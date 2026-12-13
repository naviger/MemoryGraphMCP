"""Redacted, project-attributed Keycloak group membership events."""

from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from app.domain.models import MemoryKey


KEYCLOAK_AUDIT_EVENT = "project.access.keycloak"
KeycloakPermission = Literal["read", "write"]


class KeycloakGrantGroup(BaseModel):
    model_config = ConfigDict(extra="forbid")

    group_id: UUID
    project_key: MemoryKey
    permission: KeycloakPermission


class KeycloakAuditSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_url: str = Field(min_length=1, max_length=500)
    realm: MemoryKey
    realm_id: MemoryKey
    groups: list[KeycloakGrantGroup] = Field(min_length=1, max_length=500)

    @model_validator(mode="after")
    def unique_group_bindings(self):
        if len({group.group_id for group in self.groups}) != len(self.groups):
            raise ValueError("Each group ID must have exactly one project permission binding")
        return self


class KeycloakAccessAuditEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_event_id: UUID
    realm_id: MemoryKey
    actor_realm_id: MemoryKey
    actor_id: UUID
    target_id: UUID
    group_id: UUID
    project_key: MemoryKey
    permission: KeycloakPermission
    action: Literal["grant", "revoke"]
    occurred_at: AwareDatetime


class KeycloakAuditImportResult(BaseModel):
    received: int
    attributed: int
    inserted: int
    duplicates: int
    excluded: int


def epoch_milliseconds(value: datetime) -> int:
    delta = value - datetime(1970, 1, 1, tzinfo=UTC)
    return delta.days * 86_400_000 + delta.seconds * 1_000 + delta.microseconds // 1_000
