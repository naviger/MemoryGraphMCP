"""Import bounded windows from an explicitly authorized Keycloak admin feed."""

from datetime import UTC, datetime, timedelta
import json
import re
from urllib.parse import urlsplit, quote
from uuid import UUID

import httpx

from app.domain.keycloak_audit import (
    KeycloakAccessAuditEvent, KeycloakAuditImportResult, KeycloakAuditSource, epoch_milliseconds,
)

_MAX_EVENTS = 1_000
_MAX_FEED_BYTES = 4_000_000
_MEMBERSHIP = re.compile(r"users/([0-9a-fA-F-]{36})/groups/([0-9a-fA-F-]{36})")
_ACTIONS = {"CREATE": "grant", "DELETE": "revoke"}


def _base_url(value: str) -> str:
    url = urlsplit(value)
    local = url.hostname in {"127.0.0.1", "::1", "localhost"}
    if (not url.hostname or url.username is not None or url.password is not None
            or url.query or url.fragment or (url.scheme != "https" and not (url.scheme == "http" and local))):
        raise ValueError("Use HTTPS for the audit feed, or HTTP on loopback for an isolated drill")
    return value.rstrip("/")


def _normalize_batch(events, source, start_ms, end_ms):
    bindings = {item.group_id: item for item in source.groups}
    normalized = []
    for raw in events:
        if (not isinstance(raw, dict) or raw.get("resourceType") != "GROUP_MEMBERSHIP"
                or raw.get("realmId") != source.realm_id or raw.get("error") is not None):
            continue
        operation = raw.get("operationType")
        timestamp = raw.get("time")
        path = raw.get("resourcePath")
        auth = raw.get("authDetails")
        if (not isinstance(operation, str) or operation not in _ACTIONS or type(timestamp) is not int
                or not start_ms <= timestamp < end_ms or not isinstance(path, str) or not isinstance(auth, dict)):
            continue
        match = _MEMBERSHIP.fullmatch(path)
        if match is None:
            continue
        try:
            user_id, group_id = (UUID(value) for value in match.groups())
            binding = bindings.get(group_id)
            if binding is None:
                continue
            normalized.append(KeycloakAccessAuditEvent(
                provider_event_id=raw.get("id"), realm_id=source.realm_id, actor_realm_id=auth.get("realmId"),
                actor_id=auth.get("userId"), target_id=user_id, group_id=group_id, project_key=binding.project_key,
                permission=binding.permission, action=_ACTIONS[operation],
                occurred_at=datetime.fromtimestamp(timestamp / 1_000, UTC),
            ))
        except ValueError:
            continue
    return normalized


def import_keycloak_audit(graph, source: KeycloakAuditSource, client_id: str, secret: str,
                          start: datetime, end: datetime, *, transport=None) -> KeycloakAuditImportResult:
    if (start.utcoffset() is None or end.utcoffset() is None or start.microsecond % 1_000 or end.microsecond % 1_000
            or not start < end <= datetime.now(UTC) or end - start > timedelta(days=1)):
        raise ValueError("Use a past, timezone-aware interval of up to 24 hours with millisecond precision")
    if not client_id or not secret:
        raise ValueError("Supply a dedicated audit reader client ID and secret")
    start_ms, end_ms = epoch_milliseconds(start), epoch_milliseconds(end)
    base, realm = _base_url(source.base_url), quote(source.realm, safe="")
    with httpx.Client(timeout=20, follow_redirects=False, trust_env=False, transport=transport) as client:
        token = client.post(
            f"{base}/realms/{realm}/protocol/openid-connect/token",
            data={"grant_type": "client_credentials", "client_id": client_id, "client_secret": secret},
        )
        token.raise_for_status()
        response_body = token.json()
        bearer = response_body.get("access_token") if isinstance(response_body, dict) else None
        if not isinstance(bearer, str) or not bearer:
            raise ValueError("Keycloak returned no audit reader access token")
        with client.stream(
            "GET", f"{base}/admin/realms/{realm}/admin-events",
            headers={"Authorization": f"Bearer {bearer}", "Accept": "application/json"},
            params={"resourceTypes": "GROUP_MEMBERSHIP", "dateFrom": start_ms, "dateTo": end_ms - 1,
                    "direction": "asc", "max": _MAX_EVENTS + 1},
        ) as response:
            response.raise_for_status()
            data = bytearray()
            for chunk in response.iter_bytes():
                data.extend(chunk)
                if len(data) > _MAX_FEED_BYTES:
                    raise ValueError("Audit feed response exceeded the size limit. Use a shorter interval")
    events = json.loads(data)
    if not isinstance(events, list):
        raise ValueError("Keycloak returned an unexpected admin-event response")
    if len(events) > _MAX_EVENTS:
        raise ValueError("Audit feed window contains too many events. Use a shorter interval")
    normalized = _normalize_batch(events, source, start_ms, end_ms)
    inserted = graph.record_keycloak_access_audit(
        normalized, {group.project_key for group in source.groups},
    )
    return KeycloakAuditImportResult(
        received=len(events), attributed=len(normalized), inserted=inserted,
        duplicates=len(normalized) - inserted, excluded=len(events) - len(normalized),
    )
