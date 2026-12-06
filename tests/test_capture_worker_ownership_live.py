"""Concurrency tests for capture workers sharing a real ArangoDB database."""

import anyio
import pytest

from app.services.capture_worker import CaptureWorker
from app.services.knowledge_capture import KnowledgeCaptureService
from test_project_boundaries_live import live_projects  # noqa: F401


@pytest.mark.anyio
async def test_two_capture_workers_do_not_enter_the_same_active_stream(live_projects):
    settings, workspace, _ = live_projects
    settings = settings.model_copy(update={
        "capture_project_key": "alpha", "capture_repository_key": "source",
    })
    capture = KnowledgeCaptureService(workspace.graph, None)
    first = CaptureWorker(settings, capture)
    second = CaptureWorker(settings, capture)
    entered = anyio.Event()
    resume = anyio.Event()
    calls = []

    async def job(checkpoint):
        calls.append(checkpoint.revision)
        if len(calls) == 1:
            entered.set()
            await resume.wait()
        return {"cursor": "finished"}

    with anyio.fail_after(10):
        async with anyio.create_task_group() as group:
            group.start_soon(first.poll_stream, "graph", job)
            await entered.wait()
            await second.poll_stream("graph", job)
            resume.set()

    assert calls == [0]
    assert first.checkpoint("graph").cursor == "finished"


@pytest.mark.anyio
async def test_capture_worker_can_take_over_after_process_stops_midway(
    live_projects, tmp_path, monkeypatch,
):
    import json
    import os
    from datetime import UTC, datetime
    from functools import partial
    from pathlib import Path
    import subprocess
    import sys

    from app.domain.architecture import ArchitectureLink, Repository, architecture_key
    from app.domain.knowledge_capture import CommitCapture, CommitEnvelope
    from app.repositories.factory import build_repository
    from app.services import capture_lease

    settings, workspace, _ = live_projects
    graph = workspace.graph
    graph.put_entity(Repository(key="source", name="Test source", role="source"))
    graph.put_link(ArchitectureLink(
        source_key="alpha", target_key="source", relationship_type="defines", source="fixture",
    ))
    settings = settings.model_copy(update={
        "capture_project_key": "alpha", "capture_repository_key": "source",
        "capture_spool": str(tmp_path),
    })
    shas = ("a" * 40, "b" * 40)
    for position, sha in enumerate(shas):
        envelope = CommitEnvelope(commit=CommitCapture(
            sha=sha, timestamp=datetime.now(UTC), subject=f"Fixture {position}",
            changed_files=[], diff="",
        ))
        (tmp_path / f"{position}.capture").write_text(envelope.model_dump_json())

    child = """
import anyio
from functools import partial
import json
from pathlib import Path
import sys
import time

from app.config.settings import Settings
from app.repositories.factory import build_repository
from app.services import capture_lease
from app.services.capture_worker import CaptureWorker
from app.services.knowledge_capture import KnowledgeCaptureService

capture_lease._LEASE_SECONDS = 2
settings = Settings(_env_file=None, auth_required=False, **json.load(sys.stdin))
memory = build_repository(settings)
worker = CaptureWorker(settings, KnowledgeCaptureService(memory.architecture, memory))
capture = worker.capture_local_commit

def stop_after_write(item):
    capture(item)
    Path(settings.capture_spool, "first-write").touch()
    while True:
        time.sleep(1)

worker.capture_local_commit = stop_after_write

async def run():
    await worker.poll_stream("spool", lambda _: anyio.to_thread.run_sync(
        partial(worker.read_spool, check_cancelled=anyio.from_thread.check_cancelled),
    ))

anyio.run(run)
"""
    # The child uses an independent connection and dies without running lease cleanup.
    monkeypatch.setattr(capture_lease, "_LEASE_SECONDS", 2)
    memory = build_repository(settings)
    replacement = CaptureWorker(settings, KnowledgeCaptureService(memory.architecture, memory))
    key = architecture_key("capture-worker", "alpha", "source", "spool")
    keys = [architecture_key("capture", "alpha", "commit", f"source:{sha}") for sha in shas]

    async def consume(_):
        await anyio.to_thread.run_sync(
            partial(replacement.read_spool, check_cancelled=anyio.from_thread.check_cancelled),
        )

    async def until(check):
        with anyio.fail_after(12):
            while not check():
                await anyio.sleep(0.05)

    with subprocess.Popen(
        [sys.executable, "-c", child], stdin=subprocess.PIPE, text=True,
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1])},
    ) as process:
        try:
            process.stdin.write(json.dumps({
            "ARANGO_HOST": settings.arango_url,
            "ARANGO_DATABASE": settings.arango_database,
            "ARANGO_USERNAME": settings.arango_username,
            "ARANGO_PASSWORD": settings.arango_password,
            "capture_project_key": "alpha",
            "capture_repository_key": "source",
            "capture_spool": str(tmp_path),
        }))
            process.stdin.close()
            await until(lambda: (tmp_path / "first-write").exists())
            first_observation = graph.read_entity(keys[0])
            assert first_observation is not None
            assert graph.read_entity(keys[1]) is None
            previous = graph._database().collection(graph._events).get(key)
            assert previous is not None
            await replacement.poll_stream("spool", consume)
            assert (tmp_path / "0.capture").exists()
            assert (tmp_path / "1.capture").exists()
            assert replacement.checkpoint("spool").revision == 0
            # An active worker renews even when the per-job work is blocked in a thread.
            await until(lambda: (
                graph._database().collection(graph._events).get(key)["expires_at_ms"]
                > previous["expires_at_ms"]
            ))
        finally:
            process.kill()
            await anyio.to_thread.run_sync(partial(process.wait, timeout=5))

    with anyio.fail_after(12):
        while (tmp_path / "1.capture").exists():
            await replacement.poll_stream("spool", consume)
            await anyio.sleep(0.05)

    assert not list(tmp_path.glob("*.capture"))
    assert graph.read_entity(keys[0]) == first_observation
    assert graph.read_entity(keys[1]) is not None
    observations = [node for node in workspace.entities("alpha") if node.entity_type == "Observation"]
    assert {node.key for node in observations} == set(keys)
    assert len(observations) == 2
    assert replacement.checkpoint("spool").last_success is not None


