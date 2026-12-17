from functools import partial
import json
from uuid import uuid4
from typing import Annotated

import anyio
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field

from app.auth.project_access import ProjectAccessDenied, current_project_access
from app.domain.architecture import EntityName, Task, TaskStatus
from app.domain.exceptions import ArchitectureGraphError
from app.domain.models import MemoryKey
from app.domain.project_workspace import (
    ProjectTaskCreate, ProjectTaskDetail, ProjectTaskPage, ProjectTaskPatch, ProjectTaskRecord,
    TaskCommit, TaskUpdate, VerificationCheck, WorkText,
)
from app.mcp.tools.auth import require_writer
from app.repositories.project_workspace import ProjectWorkspaceRepository


def register_task_completion(mcp: FastMCP, workspace: ProjectWorkspaceRepository) -> None:
    async def invoke(operation, project, run, *, write=False):
        try:
            actor = require_writer() if write else None
            access = current_project_access.get()
            if access is not None:
                access.require(project, write=write)
        except (ToolError, ProjectAccessDenied) as exc:
            permission = "write" if write else "read"
            raise ToolError(json.dumps({
                "code": "project_access_required", "operation": operation, "request_id": uuid4().hex,
                "message": f"Ask a project administrator for {permission} access to the selected project.",
            })) from exc
        try:
            return await anyio.to_thread.run_sync(partial(run, actor) if write else run)
        except (ArchitectureGraphError, ValueError) as exc:
            raise ToolError(json.dumps({
                "code": "task_request_rejected", "operation": operation, "request_id": uuid4().hex,
                "message": str(exc),
            })) from exc

    @mcp.tool(annotations={"readOnlyHint": True})
    async def list_project_tasks(
        project_key: MemoryKey, status: TaskStatus | None = None, owner: EntityName | None = None,
        after: MemoryKey | None = None, limit: Annotated[int, Field(ge=1, le=100)] = 25,
    ) -> ProjectTaskPage:
        """List native tasks in one project. Pass next_after as after to continue with the same filters."""
        return await invoke("list_project_tasks", project_key,
                            partial(workspace.list_project_tasks, project_key, status, owner, after, limit))

    @mcp.tool(annotations={"readOnlyHint": True})
    async def get_project_task(project_key: MemoryKey, task_key: MemoryKey) -> ProjectTaskDetail:
        """Read a native task with its version, criteria, goal links, dependencies, and completion evidence."""
        return await invoke("get_project_task", project_key, partial(workspace.get_project_task, project_key, task_key))

    @mcp.tool
    async def create_project_task(project_key: MemoryKey, draft: ProjectTaskCreate) -> ProjectTaskRecord:
        """Create one open workspace task, optionally with a native P0–P3 priority.

        Repeat the original request with its project-local idempotency key.
        """
        return await invoke("create_project_task", project_key,
                            partial(workspace.create_project_task, project_key, draft), write=True)

    @mcp.tool
    async def update_project_task(project_key: MemoryKey, task_key: MemoryKey, patch: ProjectTaskPatch) -> ProjectTaskRecord:
        """Apply supplied fields using the current task version.

        Set native priority to P0–P3 or send null to clear it. Change priority in GitHub
        for issue-linked tasks. Use complete_project_task to finish with evidence.
        """
        return await invoke("update_project_task", project_key,
                            partial(workspace.patch_project_task, project_key, task_key, patch), write=True)

    @mcp.tool
    async def complete_project_task(
        project_key: MemoryKey,
        task_key: MemoryKey,
        outcome: WorkText,
        commits: Annotated[list[TaskCommit] | None, Field(max_length=20)] = None,
        checks: Annotated[list[VerificationCheck] | None, Field(max_length=30)] = None,
        evidence_gap: Annotated[str | None, Field(max_length=500)] = None,
    ) -> Task:
        """Default task closure tool. Supply exact implementation SHAs and checks actually run.
        For each commit, supply implemented_adr_keys for project ADR graph entities that the
        commit implements. This records exact revision evidence for guidance automatically.
        Supply change_actor when the author of the change is known.
        If a commit or verification is unavailable or inapplicable, explain why in evidence_gap.
        """
        try:
            update = TaskUpdate(
                status="done", outcome=outcome, commits=commits or [], checks=checks or [],
                evidence_gap=evidence_gap,
            )
        except ValueError as exc:
            raise ToolError(str(exc)) from exc
        return await invoke("complete_project_task", project_key,
                            partial(workspace.task_update, project_key, task_key, update), write=True)
