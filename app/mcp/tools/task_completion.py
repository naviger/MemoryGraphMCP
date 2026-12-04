from functools import partial
from typing import Annotated

import anyio
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field

from app.auth.project_access import current_project_access
from app.domain.architecture import Task
from app.domain.exceptions import ArchitectureGraphError
from app.domain.models import MemoryKey
from app.domain.project_workspace import TaskCommit, TaskUpdate, VerificationCheck, WorkText
from app.mcp.tools.auth import require_writer
from app.repositories.project_workspace import ProjectWorkspaceRepository


def register_task_completion(mcp: FastMCP, workspace: ProjectWorkspaceRepository) -> None:
    @mcp.tool
    async def complete_project_task(
        project_key: MemoryKey,
        task_key: MemoryKey,
        outcome: WorkText,
        commits: Annotated[list[TaskCommit] | None, Field(max_length=20)] = None,
        checks: Annotated[list[VerificationCheck] | None, Field(max_length=30)] = None,
    ) -> Task:
        """Complete a project task and attach its implementation commits and reported checks."""
        actor = require_writer()
        access = current_project_access.get()
        if access is not None:
            access.require(project_key, write=True)
        try:
            update = TaskUpdate(status="done", outcome=outcome, commits=commits or [], checks=checks or [])
            return await anyio.to_thread.run_sync(
                partial(workspace.task_update, project_key, task_key, update, actor)
            )
        except (ArchitectureGraphError, ValueError) as exc:
            raise ToolError(str(exc)) from exc
