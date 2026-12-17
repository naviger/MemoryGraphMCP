from datetime import UTC, datetime, timedelta
from functools import partial

import httpx
import pytest

from app.config.settings import Settings
from app.domain.capture_checkpoint import CaptureHistoryInput
from app.repositories.arango_architecture import ArangoArchitectureRepository
from app.services.capture_worker import CaptureWorker
from app.services.knowledge_capture import KnowledgeCaptureService

STAMP = datetime(2026, 2, 1, tzinfo=UTC)


def record(number):
    return {
        "sha": format(number, "040x"),
        "commit": {
            "committer": {"date": (STAMP + timedelta(minutes=number)).isoformat()},
            "message": f"Change {number}",
        },
        "html_url": "https://example.test/commit",
    }


@pytest.mark.anyio
async def test_recovery_restarts_after_partial_store_without_duplicate():
    now = STAMP + timedelta(days=1)
    source_head = 1
    fail = None
    written = set()
    attempts = {}

    class Store:
        checkpoint = None

        def read_capture_checkpoint(self, project, scope, stream):
            from app.domain.capture_checkpoint import CaptureCheckpoint

            return self.checkpoint or CaptureCheckpoint(stream=stream)

        def claim_capture_lease(self, key, owner, lifetime_ms, *, renew=False):
            return True

        def release_capture_lease(self, key, owner):
            pass

        def save_capture_checkpoint(self, project, scope, checkpoint, *, lease_owner=None):
            self.checkpoint = checkpoint.model_copy(update={"revision": checkpoint.revision + 1})
            return self.checkpoint

        def read_entity(self, key):
            return key in written

    def git(request):
        path = request.url.path
        if path.endswith("/commits"):
            if request.url.params.get("since") and request.url.params["per_page"] == "100":
                page = int(request.url.params["page"])
                numbers = list(range(source_head, 0, -1))[(page - 1) * 100 : page * 100]
                return httpx.Response(200, json=[record(number) for number in numbers])
            return httpx.Response(200, json=[record(source_head)])
        if "/compare/" in path:
            page = int(request.url.params["page"])
            segment = list(range(2, source_head + 1))[(page - 1) * 100 : page * 100]
            return httpx.Response(
                200,
                json={
                    "status": "ahead",
                    "total_commits": source_head - 1,
                    "commits": [record(number) for number in segment],
                },
            )
        sha = path.rsplit("/", 1)[1]
        attempts[sha] = attempts.get(sha, 0) + 1
        return (
            httpx.Response(503) if int(sha, 16) == fail else httpx.Response(200, json={"files": []})
        )

    graph = Store()

    class Capture:
        def __init__(self):
            self.graph = graph

        def change(self, project, source, event_id, stamp, diff, **kwargs):
            from app.domain.architecture import architecture_key

            key = architecture_key("capture", project, source, event_id)
            assert key not in written
            written.add(key)

    settings = Settings(
        _env_file=None,
        auth_required=False,
        capture_project_key="alpha",
        capture_repository_key="repo",
        capture_github_repository="example/test",
    )
    worker = CaptureWorker(settings, Capture())
    async with httpx.AsyncClient(
        base_url="https://example.test/", transport=httpx.MockTransport(git)
    ) as client:
        await worker.poll_stream("commits", partial(worker.scan_github, client))
        assert graph.checkpoint.cursor == record(1)["sha"]

        source_head, fail = 123, 111
        await worker.poll_stream("commits", partial(worker.scan_github, client))
        assert graph.checkpoint.cursor == record(1)["sha"]
        assert graph.checkpoint.observed_head == record(123)["sha"]
        assert graph.checkpoint.failure == "GitHub HTTP 503"
        assert len(written) == 110
        graph.checkpoint.retry_at = now
        fail = None

        restarted = CaptureWorker(settings, Capture())
        await restarted.poll_stream("commits", partial(restarted.scan_github, client))
        assert graph.checkpoint.cursor == record(123)["sha"]
        assert graph.checkpoint.failure is None
        assert graph.checkpoint.last_failure is not None
        assert len(written) == 123
        assert attempts[record(110)["sha"]] == 1
        assert attempts[record(111)["sha"]] == 2

        restarted.request_history(
            CaptureHistoryInput(stream="commits", action="replay", since=STAMP), "operator"
        )
        await restarted.poll_stream("commits", partial(restarted.scan_github, client))
        assert graph.checkpoint.cursor == record(123)["sha"]
        assert graph.checkpoint.last_history_action == "replay"
        assert len(written) == 123


