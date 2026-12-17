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
import httpx
import jwt
from jsonschema import Draft202012Validator
from pydantic import SecretStr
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
    return mcp_request(client, headers, "tools/call", {"name": name, "arguments": arguments})


def mcp_request(client, headers, method, params):
    response = client.post("/mcp/", headers={
        **headers, "Accept": "application/json, text/event-stream",
    }, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    assert response.status_code == 200, response.text
    if "text/event-stream" in response.headers["content-type"]:
        payload, = [line[6:] for line in response.text.splitlines() if line.startswith("data: ")]
        message = json.loads(payload)
    else:
        message = response.json()
    assert "error" not in message, message
    return message["result"]


def test_document_vector_integrity_and_transaction_rollback(live_projects, monkeypatch):
    from app.domain.models import MemoryDocument

    settings, _, _ = live_projects
    repository = build_repository(settings)
    doc = MemoryDocument(key="capacity-fixture", title="Capacity", content="Synthetic", embedding=[0.1, 0.2])
    repository.write_document(doc)
    assert repository.vector_consistency() == {
        "embedded_documents": 1, "missing_vectors": 0, "mismatched_vectors": 0, "unexpected_vectors": 0,
    }

    sync = repository._sync_vector

    def fail_after_vector_write(transaction, record):
        sync(transaction, record)
        raise RuntimeError("vector mirror failure")

    with monkeypatch.context() as patch:
        patch.setattr(repository, "_sync_vector", fail_after_vector_write)
        with pytest.raises(RuntimeError, match="vector mirror failure"):
            repository.update_document_embedding(doc.model_copy(update={"embedding": [0.3, 0.4]}))
    assert repository.read_document(doc.key).embedding == [0.1, 0.2]
    assert repository.vector_consistency()["mismatched_vectors"] == 0

    vectors = repository.database.collection(settings.arango_vectors_collection)
    vectors.update({"_key": doc.key, "embedding": [0.5]})
    assert repository.vector_consistency()["mismatched_vectors"] == 1
    vectors.delete(doc.key)
    assert repository.vector_consistency()["missing_vectors"] == 1
    vectors.insert({"_key": "orphan", "embedding": [0.5]})
    assert repository.vector_consistency()["unexpected_vectors"] == 1


def test_workspace_shows_tracker_owned_task_fields(application_module, live_projects):
    from app.domain.architecture import Task, architecture_key
    from app.domain.exceptions import ArchitectureGraphError

    settings, workspace, _ = live_projects
    settings = settings.model_copy(update={"graph_event_producer_subject": "admin", "graph_event_project_key": "alpha"})
    tracker = headers_for(settings, "admin", "write")
    writer = headers_for(settings, "writer", "write")
    reader = headers_for(settings, "reader", "read")
    event = {
        "event_type": "task.upserted", "event_id": "old-delivery", "project_key": "alpha",
        "task_key": "tracker-task", "name": "Tracker task", "occurred_at": "2026-01-01T12:00:00Z",
    }
    with TestClient(application_module.create_application(settings)) as client:
        def send(headers=tracker, **updates):
            return call_mcp(client, headers, "ingest_graph_event", {"event": {**event, **updates}})

        def task_row():
            response = client.get("/api/review/projects/alpha/workspace", headers=reader)
            assert response.status_code == 200, response.text
            return next(row for row in response.json()["items"] if row["key"] == event["task_key"])

        legacy = send()["structuredContent"]
        journal = workspace.graph._database().collection(workspace.graph._events)
        receipt = journal.get(architecture_key("tracker-event", "admin", "alpha", "old-delivery"))
        assert receipt["payload"] == {**event, "description": None, "status": None}
        assert (task_row()["owner"], task_row()["priority"]) == (None, None)

        values = {"event_id": "assign", "occurred_at": "2026-01-01T13:00:00Z",
                  "owner": "Platform team", "priority": "P1"}
        assert send(headers=writer, **values)["isError"]
        assert send(**values)["structuredContent"]["outcome"] == "applied"
        assert send()["structuredContent"] == legacy
        assert send(owner=None)["isError"]
        assert (task_row()["owner"], task_row()["priority"]) == ("Platform team", "P1")

        with pytest.raises(ArchitectureGraphError, match="managed by the external tracker"):
            workspace.graph.put_entity(Task(key="tracker-task", name="Tracker task", owner=None))
        with pytest.raises(ArchitectureGraphError, match="managed by the external tracker"):
            workspace.graph.put_entity(Task(key="tracker-task", name="Tracker task", priority="P0"))
        workspace.graph.put_entity(Task(key="tracker-task", name="Local title update"))
        assert (task_row()["owner"], task_row()["priority"]) == ("Platform team", "P1")

        assert send(event_id="clear-owner", occurred_at="2026-01-01T14:00:00Z", owner=None)["structuredContent"]["outcome"] == "applied"
        assert send(event_id="late", occurred_at="2026-01-01T13:30:00Z", priority="P0")["structuredContent"]["outcome"] == "ignored_stale"
        assert (task_row()["owner"], task_row()["priority"]) == (None, "P1")
        assert send(event_id="clear-priority", occurred_at="2026-01-01T15:00:00Z", priority=None)["structuredContent"]["outcome"] == "applied"
        assert (task_row()["owner"], task_row()["priority"]) == (None, None)


def test_workspace_lists_issue_links_only_for_mapped_tasks_in_the_tracker_project(
    application_module, live_projects, monkeypatch,
):
    settings, workspace, tasks = live_projects
    unlinked = workspace.create(
        "alpha", WorkDraft(kind="Task", name="Task without a tracker issue", description="Fixture"), "fixture",
    )
    settings = settings.model_copy(update={
        "graph_event_producer_subject": "tracker", "graph_event_project_key": "alpha",
        "github_issue_tracker_repository": "naviger/example",
        "github_issue_task_map": {10: tasks["alpha"].key, 11: tasks["beta"].key},
    })

    async def skip_polling(_sync):
        pass

    monkeypatch.setattr("app.services.github_issues.GitHubIssueSync.run", skip_polling)
    token = jwt.encode({
        "sub": "reader", "roles": ["reader"], "mgmcp_projects": {"alpha": "read", "beta": "read"},
        "exp": datetime.now(timezone.utc) + timedelta(minutes=5),
    }, settings.jwt_secret_key, algorithm="HS256")
    with TestClient(application_module.create_application(settings)) as client:
        headers = {"Authorization": f"Bearer {token}"}
        alpha = client.get("/api/review/projects/alpha/workspace", headers=headers)
        assert alpha.status_code == 200, alpha.text
        assert unlinked.key in {task["key"] for task in alpha.json()["items"]}
        assert alpha.json()["task_issue_links"] == {
            tasks["alpha"].key: {"number": 10, "url": "https://github.com/naviger/example/issues/10"},
        }
        beta = client.get("/api/review/projects/beta/workspace", headers=headers)
        assert beta.status_code == 200, beta.text
        assert beta.json()["task_issue_links"] == {}


def test_workspace_can_create_and_link_github_issues(application_module, live_projects, monkeypatch):
    from app.services.github_issues import GitHubIssueSync

    settings, workspace, tasks = live_projects
    project = "alpha"
    linked = tasks[project]
    created = workspace.create(
        project, WorkDraft(kind="Task", name="Local task", description="Keep this local"), "fixture",
    )
    settings = settings.model_copy(update={
        "graph_event_producer_subject": "tracker", "graph_event_project_key": project,
        "github_issue_tracker_repository": "naviger/example",
        "github_issue_tracker_write_token": SecretStr("fixture-token"),
    })
    posts = []

    def github(request):
        if request.method == "POST":
            posts.append(json.loads(request.content))
        number = 41 if request.method == "POST" else int(request.url.path.rsplit("/", 1)[1])
        return httpx.Response(201 if request.method == "POST" else 200, json={
            "id": number + 1000, "number": number, "title": "Remote issue",
            "html_url": f"https://github.com/naviger/example/issues/{number}",
            "updated_at": "2026-12-15T11:00:00Z",
            "assignees": [{"login": "fixture-owner"}], "labels": [{"name": "priority:P1"}],
            "body": posts[-1]["body"] if number == 41 else "",
            **({"pull_request": {}} if number == 43 else {}),
        })

    def client(_sync, *, write=False):
        return httpx.AsyncClient(base_url="https://api.github.com/", transport=httpx.MockTransport(github))

    async def skip_polling(_sync):
        pass

    monkeypatch.setattr(GitHubIssueSync, "_client", client)
    monkeypatch.setattr(GitHubIssueSync, "run", skip_polling)
    writer = headers_for(settings, "writer", "write")
    reader = headers_for(settings, "reader", "read")
    base = "/api/review/projects/alpha/workspace"
    created_path = f"{base}/tasks/{created.key}/github-issue"
    linked_path = f"{base}/tasks/{linked.key}/github-issue"
    request = {"action": "create", "title": "External title", "body": "Publish only this"}
    with TestClient(application_module.create_application(settings)) as app:
        assert app.post(created_path, headers=reader, json=request).status_code == 403
        assert app.post(created_path.replace("/alpha/", "/beta/"), headers=writer, json=request).status_code == 403
        assert app.post(linked_path, headers=writer, json={"action": "link", "number": 43}).status_code == 409
        response = app.post(created_path, headers=writer, json=request)
        assert response.status_code == 200, response.text
        assert response.json()["number"] == 41
        assert app.post(created_path, headers=writer, json=request).status_code == 409
        assert posts == [{
            "title": "External title", "body": f"Publish only this\n\n<!-- memorygraphmcp-task: {created.key} -->",
        }]
        assert app.post(linked_path, headers=writer, json={"action": "link", "number": 41}).status_code == 409
        response = app.post(linked_path, headers=writer, json={"action": "link", "number": 42})
        assert response.status_code == 200, response.text
        rows = {item["key"]: item for item in app.get(base, headers=reader).json()["items"]}
        assert rows[created.key]["name"] == "Local task"
        for key in (created.key, linked.key):
            assert (rows[key]["owner"], rows[key]["priority"]) == ("fixture-owner", "P1")
    with TestClient(application_module.create_application(settings)) as restarted:
        response = restarted.get(base, headers=reader)
        assert response.status_code == 200
        assert response.json()["task_issue_links"] == {
            created.key: {"number": 41, "url": "https://github.com/naviger/example/issues/41"},
            linked.key: {"number": 42, "url": "https://github.com/naviger/example/issues/42"},
        }


def test_github_issue_trackers_isolate_projects_with_overlapping_issue_numbers(
    application_module, live_projects, monkeypatch,
):
    from app.config.settings import GitHubIssueTracker
    from app.services.github_issues import GitHubIssueSync

    settings, workspace, tasks = live_projects
    settings = settings.model_copy(update={
        "graph_event_producer_subject": "tracker",
        "graph_event_project_key": "alpha",
        "github_issue_tracker_repository": "naviger/alpha",
        "github_issue_tracker_write_token": SecretStr("legacy-write-token"),
        "github_issue_trackers": {"beta": GitHubIssueTracker(repository="naviger/beta")},
    })
    neighbor = workspace.create(
        "beta", WorkDraft(kind="Task", name="Unlinked task", description="Fixture"), "fixture",
    )
    workspace.graph.save_github_issue_task_link("alpha", "naviger/alpha", tasks["alpha"].key, "fixture", {}, 5)
    issue_data = {"alpha": ("first", "P2", 0), "beta": ("second", "P3", 0)}
    trackers = {}

    def github(request):
        repository = request.url.path.split("/")[3]
        owner, priority, minute = issue_data[repository]
        assert request.method == "GET"
        assert request.url.path == f"/repos/naviger/{repository}/issues/5"
        return httpx.Response(200, json={
            "id": 105 if repository == "alpha" else 205,
            "number": 5,
            "title": "Remote issue",
            "html_url": f"https://github.com/naviger/{repository}/issues/5",
            "updated_at": f"2026-12-16T10:{minute:02}:00Z",
            "assignees": [{"login": owner}],
            "labels": [{"name": f"priority:{priority}"}],
        })

    def client(sync, *, write=False):
        return httpx.AsyncClient(
            base_url=f"https://api.github.com/repos/{sync.repository}/",
            transport=httpx.MockTransport(github),
        )

    async def capture_tracker(sync):
        trackers[sync.project_key] = sync

    async def poll(project):
        async with trackers[project]._client() as github_client:
            await trackers[project].poll(github_client)

    monkeypatch.setattr(GitHubIssueSync, "_client", client)
    monkeypatch.setattr(GitHubIssueSync, "run", capture_tracker)
    writer = {"Authorization": "Bearer " + jwt.encode({
        "sub": "writer", "roles": ["writer"], "mgmcp_projects": {"alpha": "write", "beta": "write"},
        "exp": datetime.now(timezone.utc) + timedelta(minutes=5),
    }, settings.jwt_secret_key, algorithm="HS256")}
    alpha_only = headers_for(settings, "writer", "write")
    base = "/api/review/projects"

    with TestClient(application_module.create_application(settings)) as app:
        assert app.get(f"{base}/beta/tracker", headers=alpha_only).status_code in {403, 404}
        beta_issue = f"{base}/beta/workspace/tasks/{tasks['beta'].key}/github-issue"
        assert app.post(beta_issue, headers=alpha_only, json={"action": "link", "number": 5}).status_code == 403
        foreign_issue = f"{base}/beta/workspace/tasks/{tasks['alpha'].key}/github-issue"
        response = app.post(foreign_issue, headers=writer, json={"action": "link", "number": 5})
        assert response.status_code in {404, 409}, response.text
        response = app.post(beta_issue, headers=writer, json={"action": "link", "number": 5})
        assert response.status_code == 200, response.text
        for project in ("alpha", "beta"):
            response = app.get(f"{base}/{project}/tracker", headers=writer)
            assert response.status_code == 200, response.text
            assert response.json()["configured"] is True
            assert response.json()["github_issue_sync"]["repository"] == f"naviger/{project}"
            data = app.get(f"{base}/{project}/workspace", headers=writer).json()
            assert data["task_issue_links"] == {
                tasks[project].key: {"number": 5, "url": f"https://github.com/naviger/{project}/issues/5"},
            }
            assert data["task_issue_actions"]["can_create"] == (project == "alpha")

        def attribution(project):
            task = workspace.task(project, tasks[project].key)
            return task.owner, task.priority

        app.portal.call(poll, "alpha")
        assert attribution("alpha") == ("first", "P2")
        assert attribution("beta") == ("second", "P3")
        issue_data["alpha"] = ("alpha-changed", "P1", 1)
        app.portal.call(poll, "alpha")
        assert attribution("alpha") == ("alpha-changed", "P1")
        assert attribution("beta") == ("second", "P3")
        issue_data["beta"] = ("beta-changed", "P2", 1)
        app.portal.call(poll, "beta")
        assert attribution("alpha") == ("alpha-changed", "P1")
        assert attribution("beta") == ("beta-changed", "P2")
        unlinked = workspace.task("beta", neighbor.key)
        assert (unlinked.owner, unlinked.priority) == (None, None)


def test_count_capture_records_excludes_other_projects_and_sources(live_projects):
    from app.domain.knowledge_capture import CaptureEvent
    from app.services.knowledge_capture import KnowledgeCaptureService

    _, workspace, _ = live_projects
    capture = KnowledgeCaptureService(workspace.graph, None)
    now = datetime.now(timezone.utc)
    keys = [
        capture.store(CaptureEvent(
            project_key=project, source=source, event_id="fixture", timestamp=now, summary="Fixture evidence",
        )).key
        for project, source in (("alpha", "commit"), ("beta", "commit"), ("alpha", "pull_request"))
    ]
    assert workspace.graph.count_capture_records("alpha", "commit", keys + ["absent-key"]) == 1
    assert workspace.graph.count_capture_records("alpha", "commit", []) == 0


def test_workspace_lists_scoped_task_blockers(application_module, live_projects, monkeypatch):
    from app.domain.architecture import ArchitectureADR, ArchitectureLink, Execution

    settings, workspace, tasks = live_projects
    task = tasks["alpha"]
    blocker = workspace.create("alpha", WorkDraft(kind="Task", name="Build prerequisite", description="Fixture"),
                               "fixture")
    dependent = workspace.create("alpha", WorkDraft(kind="Task", name="Downstream", description="Fixture"),
                                 "fixture")
    for left, right, kind, source in (
        (task, blocker, "blocked_by", "fixture"),
        (blocker, task, "blocks", "second-fixture"),
        (dependent, task, "blocked_by", "fixture"),
        (task, tasks["beta"], "blocked_by", "fixture"),
    ):
        workspace.graph.put_link(ArchitectureLink(source_key=left.key, target_key=right.key,
                                                  relationship_type=kind, source=source))
    workspace.graph.put_entity(ArchitectureADR(key="project-decision", name="Indirect project decision"))
    workspace.graph.put_link(ArchitectureLink(source_key="alpha", target_key="project-decision",
                                              relationship_type="has_project_member", source="fixture"))
    empty = workspace.task_workspace_detail("alpha", task.key, False)
    assert empty.attempts_with_usage == 0 and empty.priced_attempts == 0
    started = datetime.now(timezone.utc)
    execution = Execution(
        key="cost-fixture", name="Execution with usage", project_key="alpha", task_key=task.key,
        agent="codex", mode="IMPLEMENT", state="COMPLETED", requested_by="fixture",
        created_at=started, updated_at=started,
        attempts=[{"phase": 0, "started_at": started, "ended_at": started, "state": "succeeded",
                   "usage": {"input_tokens": 400, "output_tokens": 50, "estimated_cost_usd": 0.012}},
                  {"phase": 0, "started_at": started, "ended_at": started, "state": "failed"}],
    )
    with workspace.graph._transaction() as transaction:
        workspace.put(transaction, execution)

    entities = ProjectWorkspaceRepository.entities

    def lightweight(repository, project, include_details=True):
        assert include_details is False, "Task reads should use lightweight project membership"
        return entities(repository, project, include_details)

    monkeypatch.setattr(ProjectWorkspaceRepository, "entities", lightweight)
    reader = headers_for(settings, "reader", "read")
    with TestClient(application_module.create_application(settings)) as client:
        response = client.get("/api/review/projects/alpha/workspace", headers=reader)
        assert response.status_code == 200, response.text
        assert response.json().get("task_blockers") == {
            task.key: {"keys": [blocker.key], "unavailable": True},
            dependent.key: {"keys": [task.key], "unavailable": False},
        }
        assert tasks["beta"].key not in response.text
        assert client.get("/api/review/projects/beta/workspace", headers=reader).status_code == 403
        path = f"/api/review/projects/alpha/workspace/tasks/{task.key}/details"
        detail = client.get(path, headers=reader)
        assert detail.status_code == 200, detail.text
        view = detail.json()
        assert view["blockers"] == [{"key": blocker.key, "name": blocker.name, "status": "open"}]
        assert view["unavailable_blockers"] is True and view["can_change_state"] is False
        assert view["tokens"] == 450 and view["estimated_cost_usd"] == pytest.approx(0.012)
        assert view["priced_attempts"] == 1 and view["attempts_with_usage"] == 1
        assert view["attempts_without_usage"] == 1
        assert tasks["beta"].key not in detail.text
        assert client.get(path.replace("/alpha/", "/beta/"), headers=reader).status_code == 403
        writer = headers_for(settings, "writer", "write")
        update = path.removesuffix("/details")
        assert client.post(update, headers=writer, json={"status": "in_progress"}).status_code == 200
        changed = client.get(path, headers=writer).json()
        assert changed["can_change_state"] is True
        assert changed["history"][0]["label"] == "State changed to In progress"
        entity = client.get(f"/api/review/entities/{task.key}", headers=reader).json()
        assert entity["task_project_key"] == "alpha"
        executions = client.get(update + "/executions", headers=reader)
        assert executions.status_code == 200
        assert [item["key"] for item in executions.json()] == ["cost-fixture"]
        assert all(link["key"] != "project-decision" for link in entity["links"])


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

        impact = client.get("/api/review/projects/alpha/runtime-impact", headers=reader)
        assert impact.status_code == 200 and impact.json()["components"] == []
        assert client.get("/api/review/projects/beta/runtime-impact", headers=reader).status_code == 403

        evidence = client.get("/api/review/projects/alpha/delivery-evidence", headers=reader)
        assert evidence.status_code == 200
        assert evidence.json() == {"components": [], "unassigned": [], "unassigned_count": 0}
        assert client.get("/api/review/projects/beta/delivery-evidence", headers=reader).status_code == 403

        engineering = "/api/review/projects/{}/engineering"
        result = client.get(engineering.format("alpha"), headers=reader)
        assert result.status_code == 200 and result.json()["repositories"] == []
        assert client.get(engineering.format("beta"), headers=reader).status_code == 403

        assert client.get("/api/review/queue?project_key=alpha", headers=reader).status_code == 200
        assert client.get("/api/review/queue?project_key=beta", headers=reader).status_code == 404

        exposure = "/api/review/projects/{}/package-exposure?package=pkg:pypi/fastapi"
        assert client.get(exposure.format("alpha"), headers=reader).json() == []
        assert client.get(exposure.format("beta"), headers=reader).status_code == 403
        assert not call_mcp(client, reader, "find_deployed_package", {
            "project_keys": ["alpha"], "package": "pkg:pypi/fastapi",
        }).get("isError", False)
        assert call_mcp(client, reader, "find_deployed_package", {
            "project_keys": ["alpha", "beta"], "package": "pkg:pypi/fastapi",
        })["isError"]
        assert call_mcp(client, reader, "get_change_security_guidance", {
            "project_key": "beta", "repository_key": "repo", "commit": "a" * 40, "paths": ["app/auth/scope.py"],
        })["isError"]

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


def test_project_search_uses_authorized_record_keys_without_loading_inventory(application_module, live_projects, monkeypatch):
    from app.domain.models import MemoryDocument
    from app.repositories.arango_architecture import ArangoArchitectureRepository
    from app.services.embeddings import EmbeddingService

    settings, _, _ = live_projects
    repository = build_repository(settings)
    embedding = EmbeddingService.from_settings(settings).embed_query("review evidence")
    for key, project, effective_date in (("visible-evidence", "alpha", "2026-01-01"),
                                         ("future-evidence", "alpha", "2027-01-01"),
                                         ("foreign-evidence", "beta", "2026-01-01")):
        repository.write_document(MemoryDocument(
            key=key, title="Review evidence", content="Project evidence",
            metadata={"project_key": project}, effective_date=effective_date,
            embedding=embedding.vector, embedding_provider=embedding.provider, embedding_model=embedding.model,
            embedding_dimension=embedding.dimension, embedding_version=embedding.version,
        ))

    project_scope = ArangoArchitectureRepository.project_scope
    requested_details = []

    def spy(graph, key, *, include_details=True, **kwargs):
        requested_details.append(include_details)
        return project_scope(graph, key, include_details=include_details, **kwargs)

    monkeypatch.setattr(ArangoArchitectureRepository, "project_scope", spy)
    with TestClient(application_module.create_application(settings)) as client:
        reader = headers_for(settings, "reader", "read")
        path = "/api/review/search"
        for mode in ("semantic", "hybrid"):
            query = {"project_key": "alpha", "query": "review evidence", "mode": mode, "as_of": "2026-05-01"}
            response = client.post(path, json=query, headers=reader)
            assert response.status_code == 200, response.text
            assert [row["key"] for row in response.json()["matches"]] == ["visible-evidence"]
            assert not response.json()["fallback_used"]
            assert client.post(path, json={**query, "project_key": "beta"}, headers=reader).status_code == 404
    assert requested_details and not any(requested_details)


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
    for key, project, number in (("link-a", "alpha", 107), ("link-b", "beta", 108),
                                 ("unconfirmed-a", "alpha", None)):
        journal.insert({
            "_key": key, "project_key": project, "event_type": "github_issue_link",
            "task_key": tasks[project].key, "recorded_by": "writer", "repository": "owner/repo",
            "recorded_at": "2026-01-01T10:00:00Z", "issue_number": number, "body": "private-text",
        })
    for key, project, held in (("hold-a", "alpha", True), ("release-a", "alpha", False),
                               ("hold-b", "beta", True)):
        journal.insert({
            "_key": key, "project_key": project, "event_type": "project.retention.hold_changed",
            "actor_id": "operator", "batch_id": str(uuid4()), "recorded_at": "2026-01-01T11:00:00Z",
            "held": held, "target": {"kind": "observation", "key": "obs", "fingerprint": "private-text"},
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
        assert [row["id"] for row in events] == ["guidance-a", "task-a", "ci-a", "link-a", "hold-a", "release-a"]
        assert events[0]["actor_id"] == "admin"
        assert events[2]["at"] == "2026-01-01T07:00:00.000Z"
        assert events[2]["outcome"] == "passed"
        assert {key: events[3][key] for key in ("actor_id", "task_key", "repository", "issue_number")} == {
            "actor_id": "writer", "task_key": tasks["alpha"].key, "repository": "owner/repo", "issue_number": 107,
        }
        assert [row["action"] for row in events[4:]] == ["set", "release"]
        assert all(row["target"] == {"kind": "observation", "key": "obs"} for row in events[4:])
        assert manifest["project_key"] == "alpha"
        assert manifest["window"]["end_exclusive"] is True
        assert manifest["events"] == {
            "file": "events.jsonl", "records": 6, "sha256": sha256(raw).hexdigest(),
        }
        other_route = route.replace("/alpha/", "/beta/")
        other = client.get(other_route, params=window, headers=admin)
        assert other.status_code == 200
        with ZipFile(BytesIO(other.content)) as archive:
            other_ids = [json.loads(row)["id"] for row in archive.read("events.jsonl").splitlines()]
        assert other_ids == ["task-b", "link-b", "hold-b"]
        monkeypatch.setattr("app.repositories.arango_architecture.AUDIT_EXPORT_LIMIT", 2)
        overflow = client.get(route, params=window, headers=admin)
        assert overflow.status_code == 409
        assert "shorter window" in overflow.json()["detail"]
    assert journal.count() == before + 3
    receipts = list(journal.find({"event_type": "project.audit.exported"}))
    assert sorted((r["project_key"], r["outcome"], r["records"]) for r in receipts) == [
        ("alpha", "failed", None), ("alpha", "generated", 6), ("beta", "generated", 3),
    ]
    assert all(r["actor_id"] == "admin" for r in receipts)
    assert all((r["start"], r["end"]) == ("2026-01-01", "2026-01-02") for r in receipts)
    today = datetime.now(timezone.utc).date()
    events = graph.project_audit_events("alpha", today, today + timedelta(days=1))
    assert {e["outcome"] for e in events if e["type"] == "project.audit.exported"} == {
        "failed", "generated",
    }



def test_retention_report_counts_protection_without_writes(application_module, live_projects):
    settings, workspace, tasks = live_projects
    graph = workspace.graph
    db = graph._database()
    journal = db.collection(graph._events)
    nodes = db.collection(graph._entities)
    edges = db.collection(graph._edges)
    now = datetime.now(timezone.utc)
    old = (now - timedelta(days=181)).isoformat()
    for key, stamp, project, held in (
        ("obs-aged", old, "alpha", False),
        ("obs-held", old, "alpha", True),
        ("obs-linked", old, "alpha", False),
        ("obs-both", old, "alpha", True),
        ("obs-invalid", "invalid timestamp", "alpha", False),
        ("obs-unknown", None, "alpha", False),
        ("obs-recent", now.isoformat(), "alpha", False),
        ("obs-beta", old, "beta", False),
        ("obs-boundary", (now - timedelta(days=180) + timedelta(seconds=30)).isoformat(),
         "alpha", False),
    ):
        nodes.insert({"_key": key, "entity_type": "Observation", "timestamp": stamp,
                      "metadata": {"retention_hold": held}})
        edges.insert({"_from": f"{graph._entities}/{project}",
                      "_to": f"{graph._entities}/{key}"})
    edges.insert({"_from": f"{graph._entities}/{tasks['alpha'].key}",
                  "_to": f"{graph._entities}/obs-linked"})
    edges.insert({"_from": f"{graph._entities}/obs-both",
                  "_to": f"{graph._entities}/{tasks['beta'].key}", "relationship_type": "references"})
    edges.insert({"_from": f"{graph._entities}/obs-beta",
                  "_to": f"{graph._entities}/beta", "relationship_type": "belongs_to_project"})
    edges.insert({"_from": f"{graph._entities}/alpha",
                  "_to": f"{graph._entities}/obs-beta", "relationship_type": "related_to"})
    for key, project, stamp in (
        ("usage-aged", "alpha", old),
        ("usage-recent", "alpha", (now - timedelta(days=89)).isoformat()),
        ("usage-unscoped", None, old),
        ("usage-beta", "beta", old),
        ("usage-held", "alpha", old),
        ("usage-unknown", "alpha", None),
        ("checkpoint", "alpha", old),
    ):
        journal.insert({"_key": key, "project_key": project, "timestamp": stamp,
                        "retention_hold": key == "usage-held",
                        "event_type": "capture.checkpoint" if key == "checkpoint" else "retrieval.usage"})
    before = (journal.count(), nodes.count(), edges.count())
    route = "/api/review/projects/alpha/retention-report"
    with TestClient(application_module.create_application(settings)) as client:
        assert client.get(route, headers=headers_for(settings, "writer", "write")).status_code == 403
        admin = headers_for(settings, "admin", "read")
        beta_route = route.replace("/alpha/", "/beta/")
        assert client.get(beta_route, headers=headers_for(settings, "writer", "write")).status_code == 403
        beta = client.get(beta_route, headers=admin, params={"status": "aged"})
        assert beta.status_code == 200, beta.text
        assert {row["key"] for row in beta.json()["records"]} == {"usage-beta"}
        beta_protected = client.get(beta_route, headers=admin, params={"status": "protected"})
        assert [row["key"] for row in beta_protected.json()["records"]] == ["obs-beta"]
        response = client.get(route, headers=admin)
        assert response.status_code == 200, response.text
        report = response.json()
        assert response.headers["cache-control"] == "no-store"
        assert report["records"] == []
        assert report["mode"] == "report_only"
        assert report["observations"] == {
            "aged": 1, "protected": 3, "unknown_age": 2, "within_window": 2,
        }
        assert report["retrieval_usage"] == {
            "aged": 1, "protected": 1, "unknown_age": 1, "within_window": 1,
        }
        def preview(status, **params):
            response = client.get(route, headers=admin, params={"status": status, **params})
            assert response.status_code == 200, response.text
            return {row["key"]: row for row in response.json()["records"]}

        assert set(preview("aged")) == {"obs-aged", "usage-aged"}
        unknown = preview("unknown_age")
        assert set(unknown) == {"obs-invalid", "obs-unknown", "usage-unknown"}
        assert all(row["timestamp"] is None for row in unknown.values())
        protected = preview("protected")
        assert {key: row["reasons"] for key, row in protected.items()} == {
            "obs-both": ["explicit_hold", "linked_record"],
            "obs-held": ["explicit_hold"],
            "obs-linked": ["linked_record"],
            "usage-held": ["explicit_hold"],
        }
        assert tasks["beta"].key not in json.dumps(protected)
        first = preview("protected", limit=2)
        second = preview("protected", limit=2, offset=2)
        assert len(first) == len(second) == 2 and set(first).isdisjoint(second)
        assert set(first) | set(second) == set(protected)
    assert (journal.count(), nodes.count(), edges.count()) == before


def test_retention_deletion_rollback_audit_and_restore(application_module, live_projects, monkeypatch):
    from app.domain.exceptions import ArchitectureGraphError
    from app.domain.retention import RETENTION_DELETED_EVENT, RetentionBatch

    settings, workspace, tasks = live_projects
    graph = workspace.graph
    db = graph._database()
    nodes = db.collection(graph._entities)
    edges = db.collection(graph._edges)
    journal = db.collection(graph._events)
    now = datetime.now(timezone.utc)
    expired = (now - timedelta(days=181)).isoformat()
    for key, project, stamp, hold in (
        ("remove-observation", "alpha", expired, False),
        ("held-observation", "alpha", expired, True),
        ("linked-observation", "alpha", expired, False),
        ("unknown-observation", "alpha", None, False),
        ("beta-observation", "beta", expired, False),
    ):
        nodes.insert({"_key": key, "entity_type": "Observation", "timestamp": stamp,
                      "metadata": {"retention_hold": hold}})
        edges.insert({"_key": f"{key}-membership", "_from": f"{graph._entities}/{key}",
                      "_to": f"{graph._entities}/{project}", "relationship_type": "belongs_to_project"})
    edges.insert({"_from": f"{graph._entities}/linked-observation",
                  "_to": f"{graph._entities}/{tasks['alpha'].key}", "relationship_type": "about"})
    for key, project, stamp, hold in (
        ("remove-receipt", "alpha", (now - timedelta(days=91)).isoformat(), False),
        ("held-receipt", "alpha", expired, True),
        ("beta-receipt", "beta", expired, False),
        ("unscoped-receipt", None, expired, False),
        ("recent-receipt", "alpha", (now - timedelta(days=89)).isoformat(), False),
    ):
        journal.insert({"_key": key, "project_key": project, "event_type": "retrieval.usage",
                        "timestamp": stamp, "retention_hold": hold})

    def get_restore_records():
        originals = [(nodes, nodes.get("remove-observation")),
                     (edges, edges.get("remove-observation-membership")),
                     (journal, journal.get("remove-receipt"))]
        return [(collection, {k: v for k, v in row.items() if k not in {"_rev", "_id"}})
                for collection, row in originals]

    originals = get_restore_records()
    batch_id = uuid4()

    def fail_event(*args):
        raise RuntimeError("audit unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(graph, "_write_retention_event", fail_event)
        with pytest.raises(RuntimeError, match="audit unavailable"):
            graph.apply_retention_batch("alpha", batch_id, "fixture", 100)
    assert all(collection.has(row["_key"]) for collection, row in originals)
    batch = graph.apply_retention_batch("alpha", batch_id, "fixture", 100)
    assert {(item.kind, item.key) for item in batch.targets} == {
        ("observation", "remove-observation"), ("retrieval_usage", "remove-receipt"),
    }
    assert graph.apply_retention_batch("alpha", batch_id, "fixture", 100) == batch
    assert graph.read_retention_batch("alpha", batch_id) == batch
    assert not any(collection.has(row["_key"]) for collection, row in originals)
    assert all(nodes.has(key) for key in ("held-observation", "linked-observation", "unknown-observation",
                                          "beta-observation"))
    assert all(journal.has(key) for key in ("held-receipt", "beta-receipt", "unscoped-receipt",
                                            "recent-receipt"))
    assert graph.project_retention_report("alpha")["mode"] == "report_only"

    window = {"start": now.date().isoformat(), "end": (now.date() + timedelta(days=1)).isoformat()}
    with TestClient(application_module.create_application(settings)) as client:
        for project in ("alpha", "beta"):
            response = client.get(f"/api/review/projects/{project}/audit-export", params=window,
                                  headers=headers_for(settings, "admin", "read"))
            assert response.status_code == 200, response.text
            with ZipFile(BytesIO(response.content)) as archive:
                events = [json.loads(line) for line in archive.read("events.jsonl").splitlines()]
            deletions = [event for event in events if event["type"] == RETENTION_DELETED_EVENT]
            if project == "alpha":
                assert len(deletions) == 1
                assert deletions[0]["batch_id"] == str(batch_id)
                assert {target["key"] for target in deletions[0]["targets"]} == {
                    "remove-observation", "remove-receipt",
                }
                assert all(set(target) == {"kind", "key"} for target in deletions[0]["targets"])
            else:
                assert deletions == []

    # Restore pre-deletion records with fresh revisions and replay an independently saved receipt.
    receipt = RetentionBatch.model_validate_json(batch.model_dump_json())
    event_key = graph._retention_batch_key("alpha", batch_id)
    journal.delete(event_key)
    for collection, row in originals:
        collection.insert(row)
    nodes.update({"_key": "remove-observation", "metadata": {"retention_hold": True}})
    with pytest.raises(ArchitectureGraphError, match="changed or is protected"):
        graph.replay_retention_batch(receipt)
    assert all(collection.has(row["_key"]) for collection, row in originals)
    assert not journal.has(event_key)

    nodes.replace(originals[0][1])
    assert graph.replay_retention_batch(receipt) == 2
    assert graph.replay_retention_batch(receipt) == 0
    assert not any(collection.has(row["_key"]) for collection, row in originals)
    assert journal.has(event_key)


def test_external_retention_journal_recovers_holds_and_deletions(live_projects, tmp_path, monkeypatch):
    from app.domain.retention import RetentionHoldChange
    from scripts.retention_journal import open_retention_journal

    _, workspace, _ = live_projects
    graph = workspace.graph
    db = graph._database()
    nodes, edges, events = (db.collection(name) for name in (graph._entities, graph._edges, graph._events))
    stamp = (datetime.now(timezone.utc) - timedelta(days=181)).isoformat()
    observations = [{"_key": key, "entity_type": "Observation", "timestamp": stamp,
                     "metadata": {"unrelated": True}} for key in ("hold-later", "delete-later")]
    memberships = [{"_key": row["_key"], "_from": f"{graph._entities}/{row['_key']}",
                    "_to": f"{graph._entities}/alpha", "relationship_type": "belongs_to_project"}
                   for row in observations]
    usage = {"_key": "hold-receipt-later", "project_key": "alpha", "timestamp": stamp,
             "event_type": "retrieval.usage"}
    for item, edge in zip(observations, memberships):
        nodes.insert(item)
        edges.insert(edge)
    events.insert(usage)

    path = tmp_path / "retention.sqlite"
    with open_retention_journal(path, existing=False) as journal:
        with monkeypatch.context() as patch:
            def fail_write(*args):
                raise RuntimeError("simulate failure after external prepare")

            patch.setattr(graph, "_write_retention_hold", fail_write)
            with pytest.raises(RuntimeError, match="after external prepare"):
                graph.change_retention_hold(
                    "alpha", uuid4(), "tester", "observation", "hold-later", True, prepare=journal.prepare,
                )
        assert not nodes.get("hold-later")["metadata"].get("retention_hold")
        assert isinstance(journal.pending(), RetentionHoldChange)
        with pytest.raises(ValueError, match="unresolved"):
            list(journal.recover("alpha"))

    with open_retention_journal(path, existing=False) as journal:
        pending = journal.pending()
        assert graph.replay_retention_hold(pending)
        journal.commit(pending)
        receipt_hold = graph.change_retention_hold(
            "alpha", uuid4(), "tester", "retrieval_usage", usage["_key"], True, prepare=journal.prepare,
        )
        journal.commit(receipt_hold)
        batch_id = uuid4()
        batch = graph.apply_retention_batch("alpha", batch_id, "tester", 100, prepare=journal.prepare)
        journal.commit(batch)
    assert [target.key for target in batch.targets] == ["delete-later"]
    assert nodes.get("hold-later")["metadata"] == {"retention_hold": True, "unrelated": True}
    assert events.get(usage["_key"])["retention_hold"] is True

    for operation in (pending, receipt_hold, batch):
        events.delete(graph._retention_batch_key("alpha", operation.batch_id))
    nodes.replace(observations[0])
    nodes.insert(observations[1])
    edges.insert(memberships[1])
    events.replace(usage)
    with open_retention_journal(path, existing=True) as journal:
        def recover():
            result = []
            for operation in journal.recover("alpha"):
                if isinstance(operation, RetentionHoldChange):
                    result.append(graph.replay_retention_hold(operation))
                else:
                    result.append(graph.replay_retention_batch(operation))
            return result

        assert recover() == [True, True, 1]
        assert recover() == [False, False, 0]
        assert list(journal.recover("beta")) == []
    assert {row["key"] for row in graph.project_retention_report("alpha", status="protected")["records"]} == {
        "hold-later", usage["_key"],
    }
    assert not nodes.has("delete-later") and not edges.has("delete-later")


def test_reviewed_named_result_is_retained_when_a_run_gains_an_artifact(application_module, live_projects):
    from app.domain.architecture import ArchitectureLink, Repository
    from app.domain.exceptions import ArchitectureGraphError
    from app.domain.test_runs import NamedTestResult, TestRun

    settings, workspace, _ = live_projects
    graph = workspace.graph
    graph.put_entity(Repository(key="named-ci-repo", name="Source", role="source"))
    graph.put_link(ArchitectureLink(source_key="alpha", target_key="named-ci-repo",
                                    relationship_type="defines", source="fixture"))
    commit = "a" * 40
    base = "https://github.com/example/repo/actions/runs/42"
    old = TestRun(project_key="alpha", repository_key="named-ci-repo", commit=commit, run_id="42:1",
                  finished_at=datetime.now(timezone.utc), status="passed", passed=0, failed=0, skipped=0,
                  failures=[], counts_reported=False, revision_basis="workflow_head",
                  evidence_url=f"{base}/attempts/1")
    graph.put_test_run(old)
    named = NamedTestResult(name="test_policy.test_hold", status="passed",
                            source_path="tests/test_policy.py", evidence_url=f"{base}/job/12")
    with pytest.raises(ArchitectureGraphError, match="exact passing project run"):
        graph.record_reviewed_named_test("alpha", "named-ci-repo", "b" * 40, "42:1", named)
    assert graph.record_reviewed_named_test("alpha", "named-ci-repo", commit, "42:1", named) == named
    assert graph.record_reviewed_named_test("alpha", "named-ci-repo", commit, "42:1", named) == named

    path = "/api/review/projects/alpha/testing"
    reader = headers_for(settings, "reader", "read")
    with TestClient(application_module.create_application(settings)) as client:
        response = client.get(path, headers=reader)
        assert response.status_code == 200, response.text
        assert response.json()["health"] == "unknown"
        assert response.json()["latest_run"]["status"] == "passed"
        assert response.json()["last_passing_run"] is None
        assert client.get(path, params={"run_id": old.run_id}, headers=reader).json()["health"] == "unknown"

    artifact = old.model_copy(update={"counts_reported": True, "revision_basis": "artifact", "passed": 2})
    assert graph.put_test_run(artifact).named_tests == [named]
    assert graph.put_test_run(artifact).named_tests == [named]
    assert graph.change_test_runs("alpha", "named-ci-repo", [commit])[commit].named_tests == [named]
    assert graph.latest_passing_test_run("alpha").run_id == artifact.run_id


def test_delivery_evidence_appears_in_the_project_graph(live_projects):
    from app.domain.architecture import ArchitectureLink, Repository
    from app.domain.exceptions import ArchitectureGraphError
    from app.domain.test_runs import TestRun
    from scripts.refresh_memorygraph_inventory import refresh
    from scripts.migrate_graph_edges import migrate

    settings, workspace, tasks = live_projects
    graph = workspace.graph
    graph.put_entity(Repository(key="audit-source", name="Audit source", role="source"))
    graph.put_link(ArchitectureLink(
        source_key="alpha", target_key="audit-source", relationship_type="defines",
        source="fixture",
    ))
    sha = "a" * 40
    run = TestRun(
        project_key="alpha", repository_key="audit-source", commit=sha, run_id="42:1",
        status="passed", finished_at=datetime.now(timezone.utc),
        passed=3, failed=0, skipped=0, failures=[],
    )
    workspace.task_update("alpha", tasks["alpha"].key, TaskUpdate(
        status="done", outcome="Verified in the fixture stack",
        commits=[{"repository_key": "audit-source", "sha": sha,
                  "delivery": "deployed", "delivery_url": "https://example.test/evidence"}],
    ), "fixture")
    assert graph.put_test_run(run) == run
    assert graph.put_test_run(run) == run
    for _ in range(2):
        result = refresh("alpha", "audit-source", settings, {
            "paths": {"/api/review/projects/{project}/audit-export": {"get": {}}},
        }, verified_revision=sha)
        assert result["test_runs"] == result["deployments"] == 1
    scoped = workspace.entities("alpha")
    test_run, = [node for node in scoped if node.entity_type == "TestRun"]
    deployment, = [node for node in scoped if node.entity_type == "Deployment"]
    assert graph.read_entity(test_run.key).revision == graph.read_entity(deployment.key).revision
    assert graph.read_entity(test_run.key).revision.commit == sha
    assert "RuntimeComponent" in {node.entity_type for node in scoped}
    assert "ApiEndpoint" in {node.entity_type for node in workspace.entities("alpha")}
    assert all(node.entity_type not in {"TestRun", "Deployment"}
               for node in workspace.entities("beta"))
    edges = graph._database().collection(graph._edges)
    links = list(edges.find({"source_key": deployment.key}))
    assert any(edge["relationship_type"] == "validated_by" and edge["target_key"] == test_run.key
               for edge in links)
    assert sum(edge["relationship_type"] == "deploys" for edge in links) == 2
    evidence = graph.project_delivery_evidence("alpha")
    deployed = {component.name: component.evidence for component in evidence.components if component.evidence}
    assert set(deployed) == {"MemoryGraphMCP API", "Review UI"}
    assert all(item.deployment.key == deployment.key and item.ci_status == "verified"
               and item.ci_run.key == test_run.key for item in deployed.values())
    assert evidence.unassigned_count == 0
    assert graph.project_delivery_evidence("alpha", sha) == evidence
    assert all(item.evidence is None for item in graph.project_delivery_evidence("alpha", "b" * 40).components)
    assert graph.project_delivery_evidence("beta").components == []
    assert graph.project_delivery_evidence("missing") is None
    other_run = run.model_copy(update={"run_id": "43:1", "commit": "b" * 40})
    graph.put_test_run(other_run)
    other_key = next(node.key for node in workspace.entities("alpha")
                     if node.entity_type == "TestRun" and node.key != test_run.key)
    with pytest.raises(ArchitectureGraphError, match="exact project and revision"):
        graph.put_link(ArchitectureLink(source_key=deployment.key, target_key=other_key,
                                        relationship_type="validated_by", source="fixture"))
    assert migrate(graph, apply=True)["belongs_to_project"] == 1
    assert migrate(graph, apply=True) == {}
    assert graph.project_source_repositories("alpha")[0].key == "audit-source"
    assert workspace.task_completion_evidence(graph.read_entity(tasks["alpha"].key)) is not None
    refresh("alpha", "audit-source", settings)
    assert any(node.entity_type == "ApiEndpoint" for node in workspace.entities("alpha"))
    refresh("alpha", "audit-source", settings, {"paths": {}})
    owned = list(edges.find({"source": "memorygraphmcp-inventory:alpha"}))
    assert not any(graph.read_entity(edge["target_key"]).entity_type == "ApiEndpoint" for edge in owned)
    assert list(edges.find({"source": "fixture", "source_key": "audit-source",
                            "target_key": "alpha", "relationship_type": "belongs_to_project"}))


def test_deployment_receipt_links_only_exact_project_ci(live_projects):
    from app.domain.architecture import ArchitectureLink, Repository, RuntimeComponent
    from app.domain.delivery_evidence import DeploymentReceiptInput
    from app.domain.exceptions import ArchitectureGraphError
    from app.domain.test_runs import TestRun

    _, workspace, _ = live_projects
    graph = workspace.graph
    graph.put_entity(Repository(key="receipt-repo", name="Receipt source", role="source"))
    graph.put_entity(RuntimeComponent(key="receipt-api", name="Receipt API"))
    graph.put_entity(RuntimeComponent(key="foreign-api", name="Foreign API"))
    for key, project in (("receipt-repo", "alpha"), ("receipt-api", "alpha"), ("foreign-api", "beta")):
        graph.put_link(ArchitectureLink(source_key=key, target_key=project,
                                        relationship_type="belongs_to_project", source="fixture"))
    sha = "d" * 40
    receipt = DeploymentReceiptInput(
        project_key="alpha", revision={"repository_key": "receipt-repo", "commit": sha},
        environment="Isolated local main", verified_at=datetime.now(timezone.utc),
        components=[{"component_key": "receipt-api", "container_id": "a" * 64,
                     "image_id": "sha256:" + "b" * 64, "health_url": "http://127.0.0.1:18001/health"}],
    )
    deployed = workspace.record_deployment_receipt(receipt)
    assert workspace.record_deployment_receipt(receipt) == deployed
    assert graph.project_delivery_evidence("alpha").components[0].receipts[0].ci_status == "missing"
    payload = receipt.model_dump(mode="json")
    payload["components"][0]["inventory"] = {
        "image_id": receipt.components[0].image_id, "sbom_sha256": "sha256:" + "e" * 64,
        "unidentified_components": 0, "packages": ["pkg:pypi/fastapi@1.0"],
    }
    enriched = workspace.record_deployment_receipt(DeploymentReceiptInput.model_validate(payload))
    assert enriched.key == deployed.key and enriched.verified_at == deployed.verified_at
    assert workspace.record_deployment_receipt(receipt) == enriched
    assert graph.project_delivery_evidence("alpha").components[0].evidence.deployment.component_receipts[0].inventory is None
    inventory = graph.project_delivery_evidence("alpha", include_inventory=True)
    assert inventory.components[0].evidence.deployment.component_receipts[0].inventory.packages == ["pkg:pypi/fastapi@1.0"]
    payload["components"][0]["inventory"]["sbom_sha256"] = "sha256:" + "f" * 64
    with pytest.raises(ArchitectureGraphError, match="different SBOM"):
        workspace.record_deployment_receipt(DeploymentReceiptInput.model_validate(payload))
    with pytest.raises(ArchitectureGraphError, match="exclusively"):
        workspace.record_deployment_receipt(receipt.model_copy(update={
            "components": [receipt.components[0].model_copy(update={"component_key": "foreign-api"})],
        }))
    run = TestRun(project_key="alpha", repository_key="receipt-repo", commit=sha, run_id="70:1",
                  status="passed", finished_at=datetime.now(timezone.utc), passed=1, failed=0,
                  skipped=0, failures=[], revision_basis="pr_head")
    graph.put_test_run(run)
    assert graph.project_delivery_evidence("alpha").components[0].receipts[0].ci_status == "missing"
    graph.put_test_run(run.model_copy(update={"run_id": "71:1", "revision_basis": "workflow_head"}))
    evidence = graph.project_delivery_evidence("alpha").components[0].receipts[0]
    assert evidence.ci_status == "verified" and evidence.ci_run.run_id == "71:1"
    assert evidence.deployment.environment == "Isolated local main"
    assert not graph.project_delivery_evidence("beta").components[0].receipts


def test_change_impact_joins_project_code_callers_runtime_and_linked_coverage(live_projects):
    from app.domain.architecture import (
        ApiEndpoint, ArchitectureADR, ArchitectureLink, Function, Repository, RuntimeComponent, TestSuite,
    )

    _, workspace, _ = live_projects
    graph = workspace.graph
    graph.put_entity(Repository(key="impact-repo", name="Impact source", role="source"))
    for node in (
        Function(key="impact-handler", name="Handler", qualified_name="app.api.handler", source_path="app/api.py",
                 repository_key="impact-repo", index_state="current"),
        Function(key="impact-caller", name="Caller", qualified_name="app.client.caller", source_path="app/client.py",
                 repository_key="impact-repo", index_state="current"),
        ApiEndpoint(key="impact-endpoint", name="GET /items", method="GET", path="/items"),
        RuntimeComponent(key="impact-runtime", name="Runtime"),
        ArchitectureADR(key="impact-adr", name="Decision"),
        TestSuite(key="impact-suite", name="Coverage"),
        TestSuite(key="foreign-suite", name="Foreign coverage"),
    ):
        if isinstance(node, Function):
            graph._database().collection(graph._entities).insert(graph._entity_payload(node))
        else:
            graph.put_entity(node)
    for left, right, kind in (
        ("impact-repo", "alpha", "belongs_to_project"),
        ("impact-endpoint", "alpha", "belongs_to_project"),
        ("impact-runtime", "alpha", "belongs_to_project"),
        ("impact-adr", "alpha", "belongs_to_project"),
        ("impact-suite", "alpha", "belongs_to_project"),
        ("foreign-suite", "beta", "belongs_to_project"),
        ("impact-caller", "impact-handler", "uses"),
        ("impact-handler", "impact-endpoint", "implements"),
        ("impact-runtime", "impact-endpoint", "defines"),
        ("impact-handler", "impact-adr", "implements"),
        ("impact-adr", "impact-suite", "validated_by"),
        ("impact-adr", "foreign-suite", "validated_by"),
    ):
        graph.put_link(ArchitectureLink(source_key=left, target_key=right, relationship_type=kind, source="fixture"))
    result = graph.change_impact("alpha", "impact-repo", ["app/api.py"])
    assert result.matched_paths == ["app/api.py"]
    assert [node.key for node in result.callers] == ["impact-caller"]
    assert [node.key for node in result.components] == ["impact-runtime"]
    assert [node.key for node in result.rules] == ["impact-adr"]
    assert [node.key for node in result.coverage] == ["impact-suite"]
    assert not graph.change_impact("beta", "impact-repo", ["app/api.py"]).coverage


def test_runtime_impact_keeps_topology_separate_from_scoped_outage_evidence(live_projects):
    from app.domain.architecture import ArchitectureLink, Observation, RuntimeComponent, RuntimeOutageEvidence
    from app.domain.exceptions import ArchitectureGraphError

    _, workspace, _ = live_projects
    graph = workspace.graph
    for key, project in (("db", "alpha"), ("api", "alpha"), ("ui", "alpha"), ("foreign", "beta")):
        graph.put_entity(RuntimeComponent(key=key, name=key.upper()))
        graph.put_link(ArchitectureLink(source_key=key, target_key=project,
                                        relationship_type="belongs_to_project", source="fixture"))
    for left, right in (("api", "db"), ("ui", "api"), ("db", "ui"), ("foreign", "db")):
        graph.put_link(ArchitectureLink(source_key=left, target_key=right,
                                        relationship_type="depends_on", source="fixture"))
    observed = Observation(
        key="database-drill", name="Database drill", source="test run", summary="API reported database unavailable.",
        confidence=1, timestamp=datetime.now(timezone.utc), related_entity_keys=["alpha"],
        subject_entity_keys=["db"], evidence=["Isolated recovery verification"],
        runtime_outage=RuntimeOutageEvidence(project_key="alpha", classification="drill", environment="isolated"),
    )
    with pytest.raises(ArchitectureGraphError, match="exclusively"):
        graph.add_observation(observed.model_copy(update={"subject_entity_keys": ["foreign"]}))
    with pytest.raises(ArchitectureGraphError, match="source citation"):
        graph.add_observation(observed.model_copy(update={"evidence": []}))
    graph.add_observation(observed)
    graph.add_observation(observed.model_copy(update={"key": "unstructured-note", "runtime_outage": None}))
    view = graph.project_runtime_impact("alpha", "db")
    assert [[edge.source_key for edge in path] for path in view.dependent_paths] == [["api"], ["ui", "api"]]
    assert [edge.target_key for edge in view.dependencies] == ["ui"]
    assert [(item.key, item.runtime_outage.classification) for item in view.outages] == [("database-drill", "drill")]
    assert graph.project_runtime_impact("alpha", "foreign") is None
    assert graph.project_runtime_impact("beta", "foreign").dependencies == []
    assert graph.project_runtime_impact("beta", "foreign").outages == []

def test_saved_evidence_subjects_and_relationships_are_project_scoped(application_module, live_projects):
    from app.domain.architecture import ArchitectureLink, CodeRevision, Observation, Repository, RuntimeComponent

    settings, workspace, _ = live_projects
    graph = workspace.graph
    for key, project in (("local", "alpha"), ("foreign", "beta")):
        graph.put_entity(RuntimeComponent(key=key, name=key))
        graph.put_link(ArchitectureLink(source_key=key, target_key=project,
                                        relationship_type="belongs_to_project", source="fixture"))
    graph.put_entity(Repository(key="source", name="Source", role="source"))
    graph.put_link(ArchitectureLink(source_key="alpha", target_key="source", relationship_type="defines", source="fixture"))
    sha = "a" * 40
    note = Observation(
        key="finding", name="Finding", source="fixture", summary="Verified subject.",
        confidence=1, timestamp=datetime.now(timezone.utc), related_entity_keys=["alpha"],
        subject_entity_keys=["local", "foreign"], evidence=["https://example.test/evidence"],
        source_revision=CodeRevision(repository_key="source", commit=sha),
    )
    graph.add_observation(note)
    graph.put_link(ArchitectureLink(source_key="local", target_key="foreign",
                                    relationship_type="depends_on", source="fixture"))
    with TestClient(application_module.create_application(settings)) as client:
        headers = headers_for(settings, "reader", "read")
        base = "/api/review/projects/alpha"
        subjects = client.get(f"{base}/observation-subjects", params={"revision": sha}, headers=headers)
        assert subjects.status_code == 200
        observation, = subjects.json()["observations"]
        assert [subject["key"] for subject in observation["subjects"]] == ["local"]
        assert observation["source_revision"]["commit"] == sha
        assert observation["evidence"] == ["https://example.test/evidence"]
        other = client.get(f"{base}/observation-subjects", params={"revision": "b" * 40}, headers=headers)
        assert other.json()["observations"] == []
        params = {"source": "finding", "target": "local", "kind": "about"}
        relationship = client.get(f"{base}/relationship", params=params, headers=headers)
        assert relationship.status_code == 200
        path, = relationship.json()["paths"]
        edge, = path["relationships"]
        assert (edge["source_key"], edge["relationship_type"], edge["target_key"]) == ("finding", "about", "local")
        assert client.get(f"{base}/relationship", params={**params, "target": "foreign"}, headers=headers).status_code == 404
        assert client.get(f"{base}/relationship", params={**params, "provenance": "unknown"}, headers=headers).status_code == 404
        assert client.get("/api/review/projects/beta/observation-subjects", headers=headers).status_code == 403


def test_rule_evidence_keeps_coverage_and_exact_run_separate(application_module, live_projects):
    from app.domain.architecture import (
        ArchitectureADR, ArchitectureIndex, ArchitectureLink, CodeRevision, Constraint, Repository, SourceFile, TestSuite,
    )
    from app.domain.test_runs import TestRun

    settings, workspace, _ = live_projects
    graph = workspace.graph
    sha, other = "a" * 40, "b" * 40
    for project in ("alpha", "beta"):
        repo = f"{project}-source"
        revision = CodeRevision(repository_key=repo, commit=sha)
        graph.replace_index(ArchitectureIndex(
            repository=repo, repository_key=repo, namespace=repo, revision=revision, entities=[
                Repository(key=repo, name=repo, role="source", source_revision=revision),
                SourceFile(key=f"{project}-implementation", name="implementation", source_path="app/code.py",
                           repository_key=repo, source_revision=revision),
                TestSuite(key=f"{project}-suite", name="boundary suite", source_path="tests/test_boundary.py",
                          repository_key=repo, source_revision=revision),
                TestSuite(key=f"{project}-unreported", name="unreported suite", source_path="tests/test_unknown.py",
                          repository_key=repo, source_revision=revision),
            ], links=[],
        ))
        graph.put_link(ArchitectureLink(source_key=project, target_key=repo, relationship_type="defines", source="fixture"))

    graph.put_entity(ArchitectureADR(key="adr", name="Decision"))
    graph.put_entity(Constraint(key="constraint", name="Constraint"))
    for rule in ("adr", "constraint"):
        graph.put_link(ArchitectureLink(source_key="alpha", target_key=rule, relationship_type="defines", source="fixture"))
        for suite in ("alpha-suite", "alpha-unreported"):
            graph.put_link(ArchitectureLink(source_key=rule, target_key=suite,
                                            relationship_type="validated_by", source="fixture"))
    graph.put_link(ArchitectureLink(source_key="constraint", target_key="beta-suite",
                                    relationship_type="validated_by", source="foreign fixture"))
    now = datetime.now(timezone.utc)
    run = TestRun(
        project_key="alpha", repository_key="alpha-source", commit=sha, run_id="42:1",
        status="passed", finished_at=now, passed=3, failed=0, skipped=1, failures=[],
        test_files=[{"source_path": "tests/test_boundary.py", "passed": 2, "failed": 0, "skipped": 1}],
        evidence_url="https://example.test/actions/runs/42/attempts/1",
    )
    summary = run.model_copy(update={
        "passed": 0, "skipped": 0, "test_files": [], "counts_reported": False,
        "revision_basis": "workflow_head",
    })
    assert graph.put_test_run(summary) == summary
    assert graph.put_test_run(run) == run
    assert graph.put_test_run(summary) == run
    graph.put_test_run(run.model_copy(update={
        "run_id": "43:1", "finished_at": now + timedelta(seconds=1), "revision_basis": "pr_head",
    }))
    reader = headers_for(settings, "reader", "read")
    writer = headers_for(settings, "writer", "write")
    params = {"repository_key": "alpha-source", "commit": sha}
    base = "/api/review/projects/alpha/rule-evidence"
    with TestClient(application_module.create_application(settings)) as client:
        for key in ("adr", "constraint"):
            response = client.get(f"{base}/{key}", params=params, headers=reader)
            assert response.status_code == 200, response.text
            data = response.json()
            assert data["applicability"] == ("unconfirmed" if key == "adr" else "constraint")
            assert data["run"]["run_id"] == "42:1"
            coverage = {item["node"]["key"]: item for item in data["coverage"]}
            assert set(coverage) == {"alpha-suite", "alpha-unreported"}
            assert coverage["alpha-suite"]["result"]["passed"] == 2
            assert coverage["alpha-suite"]["result"]["skipped"] == 1
            assert coverage["alpha-unreported"]["result"] is None
            old = client.get(f"{base}/{key}", params={**params, "commit": other}, headers=reader).json()
            assert old["run"] is None
            assert len(old["coverage"]) == 2 and not any(link["result"] for link in old["coverage"])
        url = f"{base}/constraint/links"
        link = {**params, "entity_key": "alpha-implementation"}
        assert client.post(url, headers=reader, json=link).status_code == 403
        assert client.post(url, headers=writer, json={**link, "commit": other}).status_code == 409
        assert client.post(url, headers=writer, json={**link, "entity_key": "beta-implementation"}).status_code == 403
        choices = client.get(f"{base}/constraint/candidates", params=params, headers=writer)
        assert choices.status_code == 200
        assert {item["key"] for item in choices.json()} == {"alpha-implementation", "alpha-suite", "alpha-unreported"}
        attached = client.post(url, headers=writer, json=link)
        assert attached.status_code == 200, attached.text
        implementation, = attached.json()["implementation"]
        assert implementation["relationship"] == "constrains"
        assert implementation["location"]["revision"]["commit"] == sha
        linked_suite = client.post(f"{base}/adr/links", headers=writer, json={**link, "entity_key": "alpha-suite"})
        assert linked_suite.status_code == 200
        assert linked_suite.json()["applicability"] == "unconfirmed"
        assert client.get("/api/review/projects/beta/rule-evidence/adr", headers=reader).status_code == 403


def test_review_task_completion_before_writing_evidence(application_module, live_projects):
    from app.domain.architecture import ArchitectureLink, CodeRevision, Repository, RuntimeComponent
    from app.domain.delivery_evidence import DeploymentReceiptInput
    from app.domain.test_runs import TestRun

    settings, workspace, tasks = live_projects
    graph = workspace.graph
    task = tasks["alpha"]
    prerequisite = workspace.create("alpha", WorkDraft(kind="Task", name="Explicit blocker", description="Prerequisite"), "fixture")
    unrelated = workspace.create("alpha", WorkDraft(kind="Task", name="Related task", description="Not a blocker"), "fixture")
    declared = workspace.create("alpha", WorkDraft(kind="Task", name="Declared blocker", description="Prerequisite"), "fixture")
    from app.domain.project_workspace import TaskEdit
    workspace.edit_task("alpha", task.key, TaskEdit(name=task.name, description=(
        f"## Execution prerequisites\n- [Declared](/entities/{declared.key}?project=alpha)\n"
        f"```md\n- [Example](/entities/{unrelated.key})\n```\n"
        f"## Notes\n- [Related](/entities/{unrelated.key})"
    )))
    for target, kind in ((prerequisite, "blocked_by"), (tasks["beta"], "blocked_by"), (unrelated, "related_to")):
        graph.put_link(ArchitectureLink(source_key=task.key, target_key=target.key, relationship_type=kind, source="fixture"))
    graph.put_entity(Repository(key="source", name="Source", role="source"))
    graph.put_entity(RuntimeComponent(key="api", name="API"))
    for node_key in ("source", "api"):
        graph.put_link(ArchitectureLink(source_key="alpha", target_key=node_key, relationship_type="defines", source="fixture"))
    sha, other = "a" * 40, "b" * 40
    now = datetime.now(timezone.utc)
    run = TestRun(
        project_key="alpha", repository_key="source", commit=sha, run_id="42:1",
        status="failed", finished_at=now, passed=3, failed=1, skipped=0, failures=[],
    )
    graph.put_test_run(run)
    graph.put_test_run(run.model_copy(update={"run_id": "42:2", "status": "passed", "failed": 0}))
    graph.put_test_run(run.model_copy(update={"run_id": "43:1"}))
    graph.put_test_run(run.model_copy(update={"run_id": "44:1", "revision_basis": "pr_head"}))
    receipt = workspace.record_deployment_receipt(DeploymentReceiptInput(
        project_key="alpha", revision=CodeRevision(repository_key="source", commit=other),
        environment="Fixture", verified_at=now, components=[{
            "component_key": "api", "container_id": "1" * 64, "image_id": "sha256:" + "2" * 64,
            "health_url": "http://127.0.0.1/readyz",
        }],
    ))
    reader = headers_for(settings, "reader", "read")
    writer = headers_for(settings, "writer", "write")
    base = f"/api/review/projects/alpha/workspace/tasks/{task.key}"
    draft = {
        "status": "done", "outcome": "Proposed outcome",
        "commits": [{"repository_key": "source", "sha": sha, "delivery": "deployed",
                     "delivery_url": f"http://127.0.0.1/entities/{receipt.key}"}],
        "checks": [{"command": "pytest", "result": "failed", "tested_commit": sha}],
    }
    with TestClient(application_module.create_application(settings)) as client:
        before = client.get(f"{base}/completion-review", headers=reader)
        assert before.status_code == 200, before.text
        assert before.json()["can_complete"] is False
        assert before.json()["prerequisites"] == [
            {"key": declared.key, "name": "Declared blocker", "status": "open", "source": "task_record"},
            {"key": prerequisite.key, "name": "Explicit blocker", "status": "open", "source": "graph"},
        ]
        assert before.json()["unavailable_prerequisites"] is True
        assert {issue["kind"] for issue in before.json()["issues"]} == {"missing"}
        assert client.get(
            f"/api/review/projects/beta/workspace/tasks/{tasks['beta'].key}/completion-review",
            headers=reader,
        ).status_code == 403
        assert client.post(f"{base}/completion-review", headers=reader, json=draft).status_code == 403
        preview = client.post(f"{base}/completion-review", headers=writer, json=draft)
        assert preview.status_code == 200, preview.text
        data = preview.json()
        assert data["can_complete"] is True
        assert data["proposed_outcome"] == draft["outcome"]
        assert {row["run_id"] for row in data["ci_runs"]} == {"42:2", "43:1"}
        assert data["deployments"][0]["key"] == receipt.key
        issues = data["issues"]
        assert {issue["kind"] for issue in issues} == {"missing", "failed", "conflicting"}
        assert any("cited deployment record names a different" in issue["message"] for issue in issues)
        assert any("Independent exact-commit CI runs disagree" in issue["message"] for issue in issues)
        assert graph.read_entity(task.key).status == "open"
        assert client.get(f"{base}/completion-review", headers=reader).json()["proposed_outcome"] is None
        assert graph.read_entity(task.key).metadata.get("task_completion") is None
        corrected = {**draft, "commits": [{"repository_key": "source", "sha": sha, "delivery": "local"}]}
        completed = client.post(base, headers=writer, json=corrected)
        assert completed.status_code == 200, completed.text
        stored = workspace.task_completion_evidence(graph.read_entity(task.key))
        assert stored.outcome == draft["outcome"] and stored.commits[0].sha == sha


def test_keycloak_grant_and_revoke_audit_drill(application_module, live_projects):
    """Exercise the authorized Admin Events feed and the real audit HTTP route."""
    from urllib.parse import urlsplit

    import httpx

    from app.domain.keycloak_audit import KeycloakAuditSource
    from app.services.keycloak_audit import import_keycloak_audit

    url = os.environ.get("MGMCP_KEYCLOAK_AUDIT_DRILL_URL")
    if not url:
        pytest.skip("Requires an isolated Keycloak server for the audit drill")
    assert urlsplit(url).hostname == "127.0.0.1", "Use a disposable loopback Keycloak instance"
    settings, workspace, _ = live_projects
    realm = f"audit-drill-{uuid4().hex}"
    realm_id, group, unrelated = (str(uuid4()) for _ in range(3))
    issuer = f"{url}/realms/{realm}"
    importer_secret = uuid4().hex
    admin_password = os.environ["MGMCP_KEYCLOAK_AUDIT_DRILL_PASSWORD"]

    def token(http, realm_name, **data):
        response = http.post(f"/realms/{realm_name}/protocol/openid-connect/token", data=data)
        response.raise_for_status()
        return response.json()["access_token"]

    with httpx.Client(base_url=url, timeout=25) as http:
        admin = token(http, "master", grant_type="password", client_id="admin-cli",
                      username="drill-admin", password=admin_password)
        http.headers["Authorization"] = f"Bearer {admin}"
        created = http.post("/admin/realms", json={
            "id": realm_id, "realm": realm, "enabled": True,
            "adminEventsEnabled": True, "adminEventsDetailsEnabled": False,
            "roles": {"realm": [{"name": "admin"}, {"name": "reader"}]},
            "groups": [
                {"id": group, "name": "alpha-read", "attributes": {"mgmcp_projects": ['{"alpha":"read"}']}},
                {"id": unrelated, "name": "unmapped"},
            ],
            "clients": [
                {
                    "clientId": "drill-app", "protocol": "openid-connect", "publicClient": True,
                    "directAccessGrantsEnabled": True,
                    "protocolMappers": [
                        {"name": "drill-audience", "protocol": "openid-connect", "protocolMapper": "oidc-audience-mapper",
                         "config": {"included.custom.audience": "drill-app", "access.token.claim": "true"}},
                        {"name": "project-claim", "protocol": "openid-connect",
                         "protocolMapper": "oidc-usermodel-attribute-mapper", "config": {
                             "user.attribute": "mgmcp_projects", "claim.name": "mgmcp_projects", "jsonType.label": "JSON",
                             "access.token.claim": "true",
                         }},
                    ],
                },
                {"clientId": "audit-reader", "protocol": "openid-connect", "publicClient": False,
                 "serviceAccountsEnabled": True, "fullScopeAllowed": False, "secret": importer_secret},
            ],
            "users": [
                {"username": username, "enabled": True, "emailVerified": True,
                 "firstName": "Test", "lastName": "Account", "email": f"{username}@example.test",
                 "realmRoles": [role], "credentials": [{"type": "password", "value": "disposable-drill-user-password"}]}
                for username, role in (("audit-exporter", "admin"), ("audit-subject", "reader"))
            ],
        })
        created.raise_for_status()
        admin_path = f"/admin/realms/{realm}"
        target = http.get(f"{admin_path}/users", params={"username": "audit-subject", "exact": "true"})
        target.raise_for_status()
        subject, = target.json()
        target_id = subject["id"]

        def client_uuid(name):
            response = http.get(f"{admin_path}/clients", params={"clientId": name})
            response.raise_for_status()
            match, = response.json()
            return match["id"]

        manager = client_uuid("realm-management")
        audit_client = f"{admin_path}/clients/{client_uuid('audit-reader')}"
        scopes = http.get(f"{admin_path}/client-scopes")
        scopes.raise_for_status()
        admin_scope, = [scope for scope in scopes.json() if scope["name"] == "kc-admin-api"]
        http.put(f"{audit_client}/default-client-scopes/{admin_scope['id']}").raise_for_status()
        service_response = http.get(f"{audit_client}/service-account-user")
        service_response.raise_for_status()
        service_account = service_response.json()["id"]
        role = http.get(f"{admin_path}/clients/{manager}/roles/view-events")
        role.raise_for_status()
        http.post(f"{audit_client}/scope-mappings/clients/{manager}", json=[role.json()]).raise_for_status()
        http.post(f"{admin_path}/users/{service_account}/role-mappings/clients/{manager}",
                  json=[role.json()]).raise_for_status()

        def account(username):
            return {"Authorization": "Bearer " + token(
                http, realm, grant_type="password", client_id="drill-app", username=username,
                password="disposable-drill-user-password",
            )}

        app = application_module.create_application(settings.model_copy(update={
            "jwt_secret_key": None, "keycloak_url": url, "keycloak_realm": realm,
            "keycloak_client_id": "drill-app", "oidc_issuer": issuer, "oidc_audience": "drill-app",
        }))
        alpha, beta = "/api/review/projects/alpha", "/api/review/projects/beta"
        member = f"{admin_path}/users/{target_id}/groups/{group}"
        start = datetime.now(timezone.utc).replace(microsecond=0)
        with TestClient(app) as client:
            assert client.get(alpha, headers=account("audit-subject")).status_code == 403
            http.put(member).raise_for_status()
            granted = account("audit-subject")
            assert client.get(alpha, headers=granted).status_code == 200
            assert client.get(beta, headers=granted).status_code == 403
            assert client.get(f"{alpha}/audit-export", headers=granted,
                              params={"start": start.date(), "end": start.date() + timedelta(days=1)}).status_code == 403
            http.delete(member).raise_for_status()
            assert client.get(alpha, headers=account("audit-subject")).status_code == 403
            # A real but unattributable membership event must remain outside both exports.
            http.put(f"{admin_path}/users/{target_id}/groups/{unrelated}").raise_for_status()
            limited = token(http, realm, grant_type="client_credentials", client_id="audit-reader",
                            client_secret=importer_secret)
            assert http.put(member, headers={"Authorization": f"Bearer {limited}"}).status_code in {401, 403}

            now = datetime.now(timezone.utc)
            end = now.replace(microsecond=now.microsecond // 1_000 * 1_000)
            source = KeycloakAuditSource(base_url=url, realm=realm, realm_id=realm_id, groups=[
                {"group_id": group, "project_key": "alpha", "permission": "read"},
            ])
            first = import_keycloak_audit(workspace.graph, source, "audit-reader", importer_secret, start, end)
            second = import_keycloak_audit(workspace.graph, source, "audit-reader", importer_secret, start, end)
            assert (first.attributed, first.inserted, first.duplicates) == (2, 2, 0), first
            assert first.excluded >= 1
            assert (second.attributed, second.inserted, second.duplicates) == (2, 0, 2), second

            from app.domain.exceptions import ArchitectureGraphError
            remap = source.model_copy(update={"groups": [source.groups[0].model_copy(update={"project_key": "beta"})]})
            with pytest.raises(ArchitectureGraphError, match="different audit evidence"):
                import_keycloak_audit(workspace.graph, remap, "audit-reader", importer_secret, start, end)

            exporter = account("audit-exporter")
            def export(project):
                response = client.get(f"{project}/audit-export", headers=exporter, params={
                    "start": start.date(), "end": end.date() + timedelta(days=1),
                })
                assert response.status_code == 200, response.text
                with ZipFile(BytesIO(response.content)) as archive:
                    manifest = json.loads(archive.read("manifest.json"))
                    raw = archive.read("events.jsonl")
                    assert manifest["schema_version"] == 2
                    assert manifest["events"]["sha256"] == sha256(raw).hexdigest()
                for private in (b"audit-subject", b"authDetails", b"representation", b"ipAddress", unrelated.encode()):
                    assert private not in raw
                return [json.loads(line) for line in raw.splitlines() if b'"project.access.keycloak"' in line]

            a_events = export(alpha)
            assert [event["action"] for event in a_events] == ["grant", "revoke"]
            assert len({event["provider_event_id"] for event in a_events}) == 2
            assert all(event["target_id"] == target_id and event["group_id"] == group
                       and event["permission"] == "read" and event["outcome"] == "applied"
                       and event["actor_id"] and event["realm_id"] == realm_id for event in a_events)
            assert export(beta) == []
            print("Keycloak audit drill: alpha grant/revoke exported, beta 0; replay inserted 0 and matched 2 duplicates.")


def test_effectiveness_counts_workspace_completion_in_linked_repository(application_module, live_projects):
    from app.domain.architecture import ArchitectureIndex, ArchitectureLink, Repository, Service
    from app.domain.models import ArchitecturalDecisionRecord

    settings, workspace, tasks = live_projects
    graph = workspace.graph
    repo = Repository(key="source", name="Source repository", role="source")
    graph.replace_index(ArchitectureIndex(
        repository=repo.name, repository_key=repo.key, namespace=repo.name,
        entities=[repo, Service(key="svc", name="Indexed service", repository_key=repo.key)], links=[],
    ))
    graph.put_link(ArchitectureLink(source_key="alpha", target_key=repo.key, relationship_type="defines", source="fixture"))
    day = datetime.now(timezone.utc).date().isoformat()
    memory = build_repository(settings)
    for key, tags in (("required-adr", ["implementation-evidence-required"]), ("informational-adr", [])):
        memory.create_adr(ArchitecturalDecisionRecord(
            key=key, title=key, status="accepted", date=day, tags=tags, decision="Use a fixture",
            rationale="Exercise scoped evidence", consequences="Fixture only", content="Use a fixture.",
        ), project_key="alpha")
    workspace.task_update("alpha", tasks["alpha"].key, TaskUpdate(
        status="done", outcome="Completed through the workspace",
        commits=[
            {"repository_key": repo.key, "sha": "a"*40},
            {"repository_key": repo.key, "sha": "b"*40, "change_actor": "agent"},
        ],
    ), "fixture")
    with TestClient(application_module.create_application(settings)) as client:
        headers = headers_for(settings, "admin", "write")
        guidance = call_mcp(client, headers, "get_project_guidance", {"project_key": "alpha"})
        assert guidance["_meta"]["memorygraph/token_usage"]["comparison"]["kind"] == "document"
        neighborhood = client.get("/api/review/graph/entities/alpha", headers=headers,
                                  params={"project_key": "alpha", "hops": 1})
        assert neighborhood.status_code == 200, neighborhood.text
        for scope in ({}, {"repository_key": repo.key}):
            response = client.get("/api/review/effectiveness", headers=headers_for(settings, "admin", "write"),
                                  params={"project_key": "alpha", "start": day, "end": day, **scope})
            assert response.status_code == 200, response.text
            data = response.json()
            assert data["delivery"]["tasks_completed"] == 1
            assert data["delivery"]["current_completed_tasks"] == 1
            assert data["delivery"]["first_pass_samples"] == 0
            assert data["delivery"]["agent_changes"] == 1
            assert data["delivery"]["unattributed_changes"] == 1
            assert data["delivery_trend"][-1]["agent_changes"] == 1
            assert data["delivery_trend"][-1]["unattributed_changes"] == 1
            assert all(item["kind"] != "Service" for item in data["traceability_items"])
            if not scope:
                assert data["economics"]["token_savings"]["samples"] == 1
                assert data["economics"]["graph_token_savings"]["samples"] == 1
                assert data["traceability_items"] == [
                    {"key": "required-adr", "name": "required-adr", "kind": "ADR", "covered": False,
                     "destination": "records"},
                ]
                assert data["health"]["constraint_test_coverage"]["denominator"] == 0
        required = graph.find_memory_entities("required-adr")[0]
        graph.put_link(ArchitectureLink(source_key="svc", target_key=required.key,
                                        relationship_type="implements", source="fixture"))
        report = client.get("/api/review/effectiveness", headers=headers_for(settings, "admin", "write"),
                            params={"project_key": "alpha"}).json()
        assert report["health"]["traceability_score"] == {"numerator": 1, "denominator": 1, "percent": 100.0}


def test_adr_finding_requires_explicit_scoped_task_conversion(application_module, live_projects):
    from app.domain.architecture import ArchitectureADR, ArchitectureLink, Observation

    settings, workspace, _ = live_projects
    graph = workspace.graph
    graph.put_entity(ArchitectureADR(key="conformance-adr", name="Return unknown for incomplete evidence"))
    graph.put_link(ArchitectureLink(source_key="alpha", target_key="conformance-adr",
                                    relationship_type="defines", source="fixture"))
    graph.add_observation(Observation(
        key="conformance-finding", name="Incomplete evidence is shown as green",
        source="adr-conformance-audit", summary="An imported summary can appear green without counts.",
        timestamp=datetime.now(timezone.utc), confidence=1, related_entity_keys=["alpha"],
        subject_entity_keys=["conformance-adr"], evidence=["https://example.com/source"],
    ))
    url = "/api/review/projects/alpha/adr-conformance-findings"
    convert = f"{url}/conformance-finding/task"
    reader = headers_for(settings, "reader", "read")
    writer = headers_for(settings, "writer", "write")
    with TestClient(application_module.create_application(settings)) as client:
        before = client.get(url, headers=reader)
        assert before.status_code == 200, before.text
        assert before.json()["can_write"] is False
        assert before.json()["items"][0]["task_key"] is None
        assert client.post(convert, headers=reader).status_code == 403
        assert client.post(convert.replace("/alpha/", "/beta/"), headers=writer).status_code == 403
        assert client.get(url, headers=writer).json()["items"][0]["task_key"] is None
        created = client.post(convert, headers=writer)
        assert created.status_code == 200, created.text
        task_key = created.json()["key"]
        assert created.json()["status"] == "open"
        assert client.post(convert, headers=writer).json()["key"] == task_key
        assert client.get(url, headers=writer).json()["items"][0]["task_key"] == task_key


def test_ai_grouping_suggests_without_creating_tasks(application_module, live_projects, monkeypatch):
    from app.domain.architecture import Observation
    from app.services.task_execution import LocalProvider, TaskExecutor

    settings, workspace, _ = live_projects
    keys = ["missing-input-evidence", "missing-output-evidence"]
    for key in keys:
        workspace.graph.add_observation(Observation(
            key=key, name=key, source="project-quality-audit", summary="Workflow evidence is missing.",
            timestamp=datetime.now(timezone.utc), confidence=1, related_entity_keys=["alpha"],
        ))

    async def no_refresh(executor):
        executor.local.url = "http://127.0.0.1:11434"

    async def generate(self, instruction, prompt):
        assert {item["key"] for item in json.loads(prompt)} == {"F1", "F2"}
        return {"groups": [
            {"title": "Discard this singleton", "finding_keys": ["F1"], "rationale": "Not a group."},
            {"title": "Discard unknown references", "finding_keys": ["F1", "F3"], "rationale": "Unknown ID."},
            {"title": "Record workflow evidence", "finding_keys": ["F1", "F2"],
             "rationale": "One workflow needs both kinds of evidence."},
        ]}

    monkeypatch.setattr(TaskExecutor, "refresh", no_refresh)
    monkeypatch.setattr(LocalProvider, "generate", generate)
    path = "/api/review/projects/alpha/findings"
    writer = headers_for(settings, "writer", "write")
    with TestClient(application_module.create_application(settings)) as client:
        response = client.post(f"{path}/suggestions", headers=writer)
        assert response.status_code == 200, response.text
        [group] = response.json()["groups"]
        assert all(item["task_key"] is None for item in client.get(path, headers=writer).json()["items"])
        payload = {"title": group["title"], "finding_keys": group["finding_keys"]}
        created = client.post(f"{path}/group-task", headers=writer, json=payload)
        assert created.status_code == 200, created.text
        task_key = created.json()["key"]
        assert {item["task_key"] for item in client.get(path, headers=writer).json()["items"]} == {task_key}
        assert client.post(f"{path}/group-task", headers=writer, json=payload).json()["key"] == task_key
        assert client.post(f"{path}/{keys[0]}/task", headers=writer).json()["key"] == task_key


def test_finding_keeps_assigned_task_if_reference_link_is_missing(application_module, live_projects, monkeypatch):
    from app.domain.architecture import ArchitectureLink, Observation, Task, architecture_key

    from app.domain.architecture_events import TaskUpserted

    settings, workspace, tasks = live_projects
    settings = settings.model_copy(update={
        "graph_event_producer_subject": "tracker", "graph_event_project_key": "alpha",
        "github_issue_tracker_repository": "naviger/example",
    })

    async def skip_polling(_sync):
        pass

    monkeypatch.setattr("app.services.github_issues.GitHubIssueSync.run", skip_polling)
    graph = workspace.graph
    finding_keys = ["alpha-input", "alpha-output", "alpha-unassigned"]
    for key in finding_keys:
        graph.add_observation(Observation(
            key=key, name=key, source="project-quality-audit", summary="Review workflow evidence.",
            timestamp=datetime.now(timezone.utc), confidence=1, related_entity_keys=["alpha"],
        ))
    # Task metadata from another project cannot claim a finding in this project.
    graph.put_entity(Task(
        key="beta-task", name="Other project task",
        metadata={"workspace_project": "alpha", "project_findings": [finding_keys[2]]},
    ))
    graph.put_link(ArchitectureLink(source_key="beta", target_key="beta-task",
                                    relationship_type="has_project_member", source="fixture"))

    path = "/api/review/projects/alpha/findings"
    writer = headers_for(settings, "writer", "write")
    with TestClient(application_module.create_application(settings)) as client:
        original = client.post(f"{path}/group-task", headers=writer, json={
            "title": "Review the input and output", "finding_keys": finding_keys[:2],
        })
        assert original.status_code == 200, original.text
        task_key = original.json()["key"]
        graph.save_github_issue_task_link("alpha", "naviger/example", task_key, "fixture", {}, 11)
        graph.ingest_event("github-issues:naviger/example", "alpha", TaskUpserted(
            event_type="task.upserted", task_key=task_key, event_id="handoff-owner",
            project_key="alpha", occurred_at=datetime.now(timezone.utc), name="Tracker title",
            owner="reviewer", priority="P1",
        ), attribution_only=True)
        completed = workspace.create(
            "alpha", WorkDraft(kind="Task", name="Completed prerequisite", description="Fixture"), "fixture",
        )
        graph.put_entity(completed.model_copy(update={"status": "done"}))
        for blocker in (tasks["alpha"], completed, tasks["beta"]):
            with graph._transaction() as transaction:
                workspace.link(transaction, task_key, blocker.key, "blocked_by", datetime.now(timezone.utc))
        assigned, _, unassigned = finding_keys
        edge_key = architecture_key(task_key, "references", assigned, "project-workspace")
        edges = graph._database().collection(graph._edges)
        edges.delete(edge_key)

        reader = headers_for(settings, "reader", "read")
        listing = client.get(path, headers=reader)
        assert listing.status_code == 200, listing.text
        data = listing.json()
        assert data["can_write"] is False
        assignments = {item["key"]: item["task_key"] for item in data["items"]}
        assert assignments == {assigned: task_key, finding_keys[1]: task_key, unassigned: None}
        assert data["tasks"] == {task_key: {
            "name": "Review the input and output", "status": "open", "owner": "reviewer", "priority": "P1",
            "blockers": [{"key": tasks["alpha"].key, "name": tasks["alpha"].name, "status": "open"}],
            "unavailable_blockers": True,
        }}
        assert data["task_issue_links"] == {
            task_key: {"number": 11, "url": "https://github.com/naviger/example/issues/11"},
        }
        assert client.get(path.replace("/alpha/", "/beta/"), headers=reader).status_code == 403
        overlapping = client.post(f"{path}/group-task", headers=writer, json={
            "title": "Overlapping group", "finding_keys": [assigned, unassigned],
        })
        assert (assignments[assigned], overlapping.status_code) == (task_key, 409), overlapping.text
        replay = client.post(f"{path}/{assigned}/task", headers=writer)
        assert replay.status_code == 200, replay.text
        assert replay.json()["key"] == task_key
        assert edges.has(edge_key)


def test_exact_changed_lines_are_scoped_and_replayable(live_projects):
    from app.domain.architecture import ArchitectureLink, Repository
    from app.domain.knowledge_capture import CommitCapture
    from app.services.knowledge_capture import KnowledgeCaptureService

    settings, workspace, _ = live_projects
    graph = workspace.graph
    key = "line-source"
    graph.put_entity(Repository(key=key, name="Line source", role="source"))
    graph.put_link(ArchitectureLink(source_key="alpha", target_key=key,
                                    relationship_type="defines", source="fixture"))
    sha = "c" * 40
    commit = CommitCapture(sha=sha, timestamp=datetime.now(timezone.utc), subject="Adjust default",
                           changed_files=["app/core.py"], diff=(
                               "diff --git a/app/core.py b/app/core.py\n--- a/app/core.py\n"
                               "+++ b/app/core.py\n@@ -9 +9 @@\n-limit = 2\n+limit = 3\n"
                           ))
    capture = KnowledgeCaptureService(graph, build_repository(settings))
    first = capture.commit("alpha", key, commit)
    assert capture.commit("alpha", key, commit).key == first.key
    files, _ = graph.captured_change_files("alpha", key, sha)
    assert [(file.path, file.line_ranges) for file in files] == [("app/core.py", [(9, 9)])]
    assert files[0].published_commit_url is None
    url = f"https://github.com/example/source/commit/{sha}"
    graph.confirm_github_commit("alpha", first.key, url)
    assert graph.captured_change_files("alpha", key, sha)[0][0].published_commit_url == url
    # Recreate the previous capture format, then replay the exact Git envelope.
    collection = graph._database().collection(graph._entities)
    stored = collection.get(first.key)
    details = stored["metadata"]["change_details"]
    details.pop("line_index")
    details["line_ranges"] = {"app/core.py": [[9, 9]]}
    collection.replace(stored)
    graph.index_existing_capture("beta", first.key, key, sha, {"wrong": []})
    assert "line_index" not in collection.get(first.key)["metadata"]["change_details"]
    capture.commit("alpha", key, commit)
    upgraded = graph.captured_change_files("alpha", key, sha)[0][0]
    assert upgraded.line_index[0][:2] == (9, 9)
    assert upgraded.published_commit_url == url
    assert graph.captured_change_files("beta", key, sha)[0] == []
    assert graph.captured_change_files("alpha", key, "d" * 40)[0] == []


def test_character_generator_lifecycle_with_project_grants(application_module, live_projects, monkeypatch):
    from app.domain.architecture import ArchitectureLink, Repository

    settings, workspace, _ = live_projects
    settings = settings.model_copy(update={
        "graph_event_producer_subject": "admin", "graph_event_project_key": "alpha",
    })
    graph = workspace.graph
    graph.put_entity(Repository(key="character-source", name="Character source", role="source"))
    graph.put_link(ArchitectureLink(source_key="alpha", target_key="character-source",
                                    relationship_type="has_project_member", source="fixture"))
    writer = headers_for(settings, "writer", "write")
    reader = headers_for(settings, "reader", "read")
    read_grant = headers_for(settings, "writer", "read")
    producer = headers_for(settings, "admin", "write")
    task_event = {
        "event_type": "task.upserted", "event_id": "iteration-opened", "project_key": "alpha",
        "task_key": "iteration-task", "name": "Refine iteration", "occurred_at": "2026-01-01T12:00:00Z",
    }
    observation = {
        "source": "integration-test", "summary": "Heel strike improved",
        "confidence": 1, "related_entity_keys": ["alpha"],
    }
    change = {
        "project_key": "alpha", "diff": "+++ b/README.md\n+Document iteration verification.",
        "linked_entities": ["iteration-goal"], "rationale": "Explain how to verify the iteration.",
    }
    sha = "a" * 40
    source_query = {
        "project_key": "alpha", "repository_key": "character-source", "commit": sha,
        "path": "README.md", "question": "How do agents track iterations and tasks?",
    }
    with TestClient(application_module.create_application(settings)) as unbound:
        denied = call_mcp(unbound, reader, "search_commit_source", source_query)
        assert denied["isError"] and "github_source_unbound" in denied["content"][0]["text"]

    async def private_source(slug, commit, paths, token):
        assert (slug, commit, paths) == ("fixture/private", sha, ["README.md"])
        assert token.get_secret_value() == "fixture-source-token"
        return {"README.md": "Track iterations with a project task.\nVerify the task before closing it.\n"}

    monkeypatch.setattr("app.services.commit_source_search.read_published_sources", private_source)
    settings = settings.model_copy(update={
        "github_change_repositories": "character-source=fixture/private",
        "ci_github_read_token": SecretStr("fixture-source-token"),
    })
    with TestClient(application_module.create_application(settings)) as client:
        def call(headers, name, **args):
            return call_mcp(client, headers, name, args)

        pinned = call(reader, "search_commit_source", **source_query)["structuredContent"]
        assert pinned["status"] == "verified"
        excerpt = pinned["excerpts"][0]
        assert (excerpt["start"], excerpt["end"]) == (1, 2)
        assert excerpt["url"] == f"https://github.com/fixture/private/blob/{sha}/README.md#L1-L2"
        assert call(reader, "search_commit_source", **{**source_query, "project_key": "beta"})["isError"]

        candidate = {"key": "disposable-enrollment", "entity_type": "Project", "name": "Disposable enrollment"}
        for restricted in (reader, writer):
            assert call(restricted, "put_architecture_entity", entity=candidate)["isError"]
        enrolled = call(producer, "put_architecture_entity", entity=candidate)
        assert not enrolled.get("isError"), enrolled
        for headers, visible in ((producer, True), (writer, False), (reader, False)):
            found = call(headers, "search_architecture_entities", request={
                "query": candidate["name"], "entity_type": "Project",
            })
            assert bool(found["structuredContent"]["result"]) is visible

        for restricted in (reader, writer):
            denial = call(restricted, "ingest_graph_event", event=task_event)
            assert denial["isError"] and "requires the configured tracker producer" in denial["content"][0]["text"]
        receipt = call(producer, "ingest_graph_event", event=task_event)["structuredContent"]
        assert receipt["outcome"] == "applied"
        assert call(producer, "ingest_graph_event", event=task_event)["structuredContent"] == receipt
        assert call(producer, "ingest_graph_event", event={
            **task_event, "project_key": "beta", "event_id": "wrong-project",
        })["isError"]
        updated = call(producer, "ingest_graph_event", event={
            **task_event, "event_id": "iteration-updated", "occurred_at": "2026-01-01T13:00:00Z",
            "name": "Refine and verify iteration", "status": "in_progress",
        })["structuredContent"]
        assert updated["outcome"] == "applied"

        # The workspace route is available to project writers independently of tracker ingestion.
        route = "/api/review/projects/alpha/workspace"
        draft = {"kind": "Task", "name": "Agent workspace task", "description": "Review a docs change"}
        assert client.post(route, headers=reader, json=draft).status_code == 403
        assert client.post(route.replace("alpha", "beta"), headers=writer, json=draft).status_code == 403
        assert client.post(route, headers=writer, json=draft).status_code == 200

        goal = call(writer, "save_project_goal", goal={
            "key": "iteration-goal", "project_key": "alpha", "name": "Natural motion",
            "task_keys": ["iteration-task"],
        })
        assert not goal.get("isError"), goal
        saved = call(writer, "add_observation", observation=observation)["structuredContent"]
        for restricted in (reader, read_grant):
            denial = call(restricted, "review_change", change=change)
            assert denial["isError"] and "write access to the selected project" in denial["content"][0]["text"]
        assert call(writer, "review_change", change={**change, "project_key": "beta"})["isError"]
        reflection = call(writer, "review_change", change=change)
        assert not reflection.get("isError"), reflection
        reviewed = reflection["structuredContent"]
        assert "Which constraints? None identified." in reviewed["summary"]
        assert "Natural motion" in reviewed["summary"]
        assert {"alpha", "iteration-goal"} <= set(reviewed["related_entity_keys"])

        completion = {
            "project_key": "alpha", "task_key": "iteration-task", "outcome": "Verified iteration.",
            "commits": [{"repository_key": "character-source", "sha": sha, "branch": "main"}],
            "checks": [{"command": "verify iteration", "result": "passed", "tested_commit": sha}],
        }
        assert call(writer, "complete_project_task", **{**completion, "project_key": "beta"})["isError"]
        assert call(writer, "complete_project_task", **completion)["structuredContent"]["status"] == "done"

    with TestClient(application_module.create_application(settings)) as fresh:
        def trace(key, *types):
            result = call_mcp(fresh, reader, "trace_architecture", {"request": {
                "key": key, "depth": 1, "limit": 100, "entity_types": types,
            }})
            assert not result.get("isError"), result
            return [row["entity"] for row in result["structuredContent"]["result"]]

        tasks = [row for row in trace("alpha", "Task") if row["key"] == "iteration-task"]
        assert len(tasks) == 1
        assert (tasks[0]["name"], tasks[0]["status"]) == ("Refine and verify iteration", "done")
        assert saved["key"] in {row["key"] for row in trace("alpha", "Observation")}
        assert reviewed["key"] in {row["key"] for row in trace("iteration-goal", "Observation")}
        denied = call_mcp(fresh, reader, "trace_architecture", {"request": {"key": "beta"}})
        assert denied["isError"] and "Project access is required" in denied["content"][0]["text"]
        evidence = workspace.task_completion_evidence(workspace.task("alpha", "iteration-task"))
        assert evidence.commits[0].sha == evidence.checks[0].tested_commit == sha


def test_native_task_tools_discoverable_via_authenticated_mcp(application_module, live_projects):
    settings, _, tasks = live_projects
    raw_token = "mgmcp_task-discovery-fixture"
    settings = settings.model_copy(update={
        "api_key_sha256": sha256(raw_token.encode()).hexdigest(),
        "api_key_role": "writer",
        "api_key_projects": ["alpha"],
    })
    writer = {"Authorization": f"Bearer {raw_token}"}
    reader = headers_for(settings, "reader", "read")
    expected = {
        "list_project_tasks": {"project_key"},
        "get_project_task": {"project_key", "task_key"},
        "create_project_task": {"project_key", "draft"},
        "update_project_task": {"project_key", "task_key", "patch"},
        "complete_project_task": {"project_key", "task_key", "outcome"},
    }
    with TestClient(application_module.create_application(settings)) as client:
        unauthorized = client.post("/mcp/", headers={"Accept": "application/json, text/event-stream"}, json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {},
        })
        assert unauthorized.status_code == 401

        for headers in (writer, reader):
            initialized = mcp_request(client, headers, "initialize", {
                "protocolVersion": "2025-06-18", "capabilities": {},
                "clientInfo": {"name": "codex-discovery-regression", "version": "1"},
            })
            assert "tools" in initialized["capabilities"]
            protocol = {**headers, "MCP-Protocol-Version": initialized["protocolVersion"]}
            assert client.post("/mcp/", headers={**protocol, "Accept": "application/json, text/event-stream"},
                               json={"jsonrpc": "2.0", "method": "notifications/initialized"}).status_code == 202

            advertised = {}
            cursors = set()
            params = {}
            while True:
                page = mcp_request(client, protocol, "tools/list", params)
                for tool in page["tools"]:
                    assert tool["name"] not in advertised
                    advertised[tool["name"]] = tool
                cursor = page.get("nextCursor")
                if cursor is None:
                    break
                assert cursor not in cursors
                cursors.add(cursor)
                params = {"cursor": cursor}

            assert expected.keys() <= advertised.keys()
            for name, required in expected.items():
                definition = advertised[name]
                schema = definition["inputSchema"]
                Draft202012Validator.check_schema(schema)
                assert schema["type"] == "object"
                assert set(schema["required"]) == required
                assert bool(definition.get("annotations", {}).get("readOnlyHint")) == (
                    name in {"list_project_tasks", "get_project_task"}
                )

        visible = call_mcp(client, reader, "get_project_task", {"project_key": "alpha", "task_key": tasks["alpha"].key})
        assert not visible.get("isError")
        denied = call_mcp(client, reader, "create_project_task", {"project_key": "alpha", "draft": {
            "name": "Reader cannot create", "description": "Discovery is not write authorization.",
            "idempotency_key": "reader-probe",
        }})
        assert denied["isError"] and "project_access_required" in denied["content"][0]["text"]
        assert call_mcp(client, writer, "list_project_tasks", {"project_key": "beta"})["isError"]


def test_native_mcp_tasks_share_workspace_and_preserve_project_scope(application_module, live_projects):
    from app.domain.architecture import ArchitectureLink, Goal, Repository

    settings, workspace, tasks = live_projects
    graph = workspace.graph
    for node in (Goal(key="native-goal", name="Clear iteration", project_key="alpha"),
                 Repository(key="native-repo", name="Fixture source", role="source")):
        if isinstance(node, Goal):
            graph.save_project_goal(node)
        else:
            graph.put_entity(node)
            graph.put_link(ArchitectureLink(source_key="alpha", target_key=node.key,
                                            relationship_type="has_project_member", source="fixture"))
    writer = headers_for(settings, "writer", "write")
    reader = headers_for(settings, "reader", "read")
    draft = {"idempotency_key": "iteration-1", "name": "Verify motion", "description": "Review a render.",
             "goal_key": "native-goal", "acceptance_criteria": ["Check the rendered outcome"]}
    with TestClient(application_module.create_application(settings)) as client:
        def call(name, headers=writer, project="alpha", **args):
            return call_mcp(client, headers, name, {"project_key": project, **args})

        assert call("create_project_task", reader, draft=draft)["isError"]
        assert call("create_project_task", project="beta", draft=draft)["isError"]
        created = call("create_project_task", draft=draft)["structuredContent"]
        task_key = created["task"]["key"]
        assert call("create_project_task", draft=draft)["structuredContent"] == created
        assert call("create_project_task", draft={**draft, "name": "Different"})["isError"]

        first = call("list_project_tasks", reader, status="open", limit=1)["structuredContent"]
        rest = call("list_project_tasks", reader, status="open", after=first["next_after"])["structuredContent"]
        assert {entry["task"]["key"] for entry in first["items"] + rest["items"]} == {task_key, tasks["alpha"].key}
        assert call("get_project_task", task_key=tasks["beta"].key)["isError"]
        detail = call("get_project_task", reader, task_key=task_key)["structuredContent"]
        assert detail["goal_keys"] == ["native-goal"]
        assert detail["acceptance_criteria"] == draft["acceptance_criteria"]

        route = "/api/review/projects/alpha/workspace"
        visible = client.get(route, headers=reader)
        assert [item["key"] for item in visible.json()["items"]].count(task_key) == 1
        paths = call_mcp(client, reader, "trace_architecture", {"request": {
            "key": "alpha", "depth": 1, "entity_types": ["Task"],
        }})["structuredContent"]["result"]
        assert [path["entity"]["key"] for path in paths].count(task_key) == 1
        in_progress = call("update_project_task", task_key=task_key, patch={
            "version": detail["version"], "status": "in_progress",
        })["structuredContent"]
        edited = client.post(f"{route}/tasks/{task_key}/edit", headers=writer, json={
            "name": "Verify motion", "description": "Review two renders.",
        })
        assert edited.status_code == 200, edited.text
        stale = call("update_project_task", task_key=task_key, patch={
            "version": in_progress["version"], "description": "Stale edit.",
        })
        assert stale["isError"] and "version changed" in stale["content"][0]["text"]
        fresh = call("get_project_task", task_key=task_key)["structuredContent"]
        assert fresh["task"]["description"] == "Review two renders."
        assert call("update_project_task", task_key=task_key, patch={
            "version": fresh["version"], "dependency_keys": [tasks["beta"].key],
        })["isError"]
        assert call("update_project_task", task_key=task_key, patch={
            "version": fresh["version"], "dependency_keys": [task_key],
        })["isError"]
        started = call("update_project_task", task_key=task_key, patch={
            "version": fresh["version"], "status": "in_progress", "dependency_keys": [tasks["alpha"].key],
        })["structuredContent"]
        assert started["task"]["started_at"]
        assert started["task"]["description"] == "Review two renders."
        assert call("get_project_task", task_key=task_key)["structuredContent"]["dependency_keys"] == [tasks["alpha"].key]
        other = call("get_project_task", task_key=tasks["alpha"].key)["structuredContent"]
        assert call("update_project_task", task_key=tasks["alpha"].key, patch={
            "version": other["version"], "dependency_keys": [task_key],
        })["isError"]

        sha = "d6f50d89d352503077095639271f75a54ed63e65"
        payload = {
            "task_key": task_key, "outcome": "Verified first and second renders.",
            "commits": [{"repository_key": "native-repo", "sha": sha}],
            "checks": [{"command": "fixture check", "result": "passed", "tested_commit": sha}],
        }
        completed = call("complete_project_task", **payload)["structuredContent"]
        assert call("complete_project_task", **payload)["structuredContent"]["ended_at"] == completed["ended_at"]
        assert call("complete_project_task", **{**payload, "outcome": "Different outcome"})["isError"]
        assert call("update_project_task", task_key=task_key, patch={
            "version": started["version"], "status": "done",
        })["isError"]

    with TestClient(application_module.create_application(settings)) as fresh_client:
        reopened = call_mcp(fresh_client, reader, "get_project_task", {
            "project_key": "alpha", "task_key": task_key,
        })["structuredContent"]
        assert reopened["task"]["status"] == "done"
        assert reopened["completion"]["outcome"] == payload["outcome"]
        assert reopened["completion"]["checks"][0]["tested_commit"] == sha
        for status, check in (("open", False), ("done", True)):
            page = call_mcp(fresh_client, reader, "list_project_tasks", {
                "project_key": "alpha", "status": status,
            })["structuredContent"]
            assert (task_key in {item["task"]["key"] for item in page["items"]}) == check


def test_native_priority_preserves_configured_and_persisted_github_ownership(
    application_module, live_projects, monkeypatch,
):
    from app.domain.architecture_events import TaskUpserted

    settings, workspace, tasks = live_projects
    graph = workspace.graph
    persisted = workspace.create(
        "alpha", WorkDraft(kind="Task", name="Issue-linked", description="Fixture"), "fixture",
    )
    graph.save_github_issue_task_link("alpha", "naviger/example", persisted.key, "fixture", {}, 11)
    graph.ingest_event("github-issues:naviger/example", "alpha", TaskUpserted(
        event_type="task.upserted", task_key=persisted.key, event_id="issue-priority",
        project_key="alpha", occurred_at=datetime.now(timezone.utc), name="Issue", priority="P1",
    ), attribution_only=True)
    settings = settings.model_copy(update={
        "graph_event_producer_subject": "tracker", "graph_event_project_key": "alpha",
        "github_issue_tracker_repository": "naviger/example",
        "github_issue_task_map": {10: tasks["alpha"].key},
    })

    async def skip_polling(_sync):
        pass

    monkeypatch.setattr("app.services.github_issues.GitHubIssueSync.run", skip_polling)
    writer = headers_for(settings, "writer", "write")
    reader = headers_for(settings, "reader", "read")
    with TestClient(application_module.create_application(settings)) as client:
        def call(name, headers=writer, **kwargs):
            return call_mcp(client, headers, name, {"project_key": "alpha", **kwargs})

        draft = {"name": "Native priority", "description": "Fixture", "idempotency_key": "priority", "priority": "P3"}
        created = call("create_project_task", draft=draft)["structuredContent"]
        assert created["task"]["priority"] == "P3"
        assert call("create_project_task", draft=draft)["structuredContent"] == created
        key = created["task"]["key"]
        patch = {"version": created["version"], "priority": "P0"}
        assert call("update_project_task", reader, task_key=key, patch=patch)["isError"]
        updated = call("update_project_task", task_key=key, patch=patch)["structuredContent"]
        assert call("get_project_task", reader, task_key=key)["structuredContent"]["task"]["priority"] == "P0"
        items = client.get("/api/review/projects/alpha/workspace", headers=reader).json()["items"]
        assert next(row for row in items if row["key"] == key)["priority"] == "P0"
        cleared = call("update_project_task", task_key=key, patch={
            "version": updated["version"], "priority": None,
        })["structuredContent"]
        assert cleared["task"]["priority"] is None

        for linked_key, expected in ((tasks["alpha"].key, None), (persisted.key, "P1")):
            record = call("get_project_task", task_key=linked_key)["structuredContent"]
            denied = call("update_project_task", task_key=linked_key, patch={
                "version": record["version"], "priority": "P0", "description": "Must not partially apply.",
            })
            assert denied["isError"] and "linked GitHub issue" in denied["content"][0]["text"]
            assert record["task"]["priority"] == expected
            assert call("get_project_task", task_key=linked_key)["structuredContent"] == record
            edited = call("update_project_task", task_key=linked_key, patch={
                "version": record["version"], "description": "Ordinary edits are supported.",
            })["structuredContent"]
            assert edited["task"]["priority"] == expected


def test_scoped_goal_edges_require_two_goals_from_the_same_project(application_module, live_projects):
    from app.domain.architecture import ArchitectureLink, Goal

    settings, workspace, tasks = live_projects
    graph = workspace.graph
    for project, keys in {"alpha": ("goal-child", "goal-parent", "goal-shared"), "beta": ("foreign-goal",)}.items():
        for key in keys:
            graph.save_project_goal(Goal(key=key, name=key, project_key=project))
    graph.put_link(ArchitectureLink(
        source_key="beta", target_key="goal-shared", relationship_type="has_project_member", source="fixture",
    ))
    writer = headers_for(settings, "writer", "write")
    reader = headers_for(settings, "reader", "read")
    reader_writer = headers_for(settings, "writer", "read")
    link = {
        "source_key": "goal-child", "target_key": "goal-parent",
        "relationship_type": "supports_goal", "source": "fixture goal hierarchy",
    }

    with TestClient(application_module.create_application(settings)) as client:
        def connect(edge=link, headers=writer, **kwargs):
            return call_mcp(client, headers, "link_architecture_entities", {"link": edge, **kwargs})

        assert "Provide project_key" in connect()["content"][0]["text"]
        assert connect(headers=reader, project_key="alpha")["isError"]
        assert connect(headers=reader_writer, project_key="alpha")["isError"]
        assert connect(project_key="beta")["isError"]
        for target in ("foreign-goal", "missing-goal", "goal-shared", tasks["alpha"].key, "goal-child"):
            assert connect({**link, "target_key": target}, project_key="alpha")["isError"]
        assert connect({**link, "relationship_type": "related_to"}, project_key="alpha")["isError"]

        relationship = connect(project_key="alpha")["structuredContent"]
        replayed = connect(project_key="alpha")["structuredContent"]
        assert relationship["created_at"] == replayed["created_at"]
        assert relationship["source_key"] == "goal-child"
        assert relationship["target_key"] == "goal-parent"
        assert call_mcp(client, writer, "save_project_goal", {"goal": {
            "key": "goal-parent", "name": "Goal with a supporting task", "project_key": "alpha",
            "task_keys": [tasks["alpha"].key],
        }})["structuredContent"]["task_keys"] == [tasks["alpha"].key]
        assert call_mcp(client, writer, "get_project_task", {
            "project_key": "alpha", "task_key": tasks["alpha"].key,
        })["structuredContent"]["goal_keys"] == ["goal-parent"]

    with TestClient(application_module.create_application(settings)) as fresh:
        trace = call_mcp(fresh, reader, "trace_architecture", {"request": {
            "key": "goal-child", "depth": 1, "entity_types": ["Goal"], "relationship_types": ["supports_goal"],
        }})["structuredContent"]["result"]
        assert [path["entity"]["key"] for path in trace] == ["goal-parent"]
