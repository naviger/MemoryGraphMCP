from typing import Literal

from pydantic import BaseModel

from app.domain.architecture import Deployment, TestRunNode
from app.domain.models import MemoryKey


class DeploymentEvidence(BaseModel):
    deployment: Deployment
    ci_status: Literal["verified", "failed", "missing", "conflicting"]
    ci_run: TestRunNode | None = None


class ComponentDeliveryEvidence(BaseModel):
    key: MemoryKey
    name: str
    evidence: DeploymentEvidence | None = None


class ProjectDeliveryEvidence(BaseModel):
    components: list[ComponentDeliveryEvidence]
    unassigned: list[DeploymentEvidence]
    unassigned_count: int