@pytest.mark.anyio
@pytest.mark.parametrize("stream", ["commits", "pulls"])
async def test_history_check_counts_only_project_records_and_leaves_capture_untouched(stream):
    from app.domain.architecture import architecture_key
    from app.domain.capture_checkpoint import CaptureCheckpoint

    since = STAMP + timedelta(minutes=2)
    source = "commit" if stream == "commits" else "pull_request"
    expected_keys = set()

    class Store:
        def count_capture_records(self, project, capture_source, keys):
            assert project == "alpha"
            assert capture_source == source
            assert set(keys) == expected_keys
            return 1

    class Capture:
        graph = Store()

    settings = Settings(_env_file=None, auth_required=False, capture_project_key="alpha",
                        capture_repository_key="repo", capture_github_repository="example/test")
    worker = CaptureWorker(settings, Capture())
    rows = [record(number) for number in (3, 2, 1)]
    if stream == "pulls":
        rows = [{
            "number": number, "head": {"sha": row["sha"]}, "state": "closed",
            "updated_at": row["commit"]["committer"]["date"],
        } for number, row in zip((3, 2, 1), rows, strict=True)]
    for number, row in zip((3, 2), rows, strict=False):
        identity = f"repo:{row['sha']}" if stream == "commits" else (
            f"repo:{number}:{row['head']['sha']}:closed:{row['updated_at']}"
        )
        expected_keys.add(architecture_key("capture", "alpha", source, identity))

    def github(request):
        assert request.method == "GET"
        assert request.url.path == f"/{stream}"
        if stream == "commits":
            assert request.url.params["since"] == since.isoformat()
            assert request.url.params.get("until")
        return httpx.Response(200, json=rows[:1] if request.url.params["per_page"] == "1" else rows)

    checkpoint = CaptureCheckpoint(
        stream=stream, history="check", history_since=since,
        cursor="previous", observed_head="previous",
    )
    async with httpx.AsyncClient(base_url="https://example.test/", transport=httpx.MockTransport(github)) as client:
        result = await worker.scan_github(client, checkpoint)
    assert set(result) == {"history_check"}
    assert result["history_check"].since == since
    assert result["history_check"].until > since
    assert (result["history_check"].missing, result["history_check"].checked) == (1, 2)
    assert checkpoint.cursor == checkpoint.observed_head == "previous"


