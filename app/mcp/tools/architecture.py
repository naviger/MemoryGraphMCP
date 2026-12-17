from __future__ import annotations

from functools import partial

import anyio
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from app.auth.project_access import ProjectAccessDenied, current_project_access
from app.domain.architecture import (
    ArchitectureEntity,
    ArchitectureIndexResult,
    ArchitectureLink,
    ArchitecturePath,
    ArchitectureRelationship,
    ArchitectureSearch,
    ArchitectureTrace,
    Constraint,
    ConstraintInput,
    ConversationSummary,
    ConversationSummaryInput,
    EntityName,
    Goal,
    GitCommit,
    Observation,
    ObservationInput,
    ProjectGoalInput,
)
from app.domain.exceptions import ArchitectureGraphError
from app.domain.knowledge_capture import ChangeReflectionInput
from app.domain.models import MemoryKey
from app.domain.project_guidance import ProjectGuidance
from app.mcp.tools.auth import require_writer
from app.services.architecture_service import ArchitectureService
from app.services.knowledge_capture import KnowledgeCaptureService


def register_architecture_tools(
    mcp: FastMCP,
    service: ArchitectureService,
    *,
    auth_required: bool,
) -> None:
    repository = service.repository

    @mcp.tool(annotations={"readOnlyHint": True})
    async def get_project_guidance(
        project_key: MemoryKey, repository_key: MemoryKey | None = None, commit: GitCommit | None = None,
        include_unknown_details: bool = False,
    ) -> ProjectGuidance:
        """Read published global and project guidance separately, with accepted ADRs and active constraints.

        When working in a checkout, supply its linked repository key and exact commit SHA together.
        Lead with what the pinned checkout supports when answer_basis is pinned_checkout, citing
        its paths and SHA. The pinned response omits current guidance and counts unverified ADRs.
        Set include_unknown_details only to diagnose missing evidence, never to choose a governing ADR.
        """
        try:
            return await service.get_project_guidance(project_key, repository_key, commit, include_unknown_details)
        except ArchitectureGraphError as exc:
            raise ToolError(str(exc)) from exc

    @mcp.tool
    async def review_change(change: ChangeReflectionInput) -> Observation:
        """Reflect on a change and store evidence, scoped entities, and tentative relationships."""
        try:
            actor = require_writer() if auth_required else None
            access = current_project_access.get()
            if access is not None:
                access.require(change.project_key, write=True)
        except (ToolError, ProjectAccessDenied) as exc:
            raise ToolError(
                "review_change requires a writer role and write access to the selected project. "
                "Ask an administrator for write access to this project."
            ) from exc
        capture = KnowledgeCaptureService(repository, service.memory)
        try:
            return await anyio.to_thread.run_sync(capture.reflect, change, actor)
        except ProjectAccessDenied as exc:
            raise ToolError("review_change requires readable evidence linked to the selected project.") from exc
        except ArchitectureGraphError as exc:
            raise ToolError(str(exc)) from exc

    @mcp.tool
    async def add_observation(observation: ObservationInput) -> Observation:
        """Record an agent observation with evidence, confidence, and related graph entities."""
        recorded_by = require_writer() if auth_required else None
        try:
            return await service.add_observation(observation, recorded_by)
        except ArchitectureGraphError as exc:
            raise ToolError(str(exc)) from exc

    @mcp.tool
    async def save_architectural_constraint(constraint: ConstraintInput) -> Constraint:
        """Save an architecture rule and its constrained entities and validating test suites."""
        if auth_required:
            require_writer()
        try:
            return await service.save_architectural_constraint(constraint)
        except ArchitectureGraphError as exc:
            raise ToolError(str(exc)) from exc

    @mcp.tool
    async def save_project_goal(goal: ProjectGoalInput) -> Goal:
        """Save a project goal and its complete set of supporting ADR, service, and task links."""
        if auth_required:
            require_writer()
        try:
            return await service.save_project_goal(goal)
        except ArchitectureGraphError as exc:
            raise ToolError(str(exc)) from exc

    @mcp.tool
    async def add_conversation_summary(
        conversation: ConversationSummaryInput,
    ) -> ConversationSummary:
        """Record a concise conversation summary and link the ADRs, risks, and tasks it surfaced."""
        recorded_by = require_writer() if auth_required else None
        try:
            return await service.add_conversation_summary(conversation, recorded_by)
        except ArchitectureGraphError as exc:
            raise ToolError(str(exc)) from exc

    @mcp.tool
    async def index_python_architecture(
        repository_name: EntityName,
        files: dict[str, str],
    ) -> ArchitectureIndexResult:
        """Index a complete Python source snapshot supplied as relative paths and source text."""
        if auth_required:
            require_writer()
        try:
            return await service.index_python(repository_name, files)
        except ArchitectureGraphError as exc:
            raise ToolError(str(exc)) from exc

    @mcp.tool
    async def put_architecture_entity(entity: ArchitectureEntity) -> ArchitectureEntity:
        """Create or update a first-class architecture entity by key and type."""
        if auth_required:
            require_writer()
        try:
            return await anyio.to_thread.run_sync(repository.put_entity, entity)
        except ArchitectureGraphError as exc:
            raise ToolError(str(exc)) from exc

    @mcp.tool
    async def import_architecture_memory(key: MemoryKey) -> ArchitectureEntity:
        """Add an existing ADR or domain concept to the graph using its memory key."""
        if auth_required:
            require_writer()
        try:
            return await service.import_memory(key)
        except ArchitectureGraphError as exc:
            raise ToolError(str(exc)) from exc

    @mcp.tool
    async def link_architecture_entities(
        link: ArchitectureLink, project_key: MemoryKey | None = None,
    ) -> ArchitectureRelationship:
        """Link graph entities with a typed relationship, confidence, and cited source.

        For a project-scoped goal link, supply project_key and a supports_goal link
        from the child goal to the parent goal. Both goals must belong to that project.
        """
        if auth_required:
            require_writer()
        try:
            if project_key is not None:
                return await anyio.to_thread.run_sync(partial(repository.put_link, link, project_key=project_key))
            if (link.relationship_type == "supports_goal" and
                    (access := current_project_access.get()) is not None and not access.unrestricted):
                raise ToolError("Provide project_key to link two goals in a project where you have write access.")
            return await anyio.to_thread.run_sync(repository.put_link, link)
        except ArchitectureGraphError as exc:
            raise ToolError(str(exc)) from exc

    @mcp.tool
    async def search_architecture_entities(request: ArchitectureSearch) -> list[ArchitectureEntity]:
        """Find graph entities by name, qualified name, source path, or linked memory key."""
        return await anyio.to_thread.run_sync(repository.search, request)

    @mcp.tool
    async def trace_architecture(request: ArchitectureTrace) -> list[ArchitecturePath]:
        """Follow typed graph relationships in either direction and return paths with provenance.

        For directly linked project records, use the project key, depth=1 and entity_types
        such as Observation or Task. This lookup does not depend on record titles. Task
        results include status. The bounded trace is not a paginated project inventory.
        """
        try:
            return await anyio.to_thread.run_sync(repository.trace, request)
        except ArchitectureGraphError as exc:
            raise ToolError(str(exc)) from exc
