from __future__ import annotations

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.middleware import Middleware

from app.auth.project_access import ProjectAccessDenied, current_project_access
from app.config.settings import Settings
from app.mcp.prompts.templates import register_prompts
from app.mcp.resources.catalog import register_resources
from app.mcp.tools.adrs import register_adr_tools
from app.mcp.tools.architecture import register_architecture_tools
from app.mcp.tools.architecture_events import register_event_tools
from app.mcp.tools.context_usage import register_context_usage
from app.mcp.tools.evidence import register_evidence_tools
from app.services.project_changes import ProjectChangesService
from app.mcp.tools.effectiveness import register_effectiveness_tools
from app.mcp.tools.revalidation import register_revalidation_tool
from app.mcp.tools.review_queue import register_review_queue_tool
from app.mcp.tools.search import register_search_tools
from app.mcp.tools.task_completion import register_task_completion
from app.repositories.project_workspace import ProjectWorkspaceRepository
from app.services.architecture_service import ArchitectureService
from app.services.context_package import ContextPackageService
from app.services.effectiveness import EffectivenessService
from app.services.ingestion_service import MemoryIngestionService
from app.services.knowledge_base import StaticKnowledgeBase
from app.services.review_queue import ReviewQueueService
from app.services.search_service import MemorySearchService
from app.services.token_usage import TokenUsageService


class ProjectAccessMiddleware(Middleware):
    async def on_call_tool(self, context, call_next):
        if current_project_access.get() is None:
            raise ToolError("Project access is required")
        try:
            return await call_next(context)
        except ProjectAccessDenied as exc:
            raise ToolError(str(exc)) from exc


def build_mcp_server(
    settings: Settings,
    service: MemorySearchService,
    knowledge_base: StaticKnowledgeBase,
    architecture_service: ArchitectureService | None = None,
    ingestion_service: MemoryIngestionService | None = None,
    workspace: ProjectWorkspaceRepository | None = None,
) -> FastMCP:
    server = FastMCP(
        settings.app_name,
        instructions=(
            "Secure engineering memory retrieval for MCP clients. "
            "Use the provided resources for architecture, design language, security, and domain guidance. "
            + (
                "Resolve the project key with search_architecture_entities, then call "
                "get_project_guidance with the linked repository key and exact checkout SHA when available. "
                "Use search_architecture_entities and trace_architecture to connect decisions, code, and tests. "
                "Review applicable constraints and their validating tests. Treat observations as sourced findings "
                "with confidence. Link goals to supporting work and conversation summaries to recorded outcomes. "
                "Follow the repository's own instructions. "
                if architecture_service is not None else ""
            )
            + (
                "Close verified project tasks with complete_project_task, supplying the implementation "
                "commits, implemented ADR graph keys, and actual checks. Record an evidence gap when any "
                "evidence is unavailable or does not apply. "
                if workspace is not None else ""
            )
            + (
                "For exact-commit code, workflow, or repository guidance questions, start with search_commit_source even when the answer also needs project evidence. "
                "Verified excerpts are published source at that commit and can be cited directly. "
                "If the answer also needs CI, a deployment receipt, or an ADR, request it through search_commit_source evidence.kind in the same call. "
                "For a missing claim, retry with a known path or use read_source_excerpts for known lines. Use Git if those paths cannot supply the needed evidence or to inspect local changes. "
                "For project records use search_project_passages, get_exact_commit_ci, get_deployment_receipts, or get_commit_adr_evidence as appropriate. "
                "Use get_change_evidence for a combined change brief. "
                "Use get_change_security_guidance for commit-pinned security rules and named tests at planned paths, "
                "and find_deployed_package for SBOM evidence in recorded deployments. "
                "Use build_context_package for compact, question-specific graph evidence. "
                "For graph-assisted answers, use prepare_context_excerpts. Submit exact supporting quotes with their excerpt IDs "
                "as claims to finalize_context_excerpts with the context ID and same query. Verify implementation in the pinned "
                "checkout; quote verification checks exact source text. Before returning, use the checked "
                "findings. Display flagged claims and unknown selections as evidence gaps. "
                if architecture_service is not None and hasattr(architecture_service.repository, "record_usage")
                else ""
            )
            + (
                "Use as_of for time-scoped search and cite relevant records. "
                "Use find_adr_conflicts with the same as_of date before treating a decision as authoritative. "
                "On ADR acceptance, show the conflict report, both decisions, overlap dates, and citations. "
                "Disclose missing conflict scope. When decisions conflict, let the writer choose the resolution. "
                "Use list_adr_conflicts and list_resolved_adr_conflicts for open and resolved conflicts, "
                "and get_review_queue for overdue validations. Report uncertainty when records are undated, stale, or conflicting. "
                if ingestion_service is not None else ""
            )
        ),
        version=settings.app_version,
    )
    if settings.project_authorization_required:
        server.add_middleware(ProjectAccessMiddleware())
    register_resources(server, knowledge_base)
    register_search_tools(server, service)
    if architecture_service is not None:
        register_architecture_tools(
            server, architecture_service, auth_required=settings.auth_required,
        )
        if hasattr(architecture_service.repository, "record_usage"):
            contexts = ContextPackageService(architecture_service.repository, architecture_service.memory)
            usage = TokenUsageService(architecture_service.repository)
            register_evidence_tools(server, ProjectChangesService(
                settings, architecture_service.repository, contexts, architecture_service.memory,
            ), usage)
            register_context_usage(server, contexts, usage)
        if hasattr(architecture_service.repository, "effectiveness_graph"):
            register_effectiveness_tools(server, EffectivenessService(
                architecture_service.repository, architecture_service.memory,
            ))
    if (
        architecture_service is not None and settings.auth_required
        and settings.graph_event_producer_subject and settings.graph_event_project_key
    ):
        register_event_tools(
            server, architecture_service.repository,
            settings.graph_event_producer_subject, settings.graph_event_project_key,
        )
    if ingestion_service is not None:
        register_adr_tools(server, ingestion_service, auth_required=settings.auth_required)
        register_revalidation_tool(server, ingestion_service.repository)
        register_review_queue_tool(server, ReviewQueueService(ingestion_service.repository))
    if workspace is not None:
        register_task_completion(server, workspace)
    register_prompts(server)
    return server
