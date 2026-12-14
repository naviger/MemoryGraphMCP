"""Durable, host-local write-ahead journal for the retention maintenance CLI."""

from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import sqlite3

from app.domain.retention import RetentionBatch, RetentionHoldChange


class RetentionJournal:
    def __init__(self, connection):
        self.connection = connection

    @staticmethod
    def _decode(row):
        kind, body = row
        return (RetentionHoldChange if kind == "hold" else RetentionBatch).model_validate_json(body)

    def pending(self):
        row = self.connection.execute(
            "SELECT kind, body FROM operations WHERE committed = 0 ORDER BY sequence LIMIT 1"
        ).fetchone()
        return self._decode(row) if row is not None else None

    def prepare(self, operation):
        kind = "hold" if isinstance(operation, RetentionHoldChange) else "delete"
        values = (operation.project_key, str(operation.batch_id), kind, operation.model_dump_json())
        with self.connection:
            self.connection.execute(
                "INSERT INTO operations(project, operation_id, kind, body) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(project, operation_id) DO NOTHING", values,
            )
            row = self.connection.execute(
                "SELECT kind, body FROM operations WHERE project = ? AND operation_id = ?", values[:2]
            ).fetchone()
            if self._decode(row) != operation:
                raise ValueError("Operation ID has different evidence in the external journal")

    def commit(self, operation):
        with self.connection:
            self.connection.execute(
                "UPDATE operations SET committed = 1 WHERE project = ? AND operation_id = ?",
                (operation.project_key, str(operation.batch_id)),
            )

    def recover(self, project):
        if self.pending() is not None:
            raise ValueError("External journal has an unresolved operation; reconcile it before recovery")
        rows = self.connection.execute(
            "SELECT kind, body FROM operations WHERE project = ? ORDER BY sequence", (project,)
        )
        for row in rows:
            yield self._decode(row)


@contextmanager
def open_retention_journal(path: Path, *, existing: bool):
    if not path.is_absolute():
        raise ValueError("The external journal must have an absolute path")
    if path.is_symlink() or (existing and not path.is_file()):
        raise ValueError("An existing regular external journal is required")
    previous_umask = os.umask(0o077)
    try:
        lock_path = path.with_name(path.name + ".lock")
        fd = os.open(lock_path, os.O_RDWR | os.O_NOFOLLOW | os.O_CREAT, 0o600)
        with os.fdopen(fd, "rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            journal_fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | (0 if existing else os.O_CREAT), 0o600)
            with os.fdopen(journal_fd, "rb") as journal_file:
                if os.fstat(journal_file.fileno()).st_mode & 0o077:
                    raise ValueError("External journal must be private to the operator")
            connection = sqlite3.connect(path)
            try:
                connection.execute("PRAGMA synchronous = FULL")
                connection.execute("PRAGMA fullfsync = ON")
                if not existing:
                    connection.execute(
                        """CREATE TABLE IF NOT EXISTS operations (
                            sequence INTEGER PRIMARY KEY,
                            project TEXT NOT NULL,
                            operation_id TEXT NOT NULL,
                            kind TEXT NOT NULL CHECK(kind IN ('hold', 'delete')),
                            body TEXT NOT NULL,
                            committed INTEGER NOT NULL DEFAULT 0 CHECK(committed IN (0, 1)),
                            UNIQUE(project, operation_id)
                        )"""
                    )
                    directory = os.open(path.parent, os.O_RDONLY)
                    try:
                        os.fsync(directory)
                    finally:
                        os.close(directory)
                yield RetentionJournal(connection)
            finally:
                connection.close()
    finally:
        os.umask(previous_umask)
