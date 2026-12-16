from datetime import date
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, Field, StringConstraints, model_validator

from app.domain.project_guidance import GuidanceRevisionEvidence
from app.domain.security_evidence import SecurityDecision, SecurityRule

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


class SourceDocumentRange(BaseModel):
    path: str
    heading: str
    end: int


class DecisionEvidence(BaseModel):
    decision: str | None = None
    status: str | None = None
    record_key: str
    title: str
    document_source: SourceDocumentRange | None = None
    implementation: list[GuidanceRevisionEvidence] = Field(default_factory=list)


class NamedTestEvidence(BaseModel):
    name: str
    status: Literal["passed", "failed", "skipped", "reported_failure", "ambiguous", "not_reported", "no_exact_run"]
    source_path: str | None = None
    url: str | None = None
    failure_paths: list[str] = Field(default_factory=list)


class SourceExcerptTarget(BaseModel):
    path: Annotated[str, StringConstraints(min_length=1, max_length=500)]
    start: int | None = Field(default=None, ge=1)
    end: int | None = Field(default=None, ge=1)
    match: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=200)] | None = None

    @model_validator(mode="after")
    def validate_location(self):
        if self.match is not None:
            if self.start is not None or self.end is not None or "\n" in self.match or "\r" in self.match:
                raise ValueError("Supply one single-line literal match or an explicit line range")
        elif self.start is None or self.end is None or not self.start <= self.end < self.start + 24:
            raise ValueError("Supply a one-based line range of at most 24 lines")
        return self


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


class ChangeSecurityRule(SecurityRule):
    matched_paths: list[str]
    test_evidence: list[NamedTestEvidence]


class ChangeSecurityDecision(SecurityDecision):
    matched_paths: list[str]
    status: Literal["active", "expired", "upcoming"]


class ChangeSecurityEvidence(BaseModel):
    status: Literal["available", "unavailable", "invalid"]
    source_url: str | None = None
    files_complete: bool
    policy_changed: bool = False
    rules: list[ChangeSecurityRule] = Field(default_factory=list)
    decisions: list[ChangeSecurityDecision] = Field(default_factory=list)


class ChangeReview(BaseModel):
    commit: CommitSHA
    repository: ChangeRepository
    file_source: Literal["github", "capture", "unavailable"]
    files: list[ChangeFile]
    files_truncated: bool
    impact: ChangeImpact
    exact_ci: ExactChangeCI | None = None
    evidence_brief: ChangeEvidenceBrief | None = None
    security: ChangeSecurityEvidence | None = None
