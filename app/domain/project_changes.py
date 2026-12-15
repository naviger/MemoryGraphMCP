from datetime import date
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, Field, StringConstraints

from app.domain.project_guidance import GuidanceRevisionEvidence

CommitSHA = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}$")]
ChangeView = Literal["pulls", "commits"]


class ChangeRepository(BaseModel):
    key: str
    name: str
    github: str | None = None


class ChangeCI(BaseModel):
    run_id: str
    status: Literal["passed", "failed", "cancelled"]
    url: str


class BranchCleanup(BaseModel):
    branch: str
    deleted_at: AwareDatetime


class ProjectChange(BaseModel):
    repository_key: str
    title: str
    url: str
    author: str | None = None
    date: AwareDatetime
    commit: CommitSHA | None = None
    number: int | None = Field(default=None, gt=0)
    status: Literal["open", "draft", "merged", "closed"] | None = None
    ci: ChangeCI | None = None
    cleanup: BranchCleanup | None = None


class ProjectChanges(BaseModel):
    repositories: list[ChangeRepository]
    changes: list[ProjectChange]
    unavailable_repositories: list[str]
    limit_per_repository: int


class ChangeFile(BaseModel):
    published_commit_url: str | None = None
    line_index: list[tuple[int, int, list[str]]] = Field(default_factory=list, exclude=True)
    line_ranges: list[tuple[int, int]] = Field(default_factory=list)
    path: str
    previous_path: str | None = None
    status: str | None = None
    additions: int | None = None
    deletions: int | None = None


class ChangeImpactEntity(BaseModel):
    key: str
    name: str
    entity_type: str
    source_path: str | None = None


class ChangeImpact(BaseModel):
    indexed_at: AwareDatetime | None = None
    indexed_commits: list[str] = Field(default_factory=list)
    matched_paths: list[str] = Field(default_factory=list)
    callers: list[ChangeImpactEntity] = Field(default_factory=list)
    components: list[ChangeImpactEntity] = Field(default_factory=list)
    rules: list[ChangeImpactEntity] = Field(default_factory=list)
    coverage: list[ChangeImpactEntity] = Field(default_factory=list)
    truncated: bool = False


class ExactChangeCI(ChangeCI):
    url: str | None = None
    finished_at: AwareDatetime
    counts_reported: bool
    passed: int
    failed: int
    skipped: int


class DecisionEvidence(BaseModel):
    status: str | None = None
    record_key: str
    title: str
    implementation: list[GuidanceRevisionEvidence] = Field(default_factory=list)


class NamedTestEvidence(BaseModel):
    name: str
    status: Literal["passed", "failed", "skipped", "reported_failure", "ambiguous", "not_reported", "no_exact_run"]
    source_path: str | None = None
    url: str | None = None
    failure_paths: list[str] = Field(default_factory=list)


class VerifiedSourceExcerpt(BaseModel):
    path: str
    start: int
    end: int
    text: str
    url: str


class ChangeEvidenceBrief(BaseModel):
    source_excerpts: list[VerifiedSourceExcerpt] = Field(default_factory=list)
    changed_lines: list[str] = Field(default_factory=list)
    question: str
    as_of: date
    decisions: list[DecisionEvidence]
    conflicting_records: list[str] = Field(default_factory=list)
    named_test: NamedTestEvidence | None = None


class ChangeReview(BaseModel):
    commit: CommitSHA
    repository: ChangeRepository
    file_source: Literal["github", "capture", "unavailable"]
    files: list[ChangeFile]
    files_truncated: bool
    impact: ChangeImpact
    exact_ci: ExactChangeCI | None = None
    evidence_brief: ChangeEvidenceBrief | None = None