def test_arango_recovery_and_workspace():
    """Opt-in integration check. Use an empty, disposable database."""
    import os
    from uuid import uuid4

    from app.domain.architecture import ArchitectureLink, Project, Repository, Service
    from app.domain.exceptions import ArchitectureGraphError
    from app.domain.project_workspace import (
        AgentArtifact,
        AgentResult,
        StartExecution,
        TaskEdit,
        TaskMove,
        TaskUpdate,
        WorkDraft,
    )
    from app.repositories.factory import build_repository
    from app.repositories.project_workspace import ProjectWorkspaceRepository

    host = os.getenv("MGMCP_RECOVERY_TEST_HOST")
    if not host:
        pytest.skip("Requires a disposable ArangoDB")
    settings = Settings(
        _env_file=None,
        auth_required=False,
        ARANGO_HOST=host,
        ARANGO_DATABASE="_system",
        ARANGO_USERNAME="root",
        ARANGO_PASSWORD=os.environ["MGMCP_RECOVERY_TEST_PASSWORD"],
        capture_project_key="alpha",
        capture_repository_key="repo",
        capture_github_repository="example/test",
        embedding_provider="deterministic",
    )
    memory = build_repository(settings)
    assert isinstance(memory.architecture, ArangoArchitectureRepository)
    graph = memory.architecture
    graph.ensure_storage_ready()
    capture = KnowledgeCaptureService(graph, memory)
    workspace = ProjectWorkspaceRepository(graph)
    for node in (
        Project(key="alpha", name="Alpha"),
        Project(key="beta", name="Beta"),
        Repository(key="repo", name="Example", role="source"),
        Service(key="service", name="App"),
    ):
        graph.put_entity(node)
    for key in ("repo", "service"):
        graph.put_link(
            ArchitectureLink(
                source_key="alpha", target_key=key, relationship_type="defines", source="fixture"
            )
        )
    assert graph.capture_journal_lag("alpha") == (0, None)

    class GitSource:
        head = 1
        fail = False

        def serve(self, request):
            path = request.url.path
            if path.endswith("/commits"):
                return httpx.Response(200, json=[record(self.head)])
            if "/compare/" in path:
                return httpx.Response(
                    200,
                    json={
                        "status": "ahead",
                        "total_commits": 2,
                        "commits": [record(2), record(3)],
                    },
                )
            if self.fail and path.endswith(record(3)["sha"]):
                return httpx.Response(503)
            return httpx.Response(200, json={"files": []})

    github = GitSource()

    async def poll(worker):
        async with httpx.AsyncClient(
            base_url="https://example.test/", transport=httpx.MockTransport(github.serve)
        ) as client:
            await worker.poll_stream("commits", partial(worker.scan_github, client))

    import anyio

    worker = CaptureWorker(settings, capture)
    anyio.run(poll, worker)
    github.head, github.fail = 3, True
    anyio.run(poll, worker)
    assert worker.checkpoint("commits").cursor == record(1)["sha"]
    assert worker.checkpoint("commits").failure == "GitHub HTTP 503"
    assert (
        len([node for node in workspace.entities("alpha") if node.entity_type == "Observation"])
        == 2
    )
    restarted = CaptureWorker(settings, capture)
    restarted.save_checkpoint(restarted.checkpoint("commits").model_copy(update={"retry_at": None}))
    github.fail = False
    anyio.run(poll, restarted)
    anyio.run(poll, restarted)
    assert restarted.checkpoint("commits").cursor == record(3)["sha"]
    assert (
        len([node for node in workspace.entities("alpha") if node.entity_type == "Observation"])
        == 3
    )

    task = workspace.create(
        "alpha",
        WorkDraft(kind="Task", name="Example task", description="Implement example"),
        "writer",
    )
    with pytest.raises(ArchitectureGraphError):
        workspace.start(
            "beta",
            task.key,
            StartExecution(request_id=uuid4().hex, agent="codex", mode="IMPLEMENT"),
            "writer",
        )
    command = StartExecution(request_id=uuid4().hex, agent="codex", mode="IMPLEMENT")
    job = workspace.start("alpha", task.key, command, "writer")
    assert workspace.start("alpha", task.key, command, "writer").key == job.key
    assert any(queued.key == job.key for queued in workspace.ready())
    claimed = workspace.transition(job, "RUNNING", context_keys=["service"])
    assert workspace.transition(job, "RUNNING") is None
    result = AgentResult(
        summary="Implemented",
        lesson="Retain coverage",
        tests=["pytest passed"],
        artifacts=[AgentArtifact(name="Patch", reference="commit:example")],
        completed=True,
    )
    assert workspace.transition(claimed, "COMPLETED", result=result).state == "COMPLETED"
    assert workspace.transition(claimed, "COMPLETED", result=result) is None
    assert graph.read_entity(task.key).status == "done"
    assert graph.read_entity(task.key).metadata["latest_execution"] == job.key
    entities = workspace.entities("alpha")
    assert len([node for node in entities if node.entity_type == "Artifact"]) == 1
    assert len([node for node in entities if node.entity_type == "Observation"]) == 4
    assert workspace.entities("beta") == []
    with pytest.raises(ArchitectureGraphError):
        workspace.task_update("alpha", task.key, TaskUpdate(status="done"), "writer")

    from app.services.task_execution import TaskExecutor

    class FakeAgent:
        phases = []

        async def perform(self, phase, execution_key, prompt):
            self.phases.append((phase, execution_key))
            assert "Implement the next example" in prompt
            assert "App" in prompt
            return AgentResult(summary=f"Finished {phase}", completed=phase != "plan")

    executor = TaskExecutor(settings, workspace, memory)
    agent = FakeAgent()
    executor.providers["codex"] = agent
    second = workspace.create(
        "alpha",
        WorkDraft(kind="Task", name="Next task", description="Implement the next example"),
        "writer",
    )
    graph.put_link(
        ArchitectureLink(
            source_key=second.key,
            target_key="service",
            relationship_type="references",
            source="fixture",
        )
    )
    job = workspace.start(
        "alpha",
        second.key,
        StartExecution(
            request_id=uuid4().hex,
            agent="codex",
            mode="FULL_LIFECYCLE",
        ),
        "writer",
    )
    for phase in range(3):
        pending = next(item for item in workspace.ready() if item.key == job.key)
        assert pending.phase == phase
        anyio.run(executor.process, pending)
    saved = workspace.executions("alpha", second.key)[0]
    assert saved.state == "COMPLETED", saved.failure
    assert agent.phases == [(name, job.key) for name in ("plan", "execute", "review")]
    assert saved.metadata["memories_created"] == 1
    assert "service" in saved.context_keys

    from app.domain.execution_usage import ExecutionUsage

    third = workspace.create(
        "alpha",
        WorkDraft(kind="Task", name="Retry fixture", description="Record retry usage"),
        "writer",
    )
    retry_job = workspace.start(
        "alpha",
        third.key,
        StartExecution(
            request_id=uuid4().hex,
            agent="codex",
            mode="PLAN_ONLY",
        ),
        "writer",
    )
    running = workspace.transition(retry_job, "RUNNING")
    usage = ExecutionUsage(input_tokens=300, cached_input_tokens=20, output_tokens=150)
    blocked = workspace.transition(running, "BLOCKED", failure="Phase timed out", usage=usage)
    assert blocked.lease_until is not None
    assert blocked.attempts[0].state == "failed"
    assert blocked.attempts[0].usage == usage
    with pytest.raises(ArchitectureGraphError):
        workspace.retry_execution("beta", third.key, retry_job.key, "writer")
    queued = workspace.retry_execution("alpha", third.key, retry_job.key, "writer")
    assert queued.key == retry_job.key and queued.phase == blocked.phase
    assert queued.lease_until is None and queued.timeline[-1]["action"] == "retry"
    with pytest.raises(ArchitectureGraphError):
        workspace.retry_execution("alpha", third.key, retry_job.key, "writer")
    running_again = workspace.transition(queued, "RUNNING")
    failure = workspace.transition(running_again, "FAILED", failure="Adapter rejected operation")
    assert failure.attempts[1].usage is None
    assert workspace.retry_execution("alpha", third.key, retry_job.key, "writer").state == "READY"

    repair_task = workspace.create(
        "alpha",
        WorkDraft(
            kind="Task",
            name="Repair fixture",
            description="Revise the reviewed patch",
        ),
        "writer",
    )
    original = workspace.start(
        "alpha",
        repair_task.key,
        StartExecution(
            request_id=uuid4().hex,
            agent="codex",
            mode="IMPLEMENT",
        ),
        "writer",
    )
    executing = workspace.transition(original, "RUNNING")
    workspace.transition(
        executing,
        "REVIEW",
        result=AgentResult(
            summary="Saved patch",
            files_modified=["app/context.py", "tests/test_context_usage.py"],
            artifacts=[
                AgentArtifact(
                    name="Local implementation patch",
                    reference="local patch",
                )
            ],
        ),
    )
    review = workspace.start(
        "alpha",
        repair_task.key,
        StartExecution(
            request_id=uuid4().hex,
            agent="codex",
            mode="REVIEW",
            patch_execution_key=original.key,
        ),
        "writer",
    )
    reviewing = workspace.transition(review, "RUNNING")
    workspace.transition(
        reviewing,
        "REVIEW",
        result=AgentResult(
            summary="Validate the source before import.",
            review_verdict="blocking",
            reviewed_target={
                "kind": "implementation patch",
                "execution_id": original.key,
                "patch_sha256": "a" * 64,
            },
        ),
    )
    draft = workspace.repair_draft("alpha", repair_task.key, review.key)
    assert "Validate the source" in draft["prompt"]
    assert draft["suggested_contract"] == {
        "acceptance_criteria": ["Validate the source before import."],
        "test_paths": ["tests/test_context_usage.py"],
    }
    with pytest.raises(ArchitectureGraphError):
        workspace.repair_draft("beta", repair_task.key, review.key)
    approval_id = uuid4().hex
    guided = workspace.fix_findings("alpha", repair_task.key, review.key, approval_id, "writer")
    assert guided.guided_repair and guided.repair_review_key == review.key
    assert guided.repair_contract.test_paths == ["tests/test_context_usage.py"]
    assert "adjacent cases" in guided.repair_prompt
    assert "Validate the source" in guided.repair_prompt
    assert (
        workspace.fix_findings("alpha", repair_task.key, review.key, approval_id, "writer").key
        == guided.key
    )
    workspace.transition(guided, "CANCELLED")
    from app.domain.repair_contract import RepairContract

    request = StartExecution(
        request_id=uuid4().hex,
        agent="codex",
        mode="IMPLEMENT",
        repair_review_key=review.key,
        repair_prompt="Edited repair prompt",
        repair_contract=RepairContract(
            acceptance_criteria=["Preserve source identity"],
            test_paths=["tests/test_arango_repository.py"],
            additional_tokens=100,
        ),
    )
    repair = workspace.start("alpha", repair_task.key, request, "writer")
    assert repair.patch_execution_key == original.key and repair.repair_patch_sha256 == "a" * 64
    assert repair.repair_prompt == "Edited repair prompt"
    assert repair.repair_token_ceiling == 100
    assert workspace.start("alpha", repair_task.key, request, "writer").key == repair.key

    repairing = workspace.transition(repair, "RUNNING")
    workspace.transition(
        repairing,
        "REVIEW",
        result=AgentResult(
            summary="Saved new patch",
            usage=ExecutionUsage(input_tokens=90, output_tokens=10),
            verification={"passed": True},
            regression_proof={"passed": True, "summary": "Reproduced and fixed"},
            artifacts=[
                AgentArtifact(
                    name="Local implementation patch",
                    reference="new patch",
                )
            ],
        ),
    )
    with pytest.raises(ArchitectureGraphError, match="superseded"):
        workspace.start(
            "alpha",
            repair_task.key,
            request.model_copy(
                update={
                    "request_id": uuid4().hex,
                }
            ),
            "writer",
        )
    review_request = StartExecution(
        request_id=uuid4().hex,
        agent="codex",
        mode="REVIEW",
        patch_execution_key=repair.key,
    )
    with pytest.raises(ArchitectureGraphError, match="budget is exhausted"):
        workspace.start("alpha", repair_task.key, review_request, "writer")
    second_review = workspace.start(
        "alpha",
        repair_task.key,
        review_request.model_copy(update={"additional_review_tokens": 50}),
        "writer",
    )
    assert second_review.repair_token_ceiling == 150
    examining = workspace.transition(second_review, "RUNNING")
    workspace.transition(
        examining,
        "REVIEW",
        result=AgentResult(
            summary="Still needs a scope decision.",
            review_verdict="blocking",
            reviewed_target={
                "kind": "implementation patch",
                "execution_id": repair.key,
                "patch_sha256": "b" * 64,
            },
        ),
    )
    escalated = workspace.repair_draft("alpha", repair_task.key, second_review.key)
    assert escalated["needs_design_review"]
    assert escalated["previous_review"]["execution_key"] == review.key
    next_request = request.model_copy(
        update={
            "request_id": uuid4().hex,
            "repair_review_key": second_review.key,
        }
    )
    with pytest.raises(ArchitectureGraphError, match="design direction"):
        workspace.start("alpha", repair_task.key, next_request, "writer")
    with pytest.raises(ArchitectureGraphError, match="criteria or test"):
        workspace.start(
            "alpha",
            repair_task.key,
            next_request.model_copy(
                update={
                    "repair_direction": "Retry against the same checks.",
                }
            ),
            "writer",
        )
    directed = workspace.start(
        "alpha",
        repair_task.key,
        next_request.model_copy(
            update={
                "repair_direction": "Keep legacy resolution behavior covered by end-to-end tests.",
                "repair_contract": request.repair_contract.model_copy(
                    update={
                        "acceptance_criteria": [
                            "Preserve legacy resolution and repository ownership"
                        ],
                    }
                ),
            }
        ),
        "writer",
    )
    assert directed.repair_direction.startswith("Keep legacy")
    with pytest.raises(ArchitectureGraphError, match="passing exact-patch review"):
        workspace.apply_approved("alpha", repair_task.key, second_review.key, "writer")
    digest = "b" * 64
    verified = {"passed": True, "command": "pytest tests/test_restore.py"}
    workspace.transition(
        workspace.transition(directed, "RUNNING"),
        "REVIEW",
        result=AgentResult(
            summary="Saved directed patch",
            verification=verified,
            regression_proof={"passed": True, "summary": "Reproduced and fixed"},
            artifacts=[
                AgentArtifact(
                    name="Local implementation patch",
                    reference="verified patch",
                    sha256=digest,
                )
            ],
        ),
    )
    passing = workspace.start(
        "alpha",
        repair_task.key,
        StartExecution(
            request_id=uuid4().hex,
            agent="codex",
            mode="REVIEW",
            patch_execution_key=directed.key,
            additional_review_tokens=50,
        ),
        "writer",
    )
    target = {
        "kind": "implementation patch",
        "execution_id": directed.key,
        "patch_sha256": digest,
        "base_commit": "a" * 40,
    }
    workspace.transition(
        workspace.transition(passing, "RUNNING"),
        "REVIEW",
        result=AgentResult(
            summary="Reviewed directed patch",
            reviewed_target=target,
            review_verdict="passed",
            verification=verified,
        ),
    )
    with pytest.raises(ArchitectureGraphError):
        workspace.apply_approved("beta", repair_task.key, passing.key, "other-writer")
    approved = workspace.apply_approved("alpha", repair_task.key, passing.key, "approving-writer")
    assert approved.mode == "APPLY_APPROVED"
    assert approved.requested_by == "approving-writer"
    assert approved.approved_patch == target
    with pytest.raises(ArchitectureGraphError, match="managed by the task workflow"):
        graph.put_entity(approved)
    assert approved.repair_contract == passing.repair_contract
    assert (
        workspace.apply_approved("alpha", repair_task.key, passing.key, "writer").key
        == approved.key
    )

    class ApprovedAgent:
        async def perform(self, phase, execution_key, prompt):
            assert execution_key == approved.key and digest in prompt
            if phase == "apply":
                return AgentResult(
                    summary="Applied",
                    verification=verified,
                    applied_commit={
                        **target,
                        "commit": "c" * 40,
                        "branch": f"codex/task-fix-{approved.key[:12]}",
                    },
                )
            assert phase == "review_commit"
            return AgentResult(
                summary="Commit passed review",
                review_verdict="passed",
                reviewed_target={"kind": "fix branch commit", "commit": "c" * 40},
            )

    executor.providers["codex"] = ApprovedAgent()
    anyio.run(executor.process, approved)
    applied = next(item for item in workspace.ready() if item.key == approved.key)
    assert applied.phase == 1
    anyio.run(executor.process, applied)
    completed = workspace.executions("alpha", repair_task.key)[0]
    assert completed.key == approved.key and completed.state == "COMPLETED"
    assert graph.read_entity(repair_task.key).status == "done"

    first = workspace.create("alpha", WorkDraft(kind="Task", name="First", description="One"), "writer")
    second = workspace.create("alpha", WorkDraft(kind="Task", name="Second", description="Two"), "writer")
    foreign = workspace.create("beta", WorkDraft(kind="Task", name="Foreign", description="Other"), "writer")
    with pytest.raises(ArchitectureGraphError, match="exclusively"):
        workspace.move_task("alpha", TaskMove(task_key=first.key, anchor_key=foreign.key, placement="before"))
    assert graph.read_entity(first.key).position is None
    move = TaskMove(task_key=second.key, anchor_key=first.key, placement="before")
    positions = workspace.move_task("alpha", move)
    assert positions[second.key] + 1 == positions[first.key]
    assert graph.read_entity(second.key).position == positions[second.key]
    assert workspace.move_task("alpha", move) == positions
    assert graph.read_entity(foreign.key).position is None
    assert first.created_at is not None
    assert first.started_at is None and first.ended_at is None
    edit = TaskEdit(name="Revised title", description="Revised details")
    edited = workspace.edit_task("alpha", first.key, edit)
    assert (edited.name, edited.description) == (edit.name, edit.description)
    assert edited.created_at == first.created_at and edited.position == positions[first.key]
    assert edited.status == "open" and edited.updated_at is not None
    assert workspace.task_edit_project(first.key) == "alpha"
    with pytest.raises(ArchitectureGraphError, match="outside this project"):
        workspace.edit_task("alpha", foreign.key, edit)
    started = workspace.task_update("alpha", first.key, TaskUpdate(status="in_progress"), "writer")
    assert workspace.task_edit_project(first.key) == "alpha"
    in_progress = workspace.edit_task("alpha", first.key, TaskEdit(name=edit.name, description="In progress details"))
    assert in_progress.started_at == started.started_at
    assert in_progress.description == "In progress details"
    finished = workspace.task_update(
        "alpha", first.key, TaskUpdate(status="done", outcome="Verified"), "writer",
    )
    assert finished.started_at == started.started_at
    assert finished.ended_at >= finished.started_at
    assert finished.position == positions[first.key]
    with pytest.raises(ArchitectureGraphError, match="read-only"):
        workspace.task_update("alpha", first.key, TaskUpdate(status="open"), "writer")
    with pytest.raises(ArchitectureGraphError, match="Only open or in-progress tasks"):
        workspace.edit_task("alpha", first.key, edit)
    assert graph.read_entity(first.key) == finished
    summary = next(node for node in workspace.entities("alpha") if node.key == first.key)
    assert datetime.fromisoformat(summary.created_at) == first.created_at
    assert datetime.fromisoformat(summary.started_at) == finished.started_at
    assert datetime.fromisoformat(summary.ended_at) == finished.ended_at
    assert summary.position == finished.position
    with graph._transaction() as tx:
        tx.collection(graph._entities).update({"_key": first.key, "created_at": None})
    legacy = next(node for node in workspace.entities("alpha") if node.key == first.key)
    assert datetime.fromisoformat(legacy.created_at) == first.created_at

    from app.domain.architecture import ArchitectureTrace, CodeRevision
    from app.services.python_architecture import PythonArchitectureIndexer

    indexer = PythonArchitectureIndexer()
    source = graph.read_entity("repo")
    first_revision = CodeRevision(repository_key=source.key, commit="a" * 40, github_repository="example/old")
    second_revision = CodeRevision(repository_key=source.key, commit="b" * 40, github_repository="example/new")
    module = "app/assets.py"
    # Recreate the rows a name-keyed pre-upgrade index would have persisted.
    old_index = indexer.build(source.name, {module: "class AssetService: pass", "gone.py": "pass"},
                              root=source.model_copy(update={"index_namespace": source.name}))
    graph.replace_index(old_index)
    with graph._transaction() as tx:
        list(tx.aql.execute(
            "FOR node IN @@nodes FILTER node.repository_key == 'repo' "
            'UPDATE node WITH {repository_key: null, index_namespace: null} IN @@nodes',
            bind_vars={"@nodes": graph._entities},
        ))
        list(tx.aql.execute(
            "FOR edge IN @@edges FILTER edge.index_repository_key == 'repo' "
            'UPDATE edge WITH {index_repository_key: null} IN @@edges',
            bind_vars={"@edges": graph._edges},
        ))
    target = next(item for item in old_index.entities if item.entity_type == "Class")
    source = graph.read_entity("repo")
    graph.replace_index(indexer.build(source.name, {module: "class AssetService: pass"},
                                      root=source, revision=first_revision))
    assert graph.read_entity(target.key).repository_key == source.key
    stale = next(item for item in old_index.entities if item.source_path == "gone.py")
    assert graph.read_entity(stale.key).index_state == "stale"
    graph.put_link(ArchitectureLink(
        source_key="service", target_key=target.key, relationship_type="references", source="test",
    ))

    # An unrelated repository can use the same display name after the rename.
    other = Repository(key="other-repo", name="New name", role="source")
    graph.put_entity(other)
    graph.put_link(ArchitectureLink(source_key="beta", target_key=other.key,
                                    relationship_type="defines", source="test"))
    graph.replace_index(indexer.build(other.name, {module: "class Other: pass"}, root=other))
    source = graph.read_entity("repo")
    graph.replace_index(indexer.build("New name", {module: "\nclass AssetService: pass"},
                                      root=source, revision=second_revision))
    assert graph.read_entity("repo").name == "New name"
    assert graph.read_entity(target.key).code_location().url.endswith(f"/{'b' * 40}/{module}#L2")
    paths = graph.trace(ArchitectureTrace(key="service", relationship_types=["references"]))
    pinned, = next(path for path in paths if path.entity.key == target.key).relationships[0].cited_code
    assert pinned.url.endswith(f"/{'a' * 40}/{module}#L1")
    static = graph.trace(ArchitectureTrace(key=source.key, relationship_types=["defines"]))
    assert static and all(path.relationships[0].source_revision == second_revision for path in static)
    for project_key, owns_target in (("alpha", True), ("beta", False)):
        detailed = graph.project_scope(project_key, strict_scope=True)
        lean = graph.project_scope(project_key, strict_scope=True, include_details=False)
        assert lean.repository_names == detailed.repository_names
        assert [(row.key, row.name, row.entity_type, row.memory_key, row.repository_key)
                for row in lean.entities] == [
            (row.key, row.name, row.entity_type, row.memory_key, row.repository_key)
            for row in detailed.entities
        ]
        assert (target.key in {entry.key for entry in lean.entities}) == owns_target

    from app.domain.knowledge_capture import CaptureEvent, CaptureSuggestion, SuggestionDecision

    candidates = [
        CaptureSuggestion(source_key="repo", target_key="service", relationship_type=kind,
                          confidence=0.7, evidence=f"Captured proof for {kind}")
        for kind in ("references", "implements", "validates")
    ]
    for timestamp, key in ((STAMP, "first-observation"), (STAMP + timedelta(hours=1), "second-observation")):
        capture.store(CaptureEvent(
            source="commit", event_id=key, project_key="alpha", timestamp=timestamp,
            summary="Capture evidence", suggestions=candidates,
        ), key=key)
    pending, = graph.capture_review("alpha", 10, None)
    assert pending.key == "second-observation" and len(pending.suggestions) == 3
    edges = graph._database().collection(graph._edges)
    assert not list(edges.find({"source": "reviewed-inference"}))

    def decision(index, action, **values):
        return SuggestionDecision(
            **candidates[index].model_dump(exclude={"confidence", "evidence"}),
            action=action, rationale="Reviewed the captured evidence", **values,
        )

    with pytest.raises(ArchitectureGraphError):
        graph.resolve_suggestion("beta", pending.key, decision(0, "accept"), "writer")
    with pytest.raises(ArchitectureGraphError, match="within this project"):
        graph.resolve_suggestion("alpha", pending.key, decision(1, "replace", replacement={
            "source_key": "other-repo", "target_key": "repo", "relationship_type": "supports_goal",
        }), "writer")
    assert not graph.suggestion_resolutions("alpha")
    assert not list(edges.find({"source": "reviewed-inference"}))

    accepted = graph.resolve_suggestion("alpha", pending.key, decision(0, "accept"), "writer")
    assert graph.resolve_suggestion("alpha", pending.key, decision(0, "accept"), "writer") == accepted
    with pytest.raises(ArchitectureGraphError, match="already been resolved"):
        graph.resolve_suggestion("alpha", "first-observation", decision(0, "reject"), "writer")
    rejected = graph.resolve_suggestion("alpha", pending.key, decision(2, "reject"), "writer")
    replaced = graph.resolve_suggestion("alpha", pending.key, decision(1, "replace", replacement={
        "source_key": "service", "target_key": "repo", "relationship_type": "persists_to",
    }), "writer")
    assert rejected.relationship_key is None
    assert accepted.suggestion.evidence == candidates[0].evidence
    assert accepted.reviewer == "writer" and accepted.resolved_at > pending.timestamp
    assert replaced.decision.rationale == "Reviewed the captured evidence"
    assert graph.capture_review("alpha", 10, None) == []
    assert [entry.decision.action for entry in graph.suggestion_resolutions("alpha")] == [
        "replace", "reject", "accept",
    ]
    assert graph.suggestion_resolutions("beta") == []
    confirmed = {(edge["source_key"], edge["relationship_type"], edge["target_key"])
                 for edge in edges.find({"source": "reviewed-inference"})}
    assert len(confirmed) == 2
    assert ("repo", "references", "service") in confirmed
    assert ("service", "persists_to", "repo") in confirmed




