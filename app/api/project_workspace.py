"""Project-granted task and knowledge capture endpoints."""

from datetime import UTC, date, datetime
from functools import partial
from typing import Annotated, Literal
import re

import anyio
import httpx
import structlog
from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import ValidationError

from app.auth.permissions import WRITER_REQUIRED, access_role, writer_subject
from app.auth.project_access import current_project_access
from app.domain.audit_export import AuditExportWindow
from app.domain.capture_checkpoint import CaptureCheckpoint, CaptureHistoryInput, CaptureStatus
from app.domain.exceptions import ArchitectureGraphError
from app.domain.knowledge_capture import SuggestionDecision
from app.domain.models import MemoryKey
from app.domain.task_completion_review import TaskCompletionReview
from app.services.github_history import GitHubFiles, GitHubHistory, HistoryKind, read_files, read_history
from app.domain.project_workspace import (
    AssistDraft,
    ConformanceFinding,
    FindingGroup,
    FindingGrouping,
    GitHubIssueAction,
    RecommendAgent,
    StartExecution,
    TaskEdit,
    TaskMove,
    TaskUpdate,
    TaskWorkspaceDetail,
    WorkDraft,
)


def build_workspace_router(prefix, workspace, executor, capture_workers, automatic_capture=None, *,
                           issue_trackers=None):
    issue_trackers = issue_trackers or {}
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
        items = await invoke(workspace.entities, project, False)
        task_keys = [node.key for node in items if node.entity_type == "Task"]
        task_blockers = await invoke(workspace.task_blockers, project, task_keys) if task_keys else {}
        tracker = issue_trackers.get(project)
        project_issue_links = await invoke(tracker.workspace_links) if tracker else {}
        await executor.refresh()
        return {
            "items": [
                node for node in items if node.entity_type in {"Task", "Goal", "Risk", "Constraint"}
            ],
            "can_write": can_write,
            "task_blockers": task_blockers,
            "task_issue_links": {key: project_issue_links[key] for key in task_keys if key in project_issue_links},
            "task_issue_actions": {"repository": tracker.repository, "can_create": tracker.can_create}
            if tracker and can_write else None,
            "agents": executor.modes(),
            "draft_available": bool(executor.local.url),
        }

    def require_audit_admin(project, request):
        claims = getattr(request.state, "auth_claims", {})
        actor = writer_subject(claims)
        if actor is None or access_role(claims) != "admin":
            raise HTTPException(403, "An administrator must access project audit and retention data")
        authorize(project, request)
        return actor

    @router.get("/{project}/retention-report")
    async def retention_report(
        project: MemoryKey, request: Request, response: Response,
        status: Literal["aged", "protected", "unknown_age"] | None = None,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ):
        require_audit_admin(project, request)
        report = await invoke(partial(workspace.retention_report, status=status, offset=offset, limit=limit), project)
        response.headers["Cache-Control"] = "no-store"
        return report

    @router.get("/{project}/audit-export")
    async def audit_export(project: MemoryKey, window: Annotated[AuditExportWindow, Query()],
                           request: Request):
        actor = require_audit_admin(project, request)
        archive, count = await invoke(workspace.audit_export, project, window, actor)
        structlog.get_logger().info(
            "project_audit_exported", project_key=project, actor=actor,
            start=window.start.isoformat(), end=window.end.isoformat(), records=count,
        )
        return Response(archive, media_type="application/zip", headers={
            "Content-Disposition": 'attachment; filename="project-audit.zip"',
            "Cache-Control": "no-store",
        })

    @router.post("/{project}/workspace")
    async def create(project: MemoryKey, draft: WorkDraft, request: Request):
        actor = authorize(project, request, write=True)
        return await invoke(workspace.create, project, draft, actor)

    @router.post("/{project}/workspace/tasks/{task}/github-issue")
    async def save_task_issue(project: MemoryKey, task: MemoryKey, data: GitHubIssueAction, request: Request):
        actor = authorize(project, request, write=True)
        tracker = issue_trackers.get(project)
        if not tracker:
            raise HTTPException(404, "GitHub issue tracking is not configured for this project")
        await invoke(workspace.task, project, task)
        try:
            return await tracker.save_task_issue(task, actor, data)
        except ArchitectureGraphError as error:
            raise HTTPException(409, str(error)) from error
        except httpx.HTTPStatusError as error:
            if error.response.status_code == 404 and data.action == "link":
                raise HTTPException(404, "GitHub issue was not found in the configured repository") from error
            raise HTTPException(502, "GitHub could not process the issue request") from error
        except (httpx.HTTPError, ValueError) as error:
            raise HTTPException(502, "GitHub did not confirm the request. Check GitHub before retrying.") from error

    @router.get("/{project}/adr-conformance-findings")
    async def conformance_findings(project: MemoryKey, request: Request, response: Response):
        actor = authorize(project, request)
        access = current_project_access.get()
        response.headers["Cache-Control"] = "no-store"
        items: list[ConformanceFinding] = await invoke(workspace.conformance_findings, project)
        return {"items": items,
                "can_write": bool(actor and (not access or access.unrestricted or access.grants.get(project) == "write"))}

    @router.post("/{project}/adr-conformance-findings/{finding}/task")
    async def convert_conformance_finding(project: MemoryKey, finding: MemoryKey, request: Request):
        actor = authorize(project, request, write=True)
        return await invoke(workspace.create_conformance_task, project, finding, actor)

    @router.get("/{project}/findings")
    async def project_findings(project: MemoryKey, request: Request, response: Response):
        actor = authorize(project, request)
        access = current_project_access.get()
        response.headers["Cache-Control"] = "no-store"
        items = await invoke(workspace.project_findings, project)
        task_keys = list(dict.fromkeys(item.task_key for item in items if item.task_key))
        tasks = await invoke(workspace.finding_task_summaries, project, task_keys) if task_keys else {}
        tracker = issue_trackers.get(project)
        issue_links = await invoke(tracker.workspace_links) if tracker and tasks else {}
        return {
            "items": items, "tasks": tasks,
            "task_issue_links": {key: issue_links[key] for key in tasks if key in issue_links},
            "can_write": bool(actor and (not access or access.unrestricted or access.grants.get(project) == "write")),
        }

    @router.post("/{project}/findings/suggestions")
    async def suggest_finding_groups(project: MemoryKey, request: Request) -> FindingGrouping:
        authorize(project, request, write=True)
        findings = await invoke(workspace.project_findings, project)
        try:
            return await executor.suggest_finding_groups(findings)
        except (ArchitectureGraphError, httpx.HTTPError, ValidationError, KeyError, ValueError) as exc:
            raise HTTPException(503, "The local model could not provide a valid grouping") from exc

    @router.post("/{project}/findings/{finding}/task")
    async def convert_finding(project: MemoryKey, finding: MemoryKey, request: Request):
        actor = authorize(project, request, write=True)
        return await invoke(workspace.create_finding_task, project, [finding], None, actor)

    @router.post("/{project}/findings/group-task")
    async def convert_finding_group(project: MemoryKey, group: FindingGroup, request: Request):
        actor = authorize(project, request, write=True)
        return await invoke(workspace.create_finding_task, project, group.finding_keys, group.title, actor)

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

    @router.get("/{project}/workspace/tasks/{task}/completion-review")
    async def task_completion_review(
        project: MemoryKey, task: MemoryKey, request: Request, response: Response,
    ) -> TaskCompletionReview:
        actor = authorize(project, request)
        access = current_project_access.get()
        can_write = bool(actor and (not access or access.unrestricted or access.grants.get(project) == "write"))
        result = await invoke(workspace.review_task_completion, project, task, None, can_write)
        response.headers["Cache-Control"] = "no-store"
        return result

    @router.post("/{project}/workspace/tasks/{task}/completion-review")
    async def preview_task_completion(
        project: MemoryKey, task: MemoryKey, draft: TaskUpdate, request: Request, response: Response,
    ) -> TaskCompletionReview:
        authorize(project, request, write=True)
        if draft.status != "done":
            raise HTTPException(422, "Only completion evidence can be reviewed here")
        result = await invoke(workspace.review_task_completion, project, task, draft, True)
        response.headers["Cache-Control"] = "no-store"
        return result

    @router.post("/{project}/workspace/tasks/{task}")
    async def update(project: MemoryKey, task: MemoryKey, data: TaskUpdate, request: Request):
        actor = authorize(project, request, write=True)
        return await invoke(workspace.task_update, project, task, data, actor)

    @router.post("/{project}/workspace/tasks/{task}/edit")
    async def edit(project: MemoryKey, task: MemoryKey, data: TaskEdit, request: Request):
        actor = authorize(project, request, write=True)
        return await invoke(workspace.edit_task, project, task, data, actor)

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

    @router.get("/{project}/workspace/tasks/{task}/details")
    async def task_details(project: MemoryKey, task: MemoryKey, request: Request, response: Response) -> TaskWorkspaceDetail:
        actor = authorize(project, request)
        access = current_project_access.get()
        can_write = bool(actor and (not access or access.unrestricted or access.grants.get(project) == "write"))
        result = await invoke(workspace.task_workspace_detail, project, task, can_write)
        response.headers["Cache-Control"] = "no-store"
        return result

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

    def github_source(project, request):
        authorize(project, request)
        worker = (capture_workers or {}).get(project)
        if not worker or not worker.settings.capture_github_repository:
            raise HTTPException(404, "GitHub history is not configured for this project")
        return worker

    @router.get("/{project}/github-history")
    async def github_history(
        project: MemoryKey, request: Request, response: Response,
        start: date | None = None, end: date | None = None,
    ) -> GitHubHistory:
        worker = github_source(project, request)
        if start and end and start > end:
            raise HTTPException(422, "Start date must not be after end date")
        try:
            async with worker.github_client() as client:
                history = await read_history(client, worker.settings.capture_github_repository,
                                             worker.settings.ci_github_branch, start, end)
        except httpx.HTTPError as exc:
            raise HTTPException(502, "GitHub history is temporarily unavailable") from exc
        response.headers["Cache-Control"] = "private, max-age=60"
        return history

    @router.get("/{project}/github-change-evidence")
    async def github_change_evidence(
        project: MemoryKey, request: Request, response: Response,
        shas: Annotated[list[str] | None, Query(max_length=4)] = None,
        paths: Annotated[list[str] | None, Query(max_length=150)] = None,
    ) -> dict:
        worker = github_source(project, request)
        if any(not re.fullmatch(r"[0-9a-f]{40}", sha) for sha in shas or []):
            raise HTTPException(422, "Invalid GitHub commit SHA")
        response.headers["Cache-Control"] = "no-store"
        return await invoke(workspace.graph.timeline_change_evidence, project, worker.repository, shas or [], paths or [])

    @router.get("/{project}/github-history/{kind}/{ref}/files")
    async def github_history_files(
        project: MemoryKey, kind: HistoryKind, ref: str, request: Request, response: Response,
    ) -> GitHubFiles:
        worker = github_source(project, request)
        pattern = r"[1-9][0-9]{0,9}" if kind == "pull" else r"[0-9a-f]{40}"
        if not re.fullmatch(pattern, ref):
            raise HTTPException(422, "Invalid GitHub reference")
        try:
            async with worker.github_client() as client:
                files = await read_files(client, kind, ref)
        except httpx.HTTPStatusError as exc:
            code = 404 if exc.response.status_code == 404 else 502
            raise HTTPException(code, "GitHub file changes are unavailable") from exc
        except httpx.HTTPError as exc:
            raise HTTPException(502, "GitHub file changes are temporarily unavailable") from exc
        response.headers["Cache-Control"] = "private, max-age=60"
        return files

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
