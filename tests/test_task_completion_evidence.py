from datetime import UTC, datetime
from types import SimpleNamespace

from app.domain.architecture import Observation, Task, architecture_key
from app.domain.test_runs import TestRun
from app.repositories.project_workspace import ProjectWorkspaceRepository


def test_completion_evidence_distinguishes_linked_commits_reported_checks_and_ci():
    timestamp = datetime.now(UTC)
    linked_sha, awaiting_sha = "a" * 40, "b" * 40
    capture_key = architecture_key("capture", "sextant", "commit", f"repo:{linked_sha}")

    def observation(key, source, metadata):
        return Observation(key=key, name=key, source=source, summary=key, timestamp=timestamp,
                           confidence=1, related_entity_keys=["task"], metadata=metadata)

    outcome = observation("outcome", "project-workspace", {
        "workspace_project": "sextant",
        "task_completion": {
            "commits": [
                {"repository_key": "repo", "sha": linked_sha},
                {"repository_key": "repo", "sha": awaiting_sha},
            ],
            "checks": [{"command": "pytest", "result": "passed", "tested_commit": linked_sha}],
            "evidence_gap": "The second commit is awaiting CI.",
        },
    })
    captured = observation(capture_key, "commit", {"capture_project": "sextant"})
    edges = [
        {"source_key": "task", "target_key": "outcome", "relationship_type": "produced"},
        {"source_key": "outcome", "target_key": capture_key, "relationship_type": "references"},
    ]

    class Collection:
        def find(self, example, limit=None):
            matches = [edge for edge in edges if all(edge.get(k) == v for k, v in example.items())]
            return matches[:limit]

    class Graph:
        _entities = "entities"
        _edges = "edges"

        def _database(self):
            return SimpleNamespace(collection=lambda name: Collection())

        def _direct_projects(self, nodes, relationships, key):
            return {"sextant"}

        def read_entity(self, key):
            return {"outcome": outcome, capture_key: captured}.get(key)

        def project_source_repositories(self, project):
            return [SimpleNamespace(key="repo", name="Sextant")]

        def change_test_runs(self, project, repository, shas):
            assert (project, repository, shas) == ("sextant", "repo", [linked_sha, awaiting_sha])
            return {linked_sha: TestRun(
                run_id="1:1", project_key=project, repository_key=repository, commit=linked_sha,
                finished_at=timestamp, status="passed", passed=3, failed=0, skipped=0, failures=[],
            )}

    view = ProjectWorkspaceRepository(Graph()).task_completion_evidence(
        Task(key="task", name="Task", status="done"),
    )
    assert [commit.capture_status for commit in view.commits] == ["linked", "awaiting_capture"]
    assert view.checks[0].command == "pytest"
    assert view.ci_runs[0].run_id == "1:1"
    assert len(view.missing) == 2
    assert "awaiting CI" in view.evidence_gap
