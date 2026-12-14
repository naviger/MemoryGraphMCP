"""Metadata retained for one committed retention operation."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.domain.models import MemoryKey

RETENTION_BATCH_LIMIT = 100
RETENTION_DELETED_EVENT = "project.retention.deleted"


class RetentionTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["observation", "retrieval_usage"]
    key: MemoryKey
    fingerprint: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


class RetentionBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    project_key: MemoryKey
    batch_id: UUID
    actor_id: Annotated[str, StringConstraints(min_length=1, max_length=200, strip_whitespace=True)]
    recorded_at: AwareDatetime
    targets: list[RetentionTarget] = Field(max_length=RETENTION_BATCH_LIMIT)

    @model_validator(mode="after")
    def unique_targets(self):
        if len({(target.kind, target.key) for target in self.targets}) != len(self.targets):
            raise ValueError("A retention batch may name each target only once")
        return self


RETENTION_HOLD_EVENT = "project.retention.hold_changed"


class RetentionHoldChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    project_key: MemoryKey
    batch_id: UUID
    actor_id: Annotated[str, StringConstraints(min_length=1, max_length=200, strip_whitespace=True)]
    recorded_at: AwareDatetime
    target: RetentionTarget
    held: bool
