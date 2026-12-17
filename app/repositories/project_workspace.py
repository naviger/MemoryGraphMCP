"""Transactional writes for project work and task executions."""

import json
import re
from hashlib import sha256
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit
from uuid import uuid4

from pydantic import TypeAdapter, ValidationError

from app.auth.project_access import current_project_access
from app.domain.architecture import (
    Agent,
    ArchitectureLink,
    Artifact,
    CodeRevision,
    Constraint,
    Deployment,
    Execution,
    Goal,
    Observation,
    Risk,
    Task,
    architecture_key,
)
from app.domain.audit_export import build_audit_bundle
from app.domain.delivery_evidence import DeploymentReceiptInput
from app.domain.exceptions import ArchitectureGraphError
from app.domain.execution_usage import ExecutionAttempt, ExecutionUsage
from app.domain.project_workspace import (
    AgentArtifact,
    AgentResult,
    ConformanceFinding,
    FindingTaskSummary,
    ProjectTaskCreate,
    ProjectTaskDetail,
    ProjectTaskPage,
    ProjectTaskPatch,
    ProjectTaskRecord,
    StartExecution,
    TaskBlocker,
    TaskCIEvidence,
    TaskCommitEvidence,
    TaskCompletionEvidence,
    TaskEdit,
    TaskHistoryEntry,
    TaskWorkspaceDetail,
    TaskMove,
    TaskUpdate,
    WorkDraft,
)
from app.domain.task_completion_review import (
    CompletionCI, CompletionDeployment, CompletionIssue, CompletionRepository, TaskCompletionReview,
    assess_completion, declared_prerequisite_keys,
)
from app.domain.repair_contract import TestPath


