"""Build the MemoryGraphMCP project's inventory from storage and delivery evidence."""

import argparse
import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

from app.config.settings import get_settings
from app.domain.architecture import (
    ApiEndpoint,
    ArchitectureLink,
    ConstraintInput,
    DatabaseCollection,
    DomainConcept,
    Goal,
    Risk,
    RuntimeComponent,
    Task,
    architecture_key,
)
from app.domain.project_workspace import TaskCommit
from app.domain.test_runs import TestRun
from app.repositories.factory import build_repository
from app.repositories.project_workspace import ProjectWorkspaceRepository
from app.services.github_test_runs import pull_test_runs


def refresh(project, repository, settings, openapi=None, verified_revision=None, backfill_ci=False):
    graph = build_repository(settings).architecture
    if repository not in {item.key for item in graph.project_source_repositories(project)}:
        raise ValueError("Select a source repository linked to the project")
    database = graph._database()
    workspace = ProjectWorkspaceRepository(graph)
    scoped = workspace.entities(project)
    adapters = {
        node.name: node for node in scoped
        if node.entity_type == "Repository" and node.role == "persistence"
        and node.repository_key == repository
    }
    suites = {
        node.source_path: node.key for node in scoped
        if node.entity_type == "TestSuite" and node.repository_key == repository
    }

    desired = {}
    owner = f"memorygraphmcp-inventory:{project}"

    def link(source, target, relation):
        edge = ArchitectureLink(
            source_key=source, target_key=target, relationship_type=relation,
            source=owner,
        )
        payload = graph._edge_payload(edge, datetime.now(UTC).isoformat())
        desired[payload["_key"]] = payload

    def register(model, name, description, identity=None):
        node = graph.put_entity(model(
            key=architecture_key("memorygraphmcp-inventory", project, identity or name),
            name=name, description=description,
        ))
        link(project, node.key, "has_project_member")
        return node.key

    api = register(RuntimeComponent, "MemoryGraphMCP API", "HTTP and MCP application server.")
    db = register(RuntimeComponent, "ArangoDB", "Stores project records, links and event history.")
    keycloak = register(RuntimeComponent, "Keycloak", "Issues identity and project-access claims.")
    worker = register(RuntimeComponent, "Capture worker", "Runs within the API and processes capture streams.")
    review = register(RuntimeComponent, "Review UI", "Browser interface and reverse proxy for the API.")
    ollama = register(RuntimeComponent, "Ollama", "Generates embeddings for the local API.")
    link(review, api, "depends_on")
    if settings.embedding_provider == "ollama":
        link(api, ollama, "depends_on")
    link(api, db, "depends_on")
    link(api, keycloak, "depends_on")
    link(api, worker, "defines")
    link(worker, db, "depends_on")

    endpoint_count = 0
    if openapi:
        for path, operations in openapi["paths"].items():
            for method in operations.keys() & {"get", "post", "put", "patch", "delete", "head", "options"}:
                name = f"{method.upper()} {path}"
                existing = next((node for node in scoped if node.entity_type == "ApiEndpoint" and node.name == name
                                 and node.repository_key == repository), None)
                if existing:
                    link(api, existing.key, "defines")
                else:
                    node = graph.put_entity(ApiEndpoint(
                        key=architecture_key("memorygraphmcp-openapi", project, method, path),
                        name=name, method=method.upper(), path=path,
                        description="Observed in the deployed MemoryGraphMCP OpenAPI document.",
                    ))
                    link(api, node.key, "defines")
                    link(project, node.key, "has_project_member")
                endpoint_count += 1

    collection_names = {
        "ArangoArchitectureRepository": (
            settings.arango_architecture_entities_collection,
            settings.arango_architecture_edges_collection,
            settings.arango_architecture_events_collection,
        ),
        "ArangoMemoryRepository": (
            settings.arango_documents_collection, settings.arango_edges_collection,
            settings.arango_vectors_collection, settings.arango_architecture_entities_collection,
            settings.arango_architecture_edges_collection,
        ),
    }
    collections = {}
    for adapter, names in collection_names.items():
        for name in names:
            if not database.has_collection(name):
                continue
            if name not in collections:
                collections[name] = register(
                    DatabaseCollection, name, f"Collection in the configured ArangoDB database {settings.arango_database}.",
                )
                link(db, collections[name], "defines")
            if adapter in adapters:
                link(adapters[adapter].key, collections[name], "persists_to")

    isolation = "tests/test_project_boundaries_live.py"
    for identity, name, rule, enforcement in (
        ("project-isolation", "Project data isolation",
         "Project-scoped HTTP and MCP requests must honor verified project grants.", "enforced"),
        ("retention-holds", "Protection of records under retention holds",
         "A retention hold or evidence relationship protects an observation from expiry; deletion remains disabled.",
         "partially_enforced"),
    ):
        key = architecture_key("memorygraphmcp-inventory", project, identity)
        graph.save_architectural_constraint(ConstraintInput(
            key=key, name=name, rule=rule, scope="MemoryGraphMCP project data",
            authority="Deployed code and required GitHub Tests", enforcement_status=enforcement,
            constrained_entity_keys=[api], test_suite_keys=[suites[isolation]] if isolation in suites else [],
        ))
        link(project, key, "has_project_member")

    graph.save_project_goal(Goal(
        key=architecture_key("memorygraphmcp-inventory", project, "verified-retention"),
        name="Make project retention verifiable", project_key=project,
        description="Validate hold protection and restore behavior before enabling automatic deletion.",
    ))
    register(Risk, "Unattributed identity-provider audit events",
             "Keycloak grant changes require an authorized, project-attributed feed before audit export.")
    register(DomainConcept, "Retention hold",
             "A protection that keeps a record from becoming eligible for expiry.")

    runs = list(database.aql.execute(
        """FOR event IN @@events
            FILTER event.event_type == "test.run.finished" AND event.project_key == @project
            FILTER event.payload.repository_key == @repository
            RETURN {key: event._key, payload: event.payload}""",
        bind_vars={"@events": graph._events, "project": project, "repository": repository},
    ))
    for row in runs:
        graph.put_test_run(TestRun.model_validate(row["payload"]))
    deployments = 0
    deployed_revisions = set()
    for item in scoped:
        if item.entity_type != "Task" or item.status != "done":
            continue
        task = graph.read_entity(item.key)
        if (not isinstance(task, Task) or task.status != "done" or task.ended_at is None
                or task.metadata.get("workspace_project") != project):
            continue
        completion = task.metadata.get("task_completion", {})
        for item in completion.get("commits", []):
            commit = TaskCommit.model_validate(item)
            if commit.delivery != "deployed" or commit.repository_key != repository:
                continue
            deployed_revisions.add(commit.sha)
            matching_runs = [row["payload"] for row in runs if row["payload"]["commit"] == commit.sha]
            with graph._transaction() as tx:
                deployment = workspace.record_deployment(tx, project, task.key, commit, matching_runs, task.ended_at)
                if commit.sha == verified_revision:
                    for component in (api, review):
                        workspace.link(tx, deployment.key, component, "deploys", task.ended_at)
            deployments += 1
    # Reconcile in one transaction. A refresh without OpenAPI leaves endpoint evidence intact.
    scoped_keys = {project, *(node.key for node in scoped), *(edge["source_key"] for edge in desired.values()),
                   *(edge["target_key"] for edge in desired.values())}
    with graph._transaction() as tx:
        edges = tx.collection(graph._edges)
        nodes = tx.collection(graph._entities)
        for payload in desired.values():
            previous = edges.get(payload["_key"])
            if previous:
                payload["created_at"] = previous["created_at"]
            edges.insert(payload, overwrite_mode="replace")
        for source in (owner, "memorygraphmcp-inventory"):
            for edge in edges.find({"source": source}):
                if edge["_key"] in desired:
                    continue
                if source != owner and not {edge["source_key"], edge["target_key"]} <= scoped_keys:
                    continue
                if openapi is None and any(
                    (nodes.get(edge[field]) or {}).get("entity_type") == "ApiEndpoint"
                    for field in ("source_key", "target_key")
                ):
                    continue
                edges.delete(edge["_key"])
    if backfill_ci:
        if (settings.ci_project_key, settings.ci_repository_key) != (project, repository):
            raise ValueError("The configured CI project and repository must match the refresh scope")
        for revision in sorted(deployed_revisions):
            asyncio.run(pull_test_runs(settings, graph, revision=revision))
    return {"collections": len(collections), "adapters": sorted(adapters),
            "test_runs": len(runs), "deployments": deployments, "openapi_operations": endpoint_count}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--openapi", type=Path, help="OpenAPI JSON from the running API")
    parser.add_argument("--verified-revision", help="Exact revision independently verified in both running images")
    parser.add_argument("--backfill-ci", action="store_true", help="Look up CI for recorded deployment revisions")
    args = parser.parse_args()
    openapi = json.loads(args.openapi.read_text()) if args.openapi else None
    print(refresh(args.project, args.repository, get_settings(), openapi, args.verified_revision, args.backfill_ci))
