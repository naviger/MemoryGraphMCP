from pydantic import AwareDatetime, BaseModel, Field

from app.domain.architecture import CodeRevision, EntityType
from app.domain.models import MemoryKey


class EvidenceSubject(BaseModel):
    key: MemoryKey
    name: str
    entity_type: EntityType


class ObservationSubject(BaseModel):
    key: MemoryKey
    name: str
    summary: str
    source: str
    timestamp: AwareDatetime
    evidence: list[str] = Field(default_factory=list)
    source_revision: CodeRevision | None = None
    subjects: list[EvidenceSubject]


class ObservationSubjects(BaseModel):
    observations: list[ObservationSubject]
    truncated: bool
