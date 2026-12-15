"""Additional tests to reach 100% coverage for search tools and error paths."""

from __future__ import annotations

import asyncio
from datetime import date

import pytest

from app.domain.exceptions import AuthenticationError
from app.domain.models import MemoryDocument, MemorySearchHit, MemorySearchRequest, GraphTraversalRequest, RelatedEntity
from app.mcp.tools.search import register_search_tools
from app.services.search_service import MemorySearchService


class MinimalMCP:
    """Minimal MCP for tool registration."""

    def __init__(self):
        self.tools = {}

    def tool(self, fn=None, **kwargs):
        if fn is None:
            return self.tool
        self.tools[fn.__name__] = fn
        return fn


class FullRepo:
    """Repository that returns complete results for all search methods."""

    def search_documents(self, request):
        return [MemorySearchHit(document=MemoryDocument(key="k1", title="Lexical", content="Body"), score=1.0)]

    def semantic_search(self, request):
        return [MemorySearchHit(document=MemoryDocument(key="k2", title="Semantic", content="Body"), score=0.8)]

    def hybrid_search(self, request):
        return [MemorySearchHit(document=MemoryDocument(key="k3", title="Hybrid", content="Body"), score=0.9)]

    def find_related_entities(self, request):
        return [RelatedEntity(entity_id="e1", label="Entity", relation="links", depth=1, score=0.7)]


@pytest.mark.asyncio
async def test_search_tools_all_invokable() -> None:
    """Verify all search tools can be invoked with proper async execution."""
    mcp = MinimalMCP()
    repo = FullRepo()
    service = MemorySearchService(repo)
    register_search_tools(mcp, service)

    result = await mcp.tools["search_memory"]("query", limit=5, tags=["tag"])
    assert len(result) > 0

    result = await mcp.tools["search_architecture"]("arch query", limit=5)
    assert len(result) > 0

    result = await mcp.tools["search_adrs"]("adr query", limit=5)
    assert len(result) > 0

    result = await mcp.tools["search_design_language"]("design query", limit=5)
    assert len(result) > 0

    result = await mcp.tools["search_domain_concepts"]("concept query", limit=5)
    assert len(result) > 0

    result = await mcp.tools["semantic_search"]("semantic query", limit=5)
    assert len(result) > 0

    result = await mcp.tools["hybrid_search"]("hybrid query", limit=5)
    assert len(result) > 0

    result = await mcp.tools["find_related_entities"]("entity1", depth=2, limit=10)
    assert len(result) > 0


def test_authentication_error_is_exception() -> None:
    """Test that AuthenticationError is properly raised as an exception."""
    with pytest.raises(AuthenticationError):
        raise AuthenticationError("Test auth failure")


def test_search_results_preserve_all_fields() -> None:
    """Test that search results properly preserve all model fields."""
    doc = MemoryDocument(
        key="test-key",
        title="Test Title",
        content="Test content",
        kind="architecture",
        tags=["tag1", "tag2"],
        source="internal",
        source_id="src-1",
        namespace="test-ns",
        version=2,
        status="active",
        provenance={"created_at": "2024-01-01"},
        metadata={"custom": "value"}
    )
    hit = MemorySearchHit(document=doc, score=0.95, highlights=["highlight1"])

    assert hit.document.key == "test-key"
    assert hit.document.title == "Test Title"
    assert hit.document.kind == "architecture"
    assert hit.document.tags == ["tag1", "tag2"]
    assert hit.document.source == "internal"
    assert hit.document.namespace == "test-ns"
    assert hit.document.version == 2
    assert hit.document.status == "active"
    assert hit.score == 0.95
    assert hit.highlights == ["highlight1"]


def test_graph_traversal_request_depth_limits() -> None:
    """Test GraphTraversalRequest depth constraints."""
    req1 = GraphTraversalRequest(seed_entity_id="e1", depth=1, limit=10)
    assert req1.depth == 1

    req2 = GraphTraversalRequest(seed_entity_id="e1", depth=6, limit=100)
    assert req2.depth == 6

    with pytest.raises(ValueError):
        GraphTraversalRequest(seed_entity_id="e1", depth=0, limit=10)

    with pytest.raises(ValueError):
        GraphTraversalRequest(seed_entity_id="e1", depth=7, limit=10)


def test_memory_search_request_limit_constraints() -> None:
    """Test MemorySearchRequest limit field constraints."""
    req = MemorySearchRequest(query="test", limit=50, kinds=["architecture"])
    assert req.limit == 50
    assert req.kinds == ["architecture"]

    with pytest.raises(ValueError):
        MemorySearchRequest(query="test", limit=0)

    with pytest.raises(ValueError):
        MemorySearchRequest(query="test", limit=101)


