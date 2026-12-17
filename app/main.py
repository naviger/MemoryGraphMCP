from __future__ import annotations

from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path
from time import monotonic

import anyio
import structlog
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastmcp.utilities.lifespan import combine_lifespans

from app.api.agent_settings import build_agent_settings_router
from app.api.effectiveness import build_effectiveness_router
from app.api.project_workspace import build_workspace_router
from app.api.review import REVIEW_API_PREFIX, build_review_router
from app.api.test_runs import build_test_run_router
from app.auth.browser_oidc import BrowserOIDC
from app.auth.jwt import JWTVerifier
from app.auth.middleware import BearerTokenMiddleware
from app.auth.project_access import ProjectAccessDenied
from app.config.logging import configure_logging
from app.config.settings import Settings, get_settings
from app.config.telemetry import configure_telemetry, instrument_fastapi
from app.domain.review_details import SearchEmbeddingDiagnostics
from app.mcp.server import build_mcp_server
from app.repositories.factory import build_repository
from app.repositories.project_workspace import ProjectWorkspaceRepository
from app.repositories.scoped import ScopedRepositories
from app.services.agent_settings import AgentRegistry
from app.services.architecture_service import ArchitectureService
from app.services.ask_graph import AskGraphService
from app.services.automatic_capture import AutomaticCapture
from app.services.capture_worker import CaptureWorker
from app.services.context_package import ContextPackageService
from app.services.effectiveness import EffectivenessService
from app.services.embeddings import EmbeddingService
from app.services.github_issues import GitHubIssueSync
from app.services.github_test_runs import GitHubBranchHead, poll_test_runs
from app.services.ingestion_service import MemoryIngestionService
from app.services.knowledge_base import StaticKnowledgeBase
from app.services.knowledge_capture import KnowledgeCaptureService
from app.services.observability import MemoryObservability
from app.services.project_changes import ProjectChangesService
from app.services.review_details import ReviewDetailService
from app.services.review_queue import ReviewQueueService
from app.services.search_service import MemorySearchService
from app.services.task_execution import TaskExecutor
from app.services.test_fix import TestFixService
from app.services.token_usage import TokenUsageService

logger = structlog.get_logger(__name__)
_EMBEDDING_PROBE_INTERVAL_SECONDS = 5.0


