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
        evidence_gap: Annotated[str | None, Field(max_length=500)] = None,
    ) -> Task:
        """Default task closure tool. Supply exact implementation SHAs and checks actually run.
        For each commit, supply implemented_adr_keys for project ADR graph entities that the
        commit implements. This records exact revision evidence for guidance automatically.
        Supply change_actor when the author of the change is known.
        If a commit or verification is unavailable or inapplicable, explain why in evidence_gap.
        """
        actor = require_writer()
        access = current_project_access.get()
        if access is not None:
            access.require(project_key, write=True)
        try:
            update = TaskUpdate(
                status="done", outcome=outcome, commits=commits or [], checks=checks or [],
                evidence_gap=evidence_gap,
            )
            return await anyio.to_thread.run_sync(
                partial(workspace.task_update, project_key, task_key, update, actor)
            )
        except (ArchitectureGraphError, ValueError) as exc:
            raise ToolError(str(exc)) from exc