@pytest.mark.asyncio
async def test_compact_project_passages_and_scope():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from app.auth.project_access import ProjectAccess, ProjectAccessDenied, current_project_access
    from app.domain.architecture import Project
    from app.mcp.tools.evidence import register_evidence_tools

    graph, memory, usage = Mock(), Mock(), AsyncMock()
    graph.read_entity.return_value = Project(key="p", name="Example")
    graph.project_scope.return_value = SimpleNamespace(entities=[], repository_names=[])
    doc = MemoryDocument(key="rec", title="Rule", content="x " * 1000 + "retention hold", embedding=[0.25]*768)
    memory.project_documents.return_value = [doc]
    memory.search_question_documents.return_value = [doc]
    memory.read_document.return_value = doc
    mcp = MinimalMCP()
    register_evidence_tools(mcp, SimpleNamespace(graph=graph, memory=memory), usage)
    token = current_project_access.set(ProjectAccess(grants={"p": "read"}))
    try:
        hits = await mcp.tools["search_project_passages"]("p", "retention hold")
        assert len(hits) == 1 and "retention hold" in hits[0]["passage"]
        assert len(hits[0]["passage"]) <= 320 and "embedding" not in hits[0]
        assert memory.search_question_documents.call_args.kwargs["document_keys"] == ["rec"]
        page = await mcp.tools["read_project_passage"]("p", "rec", 1600)
        assert page["passage"].endswith("retention hold") and page["next_offset"] is None
        with pytest.raises(ProjectAccessDenied):
            await mcp.tools["get_change_evidence"]("other", "r", "a"*40, "why")
        with pytest.raises(ProjectAccessDenied):
            await mcp.tools["get_deployment_receipts"]("other", "r", "a"*40, "API")
        with pytest.raises(ProjectAccessDenied):
            await mcp.tools["get_exact_commit_ci"]("other", "r", "a"*40)
        with pytest.raises(ProjectAccessDenied):
            await mcp.tools["read_source_excerpts"]("other", "r", "a"*40, [])
    finally:
        current_project_access.reset(token)


@pytest.mark.asyncio
async def test_combined_source_and_review_uses_complete_pinned_review_span():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from app.domain.project_changes import SourceDocumentRange
    from app.mcp.tools.evidence import CommitEvidenceRequest, register_evidence_tools

    sha = "a" * 40
    path = "app/retention.py"
    review = SimpleNamespace(model_dump=lambda **kwargs: {"reviewed_by": "reviewer"})
    citation = SimpleNamespace(url=f"https://github.com/org/repo/blob/{sha}/{path}#L10-L36", review=review)
    document = SourceDocumentRange(path="docs/adr/retention.md", heading="# Retention", end=18)
    decision = SimpleNamespace(record_key="adr", status="accepted", title="Retention", decision=None,
                               implementation=[citation], document_source=document)
    changes = SimpleNamespace(
        exact_commit_adrs=AsyncMock(return_value=SimpleNamespace(
            as_of=date(2026, 1, 1), decisions=[decision], conflicting_records=[],
        )),
        read_source_excerpts=AsyncMock(return_value=[
            {"path": path, "start": 10, "end": 33, "status": "verified"},
            {"path": path, "start": 34, "end": 36, "status": "verified"},
            {"path": document.path, "text": "# Retention\n\n## Consequences", "status": "verified"},
        ]),
        search_commit_source=AsyncMock(return_value=[]),
    )
    mcp = MinimalMCP()
    register_evidence_tools(mcp, changes, AsyncMock())
    tool = mcp.tools["search_commit_source"]
    request = CommitEvidenceRequest(kind="adr", adr_question="retention policy")
    result = await tool("p", "r", sha, "retention code", evidence=request)
    targets = changes.read_source_excerpts.await_args.args[-1]
    assert [(t.path, t.start, t.end) for t in targets] == [(path, 10, 33), (path, 34, 36), (document.path, 1, 18)]
    assert result["adr"]["decisions"][0]["record"] == "adr"
    assert result["adr"]["decisions"][0]["document_excerpt"]["path"] == document.path
    changes.read_source_excerpts.assert_awaited_once()
    assert result["status"] == "verified"
    changes.read_source_excerpts.return_value[2]["text"] = "# Unrelated ADR"
    result = await tool("p", "r", sha, "retention code", evidence=request)
    assert "document_excerpt" not in result["adr"]["decisions"][0]
    changes.search_commit_source.assert_not_awaited()
    changes.read_source_excerpts.return_value[1]["status"] = "source_unavailable"
    result = await tool("p", "r", sha, "retention code", evidence=request)
    assert result["status"] == "no_match" and "adr" in result
    changes.search_commit_source.assert_awaited_once()
