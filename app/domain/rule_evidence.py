from typing import Literal

from pydantic import BaseModel, Field

from app.domain.architecture import CodeLocation, CodeRevision, EntityType, GitCommit
from app.domain.models import MemoryKey
from app.domain.project_guidance import GuidanceRevisionEvidence
from app.domain.test_runs import TestFileResult, TestRunSummary

IMPLEMENTING_CODE = ("Service", "Module", "Class", "Function", "SourceFile", "ApiEndpoint")


class RuleEvidenceNode(BaseModel):
    key: MemoryKey
    name: str
    entity_type: EntityType
    source_path: str | None = None
    repository_key: MemoryKey | None = None
    source_revision: CodeRevision | None = None


class RuleEvidenceLink(BaseModel):
    node: RuleEvidenceNode
    relationship: Literal["implemented_by", "constrains", "validated_by"]
    source: str
    confidence: float
    location: CodeLocation | None = None
    revision: CodeRevision | None = None
    result: TestFileResult | None = None
    reported_failures: int = 0


class RuleEvidenceRun(TestRunSummary):
    evidence_url: str | None = None


class RuleEvidence(BaseModel):
    rule: RuleEvidenceNode
    repositories: list[RuleEvidenceNode]
    repository_key: MemoryKey | None = None
    commit: GitCommit | None = None
    applicability: Literal["unselected", "confirmed", "unconfirmed", "constraint"]
    confirmed_implementation: list[GuidanceRevisionEvidence] = Field(default_factory=list)
    implementation: list[RuleEvidenceLink]
    coverage: list[RuleEvidenceLink]
    run: RuleEvidenceRun | None = None
    can_attach: bool = False


class RuleEvidenceAttachment(BaseModel):
    repository_key: MemoryKey
    commit: GitCommit
    entity_key: MemoryKey
