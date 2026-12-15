"""Versioned, bounded project audit export format."""

from datetime import date
from hashlib import sha256
from io import BytesIO
import json
from zipfile import ZIP_DEFLATED, ZipFile

from pydantic import BaseModel, model_validator

from app.domain.keycloak_audit import KEYCLOAK_AUDIT_EVENT
from app.domain.retention import RETENTION_DELETED_EVENT, RETENTION_HOLD_EVENT


AUDIT_EVENT_TYPES = (
    "task.upserted",
    "task.completed",
    "test.run.finished",
    "project.guidance.published",
    "project.audit.exported",
    KEYCLOAK_AUDIT_EVENT,
    RETENTION_DELETED_EVENT,
    RETENTION_HOLD_EVENT,
    "github_issue_link",
)
AUDIT_EXPORT_LIMIT = 10_000


class AuditExportWindow(BaseModel):
    start: date
    end: date

    @model_validator(mode="after")
    def validate_window(self):
        if not 1 <= (self.end - self.start).days <= 31:
            raise ValueError("Use a UTC window of 1 to 31 days with an exclusive end date")
        return self


def build_audit_bundle(project, window, events):
    event_lines = b"".join(
        json.dumps(event, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        + b"\n"
        for event in events
    )
    manifest = {
        "schema_version": 2,
        "project_key": project,
        "window": {
            **window.model_dump(mode="json"),
            "timezone": "UTC",
            "end_exclusive": True,
            "basis": "recorded_at for tracker and CI events; published_at for guidance; Keycloak event time for imported membership changes",
        },
        "event_types": AUDIT_EVENT_TYPES,
        "coverage_limits": [
            "Tracker task events, completed GitHub issue links, CI outcomes, guidance publications, "
            "retention deletions and hold changes, and prior export receipts",
            "Keycloak coverage is limited to imported direct membership grants and revocations for configured project groups",
            "No local workspace-only task changes, other identity-provider events, or unattributed records",
            "No raw payloads, prompts, guidance text, credential data, or usage receipts",
        ],
        "events": {
            "file": "events.jsonl",
            "records": len(events),
            "sha256": sha256(event_lines).hexdigest(),
        },
    }
    archive = BytesIO()
    with ZipFile(archive, mode="w", compression=ZIP_DEFLATED) as bundle:
        bundle.writestr("manifest.json", json.dumps(manifest, indent=2) + "\n")
        bundle.writestr("events.jsonl", event_lines)
    return archive.getvalue()
