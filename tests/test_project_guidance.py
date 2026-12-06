from datetime import UTC, datetime

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from app.config.settings import Settings
from app.domain.architecture import Constraint, Project
from app.domain.project_guidance import GuidanceDecision, GuidanceScope, GuidanceState
from app.mcp.server import build_mcp_server
from app.services.architecture_service import ArchitectureService
from app.services.knowledge_base import StaticKnowledgeBase


async def test_project_guidance_is_read_only_and_uses_project_sources():
    class Graph:
        def read_entity(self, key):
            return Project(key=key, name="Example") if key == "example" else None

        def read_guidance_state(self, key):
            assert key in ("example", None)
            return GuidanceState.model_validate({
                "draft": {"text": "Unapproved global draft" if key is None else "Unapproved project draft", "edited_by": "writer",
                          "edited_at": "2026-11-22T10:00:00Z"},
                "published": {"text": "Published global" if key is None else "Published project",
                              "version": 1,
                              "edited_by": "writer", "approved_by": "admin",
                              "edited_at": "2026-11-22T09:00:00Z",
                              "published_at": "2026-11-22T09:30:00Z"},
            })

        def guidance_scope(self, key):
            assert key == "example"
            return GuidanceScope(entity_keys=["example", "service"], adr_keys=["adr"])

        def guidance_constraints(self, keys):
            assert keys == ["example", "service"]
            return [
                Constraint(
                    key="rule", name="Service boundaries", rule="Use service interfaces",
                    enforcement_status="enforced", test_suite_keys=["test-service"],
                ),
                Constraint(
                    key="old-rule", name="Former rule", rule="Retired",
                    enforcement_status="retired",
                ),
            ]

    class Memory:
        def read_guidance_decisions(self, keys, as_of):
            assert keys == ["adr"]
            assert as_of == datetime.now(UTC).date()
            return [GuidanceDecision(
                record_key="adr", title="Service boundary", decision="Use interfaces",
                rationale="Testability", evidence=["tests/test_service.py"],
            )]

    memory = Memory()
    server = build_mcp_server(
        Settings(_env_file=None, auth_required=False), None, StaticKnowledgeBase(),
        architecture_service=ArchitectureService(Graph(), memory),
    )
    async with Client(server) as client:
        tool = next(tool for tool in await client.list_tools()
                    if tool.name == "get_project_guidance")
        assert tool.annotations.readOnlyHint is True
        result = (await client.call_tool(
            tool.name, {"project_key": "example"},
        )).structured_content
        assert result["published_guidance"]["text"] == "Published project"
        assert result["global_guidance"]["text"] == "Published global"
        assert "Unapproved" not in str(result)
        assert [adr["record_key"] for adr in result["decisions"]] == ["adr"]
        assert result["decisions"][0]["evidence"] == ["tests/test_service.py"]
        assert [rule["entity_key"] for rule in result["constraints"]] == ["rule"]
        assert result["constraints"][0]["validating_test_keys"] == ["test-service"]
        with pytest.raises(ToolError, match="Project not found"):
            await client.call_tool(tool.name, {"project_key": "missing"})


async def test_revision_guidance_requires_exact_scoped_implementation_evidence():
    from types import SimpleNamespace

    from app.domain.architecture import ArchitectureADR, ArchitectureLink, CodeRevision, Observation, Repository, SourceFile
    from app.domain.exceptions import ArchitectureGraphError

    target_sha = "a" * 40
    revision = CodeRevision(repository_key="repo", commit=target_sha, github_repository="org/example")
    target = SourceFile(key="file", name="routes.py", source_path="api/routes.py", source_revision=revision)

    class Graph:
        def read_entity(self, key):
            return Project(key=key, name="Example")

        def project_source_repositories(self, key):
            return [Repository(key="repo", name="Example", role="source")]

        def guidance_scope(self, key):
            return GuidanceScope(entity_keys=["adr", "older", "newer", "file", "outcome"], adr_keys=["adr", "older", "newer"])

        def guidance_constraints(self, keys):
            return []

        def read_guidance_state(self, key):
            return GuidanceState()

        def find_memory_entities(self, key):
            return [ArchitectureADR(key=key, name=key, memory_key=key)]

        def trace(self, request, *, allowed_entity_keys=None):
            if request.relationship_types == ["referenced_by"]:
                if request.key != "newer":
                    return []
                outcome = Observation(
                    key="outcome", name="Task outcome", source="project-workspace",
                    summary="Implemented the newer decision", confidence=1, related_entity_keys=["newer"],
                    timestamp="2026-01-01T00:00:00Z",
                    metadata={"workspace_project": "example", "task_completion": {"commits": [{
                        "repository_key": "repo", "sha": "b" * 40, "implemented_adr_keys": ["newer"],
                    }]}},
                )
                return [SimpleNamespace(entity=outcome, relationships=[ArchitectureLink(
                    source_key="newer", target_key="outcome", relationship_type="referenced_by",
                    source="project-workspace", confidence=1,
                )])]
            assert request.relationship_types == ["implemented_by"]
            sha = target_sha if request.key in {"adr", "older"} else "b" * 40
            confidence = 0.8 if request.key == "older" else 1
            return [SimpleNamespace(entity=target, relationships=[ArchitectureLink(
                source_key=request.key, target_key=target.key, relationship_type="implemented_by",
                source="reviewed", confidence=confidence, source_revision=revision.model_copy(update={"commit": sha}),
            )])]

    class Memory:
        def read_guidance_decisions(self, keys, as_of):
            assert as_of is None
            return [GuidanceDecision(record_key=key, title=key, decision="Rule", rationale="Rationale",
                                     evidence=[], status="superseded" if key == "adr" else "accepted") for key in keys]

    service = ArchitectureService(Graph(), Memory())
    result = await service.get_project_guidance("example", "repo", target_sha)
    assert result.revision.commit == target_sha
    assert [decision.record_key for decision in result.decisions] == ["adr"]
    assert result.decisions[0].revision_evidence[0].url == f"https://github.com/org/example/blob/{target_sha}/api/routes.py"
    assert result.answer_basis == "revision_confirmed_adrs"
    assert result.unknown_decision_count == 2 and not result.unknown_decisions
    assert result.global_guidance is None and result.published_guidance is None and not result.constraints
    result = await service.get_project_guidance("example", "repo", target_sha, include_unknown_details=True)
    assert [(decision.record_key, decision.reason) for decision in result.unknown_decisions] == [
        ("older", "no_exact_implementation_evidence"), ("newer", "no_exact_implementation_evidence"),
    ]
    assert all(decision.applicability == "unknown" for decision in result.unknown_decisions)
    assert all("status" not in decision.model_dump() for decision in result.unknown_decisions)
    implemented = await service.get_project_guidance("example", "repo", "b" * 40)
    newer, = implemented.decisions
    assert newer.record_key == "newer"
    assert {e.entity_key for e in newer.revision_evidence} == {"file", "outcome"}
    unmatched = await service.get_project_guidance("example", "repo", "c" * 40)
    assert unmatched.answer_basis == "pinned_checkout" and not unmatched.decisions
    assert unmatched.unknown_decision_count == 3 and not unmatched.unknown_decisions
    with pytest.raises(ArchitectureGraphError, match="both repository_key and commit"):
        await service.get_project_guidance("example", "repo")
    with pytest.raises(ArchitectureGraphError, match="not a source repository"):
        await service.get_project_guidance("example", "other-repo", target_sha)
