"""Evidence and declared deployment targets for a project's Engineering landing."""

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.domain.architecture import EntityName
from app.domain.delivery_evidence import ProjectDeliveryEvidence
from app.domain.keys import MemoryKey
from app.domain.project_changes import ChangeRepository, CommitSHA, ExactChangeCI


class EnvironmentComponent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: MemoryKey
    name: EntityName


class EngineeringEnvironment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: EntityName
    repository_key: MemoryKey
    components: list[EnvironmentComponent] = Field(min_length=1, max_length=30)

    @model_validator(mode="after")
    def distinct_components(self):
        if len({component.key for component in self.components}) != len(self.components):
            raise ValueError("An environment must list each component once")
        return self


class EngineeringRepository(ChangeRepository):
    head_commit: CommitSHA | None = None
    ci: ExactChangeCI | None = None


class ProjectEngineering(BaseModel):
    repositories: list[EngineeringRepository]
    environments: list[EngineeringEnvironment]
    delivery: ProjectDeliveryEvidence