def test_workspace_routes_require_project_and_writer_grants():
    from types import SimpleNamespace

    from fastapi import FastAPI, Request
    from fastapi.testclient import TestClient

    from app.api.project_workspace import build_workspace_router
    from app.auth.project_access import ProjectAccess, ProjectAccessDenied, current_project_access

    app = FastAPI()

    @app.exception_handler(ProjectAccessDenied)
    async def denied(request, exc):
        from fastapi.responses import JSONResponse

        return JSONResponse(status_code=403, content={"detail": "project grant required"})

    @app.middleware("http")
    async def claims(request: Request, call_next):
        role = request.headers["role"]
        request.state.auth_claims = {"subject": role, "raw": {"roles": [role]}}
        key = current_project_access.set(
            ProjectAccess(grants={"alpha": "write" if role == "writer" else "read"})
        )
        try:
            return await call_next(request)
        finally:
            current_project_access.reset(key)

    workspace = SimpleNamespace(
        entities=lambda project, include_details=True: [],
        create=lambda project, data, actor: data,
        move_task=lambda project, data: {data.task_key: 1},
        graph=SimpleNamespace(
            suggestion_resolutions=lambda project: [],
            resolve_suggestion=lambda project, observation, data, actor: {
                "project": project, "observation": observation, "actor": actor,
            },
        ),
        apply_approved=lambda project, task, review, actor: {"review": review, "actor": actor},
    )

    async def refresh():
        return None

    async def can_apply_approved():
        return True

    executor = SimpleNamespace(
        modes=lambda: {},
        local=SimpleNamespace(url=None),
        refresh=refresh,
        can_apply_approved=can_apply_approved,
    )
    app.include_router(build_workspace_router("/api/review", workspace, executor, None))
    api = TestClient(app)
    path = "/api/review/projects/alpha/workspace"
    data = {"kind": "Task", "name": "Test", "description": "Test task"}
    assert api.get(path, headers={"role": "reader"}).json()["can_write"] is False
    assert api.post(path, headers={"role": "reader"}, json=data).status_code == 403
    assert api.post(path, headers={"role": "writer"}, json=data).status_code == 200
    assert api.get(path.replace("alpha", "beta"), headers={"role": "writer"}).status_code == 403

    move = {"task_key": "task", "anchor_key": "another", "placement": "before"}
    assert api.post(f"{path}/task-order", headers={"role": "reader"}, json=move).status_code == 403
    assert api.post(f"{path}/task-order", headers={"role": "writer"}, json=move).json() == {"task": 1}
    assert api.post(f"{path.replace('alpha', 'beta')}/task-order", headers={"role": "writer"}, json=move).status_code == 403

    base = path.removesuffix("/workspace")
    history = api.get(f"{base}/suggestion-resolutions", headers={"role": "reader"})
    assert history.json() == {"can_write": False, "resolutions": []}
    resolve = f"{base}/suggestions/observation/resolve"
    decision = {"source_key": "repo", "target_key": "service", "relationship_type": "references",
                "action": "accept", "rationale": "Verified source"}
    assert api.post(resolve, headers={"role": "reader"}, json=decision).status_code == 403
    assert api.post(resolve.replace("alpha", "beta"), headers={"role": "writer"}, json=decision).status_code == 403
    assert api.post(resolve, headers={"role": "writer"}, json=decision).json() == {
        "project": "alpha", "observation": "observation", "actor": "writer",
    }

    apply = f"{path}/tasks/task/executions/review/apply-approved"
    assert api.post(apply, headers={"role": "reader"}).status_code == 403
    assert api.post(apply.replace("alpha", "beta"), headers={"role": "writer"}).status_code == 403
    approved = api.post(apply, headers={"role": "writer"})
    assert approved.status_code == 200
    assert approved.json() == {"review": "review", "actor": "writer"}


