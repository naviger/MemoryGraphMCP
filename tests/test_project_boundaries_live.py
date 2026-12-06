"""Exercise the real HTTP and MCP authorization boundary and ArangoDB rollback."""

from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
import json
import os
from uuid import uuid4
from zipfile import ZipFile

from arango import ArangoClient
from arango.exceptions import DocumentInsertError
from fastapi.testclient import TestClient
import jwt
import pytest

from app.config.settings import Settings
from app.domain.architecture import Project
from app.domain.project_workspace import TaskUpdate, WorkDraft
from app.repositories.factory import build_repository
from app.repositories.project_workspace import ProjectWorkspaceRepository


@pytest.fixture
def live_projects():
    host = os.getenv("MGMCP_RECOVERY_TEST_HOST")
    if not host:
        pytest.skip("Requires a disposable ArangoDB server")
    password = os.environ["MGMCP_RECOVERY_TEST_PASSWORD"]
    system = ArangoClient(hosts=host).db("_system", username="root", password=password)
    name = f"boundary_{uuid4().hex}"
    user = f"boundary_{uuid4().hex}"
    system.create_database(name)
    try:
        system.create_user(user, password="boundary-test-password")
        system.update_permission(user, "rw", name)
        settings = Settings(
            _env_file=None, ARANGO_HOST=host, ARANGO_DATABASE=name,
            ARANGO_USERNAME=user, ARANGO_PASSWORD="boundary-test-password",
            auth_required=True, jwt_secret_key="project-boundary-test-signing-key",
            project_authorization_required=True, arango_provision_storage=False,
            embedding_provider="deterministic",
        )
        admin = build_repository(settings.model_copy(update={
            "arango_username": "root", "arango_password": password,
        }))
        admin.ensure_storage_ready()
        graph = admin.architecture
        workspace = ProjectWorkspaceRepository(graph)
        tasks = {}
        for project in ("alpha", "beta"):
            graph.put_entity(Project(key=project, name=project))
            tasks[project] = workspace.create(
                project, WorkDraft(kind="Task", name=f"{project} task", description="Fixture task"),
                "fixture",
            )
        yield settings, workspace, tasks
    finally:
        system.delete_database(name, ignore_missing=True)
        system.delete_user(user, ignore_missing=True)


def headers_for(settings, role, grant):
    token = jwt.encode({
        "sub": role, "roles": [role], "mgmcp_projects": {"alpha": grant},
        "exp": datetime.now(timezone.utc) + timedelta(minutes=5),
    }, settings.jwt_secret_key, algorithm="HS256")
    return {"Authorization": f"Bearer {token}"}


def call_mcp(client, headers, name, arguments):
    response = client.post("/mcp/", headers={
        **headers, "Accept": "application/json, text/event-stream",
    }, json={
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    })
    assert response.status_code == 200, response.text
    if "text/event-stream" in response.headers["content-type"]:
        payload, = [line[6:] for line in response.text.splitlines() if line.startswith("data: ")]
        message = json.loads(payload)
    else:
        message = response.json()
    assert "error" not in message, message
    return message["result"]


def test_project_grants_at_http_and_mcp_boundaries(application_module, live_projects):
    settings, workspace, tasks = live_projects
    alpha, beta = tasks["alpha"], tasks["beta"]
    reader = headers_for(settings, "reader", "read")
    writer = headers_for(settings, "writer", "write")
    with TestClient(application_module.create_application(settings)) as client:
        for headers in (reader, writer):
            assert client.get(f"/api/review/entities/{alpha.key}", headers=headers).status_code == 200
            assert client.get(f"/api/review/entities/{beta.key}", headers=headers).status_code == 404
            assert not call_mcp(
                client, headers, "get_project_guidance", {"project_key": "alpha"},
            ).get("isError", False)
            assert call_mcp(
                client, headers, "get_project_guidance", {"project_key": "beta"},
            )["isError"]

        edit = {"name": "Edited within alpha", "description": "Updated fixture"}
        alpha_route = f"/api/review/projects/alpha/workspace/tasks/{alpha.key}/edit"
        assert client.post(alpha_route, headers=reader, json=edit).status_code == 403
        assert client.post(alpha_route, headers=writer, json=edit).status_code == 200
        beta_route = f"/api/review/projects/beta/workspace/tasks/{beta.key}/edit"
        assert client.post(beta_route, headers=writer, json=edit).status_code == 403
        wrong_task = f"/api/review/projects/alpha/workspace/tasks/{beta.key}/edit"
        assert client.post(wrong_task, headers=writer, json=edit).status_code == 409

        def complete(headers, project, key):
            return call_mcp(client, headers, "complete_project_task", {
                "project_key": project, "task_key": key, "outcome": "Completed within alpha",
            })

        assert complete(reader, "alpha", alpha.key)["isError"]
        assert complete(writer, "beta", beta.key)["isError"]
        assert complete(writer, "alpha", beta.key)["isError"]
        assert not complete(writer, "alpha", alpha.key).get("isError", False)

    assert workspace.task("alpha", alpha.key).status == "done"
    untouched = workspace.task("beta", beta.key)
    assert (untouched.status, untouched.name) == ("open", beta.name)


