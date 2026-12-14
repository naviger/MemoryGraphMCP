"""Run one explicitly identified project retention batch or replay its recovery receipt."""

import argparse
import json
import sqlite3
from pathlib import Path
from uuid import UUID

from pydantic import TypeAdapter, ValidationError

from app.config.settings import Settings
from app.domain.exceptions import ArchitectureGraphError
from app.domain.models import MemoryKey
from app.domain.retention import RETENTION_BATCH_LIMIT, RetentionBatch, RetentionHoldChange
from app.repositories.factory import build_repository
from scripts.retention_journal import open_retention_journal


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    apply = commands.add_parser("apply")
    apply.add_argument("--batch-id", type=UUID, required=True)
    apply.add_argument("--actor", required=True)
    apply.add_argument("--limit", type=int, default=RETENTION_BATCH_LIMIT)
    apply.add_argument("--journal", type=Path, required=True)
    hold = commands.add_parser("hold")
    hold.add_argument("--journal", type=Path, required=True)
    hold.add_argument("--batch-id", type=UUID, required=True)
    hold.add_argument("--actor", required=True)
    hold.add_argument("--kind", choices=("observation", "retrieval_usage"), required=True)
    hold.add_argument("--key", required=True)
    hold.add_argument("--state", choices=("set", "release"), required=True)
    recover = commands.add_parser("recover")
    recover.add_argument("--journal", type=Path, required=True)
    export = commands.add_parser("export")
    export.add_argument("--batch-id", type=UUID, required=True)
    replay = commands.add_parser("replay")
    replay.add_argument("--receipt", type=Path, required=True)
    args = parser.parse_args()
    settings = Settings(_env_file=None)
    if args.command != "export" and settings.retention_operation_mode != "maintenance":
        parser.exit(2, "Retention is report-only. Maintenance operations are disabled.\n")

    try:
        project = TypeAdapter(MemoryKey).validate_python(args.project)
        graph = build_repository(settings).architecture
        if args.command in {"apply", "hold", "recover"}:
            with open_retention_journal(args.journal, existing=args.command == "recover") as journal:
                if args.command == "recover":
                    changes = deletions = 0
                    for operation in journal.recover(project):
                        if isinstance(operation, RetentionHoldChange):
                            changes += graph.replay_retention_hold(operation)
                        else:
                            deletions += graph.replay_retention_batch(operation)
                    print(json.dumps({"holds_replayed": changes, "deletions_replayed": deletions}))
                else:
                    operation = record_operation(graph, journal, project, args)
                    print(operation.model_dump_json())
        elif args.command == "export":
            print(graph.read_retention_batch(project, args.batch_id).model_dump_json())
        else:
            batch = RetentionBatch.model_validate_json(args.receipt.read_bytes())
            if batch.project_key != project:
                raise ValueError("Receipt does not belong to the requested project")
            print(json.dumps({"replayed": graph.replay_retention_batch(batch)}))
    except (ValidationError, ArchitectureGraphError, OSError, sqlite3.Error, ValueError) as exc:
        parser.exit(1, f"Retention operation stopped: {exc}\n")


def record_operation(graph, journal, project, args):
    actor = args.actor.strip()
    pending = journal.pending()
    if pending is not None:
        if (pending.project_key, pending.batch_id, pending.actor_id) != (project, args.batch_id, actor):
            raise ValueError("Retry the unresolved operation with its original parameters first")
        if args.command == "hold" and isinstance(pending, RetentionHoldChange):
            if (args.kind, args.key, args.state == "set") != (pending.target.kind, pending.target.key, pending.held):
                raise ValueError("The unresolved hold has different details")
            graph.replay_retention_hold(pending)
        elif args.command == "apply" and isinstance(pending, RetentionBatch):
            graph.replay_retention_batch(pending)
        else:
            raise ValueError("The unresolved operation has a different type")
        operation = pending
    elif args.command == "hold":
        key = TypeAdapter(MemoryKey).validate_python(args.key)
        operation = graph.change_retention_hold(
            project, args.batch_id, actor, args.kind, key, args.state == "set", prepare=journal.prepare,
        )
    else:
        operation = graph.apply_retention_batch(project, args.batch_id, actor, args.limit, prepare=journal.prepare)
    journal.commit(operation)
    return operation


if __name__ == "__main__":
    main()