def test_resolution_requires_replacement_only_for_replace():
    from pydantic import ValidationError

    from app.domain.knowledge_capture import SuggestionDecision

    base = dict(source_key="source", target_key="adr", relationship_type="implements",
                rationale="Reviewed the cited source")
    with pytest.raises(ValidationError, match="replacement"):
        SuggestionDecision(**base, action="replace")
    with pytest.raises(ValidationError, match="replacement"):
        SuggestionDecision(**base, action="reject", replacement={
            "source_key": "other", "target_key": "adr", "relationship_type": "validates",
        })
    assert SuggestionDecision(**base, action="accept").replacement is None


@pytest.mark.anyio
async def test_forward_capture_skips_baseline_and_reads_new_head(monkeypatch):
    from app.domain.capture_checkpoint import CaptureCheckpoint

    previous, new = record(1), record(2)
    current = previous
    comparisons = []
    indexed = []

    class Capture:
        graph = object()

    worker = CaptureWorker(Settings(
        _env_file=None, auth_required=False, capture_project_key="sextant",
        capture_repository_key="repo", capture_github_repository="naviger/Sextant",
    ), Capture(), since=STAMP, baseline_commit=previous["sha"])

    async def compare(_github, base, head):
        comparisons.append((base, head))

    async def index(_github, head):
        indexed.append(head["sha"])

    monkeypatch.setattr(worker, "compare_commits", compare)
    monkeypatch.setattr(worker, "index_github_head", index)
    async with httpx.AsyncClient(
        base_url="https://example.test/",
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=[current])),
    ) as github:
        for stream in ("commits", "index"):
            response = await worker.scan_github(github, CaptureCheckpoint(stream=stream))
            assert response["cursor"] == previous["sha"]
        assert not comparisons and not indexed
        current = new
        for stream in ("commits", "index"):
            await worker.scan_github(github, CaptureCheckpoint(stream=stream, cursor=previous["sha"]))
    assert comparisons == [(previous["sha"], new["sha"])]
    assert indexed == [new["sha"]]