def create_application(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings)
    configure_telemetry(settings)

    repository = build_repository(settings)
    observability = MemoryObservability()
    embedding_service = EmbeddingService.from_settings(settings)
    embedding_probe_lock = anyio.Lock()
    graph_repository = getattr(repository, "architecture", None)
    issue_trackers = {}
    if graph_repository:
        for project_key, target in settings.issue_tracker_targets().items():
            tracker_settings = settings.model_copy(update={
                "ci_github_read_token": target.read_token,
                "github_issue_tracker_write_token": target.write_token,
                "github_issue_task_map": target.task_map,
            })
            issue_trackers[project_key] = GitHubIssueSync(
                tracker_settings, graph_repository, target.repository, project_key,
            )
    scoped = ScopedRepositories(repository) if settings.project_authorization_required else None
    request_memory = scoped.memory if scoped else repository
    request_graph = scoped.graph if scoped else graph_repository
    service = MemorySearchService(repository=request_memory, embedding_service=embedding_service, observability=observability)
    ingestion_service = MemoryIngestionService(repository=request_memory, embedding_service=embedding_service, observability=observability)
    knowledge_base = StaticKnowledgeBase()
    ci_head = GitHubBranchHead()
    architecture_service = ArchitectureService(request_graph, request_memory) if request_graph else None
    configured_issue_tasks = {
        project: frozenset(tracker.settings.github_issue_task_map.values())
        for project, tracker in issue_trackers.items()
    }
    workspace = (ProjectWorkspaceRepository(graph_repository, configured_issue_tasks)
                 if hasattr(graph_repository, "_transaction") else None)
    mcp = build_mcp_server(
        settings=settings,
        service=service,
        knowledge_base=knowledge_base,
        ingestion_service=ingestion_service,
        architecture_service=architecture_service,
        workspace=workspace,
    )
    # A project-scoped tool call must use the bearer token for that HTTP request.
    mcp_app = mcp.http_app(path="/", stateless_http=True) if scoped else mcp.http_app(path="/")

    agent_registry = AgentRegistry(settings, graph_repository) if workspace else None
    executor = TaskExecutor(settings, workspace, repository, agent_registry) if workspace else None
    capture_workers = {}
    if graph_repository:
        capture_service = KnowledgeCaptureService(graph_repository, repository)
        if settings.capture_project_key:
            capture_workers[settings.capture_project_key] = CaptureWorker(settings, capture_service)
        for target in settings.forward_capture_targets:
            worker_settings = settings.model_copy(update={
                "capture_project_key": target.project_key,
                "capture_repository_key": target.repository_key,
                "capture_github_repository": target.github_repository,
                "ci_github_read_token": target.github_read_token or settings.ci_github_read_token,
                "ci_github_branch": target.branch,
                "capture_index_github": target.index_github,
                "capture_spool": "",
            })
            capture_workers[target.project_key] = CaptureWorker(
                worker_settings, capture_service, since=target.start_at, baseline_commit=target.baseline_commit,
            )

    automatic_capture = (
        AutomaticCapture(Path(settings.capture_spool) / "codex", KnowledgeCaptureService(graph_repository, repository))
        if graph_repository and settings.capture_spool else None
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.settings = settings
        app.state.repository = repository
        app.state.service = service
        app.state.ingestion_service = ingestion_service
        app.state.embedding_service = embedding_service
        app.state.observability = observability
        app.state.mcp = mcp
        embedding_status = await anyio.to_thread.run_sync(embedding_service.ensure_ready)
        app.state.embedding_status = embedding_status
        app.state.embedding_probe_due = monotonic() + _EMBEDDING_PROBE_INTERVAL_SECONDS
        if embedding_status["status"] == "unavailable" and settings.embed_require_ready:
            raise RuntimeError(embedding_status["error_summary"] or "Embedding capability unavailable")
        check_storage = repository.ensure_storage_ready if settings.arango_provision_storage else repository.ensure_connected
        await anyio.to_thread.run_sync(check_storage)
        logger.info(
            "memorygraphmcp_storage_ready",
            database=settings.arango_database,
            username=settings.arango_username,
            documents_collection=settings.arango_documents_collection,
            edges_collection=settings.arango_edges_collection,
            vectors_collection=settings.arango_vectors_collection,
            search_view=settings.arango_search_view,
            vector_view=settings.arango_vector_view,
        )
        logger.info("memorygraphmcp_starting", environment=settings.environment, embedding_status=embedding_status)
        async with anyio.create_task_group() as background:
            for tracker in issue_trackers.values():
                background.start_soon(tracker.run)
            if graph_repository and all((
                settings.ci_github_repository, settings.ci_project_key,
                settings.ci_repository_key,
            )):
                background.start_soon(poll_test_runs, settings, graph_repository, ci_head)
            if automatic_capture:
                background.start_soon(automatic_capture.run, min(settings.capture_interval, 2))
            for worker in capture_workers.values():
                background.start_soon(worker.run)
            if executor:
                background.start_soon(executor.run)
            try:
                yield
            finally:
                background.cancel_scope.cancel()
        logger.info("memorygraphmcp_stopping")

    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        lifespan=combine_lifespans(lifespan, mcp_app.lifespan),
    )
    @app.exception_handler(ProjectAccessDenied)
    async def deny_project_access(request: Request, exc: ProjectAccessDenied):
        return JSONResponse({"detail": str(exc)}, status_code=403)

    verifier = JWTVerifier(settings)
    browser_oidc = BrowserOIDC(settings, verifier)
    app.include_router(browser_oidc.router())
    if settings.auth_required:
        app.add_middleware(
            BearerTokenMiddleware,
            verifier=verifier,
            protected_prefix=settings.mcp_mount_path,
            additional_prefixes=(REVIEW_API_PREFIX,),
            browser=browser_oidc,
            project_claim=settings.project_grants_claim if scoped else None,
            api_key_sha256=settings.api_key_sha256,
            api_key_role=settings.api_key_role,
            api_key_projects=tuple(settings.api_key_projects),
            api_key_enrolled_projects=(
                graph_repository.automatic_project_keys
                if graph_repository and settings.api_key_allow_automatic_projects else None
            ),
        )
    provider = embedding_service.primary_provider
    review_details = ReviewDetailService(
        request_memory,
        request_graph,
        SearchEmbeddingDiagnostics(
            provider=provider.name,
            model=provider.model,
            dimension=provider.dimension,
            version=getattr(provider, "version", None),
        ),
        workspace=workspace,
    )
    context_packages = ContextPackageService(request_graph, request_memory) if request_graph else None
    def issue_tracker_status(project: str):
        tracker = issue_trackers.get(project)
        return tracker.status if tracker else None

    app.include_router(build_review_router(
        ReviewQueueService(request_memory), review_details,
        AskGraphService(request_memory, review_details, context_packages), settings.auth_required, service,
        ci_github_repository=settings.ci_github_repository,
        ci_project_key=settings.ci_project_key,
        ci_head=ci_head.current,
        tracker_project_key=settings.graph_event_project_key,
        github_issue_sync=issue_tracker_status,
        ci_repository_key=settings.ci_repository_key,
        test_fixes=TestFixService(settings, request_graph, request_memory)
        if graph_repository else None,
        changes=ProjectChangesService(settings, request_graph, context_packages, request_memory) if graph_repository else None,
        context_packages=context_packages,
        workspace=workspace,
        usage=TokenUsageService(request_graph) if graph_repository and hasattr(graph_repository, "record_usage") else None,
    ))
    if graph_repository is not None and hasattr(graph_repository, "effectiveness_graph"):
        app.include_router(build_effectiveness_router(
            EffectivenessService(request_graph, request_memory), REVIEW_API_PREFIX,
        ))
    if workspace:
        app.include_router(build_agent_settings_router(REVIEW_API_PREFIX, agent_registry))
        app.include_router(build_workspace_router(
            REVIEW_API_PREFIX, workspace, executor, capture_workers, automatic_capture,
            issue_trackers=issue_trackers,
        ))
    app.include_router(build_test_run_router(settings, graph_repository))
    app.mount(settings.mcp_mount_path, mcp_app)
    instrument_fastapi(app)

    async def get_embedding_status() -> dict[str, object]:
        async with embedding_probe_lock:
            if monotonic() >= getattr(app.state, "embedding_probe_due", 0.0):
                app.state.embedding_status = await anyio.to_thread.run_sync(
                    partial(embedding_service.ensure_ready, pull_model=False),
                )
                app.state.embedding_probe_due = monotonic() + _EMBEDDING_PROBE_INTERVAL_SECONDS
            return app.state.embedding_status

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, object]:
        embedding_status = await get_embedding_status()
        status = "ok" if embedding_status["status"] in {"ready", "degraded"} else "error"
        payload = {
            "status": status,
            "embedding.status": embedding_status["status"],
            "embedding.model": embedding_status["model"],
            "embedding.provider_url": embedding_status["provider_url"],
            "embedding.last_probe_at": embedding_status.get("last_probe_at"),
            "embedding.error_summary": embedding_status.get("error_summary"),
        }
        return payload

    @app.get("/readyz", include_in_schema=False)
    async def readyz() -> dict[str, object]:
        try:
            await anyio.to_thread.run_sync(repository.ensure_connected)
        except Exception:  # pragma: no cover - readiness should surface infrastructure failures
            raise HTTPException(status_code=503, detail="Not ready")
        embedding_status = await get_embedding_status()
        if embedding_status["status"] == "unavailable" and settings.embed_require_ready:
            raise HTTPException(status_code=503, detail="Embedding capability unavailable")
        return {
            "status": "ready",
            "embedding.status": embedding_status["status"],
            "semantic_search_available": embedding_status["status"] == "ready",
        }

    @app.get("/capabilities", include_in_schema=False)
    async def capabilities() -> dict[str, object]:
        embedding_status = await get_embedding_status()
        return {
            "semantic_search_available": embedding_status["status"] == "ready",
            "embedding": {
                "status": embedding_status["status"],
                "model": embedding_status["model"],
                "provider_url": embedding_status["provider_url"],
                "last_probe_at": embedding_status.get("last_probe_at"),
                "error_summary": embedding_status.get("error_summary"),
            },
        }

    return app


app = create_application()


def main() -> None:
    settings = get_settings()
    uvicorn.run(
        "app.main:app",
        host=settings.http_host,
        port=settings.http_port,
        reload=False,
        factory=False,
    )


if __name__ == "__main__":
    main()
