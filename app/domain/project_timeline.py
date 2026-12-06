"""Dated project activity with explicit date provenance."""

from datetime import date
from typing import Annotated, Literal, get_args

from pydantic import AwareDatetime, BaseModel, Field, StringConstraints, model_validator

from app.domain.models import MemoryKey
from app.domain.project_workspace import VerificationCheck
from app.domain.test_runs import TestRunID, TestRunSummary


TimelineKind = Literal[
    "task", "adr", "commit", "pull_request", "test_run", "guidance",
    "observation", "constraint", "goal", "risk", "evaluation", "index", "deployment",
    "repository", "domain_concept", "service", "module", "class", "function",
    "source_file", "api_endpoint", "database_collection", "test_suite", "test_check",
]


ARCHITECTURE_KINDS = {
    "ADR": "adr", "Repository": "repository", "DomainConcept": "domain_concept", "Service": "service",
    "Module": "module", "Class": "class", "Function": "function", "SourceFile": "source_file",
    "ApiEndpoint": "api_endpoint", "DatabaseCollection": "database_collection", "TestSuite": "test_suite",
}
TimelineRevision = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,128}:[0-9a-f]{40}(?:[0-9a-f]{24})?$")]


class ProjectTimelineQuery(BaseModel):
    kind: TimelineKind | None = None
    kinds: list[TimelineKind] = Field(default_factory=list, max_length=len(get_args(TimelineKind)))
    start: date | None = None
    end: date | None = None
    related_keys: list[MemoryKey] = Field(default_factory=list, max_length=100)
    related_runs: list[TestRunID] = Field(default_factory=list, max_length=100)
    related_revisions: list[TimelineRevision] = Field(default_factory=list, max_length=100)
    health_only: bool = False
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=40, ge=1, le=100)

    @property
    def selected_kinds(self) -> list[TimelineKind]:
        return list(dict.fromkeys([*self.kinds, *([self.kind] if self.kind else [])]))

    @property
    def related_only(self) -> bool:
        return bool(self.related_keys or self.related_runs or self.related_revisions)

    @model_validator(mode="after")
    def ordered_dates(self):
        if self.start and self.end and self.start > self.end:
            raise ValueError("Start date must not be after end date")
        return self


class TimelineEntry(BaseModel):
    id: str
    kind: TimelineKind
    title: str
    action: str
    timestamp: AwareDatetime
    basis: Literal["occurred", "recorded", "effective"]
    source: str | None = None
    destination: Literal["entities", "records", "Testing", "Guidance", "Effectiveness"] | None = None
    key: MemoryKey | None = None
    run_id: TestRunID | None = None
    revision_match: bool = False


class CodeLifecycleEvent(BaseModel):
    timestamp: AwareDatetime
    action: Literal["created", "changed", "deleted"]
    source: Literal["github", "local", "unknown"] = "unknown"
    source_url: str | None = None
    key: MemoryKey
    revision: str | None = None
    branch: str | None = None


class CodeLifecycle(BaseModel):
    repository_key: MemoryKey | None = None
    repository: str
    path: str
    events: list[CodeLifecycleEvent]


class TimelineCheckReport(BaseModel):
    key: MemoryKey
    timestamp: AwareDatetime
    checks: list[VerificationCheck]


class TimelineTestDay(BaseModel):
    day: date
    ci_runs: int
    latest_run: TestRunSummary | None = None
    health: Literal["red", "yellow", "green", "unknown"] = "unknown"
    reports: list[TimelineCheckReport] = Field(default_factory=list)


class ProjectTimeline(BaseModel):
    entries: list[TimelineEntry]
    next_offset: int | None = None
    counts: dict[TimelineKind, int] = Field(default_factory=dict)
    code: list[CodeLifecycle] = Field(default_factory=list)
    test_days: list[TimelineTestDay] = Field(default_factory=list)
    check_report: TimelineCheckReport | None = None
    test_result: TestRunSummary | None = None
    test_health: Literal["red", "yellow", "green", "unknown"] = "unknown"