def test_forward_project_activity_baselines_existing_snapshots():
    from types import SimpleNamespace

    from app.domain.architecture import Task
    from app.domain.capture_checkpoint import CaptureCheckpoint

    before = Task(key="task", name="Example", description="Before")
    current = before
    observations = []

    class Graph:
        def capture_journal(self, project, limit, since):
            assert (project, limit, since) == ("sextant", 100, STAMP)
            return []

        def project_scope(self, project):
            return SimpleNamespace(entities=[current])

        def capture_conversations(self, keys):
            return []

        def read_entity(self, key):
            return current

    class Capture:
        graph = Graph()

        def store(self, event, **kwargs):
            observations.append(event)

    worker = CaptureWorker(Settings(_env_file=None, auth_required=False,
                                    capture_project_key="sextant"), Capture(), since=STAMP)
    baseline = worker.read_graph(CaptureCheckpoint(stream="graph"))
    assert not observations
    assert baseline["snapshot_fingerprints"]["task"]
    current = before.model_copy(update={"status": "done"})
    worker.read_graph(CaptureCheckpoint(stream="graph", **baseline))
    assert len(observations) == 1 and "recorded as done" in observations[0].summary


@pytest.mark.anyio
async def test_github_confirms_existing_local_commit_without_recapturing():
    from unittest.mock import Mock

    from app.domain.architecture import Observation, architecture_key

    project, repository = "project", "repo"
    row = record(1)
    row["html_url"] = f"https://github.com/example/sextant/commit/{row['sha']}"
    key = architecture_key("capture", project, "commit", f"{repository}:{row['sha']}")
    existing = Observation(key=key, name="Local commit", source="commit", timestamp=STAMP,
                           summary="Local commit", confidence=1, related_entity_keys=[project],
                           evidence=[f"git commit {row['sha']}"])
    graph = Mock()
    graph.read_entity.return_value = existing
    capture = Mock(graph=graph)
    worker = CaptureWorker(Settings(_env_file=None, auth_required=False,
                                    capture_project_key=project, capture_repository_key=repository), capture)

    await worker.read_github_change(None, row, pull=False)

    graph.confirm_github_commit.assert_called_once_with(project, key, row["html_url"])
    capture.change.assert_not_called()
