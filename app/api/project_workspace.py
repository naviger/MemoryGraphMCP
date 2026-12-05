"""Project-granted task and knowledge capture endpoints."""

from datetime import UTC, datetime
from functools import partial

import anyio
import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import ValidationError

from app.auth.permissions import WRITER_REQUIRED, writer_subject
from app.auth.project_access import current_project_access
from app.domain.capture_checkpoint import CaptureCheckpoint, CaptureHistoryInput, CaptureStatus
from app.domain.exceptions import ArchitectureGraphError
from app.domain.knowledge_capture import SuggestionDecision
from app.domain.models import MemoryKey
from app.domain.project_workspace import (
    AssistDraft,
    RecommendAgent,
    StartExecution,
    TaskMove,
    TaskUpdate,
    WorkDraft,
)


def build_workspace_router(prefix, workspace, executor, capture_workers, automatic_capture=None):
    router = APIRouter(prefix=f"{prefix}/projects", tags=["Project workspace"])

    def authorize(project, request, *, write=False):
        access = current_project_access.get()
        if access is not None:
            access.require(project, write=write)
        actor = writer_subject(getattr(request.state, "auth_claims", {}))
        if write and not actor:
            raise HTTPException(403, WRITER_REQUIRED)
        return actor

    async def invoke(fn, *args):
        try:
            return await anyio.to_thread.run_sync(partial(fn, *args))
        except ArchitectureGraphError as exc:
            raise HTTPException(409, str(exc)) from exc

    @router.get("/{project}/workspace")
    async def overview(project: MemoryKey, request: Request):
        actor = authorize(project, request)
        access = current_project_access.get()
        can_write = bool(
            actor and (not access or access.unrestricted or access.grants.get(project) == "write")
        )
        items = await invoke(workspace.entities, project)
        await executor.refresh()
        return {
            "items": [
                node for node in items if node.entity_type in {"Task", "Goal", "Risk", "Constraint"}
            ],
            "can_write": can_write,
            "agents": executor.modes(),
            "draft_available": bool(executor.local.url),
        }

    @router.post("/{project}/workspace")
    async def create(project: MemoryKey, draft: WorkDraft, request: Request):
        actor = authorize(project, request, write=True)
        return await invoke(workspace.create, project, draft, actor)

    @router.post("/{project}/workspace/draft")
    async def draft(project: MemoryKey, data: AssistDraft, request: Request):
        authorize(project, request, write=True)
        try:
            await executor.refresh()
            return await executor.local.draft(data)
        except (
            ArchitectureGraphError,
            httpx.HTTPError,
            ValidationError,
            KeyError,
            ValueError,
        ) as exc:
            raise HTTPException(503, "The local model could not generate a usable draft") from exc

    @router.post("/{project}/workspace/task-order")
    async def move(project: MemoryKey, data: TaskMove, request: Request):
        authorize(project, request, write=True)
        return await invoke(workspace.move_task, project, data)

    @router.post("/{project}/workspace/tasks/{task}")
    async def update(project: MemoryKey, task: MemoryKey, data: TaskUpdate, request: Request):
        actor = authorize(project, request, write=True)
        return await invoke(workspace.task_update, project, task, data, actor)

    @router.post("/{project}/workspace/tasks/{task}/recommend-agent")
    async def recommend(
        project: MemoryKey, task: MemoryKey, data: RecommendAgent, request: Request
    ):
        authorize(project, request, write=True)
        record = await invoke(workspace.task, project, task)
        try:
            return await executor.recommend(record, data.mode)
        except (ArchitectureGraphError, httpx.HTTPError, ValueError, KeyError) as exc:
            raise HTTPException(503, "Could not obtain an eligible agent recommendation") from exc

    @router.get("/{project}/workspace/tasks/{task}/executions")
    async def history(project: MemoryKey, task: MemoryKey, request: Request):
        authorize(project, request)
        return await invoke(workspace.executions, project, task)

    @router.post("/{project}/workspace/tasks/{task}/executions")
    async def start(project: MemoryKey, task: MemoryKey, command: StartExecution, request: Request):
        actor = authorize(project, request, write=True)
        if command.guided_repair:
            raise HTTPException(422, "Use the repair approval action")
        await executor.refresh()
        if command.mode not in executor.modes().get(command.agent, []):
            raise HTTPException(422, "This agent does not support the selected mode")
        return await invoke(workspace.start, project, task, command, actor)

    @router.post("/{project}/workspace/tasks/{task}/executions/{execution}/apply-approved")
    async def apply_approved(
        project: MemoryKey, task: MemoryKey, execution: MemoryKey, request: Request
    ):
        actor = authorize(project, request, write=True)
        await executor.refresh()
        if not await executor.can_apply_approved():
            raise HTTPException(409, "A Codex bridge with approved patch support is required")
        return await invoke(workspace.apply_approved, project, task, execution, actor)

    @router.post(
        "/{project}/workspace/tasks/{task}/executions/{execution}/fix-findings/{request_id}"
    )
    async def fix_findings(
        project: MemoryKey,
        task: MemoryKey,
        execution: MemoryKey,
        request_id: MemoryKey,
        request: Request,
    ):
        actor = authorize(project, request, write=True)
        await executor.refresh()
        if not {"IMPLEMENT", "REVIEW"} <= set(executor.modes().get("codex", [])):
            raise HTTPException(409, "Codex Implement and Review must both be enabled")
        return await invoke(workspace.fix_findings, project, task, execution, request_id, actor)

    @router.get("/{project}/workspace/tasks/{task}/executions/{execution}/repair-draft")
    async def repair_draft(
        project: MemoryKey, task: MemoryKey, execution: MemoryKey, request: Request
    ):
        authorize(project, request, write=True)
        await executor.refresh()
        if "IMPLEMENT" not in executor.modes().get("codex", []):
            raise HTTPException(409, "Codex Implement must be enabled to repair this patch")
        draft = await invoke(workspace.repair_draft, project, task, execution)
        draft["model"] = await executor.codex_model_label() or draft["model"]
        return draft

    @router.post("/{project}/workspace/tasks/{task}/executions/{execution}/retry")
    async def retry(project: MemoryKey, task: MemoryKey, execution: MemoryKey, request: Request):
        actor = authorize(project, request, write=True)
        return await invoke(workspace.retry_execution, project, task, execution, actor)

    @router.post("/{project}/workspace/tasks/{task}/executions/{execution}/cancel")
    async def cancel(project: MemoryKey, task: MemoryKey, execution: MemoryKey, request: Request):
        actor = authorize(project, request, write=True)
        jobs = await invoke(workspace.executions, project, task)
        job = next((item for item in jobs if item.key == execution), None)
        if job is None:
            raise HTTPException(404, "Execution not found")
        try:
            return await executor.cancel(job, actor)
        except ArchitectureGraphError as exc:
            raise HTTPException(409, str(exc)) from exc
        except httpx.HTTPError as exc:
            raise HTTPException(503, "The agent could not confirm cancellation") from exc

    @router.get("/{project}/suggestion-resolutions")
    async def suggestion_resolutions(project: MemoryKey, request: Request):
        actor = authorize(project, request)
        access = current_project_access.get()
        can_write = bool(
            actor and (not access or access.unrestricted or access.grants.get(project) == "write")
        )
        return {"can_write": can_write, "resolutions": await invoke(workspace.graph.suggestion_resolutions, project)}

    @router.post("/{project}/suggestions/{observation}/resolve")
    async def resolve_suggestion(project: MemoryKey, observation: MemoryKey, data: SuggestionDecision, request: Request):
        actor = authorize(project, request, write=True)
        return await invoke(workspace.graph.resolve_suggestion, project, observation, data, actor)

    @router.get("/{project}/capture")
    async def capture_status(project: MemoryKey, request: Request) -> CaptureStatus:
        authorize(project, request)
        capture = (capture_workers or {}).get(project)
        if capture:
            status = await invoke(capture.status)
        else:
            status = CaptureStatus(configured=False, interval_seconds=0)
            count, oldest = await invoke(workspace.graph.capture_journal_lag, project)
            if count:
                status.streams.append(CaptureCheckpoint(
                    stream="graph", active=False, pending_count=count, oldest_pending=oldest,
                ))
        if automatic_capture:
            source = await invoke(automatic_capture.status, project)
            if source:
                status.streams.append(source)
                status.configured = status.configured or source.active
        status.repositories = await invoke(workspace.graph.capture_repository_status, project)
        return status

    @router.post("/{project}/capture")
    async def schedule(project: MemoryKey, data: CaptureHistoryInput, request: Request):
        actor = authorize(project, request, write=True)
        capture = (capture_workers or {}).get(project)
        if not capture or data.stream not in capture.streams():
            raise HTTPException(404, "Capture stream is not configured for this project")
        if data.since >= datetime.now(UTC):
            raise HTTPException(422, "Choose a date in the past")
        return await invoke(capture.request_history, data, actor)

    return router