@pytest.mark.anyio
async def test_two_automatic_capture_workers_share_one_spool_owner(live_projects, tmp_path):
    from app.services.automatic_capture import AutomaticCapture

    _, workspace, _ = live_projects
    capture = KnowledgeCaptureService(workspace.graph, None)
    first = AutomaticCapture(tmp_path, capture)
    second = AutomaticCapture(tmp_path, capture)
    entered = anyio.Event()
    resume = anyio.Event()
    calls = []

    def consume(*, check_cancelled):
        check_cancelled()
        calls.append("entered")
        if len(calls) == 1:
            anyio.from_thread.run_sync(entered.set)
            anyio.from_thread.run(resume.wait)

    first.poll = second.poll = consume
    with anyio.fail_after(10):
        async with anyio.create_task_group() as group:
            group.start_soon(first.poll_once)
            try:
                await entered.wait()
                await second.poll_once()
            finally:
                resume.set()
    assert calls == ["entered"]


def test_expired_capture_owner_cannot_advance_checkpoint_or_release_successor(live_projects):
    from app.domain.architecture import architecture_key
    from app.domain.capture_checkpoint import CaptureCheckpoint
    from app.domain.exceptions import ArchitectureGraphError

    _, workspace, _ = live_projects
    graph = workspace.graph
    key = architecture_key("capture-worker", "alpha", "journal", "graph")
    assert graph.claim_capture_lease(key, "old", 60_000)
    graph._database().collection(graph._events).update({"_key": key, "expires_at_ms": 0})
    assert not graph.claim_capture_lease(key, "old", 60_000, renew=True)
    assert graph.claim_capture_lease(key, "next", 60_000)

    checkpoint = CaptureCheckpoint(stream="graph", cursor="safe")
    with pytest.raises(ArchitectureGraphError, match="no longer owns"):
        graph.save_capture_checkpoint("alpha", "journal", checkpoint, lease_owner="old")
    graph.release_capture_lease(key, "old")
    assert not graph.claim_capture_lease(key, "third", 60_000)
    saved = graph.save_capture_checkpoint("alpha", "journal", checkpoint, lease_owner="next")
    assert saved.cursor == "safe"


@pytest.mark.anyio
async def test_existing_task_executor_claim_rejects_a_second_worker_and_allows_recovery(
    live_projects,
):
    from datetime import UTC, datetime, timedelta

    from app.domain.project_workspace import StartExecution
    from app.repositories.factory import build_repository
    from app.repositories.project_workspace import ProjectWorkspaceRepository

    settings, first, tasks = live_projects
    second = ProjectWorkspaceRepository(build_repository(settings).architecture)
    job = first.start("alpha", tasks["alpha"].key, StartExecution(
        request_id="worker-race", agent="codex", mode="PLAN_ONLY",
    ), "fixture")
    claimed = []

    async def claim(workspace):
        result = await anyio.to_thread.run_sync(workspace.transition, job, "RUNNING")
        if result is not None:
            claimed.append(result)

    async with anyio.create_task_group() as group:
        group.start_soon(claim, first)
        group.start_soon(claim, second)
    winner, = claimed
    assert not second.ready()

    graph = first.graph
    graph._database().collection(graph._entities).update({
        "_key": job.key, "lease_until": (datetime.now(UTC) - timedelta(seconds=1)).isoformat(),
    })
    expired, = second.ready()
    recovered = second.transition(expired, "RUNNING")
    assert recovered.revision > winner.revision
    assert recovered.attempts[0].state == "interrupted"
    assert first.transition(winner, "COMPLETED") is None
