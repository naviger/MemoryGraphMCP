from datetime import UTC, datetime, timedelta
import json
from uuid import uuid4

import httpx
import pytest

from app.domain.keycloak_audit import KeycloakAuditSource, epoch_milliseconds
from app.services.keycloak_audit import import_keycloak_audit


def test_audit_feed_filters_and_redacts_before_storage():
    group, target, actor, eid = (str(uuid4()) for _ in range(4))
    source = KeycloakAuditSource(base_url="http://127.0.0.1:8080", realm="example", realm_id="realm-primary",
                                 groups=[{"group_id": group, "project_key": "alpha", "permission": "read"}])
    start = datetime(2025, 1, 1, tzinfo=UTC)
    end = start + timedelta(hours=1)
    row = {
        "id": eid, "resourceType": "GROUP_MEMBERSHIP", "realmId": source.realm_id, "operationType": "CREATE",
        "time": epoch_milliseconds(start), "resourcePath": f"users/{target}/groups/{group}",
        "authDetails": {"userId": actor, "realmId": "master", "ipAddress": "private"},
        "representation": "private representation", "details": {"email": "private"},
    }
    invalid = [
        {"realmId": "other"}, {"id": None}, {"error": "forbidden"}, {"operationType": "UPDATE"},
        {"time": epoch_milliseconds(end)}, {"resourcePath": f"users/{target}/groups/{uuid4()}"},
        {"resourcePath": f"users/{target}/groups/{group}/child"}, {"authDetails": None},
    ]

    def handler(request):
        if request.method == "POST":
            assert request.url.path == "/realms/example/protocol/openid-connect/token"
            assert b"client_credentials" in request.content
            return httpx.Response(200, json={"access_token": "token"})
        assert request.url.path == "/admin/realms/example/admin-events"
        assert request.headers["Authorization"] == "Bearer token"
        assert request.url.params["dateTo"] == str(epoch_milliseconds(end) - 1)
        return httpx.Response(200, json=[row, *({**row, **values} for values in invalid)])

    class Graph:
        def record_keycloak_access_audit(self, events, projects):
            assert projects == {"alpha"}
            event, = events
            assert event.action == "grant"
            assert str(event.target_id) == target
            assert "private" not in json.dumps(event.model_dump(mode="json"))
            return 1

    result = import_keycloak_audit(Graph(), source, "reader", "secret", start, end,
                                   transport=httpx.MockTransport(handler))
    assert (result.received, result.attributed, result.inserted, result.excluded) == (9, 1, 1, 8)


def test_audit_import_rejects_overflow_and_unsafe_remote_transport():
    source = KeycloakAuditSource(base_url="https://keycloak.example", realm="example", realm_id="realm-main",
                                 groups=[{"group_id": str(uuid4()), "project_key": "alpha", "permission": "read"}])
    start = datetime(2025, 1, 1, tzinfo=UTC)
    end = start + timedelta(hours=1)

    def handler(request):
        if request.method == "POST":
            return httpx.Response(200, json={"access_token": "token"})
        return httpx.Response(200, json=[{}] * 1001)

    with pytest.raises(ValueError, match="too many"):
        import_keycloak_audit(None, source, "reader", "secret", start, end, transport=httpx.MockTransport(handler))
    insecure = source.model_copy(update={"base_url": "http://keycloak.example"})
    with pytest.raises(ValueError, match="Use HTTPS"):
        import_keycloak_audit(None, insecure, "reader", "secret", start, end)
