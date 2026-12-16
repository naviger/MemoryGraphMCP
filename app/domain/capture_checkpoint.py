"""Durable source checkpoints and operator-requested history scans."""

from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field

from app.domain.architecture import GitCommit
from app.domain.models import MemoryKey

CaptureStream = Literal["spool", "graph", "commits", "pulls", "index", "codex"]


class GitHubHistoryCheck(BaseModel):
    since: AwareDatetime
    until: AwareDatetime
    checked: int = Field(ge=0)
    missing: int = Field(ge=0)


class CaptureCheckpoint(BaseModel):
    stream: CaptureStream
    revision: int = 0
    cursor: str | None = None
    observed_head: str | None = None
    observed_timestamp: AwareDatetime | None = None
    last_history_action: Literal["replay", "backfill"] | None = None
    last_history_completed: AwareDatetime | None = None
    active: bool = True
    failed_count: int | None = None
    excluded_count: int | None = None
    snapshot_fingerprints: dict[str, str] | None = Field(default=None, exclude=True)
    pending_count: int | None = None
    oldest_pending: AwareDatetime | None = None
    source_timestamp: AwareDatetime | None = None
    last_success: AwareDatetime | None = None
    last_failure: AwareDatetime | None = None
    failure: str | None = None
    consecutive_failures: int = 0
    retry_at: AwareDatetime | None = None
    history_check: GitHubHistoryCheck | None = None
    history_check_error: str | None = None
    history: Literal["check", "replay", "backfill"] | None = None
    history_since: AwareDatetime | None = None
    history_requested_by: str | None = None


class CaptureHistoryInput(BaseModel):
    stream: Literal["commits", "pulls"]
    action: Literal["check", "replay", "backfill"]
    since: AwareDatetime


class CaptureRevision(BaseModel):
    sha: GitCommit
    timestamp: AwareDatetime | None = None
    branch: str | None = None


class RepositoryCaptureStatus(BaseModel):
    key: MemoryKey
    name: str
    captured: CaptureRevision | None = None
    indexed: CaptureRevision | None = None


class CaptureStatus(BaseModel):
    configured: bool
    interval_seconds: int
    streams: list[CaptureCheckpoint] = Field(default_factory=list)
    repositories: list[RepositoryCaptureStatus] = Field(default_factory=list)
