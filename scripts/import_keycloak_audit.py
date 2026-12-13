"""Read-only Keycloak feed import using explicitly mapped grant groups."""

import argparse
from datetime import datetime
import os
from pathlib import Path

import httpx
from pydantic import ValidationError

from app.config.settings import get_settings
from app.domain.exceptions import ArchitectureGraphError
from app.domain.keycloak_audit import KeycloakAuditSource
from app.repositories.factory import build_repository
from app.services.keycloak_audit import import_keycloak_audit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="JSON configuration for one Keycloak realm")
    parser.add_argument("--start", type=datetime.fromisoformat, required=True, help="Inclusive ISO 8601 timestamp")
    parser.add_argument("--end", type=datetime.fromisoformat, required=True, help="Exclusive ISO 8601 timestamp")
    args = parser.parse_args()
    try:
        source = KeycloakAuditSource.model_validate_json(args.source.read_text())
        graph = build_repository(get_settings()).architecture
        result = import_keycloak_audit(
            graph, source,
            os.environ.get("MGMCP_KEYCLOAK_AUDIT_CLIENT_ID", ""),
            os.environ.get("MGMCP_KEYCLOAK_AUDIT_CLIENT_SECRET", ""), args.start, args.end,
        )
    except ValidationError:
        parser.exit(1, "Invalid audit source configuration. Check realm IDs and unique group bindings.\n")
    except httpx.HTTPStatusError as exc:
        parser.exit(1, f"Keycloak rejected the audit request (HTTP {exc.response.status_code}).\n")
    except (httpx.RequestError, OSError):
        parser.exit(1, "Could not read the audit configuration or reach Keycloak.\n")
    except (ArchitectureGraphError, ValueError) as exc:
        parser.exit(1, f"Audit import aborted: {exc}\n")
    print(result.model_dump_json())


if __name__ == "__main__":
    main()
