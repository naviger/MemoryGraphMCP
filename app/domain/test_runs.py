from __future__ import annotations

from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Annotated, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.domain.models import MemoryKey

RunStatus = Literal["passed", "failed", "cancelled"]
TestLabel = Annotated[str, StringConstraints(min_length=1, max_length=1000)]
TestRunID = Annotated[str, StringConstraints(pattern=r"^[0-9]+:[0-9]+$", max_length=64)]


class TestFailure(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: TestLabel
    source_path: TestLabel | None = None
    kind: Literal["failure", "error"]
    exception_type: Annotated[str, StringConstraints(
        max_length=100, pattern=r"^[A-Za-z_][A-Za-z_0-9]*$"
    )] | None = None


class TestWarning(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: TestLabel
    source_path: TestLabel | None = None
    message: TestLabel
    stage: Literal["build", "test"]


class TestFileResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_path: TestLabel
    passed: int = Field(ge=0)
    failed: int = Field(ge=0)
    skipped: int = Field(ge=0)

    @field_validator("source_path")
    @classmethod
    def validate_source_path(cls, value: str) -> str:
        path = PurePosixPath(value)
        if not path.parts or path.is_absolute() or ".." in path.parts or str(path) != value:
            raise ValueError("Expected a normalized repository-relative test path")
        return value


class NamedTestResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: TestLabel
    status: Literal["passed", "failed", "skipped"]
    source_path: TestLabel | None = None
    evidence_url: Annotated[str, StringConstraints(pattern=r"^https://github\.com/[^/]+/[^/]+/actions/runs/\d+/job/\d+$")] | None = None



class TestRunInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: TestRunID
    commit: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}$")]
    finished_at: AwareDatetime
    status: RunStatus
    passed: int = Field(ge=0)
    failed: int = Field(ge=0)
    skipped: int = Field(ge=0)
    failures: list[TestFailure] = Field(max_length=500)
    named_tests: list[NamedTestResult] = Field(default_factory=list, max_length=2000)
    test_files: list[TestFileResult] = Field(default_factory=list, max_length=500)
    build_status: Literal["passed", "failed", "skipped"] | None = None
    counts_reported: bool = True
    revision_basis: Literal["artifact", "workflow_head", "pr_head"] = "artifact"
    warning_count: int | None = Field(default=None, ge=0)
    warnings: list[TestWarning] = Field(default_factory=list, max_length=100)

    @field_validator("finished_at")
    @classmethod
    def normalize_time(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def validate_counts(self) -> "TestRunInput":
        if len(self.failures) > self.failed or (self.status == "passed" and self.failed):
            raise ValueError("Failure details and status must agree with the failed count")
        if self.warnings and (self.warning_count is None or len(self.warnings) > self.warning_count):
            raise ValueError("Warning details must agree with the warning count")
        paths = {item.source_path for item in self.test_files}
        if len(paths) != len(self.test_files) or any(
            sum(getattr(item, status) for item in self.test_files) > getattr(self, status)
            for status in ("passed", "failed", "skipped")
        ) or (self.test_files and not self.counts_reported):
            raise ValueError("File-level results must be unique and agree with reported totals")
        if len({(item.name, item.source_path) for item in self.named_tests}) != len(self.named_tests):
            raise ValueError("Named test identities must be unique")
        artifact_tests = [item for item in self.named_tests if item.evidence_url is None]
        if artifact_tests and (not self.counts_reported or any(
            sum(item.status == status for item in artifact_tests) > getattr(self, status)
            for status in ("passed", "failed", "skipped")
        )):
            raise ValueError("Named artifact results must agree with reported totals")
        if any(item.evidence_url and (self.status != "passed" or item.status != "passed"
               or f"/actions/runs/{self.run_id.split(':')[0]}/job/" not in item.evidence_url)
               for item in self.named_tests):
            raise ValueError("Reviewed required checks must refer to a passing job in this run")
        return self


class TestRun(TestRunInput):
    project_key: MemoryKey
    repository_key: MemoryKey
    source: Literal["github-actions"] = "github-actions"
    evidence_url: str | None = None


    def adds_artifact_to(self, previous: "TestRun") -> bool:
        identity = {"project_key", "repository_key", "commit", "run_id", "source", "status", "evidence_url"}
        return (self.revision_basis == "artifact" and self.counts_reported
                and previous.revision_basis == "workflow_head" and not previous.counts_reported
                and self.evidence_url is not None
                and self.model_dump(include=identity) == previous.model_dump(include=identity))


class TestValidationLink(BaseModel):
    key: MemoryKey
    name: str
    entity_type: Literal["ADR", "Constraint"]
    memory_key: MemoryKey | None = None


class TestFailureDetail(TestFailure):
    validations: list[TestValidationLink] = Field(default_factory=list)


class TestRunDetail(TestRun):
    failures: list[TestFailureDetail]


class LastPassingRun(BaseModel):
    run_id: TestRunID
    finished_at: AwareDatetime
    run_url: str | None = None


class ProjectTestRuns(BaseModel):
    latest_run: TestRunDetail | None = None
    run_url: str | None = None
    can_suggest_fix: bool = False
    can_review_fix: bool = False
    can_draft_fix: bool = False
    can_apply_draft: bool = False
    can_complete_fix: bool = False
    can_publish_fix: bool = False
    last_passing_run: LastPassingRun | None = None
    health: Literal["red", "yellow", "green", "unknown"] = "unknown"


class ProjectCIHealth(BaseModel):
    health: Literal["red", "yellow", "green", "unknown"]
    freshness: Literal["current", "stale", "unverified", "unknown"]
    head_commit: str | None = None
    run_commit: str | None = None


def project_ci_health(run: TestRun | None, head_commit: str | None) -> ProjectCIHealth:
    health = ci_run_health(run)
    freshness = "unknown"
    if head_commit:
        if run is None:
            freshness = "unverified"
        elif run.commit != head_commit:
            freshness = "stale"
            health = "red" if health == "red" else "yellow"
        elif run.build_status == "failed" or run.status == "cancelled" or not (
            run.revision_basis == "artifact" and run.counts_reported and (run.passed or run.failed)
        ):
            freshness = "unverified"
        else:
            freshness = "current"
    return ProjectCIHealth(
        health=health, freshness=freshness, head_commit=head_commit,
        run_commit=run.commit if run else None,
    )


def ci_run_health(run: TestRun | TestRunSummary | None) -> Literal["red", "yellow", "green", "unknown"]:
    if run is None:
        return "unknown"
    if run.status == "failed" or run.build_status == "failed" or run.failed:
        return "red"
    if run.revision_basis != "artifact" or not run.counts_reported:
        return "unknown"
    if run.build_status != "passed" or run.status != "passed" or run.warning_count is None:
        return "unknown"
    if run.warning_count:
        return "yellow"
    return "green" if run.passed else "unknown"


class TestRunSummary(BaseModel):
    run_id: TestRunID
    commit: str
    finished_at: AwareDatetime
    status: RunStatus
    passed: int
    failed: int
    skipped: int
    counts_reported: bool = True
    revision_basis: Literal["artifact", "workflow_head", "pr_head"] = "artifact"
    warning_count: int | None = None
    build_status: Literal["passed", "failed", "skipped"] | None = None


class TestRunHistory(BaseModel):
    runs: list[TestRunSummary]
    next_cursor: str | None = None


class FailingAttempt(BaseModel):
    run_id: TestRunID
    finished_at: AwareDatetime


class RecurringTestFailure(BaseModel):
    name: TestLabel
    source_path: TestLabel | None = None
    attempts: list[FailingAttempt]


class RecurringTestFailures(BaseModel):
    window_size: int
    attempts_examined: int
    failures: list[RecurringTestFailure]


class TestFixRequest(BaseModel):
    run_id: TestRunID
    failure_index: int = Field(ge=0, lt=500)
    issue_type: Literal["failure", "warning"] = "failure"
