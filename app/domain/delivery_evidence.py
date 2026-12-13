from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from app.domain.architecture import (CodeRevision, Deployment, DeploymentComponentReceipt, EntityName,
                                     TestRunNode)
from app.domain.models import MemoryKey


class DeploymentEvidence(BaseModel):
    deployment: Deployment
    ci_status: Literal["verified", "failed", "missing", "conflicting"]
    ci_run: TestRunNode | None = None


class ComponentDeliveryEvidence(BaseModel):
    key: MemoryKey
    name: str
    evidence: DeploymentEvidence | None = None
    receipts: list[DeploymentEvidence] = Field(default_factory=list)


class ProjectDeliveryEvidence(BaseModel):
    components: list[ComponentDeliveryEvidence]
    unassigned: list[DeploymentEvidence]
    unassigned_count: int


class DeploymentReceiptInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_key: MemoryKey
    revision: CodeRevision
    environment: EntityName
    verified_at: AwareDatetime
    components: list[DeploymentComponentReceipt] = Field(min_length=1, max_length=30)

    @model_validator(mode="after")
    def unique_components(self):
        if len({item.component_key for item in self.components}) != len(self.components):
            raise ValueError("List each runtime component once")
        if len({item.container_id for item in self.components}) != len(self.components):
            raise ValueError("List each running container once")
        return self
