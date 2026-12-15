from datetime import date
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, Field, StringConstraints

from app.domain.architecture import EnforcementStatus, GitCommit
from app.domain.models import ADRStatus, EvidenceCitation, MemoryKey


class GuidanceRevision(BaseModel):
    repository_key: MemoryKey
    commit: GitCommit


class ImplementationReview(BaseModel):
    reviewer: str
    checked_at: AwareDatetime


class GuidanceRevisionEvidence(BaseModel):
    entity_key: MemoryKey
    name: str
    source: str
    path: str | None = None
    url: str | None = None
    review: ImplementationReview | None = None


class UnknownGuidanceDecision(BaseModel):
    record_key: MemoryKey
    title: str
    applicability: Literal["unknown"] = "unknown"
    reason: Literal["no_exact_implementation_evidence"] = "no_exact_implementation_evidence"


class GuidanceDecision(BaseModel):
    record_key: MemoryKey
    title: str
    decision: str
    rationale: str
    status: ADRStatus | None = None
    revision_evidence: list[GuidanceRevisionEvidence] = Field(default_factory=list)
    effective_date: date | None = None
    expiration_date: date | None = None
    last_validated: date | None = None
    source: str | None = None
    source_id: str | None = None
    evidence: list[EvidenceCitation]


class GuidanceConstraint(BaseModel):
    entity_key: MemoryKey
    name: str
    rule: str
    scope: str | None = None
    authority: str | None = None
    enforcement_status: EnforcementStatus
    constrained_entity_keys: list[MemoryKey]
    validating_test_keys: list[MemoryKey]


GuidanceText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=12000)]


class GuidanceDraftInput(BaseModel):
    text: GuidanceText
    revision: int = Field(ge=0)


class GuidanceApproval(BaseModel):
    revision: int = Field(ge=1)
    approve: Literal[True]


class GuidanceDraft(BaseModel):
    text: GuidanceText
    edited_by: str
    edited_at: AwareDatetime


class PublishedGuidance(GuidanceDraft):
    version: int = Field(ge=1)
    approved_by: str
    published_at: AwareDatetime


class GuidanceState(BaseModel):
    revision: int = 0
    draft: GuidanceDraft | None = None
    published: PublishedGuidance | None = None


class GuidanceEditor(GuidanceState):
    can_edit: bool
    can_publish: bool
    history: list[PublishedGuidance]
    next_before_version: int | None = None


class ProjectGuidance(BaseModel):
    project_key: MemoryKey
    project_name: str
    as_of: date
    revision: GuidanceRevision | None = None
    revision_note: str | None = None
    answer_basis: Literal["pinned_checkout", "revision_confirmed_adrs"] | None = None
    unknown_decision_count: int = 0
    decisions: list[GuidanceDecision]
    unknown_decisions: list[UnknownGuidanceDecision] = Field(default_factory=list)
    constraints: list[GuidanceConstraint]
    global_guidance: PublishedGuidance | None = None
    published_guidance: PublishedGuidance | None = Field(default=None, description="Published project guidance")


class GuidanceScope(BaseModel):
    entity_keys: list[MemoryKey]
    adr_keys: list[MemoryKey]
