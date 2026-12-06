from __future__ import annotations

from app.domain.models import MemoryDocument
from app.services.memory_graph_service import MemoryGraphService


def test_graph_service_detects_conflicting_relationships() -> None:
    service = MemoryGraphService()

    left = MemoryDocument(key="memory-left", title="Auth policy", content="Use JWT bearer tokens.", namespace="platform")
    right = MemoryDocument(key="memory-right", title="Auth policy", content="Use session cookies.", namespace="platform")

    relationships = service.compare_conflicts(left, right)

    assert relationships[0]["status"] == "conflict"
    assert "JWT" in relationships[0]["details"]


def test_graph_service_builds_relationships_for_related_documents() -> None:
    service = MemoryGraphService()

    document = MemoryDocument(
        key="memory-1",
        title="Authentication",
        content="This service validates JWT bearer tokens and scopes the token to a namespace.",
        namespace="platform",
    )

    relationships = service.build_relationships(document)

    assert any(item["type"] == "depends_on" for item in relationships)
    assert any(item["type"] == "references" for item in relationships)