def test_task_completion_rolls_back_after_arango_write_failure(live_projects, monkeypatch):
    _, workspace, tasks = live_projects
    task = tasks["alpha"]
    graph = workspace.graph
    update = TaskUpdate(status="done", outcome="Rollback test outcome", checks=[
        {"command": "pytest rollback fixture", "result": "passed"},
    ])
    db = graph._database()
    before = {name: db.collection(name).count() for name in (graph._entities, graph._edges)}
    put = workspace.put

    def fail_after_writing_task(transaction, node):
        put(transaction, node)
        if node.key == task.key:
            # An actual duplicate-key write fails after the outcome, links and task were staged.
            transaction.collection(graph._entities).insert({"_key": node.key})

    with monkeypatch.context() as patch:
        patch.setattr(workspace, "put", fail_after_writing_task)
        with pytest.raises(DocumentInsertError) as error:
            workspace.task_update("alpha", task.key, update, "fixture")
    assert error.value.error_code == 1210
    assert workspace.task("alpha", task.key) == task
    assert {name: db.collection(name).count() for name in before} == before

    completed = workspace.task_update("alpha", task.key, update, "fixture")
    assert completed.status == "done"
    assert workspace.task_completion_evidence(completed).outcome == update.outcome


def test_project_audit_export_is_scoped_and_redacted(application_module, live_projects, monkeypatch):
    settings, workspace, tasks = live_projects
    graph = workspace.graph
    journal = graph._database().collection(graph._events)
    for key, project in (("task-a", "alpha"), ("task-b", "beta"), ("task-unscoped", None)):
        journal.insert({
            "_key": key, "project_key": project, "event_type": "task.completed",
            "task_key": tasks[project].key if project else "unscoped-task", "outcome": "applied",
            "recorded_at": "2026-01-01T00:00:00Z", "payload": {"description": "private-text"},
        })
    journal.insert({
        "_key": "guidance-a", "project_key": "alpha", "event_type": "project.guidance.published",
        "published_at": "2026-01-01T00:00:00Z", "approved_by": "admin", "version": 2,
        "text": "private-text",
    })
    journal.insert({
        "_key": "ci-a", "project_key": "alpha", "event_type": "test.run.finished",
        "recorded_at": "2026-01-01T09:00:00+02:00",
        "payload": {"run_id": "10:1", "repository_key": "repo-a", "commit": "a" * 40,
                    "status": "passed", "warnings": [{"message": "private-text"}]},
    })
    for key, kind, when in (
        ("at-end", "task.upserted", "2026-01-02T00:00:00Z"),
        ("before-start", "task.upserted", "2025-12-31T23:59:59Z"),
        ("out-of-scope-kind", "retrieval.usage", "2026-01-01T00:00:00Z"),
    ):
        journal.insert({
            "_key": key, "project_key": "alpha", "event_type": kind, "recorded_at": when,
        })
    route = "/api/review/projects/alpha/audit-export"
    window = {"start": "2026-01-01", "end": "2026-01-02"}
    admin = headers_for(settings, "admin", "write")
    before = journal.count()
    with TestClient(application_module.create_application(settings)) as client:
        for role in ("reader", "writer"):
            headers = headers_for(settings, role, "write")
            assert client.get(route, params=window, headers=headers).status_code == 403
        for invalid in ("2026-01-01", "2026-02-03"):
            assert client.get(route, params={**window, "end": invalid}, headers=admin).status_code == 422
        response = client.get(route, params=window, headers=admin)
        assert response.status_code == 200, response.text
        assert response.headers["content-type"] == "application/zip"
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["content-disposition"] == 'attachment; filename="project-audit.zip"'
        with ZipFile(BytesIO(response.content)) as archive:
            assert set(archive.namelist()) == {"events.jsonl", "manifest.json"}
            manifest = json.loads(archive.read("manifest.json"))
            raw = archive.read("events.jsonl")
        assert b"private-text" not in raw
        events = [json.loads(row) for row in raw.splitlines()]
        assert [row["id"] for row in events] == ["guidance-a", "task-a", "ci-a"]
        assert events[0]["actor_id"] == "admin"
        assert events[2]["at"] == "2026-01-01T07:00:00.000Z"
        assert events[2]["outcome"] == "passed"
        assert manifest["project_key"] == "alpha"
        assert manifest["window"]["end_exclusive"] is True
        assert manifest["events"] == {
            "file": "events.jsonl", "records": 3, "sha256": sha256(raw).hexdigest(),
        }
        other_route = route.replace("/alpha/", "/beta/")
        other = client.get(other_route, params=window, headers=admin)
        assert other.status_code == 200
        with ZipFile(BytesIO(other.content)) as archive:
            other_ids = [json.loads(row)["id"] for row in archive.read("events.jsonl").splitlines()]
        assert other_ids == ["task-b"]
        monkeypatch.setattr("app.repositories.arango_architecture.AUDIT_EXPORT_LIMIT", 2)
        overflow = client.get(route, params=window, headers=admin)
        assert overflow.status_code == 409
        assert "shorter window" in overflow.json()["detail"]
    assert journal.count() == before