class ProjectWorkspaceRepository:
    def __init__(self, graph, configured_issue_tasks=None):
        self.graph = graph
        self.configured_issue_tasks = configured_issue_tasks or {}

    def entities(self, project, include_details=True):
        return self.graph.project_scope(project, strict_scope=True, include_details=include_details).entities

    def task_blockers(self, project, task_keys, *, dependents=None):
        rows = self.graph._database().aql.execute(
            """
            WITH @@nodes
            FOR task_key IN @dependents
                LET blockers = (
                    FOR blocker, edge IN 1..1 OUTBOUND CONCAT(@collection, "/", task_key) @@edges
                        FILTER edge.relationship_type == "blocked_by" AND blocker.entity_type == "Task"
                        RETURN DISTINCT blocker._key
                )
                FILTER LENGTH(blockers) > 0
                LET visible = (
                    FOR key IN blockers
                        FILTER key IN @task_keys
                        LET blocker = DOCUMENT(@collection, key)
                        FILTER blocker.metadata.workspace_project == null OR blocker.metadata.workspace_project == @project
                        SORT LOWER(blocker.name), key
                        RETURN key
                )
                RETURN {task_key, keys: visible, unavailable: LENGTH(visible) != LENGTH(blockers)}
            """,
            bind_vars={"@nodes": self.graph._entities, "@edges": self.graph._edges,
                       "collection": self.graph._entities, "project": project, "task_keys": task_keys,
                       "dependents": task_keys if dependents is None else dependents},
        )
        return {row["task_key"]: {"keys": row["keys"], "unavailable": row["unavailable"]} for row in rows}

    def audit_export(self, project, window, actor):
        request_id = uuid4().hex
        try:
            events = self.graph.project_audit_events(project, window.start, window.end)
            bundle = build_audit_bundle(project, window, events)
        except ArchitectureGraphError:
            self.graph.record_audit_export(project, window, actor, request_id, "failed")
            raise
        self.graph.record_audit_export(project, window, actor, request_id, "generated", len(events))
        return bundle, len(events)

    def retention_report(self, project, *, status, offset, limit):
        return self.graph.project_retention_report(project, status=status, offset=offset, limit=limit)

    def task(self, project, key):
        if not any(
            node.key == key and node.entity_type == "Task"
            for node in self.entities(project, include_details=False)
        ):
            raise ArchitectureGraphError("Task is outside this project")
        task = self.graph.read_entity(key)
        if not isinstance(task, Task):
            raise ArchitectureGraphError("Task no longer exists")
        return task

    def put(self, tx, node):
        tx.collection(self.graph._entities).insert(
            self.graph._entity_payload(node),
            overwrite_mode="replace",
        )

    def link(self, tx, left, right, kind, now):
        document = self.graph._edge_payload(
            ArchitectureLink(
                source_key=left,
                target_key=right,
                relationship_type=kind,
                source="project-workspace",
            ),
            now.isoformat(),
        )
        tx.collection(self.graph._edges).insert(document, overwrite_mode="ignore")

    @staticmethod
    def _task_fingerprint(value):
        return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    def _task_record(self, task: Task) -> ProjectTaskRecord:
        return ProjectTaskRecord(
            task=task.model_copy(update={"metadata": {}}),
            version=self._task_fingerprint(task.model_dump(mode="json")),
            acceptance_criteria=task.metadata.get("acceptance_criteria", []),
        )

    def list_project_tasks(self, project, status, owner, after, limit):
        rows = self.graph._database().aql.execute(
            """
            WITH @@nodes
            FOR task, membership IN 1..1 ANY @root @@edges
                FILTER membership.relationship_type IN ["defines", "related_to", "references", "belongs_to_project"]
                FILTER task.entity_type == "Task"
                FILTER @status == null OR task.status == @status OR (@status == "open" AND task.status == null)
                FILTER @owner == null OR task.owner == @owner
                FILTER @after == null OR task._key > @after
                COLLECT key = task._key
                LET item = DOCUMENT(@collection, key)
                LET projects = (
                    FOR root, edge IN 1..1 ANY item._id @@edges
                        FILTER edge.relationship_type IN ["defines", "related_to", "references", "belongs_to_project"]
                        FILTER root.entity_type == "Project"
                        RETURN DISTINCT root._id
                )
                FILTER projects == [@root]
                SORT key
                LIMIT @limit
                RETURN item
            """,
            bind_vars={"@nodes": self.graph._entities, "@edges": self.graph._edges,
                       "root": f"{self.graph._entities}/{project}", "collection": self.graph._entities,
                       "status": status, "owner": owner, "after": after, "limit": limit + 1},
        )
        items = [self._task_record(Task.model_validate(row)) for row in rows]
        return ProjectTaskPage(items=items[:limit], next_after=items[limit - 1].task.key if len(items) > limit else None)

    def get_project_task(self, project, key):
        task = self.task(project, key)
        if self.task_project(key) != project:
            raise ArchitectureGraphError("Task is outside this project")
        db = self.graph._database()
        nodes, edges = db.collection(self.graph._entities), db.collection(self.graph._edges)
        associations = {}
        for kind, entity_type in (("supports_goal", "Goal"), ("blocked_by", "Task")):
            associations[kind] = sorted({
                edge["target_key"] for edge in edges.find({"source_key": key, "relationship_type": kind})
                if self.graph._direct_projects(nodes, edges, edge["target_key"]) == {project}
                and (nodes.get(edge["target_key"]) or {}).get("entity_type") == entity_type
            })
        return ProjectTaskDetail(
            **self._task_record(task).model_dump(), goal_keys=associations["supports_goal"],
            dependency_keys=associations["blocked_by"], completion=self.task_completion_evidence(task),
        )

    def create_project_task(self, project, draft: ProjectTaskCreate, actor):
        task = self.create(project, WorkDraft(kind="Task", name=draft.name, description=draft.description),
                           actor, native=draft)
        return self._task_record(task)

    def create(self, project, draft: WorkDraft, actor: str, *, native: ProjectTaskCreate | None = None):
        now = datetime.now(UTC)
        base = dict(
            key=architecture_key("workspace", project, uuid4().hex),
            name=draft.name,
            description=draft.description,
            metadata={"workspace_project": project, "created_by": actor},
        )
        if draft.kind == "Constraint":
            if not draft.scope or not draft.authority:
                raise ArchitectureGraphError("Constraints require both scope and authority")
            base["constrained_entity_keys"] = [project]
            node = Constraint(
                **base,
                rule=draft.description,
                scope=draft.scope,
                authority=draft.authority,
                enforcement_status="proposed",
            )
        elif draft.kind == "Goal":
            node = Goal(**base, project_key=project)
        else:
            node = Task(**base, created_at=now) if draft.kind == "Task" else Risk(**base)
        with self.graph._transaction() as tx:
            nodes = tx.collection(self.graph._entities)
            edges = tx.collection(self.graph._edges)
            self.graph._require_entity_type(nodes, project, "Project")
            if native is not None:
                key = architecture_key("native-task", project, native.idempotency_key)
                fields = native.model_dump(mode="json", exclude={"idempotency_key"})
                if native.priority is None:
                    fields.pop("priority")  # Keep prior creation requests replayable.
                fingerprint = self._task_fingerprint(fields)
                if existing := nodes.get(key):
                    if (existing.get("metadata", {}).get("create_request") != fingerprint
                            or self.graph._direct_projects(nodes, edges, key) != {project}):
                        raise ArchitectureGraphError("Creation key is already in use. Retry the original request or use a new key.")
                    return Task.model_validate(existing)
                if native.goal_key:
                    self._require_project_task_target(nodes, edges, project, native.goal_key, "Goal")
                if native.priority is not None and key in self.configured_issue_tasks.get(project, ()):
                    raise ArchitectureGraphError("Priority is managed by the linked GitHub issue. Change its priority label in GitHub.")
                node.key = key
                node.priority = native.priority
                node.metadata.update(create_request=fingerprint, acceptance_criteria=native.acceptance_criteria)
            self.put(tx, node)
            self.link(tx, project, node.key, "has_project_member", now)
            if native and native.goal_key:
                self.link(tx, node.key, native.goal_key, "supports_goal", now)
            if draft.kind == "Constraint":
                self.link(tx, node.key, project, "constrains", now)
        return node

    def conformance_findings(self, project: str) -> list[ConformanceFinding]:
        return [finding for finding in self.project_findings(project) if finding.category == "adr"]

    def project_findings(self, project: str) -> list[ConformanceFinding]:
        return self._project_findings(self.graph._database(), project)

    def finding_task_summaries(self, project: str, task_keys: list[str]) -> dict[str, FindingTaskSummary]:
        tasks = {item.key: item for item in self.entities(project, False) if item.entity_type == "Task"}
        assigned = [key for key in task_keys if key in tasks]
        blockers_by_task = self.task_blockers(project, list(tasks), dependents=assigned) if assigned else {}
        summaries = {}
        for key in assigned:
            task = tasks[key]
            blockers = blockers_by_task.get(key, {"keys": [], "unavailable": False})
            summaries[key] = FindingTaskSummary(
                name=task.name, status=task.status or "open", owner=task.owner, priority=task.priority,
                blockers=[
                    TaskBlocker(key=blocker, name=tasks[blocker].name, status=tasks[blocker].status or "open")
                    for blocker in blockers["keys"] if tasks[blocker].status != "done"
                ],
                unavailable_blockers=blockers["unavailable"],
            )
        return summaries

    def _project_findings(self, db, project: str) -> list[ConformanceFinding]:
        rows = db.aql.execute(
            """
            WITH @@nodes
            LET task_assignments = (
                FOR task, membership IN 1..1 ANY @project_id @@edges
                    FILTER task.entity_type == "Task" AND task.metadata.workspace_project == @project
                        AND membership.relationship_type IN ["defines", "belongs_to_project", "related_to", "references"]
                    FILTER LENGTH(
                        FOR owner, edge IN 1..1 ANY task._id @@edges
                            FILTER owner.entity_type == "Project" AND owner._id != @project_id
                                AND edge.relationship_type IN ["defines", "belongs_to_project", "related_to", "references"]
                            LIMIT 1 RETURN 1
                    ) == 0
                    LET grouped = task.metadata.project_findings
                    FOR key IN UNION(IS_ARRAY(grouped) ? grouped : [], [task.metadata.conformance_finding])
                        FILTER IS_STRING(key)
                        COLLECT finding_key = key AGGREGATE task_key = MIN(task._key)
                        RETURN {finding_key, task_key}
            )
            LET assigned_tasks = ZIP(task_assignments[*].finding_key, task_assignments[*].task_key)
            FOR finding, membership IN 1..1 ANY @project_id @@edges
                FILTER finding.entity_type == "Observation" AND finding.kind == "finding"
                    AND finding.source IN ["adr-conformance-audit", "project-quality-audit"]
                    AND finding.index_state != "stale"
                    AND (finding.metadata.capture_project == null OR finding.metadata.capture_project == @project)
                    AND membership.relationship_type IN ["belongs_to_project", "related_to"]
                COLLECT finding_key = finding._key
                LET finding = DOCUMENT(@@nodes, finding_key)
                FILTER LENGTH(
                    FOR owner, edge IN 1..1 ANY finding._id @@edges
                        FILTER owner.entity_type == "Project" AND owner._id != @project_id
                            AND edge.relationship_type IN ["defines", "belongs_to_project", "related_to", "references"]
                        LIMIT 1 RETURN 1
                ) == 0
                LET decisions = (
                    FOR adr, subject IN 1..1 OUTBOUND finding._id @@edges
                        FILTER subject.relationship_type == "about" AND adr.entity_type == "ADR"
                            AND adr.index_state != "stale"
                        FILTER LENGTH(
                            FOR owner, edge IN 1..1 ANY adr._id @@edges
                                FILTER owner._id == @project_id
                                    AND edge.relationship_type IN ["defines", "belongs_to_project", "related_to", "references"]
                                LIMIT 1 RETURN 1
                        ) > 0
                        SORT adr._key
                        RETURN DISTINCT {key: adr._key, name: adr.name}
                )
                LET is_adr = finding.source == "adr-conformance-audit"
                FILTER !is_adr OR LENGTH(decisions) == 1
                LET adr = FIRST(decisions)
                SORT finding.timestamp DESC, finding_key
                RETURN {key: finding_key, name: finding.name, summary: finding.summary, category: is_adr ? "adr" : "project",
                    adr_key: adr.key, adr_name: adr.name, evidence: NOT_NULL(finding.evidence, []),
                    task_key: assigned_tasks[finding_key]}
            """,
            bind_vars={"@nodes": self.graph._entities, "@edges": self.graph._edges,
                       "project_id": f"{self.graph._entities}/{project}", "project": project},
        )
        return [ConformanceFinding.model_validate(row) for row in rows]

    def create_conformance_task(self, project: str, finding_key: str, actor: str) -> Task:
        return self.create_finding_task(project, [finding_key], None, actor)

    def create_finding_task(self, project: str, finding_keys: list[str], title: str | None, actor: str) -> Task:
        now = datetime.now(UTC)
        keys = sorted(finding_keys)
        key = architecture_key("conformance-task", project, *keys)
        with self.graph._transaction() as tx:
            nodes = tx.collection(self.graph._entities)
            edges = tx.collection(self.graph._edges)
            scoped = {finding.key: finding for finding in self._project_findings(tx, project)}
            if any(k not in scoped or self.graph._direct_projects(nodes, edges, k) != {project} for k in keys):
                raise ArchitectureGraphError("A finding is outside this project or no longer available")
            findings = [scoped[k] for k in keys]
            existing = nodes.get(key)
            if existing:
                metadata = existing.get("metadata", {})
                if (existing["entity_type"] != "Task"
                        or (metadata.get("project_findings") != keys and [metadata.get("conformance_finding")] != keys)
                        or self.graph._direct_projects(nodes, edges, key) != {project}):
                    raise ArchitectureGraphError("The findings' task could not be verified")
            elif len(findings) == 1 and findings[0].task_key:
                existing = nodes.get(findings[0].task_key)
                if not existing or self.graph._direct_projects(nodes, edges, existing["_key"]) != {project}:
                    raise ArchitectureGraphError("The findings' task could not be verified")
            if existing:
                for finding in findings:
                    self.link(tx, existing["_key"], finding.key, "references", now)
                return Task.model_validate(existing)
            if any(finding.task_key for finding in findings):
                raise ArchitectureGraphError("A finding already has a task. Refresh and review the remaining findings.")
            description = []
            for finding in findings:
                details = f"{finding.summary if len(findings) == 1 else finding.summary[:650]}\n\n"
                details += f"[Finding](/entities/{finding.key}?project={project})"
                if finding.adr_key:
                    details += f" · [ADR](/entities/{finding.adr_key}?project={project})"
                description.append(details)
            task = Task(
                key=key, name=title or findings[0].name, created_at=now, description="\n\n".join(description),
                metadata={"workspace_project": project, "created_by": actor, "project_findings": keys},
            )
            self.put(tx, task)
            self.link(tx, project, key, "has_project_member", now)
            for target in {target for finding in findings for target in (finding.key, finding.adr_key) if target}:
                self.link(tx, key, target, "references", now)
            return task

    def observation(self, tx, project, task, summary, evidence, actor, related, now, identity,
                    completion=None):
        key = architecture_key("workspace-outcome", project, task.key, identity)
        metadata = {"capture_project": project, "workspace_project": project}
        if completion:
            metadata["task_completion"] = completion
        observation = Observation(
            key=key,
            name=f"Task outcome: {task.name}"[:500],
            source="project-workspace",
            summary=summary,
            confidence=1,
            timestamp=now,
            recorded_by=actor,
            evidence=[item[:1200] for item in evidence[:50]],
            related_entity_keys=list(dict.fromkeys([task.key, *related])),
            metadata=metadata,
        )
        self.put(tx, observation)
        self.link(tx, project, key, "has_project_member", now)
        self.link(tx, task.key, key, "produced", now)
        self.link(tx, key, task.key, "about", now)
        for target in dict.fromkeys(related):
            self.link(tx, key, target, "references", now)
        return key

    def _task_in_transaction(self, tx, project, task):
        nodes = tx.collection(self.graph._entities)
        row = self.graph._require_entity_type(nodes, task.key, "Task")
        if self.graph._direct_projects(nodes, tx.collection(self.graph._edges), task.key) != {
            project
        }:
            raise ArchitectureGraphError("Task must belong exclusively to this project")
        return Task.model_validate(row)

    def task_project(self, key):
        database = self.graph._database()
        owners = self.graph._direct_projects(
            database.collection(self.graph._entities), database.collection(self.graph._edges), key,
        )
        return next(iter(owners)) if len(owners) == 1 else None

    def task_workspace_detail(self, project, key, can_write):
        items = {item.key: item for item in self.entities(project, False) if item.entity_type == "Task"}
        if key not in items or self.task_project(key) != project:
            raise ArchitectureGraphError("Task is outside this project")
        task = self.graph.read_entity(key)
        if not isinstance(task, Task):
            raise ArchitectureGraphError("Task is unavailable")
        blockers = self.task_blockers(project, list(items), dependents=[key]).get(key, {"keys": [], "unavailable": False})
        history = [TaskHistoryEntry.model_validate(entry) for entry in task.metadata.get("task_history", [])]
        recorded = {entry.timestamp for entry in history}
        milestones = [(task.created_at, "Task created"), (task.started_at, "Work started"),
                      (task.ended_at, "Task completed" if task.status == "done" else "Task cancelled")]
        history.extend(TaskHistoryEntry(timestamp=when, label=label)
                       for when, label in milestones if when and when not in recorded)
        database = self.graph._database()
        tracker = database.aql.execute(
            """
            FOR event IN @@events
                FILTER event.project_key == @project AND event.task_key == @task AND event.outcome == "applied"
                FILTER event.event_type IN ["task.upserted", "task.completed"]
                SORT DATE_TIMESTAMP(event.occurred_at) DESC, event._key DESC
                LIMIT 30
                RETURN {timestamp: event.occurred_at,
                        label: event.event_type == "task.completed" ? "Tracker completed task" : "Tracker updated task"}
            """,
            bind_vars={"@events": self.graph._events, "project": project, "task": key},
        )
        history.extend(TaskHistoryEntry.model_validate(entry) for entry in tracker)
        usage = self._usage(database, project, key)
        return TaskWorkspaceDetail(
            blockers=[{"key": item, "name": items[item].name, "status": items[item].status or "open"}
                      for item in blockers["keys"]],
            unavailable_blockers=blockers["unavailable"],
            can_change_state=bool(can_write and task.status != "done" and not task.metadata.get("active_execution")),
            history=sorted(history, key=lambda item: item.timestamp, reverse=True)[:50],
            tokens=usage["tokens"], attempts_with_usage=usage["measured"], attempts_without_usage=usage["unknown"],
            priced_attempts=usage["priced"], estimated_cost_usd=usage["estimated_cost"],
        )

    def task_edit_project(self, key):
        database = self.graph._database()
        nodes = database.collection(self.graph._entities)
        row = nodes.get(key)
        if (not row or row.get("entity_type") != "Task" or row.get("status", "open") not in {"open", "in_progress"}
                or (row.get("metadata") or {}).get("active_execution")):
            return None
        owners = self.graph._direct_projects(nodes, database.collection(self.graph._edges), key)
        return next(iter(owners)) if len(owners) == 1 else None

    @staticmethod
    def _task_history(task, event):
        entries = [*task.metadata.get("task_history", []), event.model_dump(mode="json")]
        return {**task.metadata, "task_history": entries[-50:]}

    def edit_task(self, project, key, edit: TaskEdit, actor=None):
        with self.graph._transaction() as tx:
            nodes = tx.collection(self.graph._entities)
            row = self.graph._require_entity_type(nodes, key, "Task")
            if self.graph._direct_projects(nodes, tx.collection(self.graph._edges), key) != {project}:
                raise ArchitectureGraphError("Task is outside this project")
            task = Task.model_validate(row)
            if task.status not in {"open", "in_progress"} or task.metadata.get("active_execution"):
                raise ArchitectureGraphError("Only open or in-progress tasks without an active execution can be edited")
            fields = edit.model_dump()
            if all(getattr(task, name) == value for name, value in fields.items()):
                return task
            now = datetime.now(UTC)
            updated = task.model_copy(update={
                **fields, "updated_at": now,
                "metadata": self._task_history(task, TaskHistoryEntry(timestamp=now, label="Task edited", actor=actor)),
            })
            self.put(tx, updated)
        return updated

    def _require_project_task_target(self, nodes, edges, project, key, kind):
        if self.graph._direct_projects(nodes, edges, key) != {project}:
            raise ArchitectureGraphError(f"Choose a {kind.lower()} linked directly to this project.")
        self.graph._require_entity_type(nodes, key, kind)

    def patch_project_task(self, project, key, patch: ProjectTaskPatch, actor):
        task = self.task(project, key)
        changes = patch.model_dump(exclude_unset=True, exclude={"version", "dependency_keys", "acceptance_criteria", "status"})
        now = datetime.now(UTC)
        changes_priority = "priority" in changes
        # Check the journal in the same transaction so issue linking cannot race the priority write.
        with self.graph._transaction(with_events=changes_priority, write_edges=changes_priority) as tx:
            task = self._task_in_transaction(tx, project, task)
            if self._task_record(task).version != patch.version:
                raise ArchitectureGraphError("Task version changed. Read the task and retry with its current version.")
            if task.status == "done" or task.metadata.get("active_execution"):
                raise ArchitectureGraphError("Completed tasks and tasks with an active execution are read-only.")
            if task.status == "cancelled" and patch.status != "open":
                raise ArchitectureGraphError("Reopen a cancelled task before editing it.")
            if changes_priority and (
                key in self.configured_issue_tasks.get(project, ())
                or any(tx.collection(self.graph._events).find({
                    "event_type": "github_issue_link", "project_key": project, "task_key": key,
                }, limit=1))
            ):
                raise ArchitectureGraphError("Priority is managed by the linked GitHub issue. Change its priority label in GitHub.")
            if patch.status and patch.status != task.status:
                changes.update(task.status_changes(patch.status, now))
            metadata = self._task_history(task, TaskHistoryEntry(timestamp=now, label="Task updated", actor=actor))
            if patch.acceptance_criteria is not None:
                metadata["acceptance_criteria"] = patch.acceptance_criteria
            if patch.dependency_keys is not None:
                self._replace_task_dependencies(tx, project, key, patch.dependency_keys, now)
            updated = task.model_copy(update={**changes, "metadata": metadata})
            self.put(tx, updated)
        return self._task_record(updated)

    def _replace_task_dependencies(self, tx, project, key, dependencies, now):
        nodes = tx.collection(self.graph._entities)
        edges = tx.collection(self.graph._edges)
        for dependency in dependencies:
            self._require_project_task_target(nodes, edges, project, dependency, "Task")
        pending = set(dependencies)
        checked = set()
        while pending:
            dependency = pending.pop()
            if dependency == key:
                raise ArchitectureGraphError("Dependencies cannot contain a cycle.")
            if dependency in checked or self.graph._direct_projects(nodes, edges, dependency) != {project}:
                continue
            checked.add(dependency)
            pending.update(
                edge["target_key"] for edge in edges.find({"source_key": dependency, "relationship_type": "blocked_by"})
            )
        for edge in edges.find({"source_key": key, "relationship_type": "blocked_by"}):
            if edge["target_key"] not in dependencies:
                edges.delete(edge["_key"])
        for dependency in dependencies:
            self.link(tx, key, dependency, "blocked_by", now)

    def task_update(self, project, key, update: TaskUpdate, actor: str):
        task = self.task(project, key)
        if update.status == "done" and not update.outcome:
            raise ArchitectureGraphError("Record an outcome before completing a task")
        source_keys = {
            repo.key for repo in self.graph.project_source_repositories(project)
        } if update.commits else set()
        if any(commit.repository_key not in source_keys for commit in update.commits):
            raise ArchitectureGraphError("Implementation commits must use a linked source repository")
        ci_runs = []
        for repository in source_keys:
            shas = [commit.sha for commit in update.commits if commit.repository_key == repository]
            for run in self.graph.change_test_runs(project, repository, shas).values():
                ci_runs.append(run.model_dump(mode="json", include={
                    "source", "run_id", "repository_key", "commit", "status", "finished_at",
                    "passed", "failed", "skipped", "build_status",
                }))
        completion = {
            "commits": [
                commit.model_dump(
                    mode="json", exclude=set() if commit.implemented_adr_keys else {"implemented_adr_keys"},
                )
                for commit in update.commits
            ],
            "checks": [check.model_dump(mode="json") for check in update.checks],
            "ci_runs": ci_runs,
            "evidence_gap": update.evidence_gap,
        } if update.commits or update.checks or update.evidence_gap else None
        now = datetime.now(UTC)
        with self.graph._transaction() as tx:
            task = self._task_in_transaction(tx, project, task)
            if task.metadata.get("active_execution"):
                raise ArchitectureGraphError("An execution is already active for this task")
            if task.status == update.status:
                previous = task.metadata.get("task_completion", {})
                if update.status == "done" and (
                    ("completion_outcome" in task.metadata and task.metadata["completion_outcome"] != update.outcome)
                    or any(previous.get(field) != (completion or {}).get(field)
                           for field in ("commits", "checks", "evidence_gap"))
                ):
                    raise ArchitectureGraphError("Task was already completed with different evidence")
                return task
            if task.status == "done":
                raise ArchitectureGraphError("Completed tasks are read-only")
            if update.status == "done":
                latest = task.metadata.get("latest_execution")
                row = tx.collection(self.graph._entities).get(latest) if latest else None
                related = (
                    [latest]
                    if row and row.get("project_key") == project and row.get("task_key") == key
                    else []
                )
                nodes = tx.collection(self.graph._entities)
                evidence = [f"Outcome recorded by {actor}"]
                evidence.extend(f"GitHub Actions attempt {run['run_id']}" for run in ci_runs)
                for commit in update.commits:
                    capture_key = architecture_key(
                        "capture", project, "commit", f"{commit.repository_key}:{commit.sha}",
                    )
                    edges = tx.collection(self.graph._edges)
                    for adr_key in commit.implemented_adr_keys:
                        adr = self.graph._require_entity_type(nodes, adr_key, "ADR")
                        if not adr.get("memory_key") or self.graph._direct_projects(nodes, edges, adr_key) != {project}:
                            raise ArchitectureGraphError("Implementation ADRs must be linked directly to this project")
                        related.append(adr_key)
                    if commit.delivery == "deployed":
                        self.record_deployment(tx, project, key, commit, ci_runs, now)
                    captured = nodes.get(capture_key)
                    if (captured and captured["entity_type"] == "Observation"
                            and captured.get("metadata", {}).get("capture_project") == project):
                        related.append(capture_key)
                    evidence.append(f"Implementation commit {commit.sha} in repository {commit.repository_key}")
                outcome_key = self.observation(
                    tx, project, task, update.outcome, evidence, actor, related, now, uuid4().hex,
                    completion=completion,
                )
            changes = task.status_changes(update.status, now)
            labels = {"open": "Open", "in_progress": "In progress", "done": "Completed", "cancelled": "Cancelled"}
            event = TaskHistoryEntry(timestamp=now, label=f"State changed to {labels[update.status]}", actor=actor)
            changes["metadata"] = self._task_history(task, event)
            if update.status == "done":
                changes["metadata"].update(completion_outcome=update.outcome, completion_observation=outcome_key)
            if completion:
                changes["metadata"]["task_completion"] = completion
            task = task.model_copy(update=changes)
            self.put(tx, task)
        return task

    def record_deployment(self, tx, project, task_key, commit, ci_runs, verified_at):
        deployment = Deployment(
            key=architecture_key("deployment", project, task_key, commit.repository_key, commit.sha),
            name=f"Verified deployment · {commit.sha[:12]}", project_key=project,
            revision=CodeRevision(repository_key=commit.repository_key, commit=commit.sha),
            evidence_url=str(commit.delivery_url), verified_at=verified_at,
        )
        self.graph.put_delivery_node(tx, deployment, commit.repository_key, verified_at)
        self.link(tx, task_key, deployment.key, "produced", verified_at)
        nodes = tx.collection(self.graph._entities)
        for run in ci_runs:
            if run["repository_key"] != commit.repository_key or run["commit"] != commit.sha:
                continue
            run_key = architecture_key(
                "test-run", run["source"], run["repository_key"], run["run_id"],
            )
            if run["status"] == "passed" and run.get("revision_basis") != "pr_head" and nodes.get(run_key):
                self.link(tx, deployment.key, run_key, "validated_by", verified_at)

        return deployment

    def record_deployment_receipt(self, receipt: DeploymentReceiptInput) -> Deployment:
        project = receipt.project_key
        repository = receipt.revision.repository_key
        if repository not in {node.key for node in self.graph.project_source_repositories(project)}:
            raise ArchitectureGraphError("The source repository must belong to the receipt project")
        components = sorted(receipt.components, key=lambda item: item.component_key)
        key = architecture_key(
            "deployment-receipt", project, repository, receipt.revision.commit, receipt.environment,
            *(f"{item.component_key}:{item.container_id}:{item.image_id}" for item in components),
        )
        deployment = Deployment(
            key=key, name=f"Deployment receipt · {receipt.revision.commit[:12]}",
            project_key=project, revision=receipt.revision, verified_at=receipt.verified_at,
            environment=receipt.environment, component_receipts=components,
        )
        with self.graph._transaction() as tx:
            nodes = tx.collection(self.graph._entities)
            edges = tx.collection(self.graph._edges)
            for item in components:
                self.graph._require_entity_type(nodes, item.component_key, "RuntimeComponent")
                if self.graph._direct_projects(nodes, edges, item.component_key) != {project}:
                    raise ArchitectureGraphError("Each component must belong exclusively to the receipt project")
            previous = nodes.get(key)
            if previous:
                deployment = Deployment.model_validate(previous)
                observed = {item.component_key: item for item in components}
                for item in deployment.component_receipts:
                    inventory = observed[item.component_key].inventory
                    if inventory is None:
                        continue
                    if item.inventory and item.inventory.sbom_sha256 != inventory.sbom_sha256:
                        raise ArchitectureGraphError("This receipt already has a different SBOM for that image")
                    if item.inventory is None:
                        item.inventory = inventory
            self.graph.put_delivery_node(tx, deployment, repository, deployment.verified_at)
            for item in components:
                self.link(tx, deployment.key, item.component_key, "deploys", deployment.verified_at)
            passing_runs = tx.aql.execute(
                """FOR node IN @@nodes
                   FILTER node.entity_type == "TestRun" AND node.project_key == @project
                   FILTER node.revision.repository_key == @repository AND node.revision.commit == @revision
                   FILTER node.status == "passed" AND node.revision_basis != "pr_head"
                   RETURN node._key""",
                bind_vars={"@nodes": self.graph._entities, "project": project, "repository": repository,
                           "revision": receipt.revision.commit},
            )
            for run_key in passing_runs:
                self.link(tx, deployment.key, run_key, "validated_by", deployment.verified_at)
        return deployment

    def review_task_completion(
        self, project: str, key: str, draft: TaskUpdate | None, can_write: bool,
    ) -> TaskCompletionReview:
        access = current_project_access.get()
        if access:
            access.require(project)
        scope = self.graph.project_scope(project, strict_scope=True, include_details=False)
        allowed = {node.key for node in scope.entities}
        task = self.graph.read_entity(key) if key in allowed else None
        if not isinstance(task, Task):
            raise ArchitectureGraphError("Task is outside this project")
        repositories = {
            repo.key: CompletionRepository(
                key=repo.key, name=repo.name,
                github_repository=repo.source_revision.github_repository if repo.source_revision else None,
            )
            for repo in self.graph.project_source_repositories(project) if repo.key in allowed
        }
        commits = draft.commits if draft else []
        if any(item.repository_key not in repositories for item in commits):
            raise ArchitectureGraphError("Implementation commits must use a linked source repository")
        revisions = [[item.repository_key, item.sha] for item in commits]
        captures = {
            (item.repository_key, item.sha): architecture_key("capture", project, "commit", f"{item.repository_key}:{item.sha}")
            for item in commits
        }
        db = self.graph._database()
        owners = self.graph._direct_projects(db.collection(self.graph._entities), db.collection(self.graph._edges), key)
        row, = db.aql.execute(
            """
            WITH @@nodes
            LET blockers = (
                FOR node, edge IN 1..1 OUTBOUND @task_id @@edges
                    FILTER edge.relationship_type == "blocked_by" AND node.entity_type == "Task"
                    RETURN DISTINCT node._key
            )
            LET prerequisite_keys = MINUS(UNION_DISTINCT(blockers, @declared), [@task])
            LET produced = (
                FOR node, edge IN 1..1 OUTBOUND @task_id @@edges
                    FILTER edge.relationship_type == "produced"
                    RETURN DISTINCT node._key
            )
            LET outcome = FIRST(
                FOR key IN produced
                    LET node = DOCUMENT(@node_collection, key)
                    FILTER node.entity_type == "Observation" AND node.metadata.workspace_project == @project
                    SORT DATE_TIMESTAMP(node.timestamp) DESC, key
                    RETURN {key, summary: node.summary}
            )
            LET execution = FIRST(
                FOR node IN @@nodes
                    FILTER node.entity_type == "Execution" AND node.project_key == @project AND node.task_key == @task
                    SORT DATE_TIMESTAMP(node.created_at) DESC, node._key
                    RETURN {key: node._key, state: node.state,
                            summary: NOT_NULL(node.failure, LAST(NOT_NULL(node.results, [])).summary)}
            )
            LET ci_runs = (
                FOR revision IN @revisions
                    FOR run IN (
                        FOR event IN @@events
                            FILTER event.event_type == "test.run.finished" AND event.project_key == @project
                            FILTER event.payload.repository_key == revision[0] AND event.payload.commit == revision[1]
                            FILTER event.payload.revision_basis != "pr_head"
                            COLLECT workflow = FIRST(SPLIT(event.payload.run_id, ":")) INTO runs = event.payload
                            LET latest = FIRST(
                                FOR attempt IN runs
                                    SORT TO_NUMBER(LAST(SPLIT(attempt.run_id, ":"))) DESC
                                    LIMIT 1
                                    RETURN attempt
                            )
                            SORT DATE_TIMESTAMP(latest.finished_at) DESC, workflow
                            LIMIT 25
                            RETURN KEEP(latest, ["repository_key", "commit", "run_id", "source", "status",
                                                 "passed", "failed", "skipped", "counts_reported", "evidence_url"])
                    ) RETURN run
            )
            LET deployment_records = (
                FOR node IN @@nodes
                    FILTER node.entity_type == "Deployment" AND node.project_key == @project
                    FILTER node.revision.repository_key IN @repositories
                    FILTER node._key IN produced OR [node.revision.repository_key, node.revision.commit] IN @revisions
                           OR node._key IN @cited_deployments OR node.evidence_url IN @cited_urls
                    SORT DATE_TIMESTAMP(node.verified_at) DESC, node._key
                    LIMIT 50
                    RETURN MERGE(KEEP(node, ["name", "environment", "verified_at", "evidence_url"]), {
                        key: node._key, repository_key: node.revision.repository_key, commit: node.revision.commit,
                        component_count: LENGTH(NOT_NULL(node.component_receipts, [])),
                        linked_to_task: node._key IN produced
                    })
            )
            LET captured = (
                FOR key IN @capture_keys
                    LET node = DOCUMENT(@node_collection, key)
                    FILTER node.entity_type == "Observation" AND node.source == "commit"
                        AND node.metadata.capture_project == @project
                    RETURN key
            )
            LET visible = (
                FOR key IN prerequisite_keys
                    FILTER key IN @allowed
                    LET node = DOCUMENT(@node_collection, key)
                    FILTER node.entity_type == "Task"
                    FILTER node.metadata.workspace_project == null OR node.metadata.workspace_project == @project
                    SORT LOWER(node.name), key
                    RETURN {key, name: node.name, status: NOT_NULL(node.status, "open"),
                            source: key IN blockers ? "graph" : "task_record"}
            )
            RETURN {
                prerequisites: visible,
                unavailable_prerequisites: LENGTH(prerequisite_keys) > LENGTH(visible),
                recorded_outcome: outcome, latest_execution: execution, ci_runs, deployment_records, captured
            }
            """,
            bind_vars={
                "@nodes": self.graph._entities, "@edges": self.graph._edges, "@events": self.graph._events,
                "node_collection": self.graph._entities, "task_id": f"{self.graph._entities}/{key}", "task": key,
                "project": project, "revisions": revisions, "allowed": sorted(allowed), "repositories": list(repositories),
                "capture_keys": list(captures.values()),
                "declared": declared_prerequisite_keys(task.description, task.metadata.get("blocked_by_task_keys")),
                "cited_deployments": [self._cited_deployment(item.delivery_url) for item in commits if item.delivery_url],
                "cited_urls": [str(item.delivery_url) for item in commits if item.delivery_url],
            },
        )
        result = TaskCompletionReview(
            can_complete=can_write and owners == {project} and task.status != "done"
            and not task.metadata.get("active_execution"),
            active_execution=bool(task.metadata.get("active_execution")),
            repositories=list(repositories.values()), prerequisites=row["prerequisites"],
            unavailable_prerequisites=row["unavailable_prerequisites"], recorded_outcome=row["recorded_outcome"],
            latest_execution=row["latest_execution"], proposed_outcome=draft.outcome if draft else None,
            checks=draft.checks if draft else [], evidence_gap=draft.evidence_gap if draft else None,
            ci_runs=[CompletionCI.model_validate(run) for run in row["ci_runs"]],
            deployments=[CompletionDeployment.model_validate(item) for item in row["deployment_records"]],
        )
        for commit in commits:
            capture = captures[commit.repository_key, commit.sha]
            captured = capture in row["captured"]
            result.commits.append(TaskCommitEvidence(
                **commit.model_dump(), repository_name=repositories[commit.repository_key].name,
                capture_status="unlinked" if captured else "awaiting_capture", capture_key=capture if captured else None,
            ))
        result.issues = assess_completion(result)
        for commit in commits:
            if commit.delivery != "deployed":
                continue
            cited_key = self._cited_deployment(commit.delivery_url)
            cited = [item for item in result.deployments if item.key == cited_key]
            if not cited:
                cited = [item for item in result.deployments if item.evidence_url == str(commit.delivery_url)]
            if cited and all((item.repository_key, item.commit) != (commit.repository_key, commit.sha) for item in cited):
                result.issues.append(CompletionIssue(kind="conflicting", message=(
                    f"The cited deployment record names a different repository or commit than {commit.sha[:12]}."
                )))
        return result

    @staticmethod
    def _cited_deployment(url):
        path = urlsplit(str(url)).path
        match = re.fullmatch(r"/entities/([a-zA-Z0-9_-]+)/?", path)
        return match[1] if match else None

    def task_completion_evidence(self, task: Task) -> TaskCompletionEvidence | None:
        if task.status != "done":
            return None
        db = self.graph._database()
        nodes = db.collection(self.graph._entities)
        edges = db.collection(self.graph._edges)
        projects = self.graph._direct_projects(nodes, edges, task.key)
        access = current_project_access.get()
        if access and not access.unrestricted:
            projects.intersection_update(access.grants)
        if len(projects) != 1:
            return None
        project, = projects
        outcomes = []
        for edge in edges.find({"source_key": task.key, "relationship_type": "produced"}):
            node = self.graph.read_entity(edge["target_key"])
            if (isinstance(node, Observation) and node.source == "project-workspace"
                    and node.metadata.get("workspace_project") == project):
                outcomes.append(node)
        outcome = max(outcomes, key=lambda item: (item.timestamp, item.key), default=None)
        evidence = outcome.metadata.get("task_completion", {}) if outcome else {}
        repositories = {repo.key: repo.name for repo in self.graph.project_source_repositories(project)}
        result = TaskCompletionEvidence(
            outcome_key=outcome.key if outcome else None,
            outcome=outcome.summary if outcome else None,
            checks=evidence.get("checks", []),
            evidence_gap=evidence.get("evidence_gap"),
        )
        for commit in evidence.get("commits", []):
            repository, sha = commit["repository_key"], commit["sha"]
            if repository not in repositories:
                continue
            capture_key = architecture_key("capture", project, "commit", f"{repository}:{sha}")
            captured = self.graph.read_entity(capture_key)
            observed = (isinstance(captured, Observation) and captured.source == "commit"
                        and captured.metadata.get("capture_project") == project)
            linked = observed and any(edges.find({
                "source_key": outcome.key, "target_key": capture_key, "relationship_type": "references",
            }, limit=1))
            decisions = {}
            for adr_key in commit.get("implemented_adr_keys", []):
                adr = nodes.get(adr_key)
                if adr and adr.get("entity_type") == "ADR" and self.graph._direct_projects(nodes, edges, adr_key) == {project}:
                    decisions[adr_key] = adr["name"]
            result.commits.append(TaskCommitEvidence(
                **commit, repository_name=repositories[repository], implementation_adr_names=decisions,
                capture_status="linked" if linked else "unlinked" if observed else "awaiting_capture",
                capture_key=capture_key if observed else None,
            ))
        for repository in dict.fromkeys(commit.repository_key for commit in result.commits):
            shas = [commit.sha for commit in result.commits if commit.repository_key == repository]
            for run in self.graph.change_test_runs(project, repository, shas).values():
                result.ci_runs.append(TaskCIEvidence.model_validate(run.model_dump()))
        if outcome is None:
            result.missing.append("No completion outcome recorded.")
        if not result.commits:
            result.missing.append("No implementation commit recorded.")
        elif any(commit.capture_status != "linked" for commit in result.commits):
            result.missing.append("One or more implementation commits have no linked capture record.")
        ran = [check for check in result.checks if check.result in {"passed", "failed"}]
        if not result.checks and not result.ci_runs:
            result.missing.append("No reported checks or matching CI results recorded.")
        elif not ran and not result.ci_runs:
            result.missing.append("All reported checks were skipped or blocked, and no matching CI run was imported.")
        if any(not check.tested_commit for check in ran):
            result.missing.append("One or more reported checks have no tested commit.")
        verified_shas = {check.tested_commit for check in ran}
        verified_shas.update(run.commit for run in result.ci_runs)
        if (ran or result.ci_runs) and any(commit.sha not in verified_shas for commit in result.commits):
            result.missing.append("One or more implementation commits have no matching check or CI result.")
        return result

    def move_task(self, project, move: TaskMove):
        if move.task_key == move.anchor_key:
            raise ArchitectureGraphError("Choose a different task as the destination")
        with self.graph._transaction() as tx:
            nodes = tx.collection(self.graph._entities)
            edges = tx.collection(self.graph._edges)
            project_id = f"{self.graph._entities}/{project}"
            task_keys = {
                edge[other]
                for endpoint, other in (("_from", "target_key"), ("_to", "source_key"))
                for edge in edges.find({endpoint: project_id})
                if edge["relationship_type"] in {"defines", "related_to", "references", "belongs_to_project"}
            }
            ordered = []
            for key in task_keys:
                row = nodes.get(key)
                if row and row["entity_type"] == "Task" and self.graph._direct_projects(
                    nodes, edges, key
                ) == {project}:
                    ordered.append(Task.model_validate(row))
            ordered.sort(key=lambda task: (task.position is None, task.position or 0, task.key))
            moving = next((task for task in ordered if task.key == move.task_key), None)
            if moving is None or not any(task.key == move.anchor_key for task in ordered):
                raise ArchitectureGraphError("Both tasks must belong exclusively to this project")
            ordered.remove(moving)
            anchor = next(index for index, task in enumerate(ordered) if task.key == move.anchor_key)
            ordered.insert(anchor + (move.placement == "after"), moving)
            positions = {}
            for index, task in enumerate(ordered, start=1):
                if task.position != index:
                    nodes.update({"_key": task.key, "position": index})
                positions[task.key] = index
        return positions

    @staticmethod
    def repair_target(review, project, task_key):
        if review.project_key != project or review.task_key != task_key or review.agent != "codex":
            raise ArchitectureGraphError("Review does not belong to this task")
        for result in reversed(review.results):
            target = result.get("reviewed_target") or {}
            if (
                result.get("review_verdict") == "blocking"
                and target.get("kind") == "implementation patch"
                and target.get("execution_id")
                and target.get("patch_sha256")
            ):
                return result, target
        raise ArchitectureGraphError("This review has no blocking findings on an identified patch")

    def previous_blocking_review(self, source, project, task_key, read):
        if source.project_key != project or source.task_key != task_key or source.agent != "codex":
            raise ArchitectureGraphError("Implementation does not belong to this task")
        if not source.repair_review_key:
            return None
        earlier = read(source.repair_review_key)
        if not isinstance(earlier, Execution):
            raise ArchitectureGraphError("The previous review is unavailable")
        result, _ = self.repair_target(earlier, project, task_key)
        return {"execution_key": earlier.key, "findings": result["summary"]}

    def _usage(self, database, project, task_key):
        return next(
            iter(
                database.aql.execute(
                    """
            FOR job IN @@nodes
                FILTER job.entity_type == "Execution" AND job.task_key == @task
                FILTER job.project_key == @project
                LET attempts = (FOR attempt IN (IS_ARRAY(job.attempts) ? job.attempts : [])
                    FILTER attempt.ended_at != null RETURN attempt)
                LET tokens = SUM(
                    FOR attempt IN attempts FILTER attempt.usage != null
                    RETURN attempt.usage.input_tokens + attempt.usage.output_tokens
                )
                LET missing = LENGTH(FOR attempt IN attempts FILTER attempt.usage == null RETURN 1)
                LET with_cost = (FOR attempt IN attempts FILTER IS_NUMBER(attempt.usage.estimated_cost_usd)
                    RETURN attempt.usage.estimated_cost_usd)
                LET legacy = LENGTH(attempts) == 0 AND LENGTH(job.results) > 0 ? 1 : 0
                COLLECT AGGREGATE total = SUM(tokens), unknown = SUM(missing + legacy),
                    measured = SUM(LENGTH(attempts) - missing), priced = SUM(LENGTH(with_cost)),
                    estimated_cost = SUM(SUM(with_cost))
                RETURN {tokens: NOT_NULL(total, 0), unknown: NOT_NULL(unknown, 0),
                        measured: NOT_NULL(measured, 0), priced: NOT_NULL(priced, 0),
                        estimated_cost: NOT_NULL(estimated_cost, 0)}
            """,
                    bind_vars={
                        "@nodes": self.graph._entities,
                        "project": project,
                        "task": task_key,
                    },
                )
            ),
            {"tokens": 0, "unknown": 0, "measured": 0, "priced": 0, "estimated_cost": 0},
        )

    def task_token_total(self, project, task_key):
        return self._usage(self.graph._database(), project, task_key)["tokens"]

    @staticmethod
    def suggested_repair_contract(source, findings):
        existing = source.repair_contract
        criteria = [
            item.strip()[:1000]
            for item in re.split(r"(?:^|\n|(?<=\.))\s*\d+[.)]\s+", findings)
            if item.strip()
        ][:8]
        test_paths = list(existing.test_paths) if existing else []
        test_path = TypeAdapter(TestPath)
        for result in source.results:
            for path in result.get("files_modified", []):
                try:
                    path = test_path.validate_python(path)
                except ValidationError:
                    continue
                if path not in test_paths:
                    test_paths.append(path)
        return {"acceptance_criteria": criteria, "test_paths": test_paths[:8]}

    def repair_draft(self, project, task_key, review_key):
        self.task(project, task_key)
        review = self.graph.read_entity(review_key)
        if not isinstance(review, Execution):
            raise ArchitectureGraphError("Review does not belong to this task")
        result, target = self.repair_target(review, project, task_key)
        source = self.graph.read_entity(target["execution_id"])
        if not isinstance(source, Execution):
            raise ArchitectureGraphError("The reviewed implementation is unavailable")
        earlier = self.previous_blocking_review(source, project, task_key, self.graph.read_entity)
        return {
            "needs_design_review": earlier is not None,
            "usage": self._usage(self.graph._database(), project, task_key),
            "previous_contract": source.repair_contract,
            "suggested_contract": self.suggested_repair_contract(source, result["summary"]),
            "suggested_direction": (
                "Adjust the approach to address the latest blockers. First add a regression "
                "case for each blocker that fails on the blocked patch. Then make the smallest "
                "change that passes those same tests."
            ),
            "previous_review": earlier,
            "agent": "codex",
            "model": "Codex CLI default",
            "reason": "Codex can resume this exact local patch in an isolated clone.",
            "patch_execution_key": target["execution_id"],
            "patch_sha256": target["patch_sha256"],
            "prompt": (
                "Address the blocking review findings below in the staged implementation. "
                "Preserve unrelated changes and run focused regression tests. "
                "Report how each finding was addressed.\n\n"
                + result["summary"]
                + (
                    f"\n\nEarlier blockers to preserve in the tests:\n{earlier['findings']}"
                    if earlier
                    else ""
                )
            )[:8000],
        }

    def fix_findings(self, project, task, review_key, request_id, actor):
        draft = self.repair_draft(project, task, review_key)
        review = self.graph.read_entity(review_key)
        source = self.graph.read_entity(draft["patch_execution_key"])
        if review.guided_repair or source.guided_repair:
            raise ArchitectureGraphError(
                "This repair already received an independent review. Resolve the open finding "
                "before approving another repair."
            )
        history = []
        seen = {review_key}
        for _ in range(6):
            earlier = self.previous_blocking_review(source, project, task, self.graph.read_entity)
            if not earlier or earlier["execution_key"] in seen:
                break
            seen.add(earlier["execution_key"])
            history.append(earlier["findings"][:600])
            ancestor = self.graph.read_entity(earlier["execution_key"])
            _, target = self.repair_target(ancestor, project, task)
            source = self.graph.read_entity(target["execution_id"])
            if not isinstance(source, Execution):
                break
        evidence = review.results[-1].get("verification") or {}
        prompt = (
            "Own this repair end to end. Read the original task and exact staged patch. "
            "Infer the general requirement behind the findings. Reproduce the latest failure, "
            "then test adjacent cases, boundary sizes, and interactions between multiple records "
            "where relevant. Preserve earlier fixes. Implement the smallest coherent repair and "
            "write regression tests before requesting independent review.\n\n"
            + draft["prompt"][:3000]
            + "\n\nEarlier findings:\n"
            + "\n".join(history)
            + "\n\nRecorded deterministic test evidence:\n"
            + str(evidence.get("output", ""))[:850]
        )
        return self.start(
            project,
            task,
            StartExecution(
                request_id=request_id,
                agent="codex",
                mode="IMPLEMENT",
                guided_repair=True,
                repair_review_key=review_key,
                repair_prompt=prompt[:8000],
                repair_direction=draft["suggested_direction"],
                repair_contract=draft["suggested_contract"],
            ),
            actor,
        )

    def apply_approved(self, project, key, review_key, actor) -> Execution:
        task = self.task(project, key)
        now = datetime.now(UTC)
        with self.graph._transaction() as tx:
            nodes = tx.collection(self.graph._entities)
            task = self._task_in_transaction(tx, project, task)
            review = Execution.model_validate(
                self.graph._require_entity_type(nodes, review_key, "Execution")
            )
            result = review.results[-1] if review.results else {}
            target = result.get("reviewed_target") or {}
            if (
                (review.project_key, review.task_key, review.agent) != (project, key, "codex")
                or review.state not in {"REVIEW", "COMPLETED"}
                or result.get("review_verdict") != "passed"
                or target.get("kind") != "implementation patch"
                or not all(
                    target.get(field) for field in ("execution_id", "base_commit", "patch_sha256")
                )
                or not review.repair_contract
                or not (result.get("verification") or {}).get("passed")
            ):
                raise ArchitectureGraphError(
                    "A passing exact-patch review with required tests is needed"
                )
            source_key = target["execution_id"]
            source = Execution.model_validate(
                self.graph._require_entity_type(nodes, source_key, "Execution")
            )
            if (source.project_key, source.task_key, source.agent) != (
                project,
                key,
                "codex",
            ) or not any(
                artifact.get("name") == "Local implementation patch"
                and artifact.get("sha256") == target.get("patch_sha256")
                for entry in source.results
                for artifact in entry.get("artifacts", [])
            ):
                raise ArchitectureGraphError("The reviewed patch is unavailable for this task")
            execution_key = architecture_key("approved-patch", project, key, source_key)
            existing = nodes.get(execution_key)
            if existing:
                return Execution.model_validate(existing)
            if task.metadata.get("active_execution") or task.status == "cancelled":
                raise ArchitectureGraphError(
                    "The task already has an active execution or is cancelled"
                )
            newer = tx.aql.execute(
                """
                FOR job IN @@nodes
                    FILTER job.entity_type == "Execution" AND job.project_key == @project
                    FILTER job.task_key == @task AND job.patch_execution_key == @source
                    FILTER job._key != @review
                    FOR entry IN job.results
                        FILTER (job.repair_review_key != null
                            AND "Local implementation patch" IN entry.artifacts[*].name)
                            OR (job.created_at >= @created
                            AND entry.reviewed_target.kind == "implementation patch"
                            AND entry.review_verdict != null)
                        LIMIT 1 RETURN true
                """,
                bind_vars={
                    "@nodes": self.graph._entities,
                    "project": project,
                    "task": key,
                    "source": source_key,
                    "review": review.key,
                    "created": review.model_dump(mode="json")["created_at"],
                },
            )
            if next(iter(newer), False):
                raise ArchitectureGraphError("A newer patch or review superseded this approval")
            job = Execution(
                key=execution_key,
                name=f"{task.name} approved patch"[:500],
                project_key=project,
                task_key=key,
                agent="codex",
                mode="APPLY_APPROVED",
                patch_execution_key=source_key,
                approved_review_key=review.key,
                approved_patch=target,
                repair_contract=review.repair_contract,
                requested_by=actor,
                created_at=now,
                updated_at=now,
                timeline=[{"state": "READY", "timestamp": now.isoformat(), "actor": actor}],
            )
            self.put(tx, job)
            self.put(
                tx,
                task.model_copy(
                    update={
                        "metadata": {**task.metadata, "active_execution": job.key},
                    }
                ),
            )
            self.link(tx, project, job.key, "has_project_member", now)
            self.link(tx, task.key, job.key, "produced", now)
            self.link(tx, job.key, review.key, "references", now)
            self.link(tx, job.key, source.key, "references", now)
        return job

    def start(self, project, key, command: StartExecution, actor: str) -> Execution:
        task = self.task(project, key)
        now = datetime.now(UTC)
        execution_key = architecture_key("task-execution", project, key, command.request_id)
        agent_key = architecture_key("execution-agent", project, command.agent)
        with self.graph._transaction() as tx:
            nodes = tx.collection(self.graph._entities)
            existing = nodes.get(execution_key)
            if existing:
                execution = Execution.model_validate(existing)
                if (
                    execution.agent,
                    execution.guided_repair,
                    execution.mode,
                    execution.requested_by,
                    execution.patch_execution_key if not execution.repair_review_key else None,
                    execution.repair_review_key,
                    execution.repair_prompt,
                    execution.repair_direction,
                    execution.repair_contract if execution.repair_review_key else None,
                    execution.additional_review_tokens,
                    execution.approve_review_attempt,
                ) != (
                    command.agent,
                    command.guided_repair,
                    command.mode,
                    actor,
                    command.patch_execution_key,
                    command.repair_review_key,
                    command.repair_prompt,
                    command.repair_direction,
                    command.repair_contract,
                    command.additional_review_tokens,
                    command.approve_review_attempt,
                ):
                    raise ArchitectureGraphError("Execution request ID was already used")
                return execution
            task = self._task_in_transaction(tx, project, task)
            if (
                task.metadata.get("active_execution")
                or task.status == "cancelled"
                or (
                    task.status == "done"
                    and not (command.patch_execution_key or command.repair_review_key)
                )
            ):
                raise ArchitectureGraphError("Task must be open and have no active execution")
            if (command.additional_review_tokens or command.approve_review_attempt) and (
                not command.patch_execution_key or command.mode != "REVIEW"
            ):
                raise ArchitectureGraphError("Extra review tokens apply only to exact patch review")
            source_key = command.patch_execution_key
            patch_hash = None
            contract = command.repair_contract
            ceiling = None
            if command.repair_review_key:
                if source_key or command.mode != "IMPLEMENT" or command.agent != "codex":
                    raise ArchitectureGraphError("Repair requires the Codex Implement workflow")
                if not command.repair_prompt:
                    raise ArchitectureGraphError("A repair prompt is required")
                review = Execution.model_validate(
                    self.graph._require_entity_type(
                        nodes,
                        command.repair_review_key,
                        "Execution",
                    )
                )
                _, target = self.repair_target(review, project, key)
                source_key, patch_hash = target["execution_id"], target["patch_sha256"]
            elif command.repair_prompt or command.repair_direction or contract:
                raise ArchitectureGraphError("A repair prompt requires a blocking review")
            if source_key:
                if not command.repair_review_key and (
                    command.mode != "REVIEW" or command.agent != "codex"
                ):
                    raise ArchitectureGraphError("Patch review requires the Codex Review workflow")
                source = Execution.model_validate(
                    self.graph._require_entity_type(
                        nodes,
                        source_key,
                        "Execution",
                    )
                )
                if (
                    source.project_key != project
                    or source.task_key != key
                    or source.agent != "codex"
                    or not any(
                        artifact.get("name") == "Local implementation patch"
                        for result in source.results
                        for artifact in result.get("artifacts", [])
                    )
                ):
                    raise ArchitectureGraphError("Execution has no reviewable patch for this task")
                if source.guided_repair:
                    raise ArchitectureGraphError(
                        "This patch is managed by the guided repair and independent review."
                    )
                if command.repair_review_key:

                    def read_in_transaction(execution_key):
                        row = nodes.get(execution_key)
                        if row and row["entity_type"] == "Execution":
                            return Execution.model_validate(row)
                        return None

                    earlier = self.previous_blocking_review(
                        source, project, key, read_in_transaction
                    )
                    if earlier and not command.repair_direction:
                        raise ArchitectureGraphError(
                            "This revised patch is blocked again. Record design direction first."
                        )
                    if not contract:
                        raise ArchitectureGraphError(
                            "Confirm the acceptance criteria and regression checks first."
                        )
                    if (
                        earlier
                        and not command.guided_repair
                        and source.repair_contract
                        and (
                            source.repair_contract.acceptance_criteria
                            == contract.acceptance_criteria
                            and source.repair_contract.test_paths == contract.test_paths
                        )
                    ):
                        raise ArchitectureGraphError(
                            "Revise the acceptance criteria or test selection before continuing."
                        )
                    if contract.additional_tokens is not None:
                        ceiling = (
                            self._usage(tx, project, key)["tokens"] + contract.additional_tokens
                        )
                    superseded = tx.aql.execute(
                        """
                        FOR job IN @@nodes
                            FILTER job.entity_type == "Execution" AND job.task_key == @task
                            FILTER job.project_key == @project
                            FILTER job.patch_execution_key == @source
                            FILTER job.repair_review_key != null
                            FOR result IN job.results
                                FOR artifact IN result.artifacts
                                    FILTER artifact.name == "Local implementation patch"
                                    LIMIT 1 RETURN true
                        """,
                        bind_vars={
                            "@nodes": self.graph._entities,
                            "task": key,
                            "project": project,
                            "source": source_key,
                        },
                    )
                    if next(iter(superseded), False):
                        raise ArchitectureGraphError("A newer patch has superseded this review")
                elif source.repair_contract:
                    implementation = next(
                        (value for value in reversed(source.results) if value.get("verification")),
                        {},
                    )
                    if source.repair_review_key and not (
                        implementation.get("regression_proof") or {}
                    ).get("passed"):
                        raise ArchitectureGraphError(
                            "Prove the regression on the blocked patch before model review"
                        )
                    if not implementation.get("verification", {}).get("passed"):
                        raise ArchitectureGraphError("Required tests must pass before model review")
                    contract = source.repair_contract
                    ceiling = source.repair_token_ceiling
                    used = self._usage(tx, project, key)["tokens"]
                    if command.approve_review_attempt:
                        ceiling = None
                    elif command.additional_review_tokens or command.approve_review_attempt:
                        ceiling = max(used, ceiling or 0) + command.additional_review_tokens
                    if ceiling is not None and used >= ceiling:
                        raise ArchitectureGraphError(
                            "The approved repair token budget is exhausted"
                        )
                elif command.additional_review_tokens:
                    raise ArchitectureGraphError("This patch has no repair token budget to extend")
            job = Execution(
                key=execution_key,
                name=f"{task.name} execution"[:500],
                project_key=project,
                task_key=key,
                patch_execution_key=source_key,
                repair_review_key=command.repair_review_key,
                guided_repair=command.guided_repair,
                repair_patch_sha256=patch_hash,
                repair_prompt=command.repair_prompt,
                repair_direction=command.repair_direction,
                repair_contract=contract,
                repair_token_ceiling=ceiling,
                additional_review_tokens=command.additional_review_tokens,
                approve_review_attempt=command.approve_review_attempt,
                requested_by=actor,
                agent=command.agent,
                mode=command.mode,
                created_at=now,
                updated_at=now,
                timeline=[{"state": "READY", "timestamp": now.isoformat(), "actor": actor}],
            )
            self.put(tx, Agent(key=agent_key, name=command.agent, project_key=project))
            self.put(tx, job)
            self.put(
                tx,
                task.model_copy(
                    update={
                        **task.status_changes(task.status if command.patch_execution_key else "in_progress", now),
                        "metadata": {**task.metadata, "active_execution": job.key},
                    }
                ),
            )
            self.link(tx, project, job.key, "has_project_member", now)
            if job.repair_review_key:
                self.link(tx, job.key, job.repair_review_key, "references", now)
            if job.patch_execution_key:
                self.link(tx, job.key, job.patch_execution_key, "references", now)
            self.link(tx, project, agent_key, "has_project_member", now)
            self.link(tx, task.key, job.key, "produced", now)
            self.link(tx, job.key, agent_key, "uses", now)
        return job

    def executions(self, project, task_key):
        self.task(project, task_key)
        return self._query(
            "FILTER job.project_key == @project AND job.task_key == @task "
            "SORT job.created_at DESC LIMIT 30",
            {"project": project, "task": task_key},
        )

    def ready(self):
        return self._query(
            'FILTER job.state == "READY" OR '
            '(job.state IN ["RUNNING", "BLOCKED", "CANCEL_REQUESTED"] '
            "AND DATE_TIMESTAMP(job.lease_until) < @now) "
            "SORT job.updated_at LIMIT 10",
            {"now": int(datetime.now(UTC).timestamp() * 1000)},
        )

    def _query(self, query, bindings):
        return [
            Execution.model_validate(row)
            for row in self.graph._database().aql.execute(
                'FOR job IN @@nodes FILTER job.entity_type == "Execution" ' + query + " RETURN job",
                bind_vars={"@nodes": self.graph._entities, **bindings},
            )
        ]

    def retry_execution(self, project, task_key, execution_key, actor):
        task = self.task(project, task_key)
        now = datetime.now(UTC)
        with self.graph._transaction() as tx:
            task = self._task_in_transaction(tx, project, task)
            row = self.graph._require_entity_type(
                tx.collection(self.graph._entities),
                execution_key,
                "Execution",
            )
            job = Execution.model_validate(row)
            if job.project_key != project or job.task_key != task_key:
                raise ArchitectureGraphError("Execution does not belong to this task")
            if (
                job.repair_token_ceiling is not None
                and self._usage(tx, project, task_key)["tokens"] >= job.repair_token_ceiling
            ):
                raise ArchitectureGraphError("The approved repair token budget is exhausted")
            active = task.metadata.get("active_execution")
            if (
                job.state not in {"BLOCKED", "FAILED"}
                or active
                and active != job.key
                or task.status == "cancelled"
                or (task.status == "done" and not job.approved_review_key)
            ):
                raise ArchitectureGraphError(
                    "This execution cannot be retried in its current state"
                )
            self.put(
                tx,
                task.model_copy(
                    update={
                        **task.status_changes(task.status if job.approved_review_key else "in_progress", now),
                        "metadata": {**task.metadata, "active_execution": job.key},
                    }
                ),
            )
            updated = job.model_copy(
                update={
                    "state": "READY",
                    "failure": None,
                    "lease_until": None,
                    "updated_at": now,
                    "revision": job.revision + 1,
                    "timeline": [
                        *job.timeline,
                        {
                            "state": "READY",
                            "timestamp": now.isoformat(),
                            "phase": job.phase,
                            "actor": actor,
                            "action": "retry",
                        },
                    ][-100:],
                }
            )
            self.put(tx, updated)
            return updated

    def transition(
        self,
        job,
        state,
        *,
        context_keys=None,
        result: AgentResult | None = None,
        failure=None,
        usage: ExecutionUsage | None = None,
        actor="execution-worker",
    ):
        now = datetime.now(UTC)
        with self.graph._transaction() as tx:
            nodes = tx.collection(self.graph._entities)
            prior = Execution.model_validate(
                self.graph._require_entity_type(nodes, job.key, "Execution")
            )
            if prior.revision != job.revision:
                return None
            updates = {
                "state": state,
                "revision": prior.revision + 1,
                "updated_at": now,
                "failure": failure,
                "lease_until": now + timedelta(minutes=10)
                if state in {"RUNNING", "BLOCKED"} or (state == "CANCEL_REQUESTED" and failure)
                else (now if state == "CANCEL_REQUESTED" else None),
                "timeline": [
                    *prior.timeline,
                    {
                        "state": state,
                        "timestamp": now.isoformat(),
                        "phase": prior.phase,
                        "actor": actor,
                    },
                ][-100:],
            }
            attempts = list(prior.attempts)
            if state == "RUNNING" and context_keys is None:
                if attempts and attempts[-1].state == "running":
                    attempts[-1] = attempts[-1].model_copy(
                        update={
                            "state": "interrupted",
                            "ended_at": now,
                        }
                    )
                attempts.append(ExecutionAttempt(phase=prior.phase, started_at=now))
            elif state != "RUNNING" and attempts and attempts[-1].state == "running":
                attempt_state = (
                    "succeeded"
                    if result
                    else ("interrupted" if state.startswith("CANCEL") else "failed")
                )
                attempts[-1] = attempts[-1].model_copy(
                    update={
                        "state": attempt_state,
                        "ended_at": now,
                        "failure": failure,
                        "usage": result.usage if result else usage,
                    }
                )
            updates["attempts"] = attempts
            if context_keys is not None:
                updates["context_keys"] = context_keys
                for key in context_keys:
                    if nodes.get(key):
                        self.link(tx, job.key, key, "references", now)
            if result:
                if (
                    result.generated_contract
                    and prior.agent == "codex"
                    and not prior.repair_contract
                ):
                    updates["repair_contract"] = result.generated_contract
                updates["results"] = [*prior.results, result.model_dump(mode="json")]
                updates["phase"] = prior.phase + 1
            if state in {"COMPLETED", "PLANNED", "FAILED", "REVIEW", "CANCELLED"}:
                task = Task.model_validate(
                    self.graph._require_entity_type(nodes, job.task_key, "Task")
                )
                metadata = dict(task.metadata)
                if metadata.get("active_execution") != job.key:
                    raise ArchitectureGraphError("Task no longer belongs to this execution")
                metadata.pop("active_execution", None)
                metadata["latest_execution"] = job.key
                status = (
                    "done" if state == "COMPLETED" and task.status != "cancelled" else task.status
                )
                self.put(tx, task.model_copy(update={**task.status_changes(status, now), "metadata": metadata}))
                if state == "COMPLETED" and result:
                    artifact_keys = []
                    produced = []
                    for entry in updates["results"]:
                        produced.extend(
                            AgentArtifact.model_validate(item) for item in entry["artifacts"]
                        )
                        produced.extend(
                            AgentArtifact(name="Modified file", reference=path)
                            for path in entry["files_modified"]
                        )
                        if entry["pull_request"]:
                            produced.append(
                                AgentArtifact(name="Pull request", reference=entry["pull_request"])
                            )
                    unique = {(item.name, item.reference): item for item in produced}
                    for index, item in enumerate(list(unique.values())[:50]):
                        key = architecture_key("execution-artifact", job.key, str(index))
                        artifact = Artifact(
                            key=key,
                            name=item.name,
                            reference=item.reference,
                            project_key=job.project_key,
                        )
                        self.put(tx, artifact)
                        self.link(tx, job.project_key, key, "has_project_member", now)
                        self.link(tx, job.key, key, "produced", now)
                        artifact_keys.append(key)
                    context = [key for key in prior.context_keys if nodes.get(key)]
                    summary = "\n\n".join(
                        dict.fromkeys(
                            entry["lesson"] or entry["summary"] for entry in updates["results"]
                        )
                    )
                    tests = [test for entry in updates["results"] for test in entry["tests"]]
                    self.observation(
                        tx,
                        job.project_key,
                        task,
                        summary[:16000],
                        [f"Execution {job.key}", *tests],
                        job.requested_by,
                        [job.key, *artifact_keys, *context[:45]],
                        now,
                        job.key,
                    )
            if state in {"COMPLETED", "PLANNED", "REVIEW", "FAILED", "CANCELLED"}:
                updates["metadata"] = {
                    **prior.metadata,
                    "duration_seconds": (now - prior.created_at).total_seconds(),
                    "review_findings": sum(
                        len(entry["review_comments"])
                        for entry in updates.get("results", prior.results)
                    ),
                    "memories_created": int(state == "COMPLETED"),
                    "artifacts_created": len(artifact_keys)
                    if state == "COMPLETED" and result
                    else 0,
                }
            updated = prior.model_copy(update=updates)
            self.put(tx, updated)
            return updated
