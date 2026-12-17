from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from hashlib import sha256
import json
from uuid import UUID

from arango.database import StandardDatabase, TransactionDatabase
from arango.exceptions import ArangoServerError, CollectionCreateError
from pydantic import TypeAdapter

from app.domain.audit_export import AUDIT_EVENT_TYPES, AUDIT_EXPORT_LIMIT
from app.domain.architecture import (
    FORWARD_RELATIONSHIPS,
    INVERSE_RELATIONSHIPS,
    ArchitectureEntity,
    ArchitectureADR,
    ArchitectureIndex,
    ArchitectureLink,
    ArchitectureNeighborhood,
    ArchitecturePath,
    ArchitectureRelationship,
    ArchitectureSearch,
    ArchitectureTrace,
    CodeRevision,
    Constraint,
    Deployment,
    ConstraintInput,
    ConversationSummary,
    EntityType,
    Execution,
    Goal,
    Observation,
    Project,
    RelationshipType,
    Repository,
    Task,
    TestRunNode,
    architecture_key,
)
from app.domain.architecture_events import (
    TRACKER_TASK_FIELDS,
    GraphEvent,
    GraphEventReceipt,
    TaskUpserted,
    TrackerActivity,
)
from app.domain.capture_checkpoint import (
    CaptureCheckpoint, CaptureRevision, CaptureStream, RepositoryCaptureStatus,
)
from app.domain.context_usage import UsageOutcome, UsageReceipt, UsageScope
from app.domain.effectiveness import DevelopmentOutcome, OutcomeReceipt
from app.domain.delivery_evidence import ProjectDeliveryEvidence
from app.domain.evidence_queries import ObservationSubject, ObservationSubjects
from app.domain.exceptions import ArchitectureGraphError
from app.domain.keycloak_audit import KEYCLOAK_AUDIT_EVENT, KeycloakAccessAuditEvent
from app.domain.knowledge_capture import CaptureReviewItem, SuggestionDecision, SuggestionResolution
from app.domain.project_changes import BranchCleanup, ChangeFile, ChangeImpact
from app.domain.project_timeline import ARCHITECTURE_KINDS, ProjectTimeline, ProjectTimelineQuery, TimelineTestDay
from app.domain.project_guidance import (
    GuidanceDraft, GuidanceRevision, GuidanceRevisionEvidence,
    GuidanceScope,
    GuidanceState,
    PublishedGuidance,
)
from app.domain.review_details import ProjectScope
from app.domain.test_drafts import FixWorkflow
from app.domain.rule_evidence import IMPLEMENTING_CODE, RuleEvidenceAttachment, RuleEvidenceLink, RuleEvidenceNode
from app.domain.retention import (
    RETENTION_BATCH_LIMIT, RETENTION_DELETED_EVENT, RETENTION_HOLD_EVENT,
    RetentionBatch, RetentionHoldChange, RetentionTarget,
)
from app.domain.runtime_impact import RuntimeDependency, RuntimeImpact, dependent_paths
from app.domain.test_runs import (
    FailingAttempt,
    RecurringTestFailure,
    RecurringTestFailures,
    NamedTestResult,
    TestFailureDetail,
    TestRun,
    TestRunDetail,
    TestRunHistory,
    TestRunSummary,
    ci_run_health,
    TestValidationLink,
)

_ENTITY = TypeAdapter(ArchitectureEntity)
_STATIC_SOURCE = "static-analysis"
_OBSERVATION_SOURCE_PREFIX = "observation:"
_GOAL_SOURCE_PREFIX = "project-goal:"
_CONSTRAINT_SOURCE_PREFIX = "architectural-constraint:"
_CONVERSATION_SOURCE_PREFIX = "conversation-summary:"
_BATCH_SIZE = 500


class ArangoArchitectureRepository:
    def __init__(
        self,
        database: Callable[[], StandardDatabase],
        entities_collection: str = "architecture_entities",
        edges_collection: str = "architecture_edges",
        events_collection: str = "architecture_events",
    ) -> None:
        self._database = database
        self._entities = entities_collection
        self._edges = edges_collection
        self._events = events_collection

    def ensure_storage_ready(self) -> None:
        database = self._database()
        for name, edge in ((self._entities, False), (self._edges, True), (self._events, False)):
            if not database.has_collection(name):
                try:
                    database.create_collection(name, edge=edge)
                except CollectionCreateError as exc:
                    if exc.error_code != 1207:  # Another instance created the collection.
                        raise

    @contextmanager
    def _transaction(
        self, *, with_events: bool = False, read_edges: bool = False, write_edges: bool = False,
        with_entities: bool = True,
    ) -> Iterator[TransactionDatabase]:
        collections = [self._events if with_events else self._edges]
        if with_entities:
            collections.insert(0, self._entities)
        if with_events and write_edges:
            collections.append(self._edges)
        options = {"read": [self._edges]} if read_edges else {}
        transaction = self._database().begin_transaction(exclusive=collections, **options)
        try:
            yield transaction
            transaction.commit_transaction()
        except BaseException:
            with suppress(ArangoServerError):
                transaction.abort_transaction()
            raise

    @staticmethod
    def _entity_payload(entity: ArchitectureEntity) -> dict:
        return {**entity.model_dump(mode="json"), "_key": entity.key}

    def put_entity(self, entity: ArchitectureEntity) -> ArchitectureEntity:
        if isinstance(entity, Execution):
            raise ArchitectureGraphError("Task executions are managed by the task workflow")
        if isinstance(entity, (Deployment, TestRunNode)):
            raise ArchitectureGraphError("Deployment and CI evidence are managed by the delivery workflow")
        if isinstance(entity, Observation):
            raise ArchitectureGraphError(
                "Use add_observation to record an observation and its links"
            )
        if isinstance(entity, ConversationSummary):
            raise ArchitectureGraphError("Use add_conversation_summary to record a concise summary")
        if isinstance(entity, Goal) and (
            entity.project_key or entity.adr_keys or entity.service_keys or entity.task_keys
        ):
            raise ArchitectureGraphError("Use save_project_goal to manage project goal links")
        if isinstance(entity, Constraint) and (
            entity.rule
            or entity.scope
            or entity.authority
            or entity.enforcement_status
            or entity.constrained_entity_keys
            or entity.test_suite_keys
        ):
            raise ArchitectureGraphError("Use save_architectural_constraint to manage rules")
        if entity.index_state is not None or entity.source_revision is not None or entity.repository_key is not None:
            raise ArchitectureGraphError("Index state is assigned by Python ingestion")
        with self._transaction() as transaction:
            nodes = transaction.collection(self._entities)
            existing = nodes.get(entity.key)
            if existing and existing.get("index_state") is not None:
                raise ArchitectureGraphError(
                    "Update indexed entities by reindexing their repository"
                )
            if existing and existing["entity_type"] == "Goal" and existing.get("project_key"):
                raise ArchitectureGraphError("Use save_project_goal to update a project goal")
            if existing and existing["entity_type"] == "Constraint" and existing.get("rule"):
                raise ArchitectureGraphError("Use save_architectural_constraint to update a rule")
            if existing and existing["entity_type"] != entity.entity_type:
                raise ArchitectureGraphError(f"Entity '{entity.key}' already has a different type")
            if isinstance(entity, Project):
                now = datetime.now(UTC)
                if existing:
                    previous = Project.model_validate(existing)
                    timestamps = {"created_at", "updated_at"}
                    if previous.model_dump(exclude=timestamps) == entity.model_dump(
                        exclude=timestamps
                    ):
                        return previous
                    entity = entity.model_copy(update={
                        "created_at": previous.created_at, "updated_at": now,
                    })
                else:
                    entity = entity.model_copy(update={"created_at": now, "updated_at": now})
            if isinstance(entity, Task):
                tracker_values = {field: (existing or {}).get(field) for field in TRACKER_TASK_FIELDS}
                if any(getattr(entity, field) != tracker_values[field]
                       for field in entity.model_fields_set & TRACKER_TASK_FIELDS):
                    raise ArchitectureGraphError("Task owner and priority are managed by the external tracker")
                entity = entity.model_copy(update=tracker_values)
                if existing:
                    previous_task = Task.model_validate(existing)
                    entity = entity.model_copy(update={
                        "created_at": previous_task.created_at or entity.created_at,
                    })
                elif entity.created_at is None:
                    entity = entity.model_copy(update={"created_at": datetime.now(UTC)})
            result = nodes.insert(
                self._entity_payload(entity), overwrite_mode="replace", return_new=True
            )
            return _ENTITY.validate_python(result["new"])

    def _edge_payload(self, link: ArchitectureLink, now: str) -> dict:
        source, target = link.source_key, link.target_key
        kind = link.relationship_type
        if source == target:
            raise ArchitectureGraphError("A relationship requires two different entities")
        if kind not in FORWARD_RELATIONSHIPS:
            source, target = target, source
            kind = INVERSE_RELATIONSHIPS[kind]
        elif kind == "related_to":
            source, target = sorted((source, target))
        return {
            "_key": architecture_key(source, kind, target, link.source),
            "_from": f"{self._entities}/{source}",
            "_to": f"{self._entities}/{target}",
            "source_key": source,
            "target_key": target,
            "relationship_type": kind,
            "confidence": link.confidence,
            "source": link.source,
            "source_revision": link.source_revision.model_dump(mode="json") if link.source_revision else None,
            "created_at": now,
            "updated_at": now,
        }

    def add_observation(self, observation: Observation, *, replay: bool = False) -> Observation:
        with self._transaction() as transaction:
            nodes = transaction.collection(self._entities)
            existing = nodes.get(observation.key)
            if existing is not None:
                if existing["entity_type"] == "Observation":
                    previous = Observation.model_validate(existing)
                    if (replay and previous.metadata == observation.metadata) or previous.model_dump(
                        exclude={"timestamp"}
                    ) == observation.model_dump(
                        exclude={"timestamp"}
                    ):
                        return previous
                raise ArchitectureGraphError(f"Entity key '{observation.key}' is already in use")

            linked_keys = dict.fromkeys([*observation.related_entity_keys, *observation.subject_entity_keys])
            for key in linked_keys:
                if key == observation.key:
                    raise ArchitectureGraphError("An observation cannot link to itself")
                if not nodes.has(key):
                    raise ArchitectureGraphError(f"Architecture entity '{key}' was not found")

            edges = transaction.collection(self._edges)
            outage = observation.runtime_outage
            if outage:
                self._require_entity_type(nodes, outage.project_key, "Project")
                if not observation.subject_entity_keys or not observation.evidence:
                    raise ArchitectureGraphError("Runtime outage evidence requires component subjects and a source citation")
                for key in observation.subject_entity_keys:
                    self._require_entity_type(nodes, key, "RuntimeComponent")
                    if self._direct_projects(nodes, edges, key) != {outage.project_key}:
                        raise ArchitectureGraphError("Runtime outage subjects must belong exclusively to its project")
                membership = ArchitectureLink(
                    source_key=observation.key, target_key=outage.project_key,
                    relationship_type="belongs_to_project",
                    source=f"{_OBSERVATION_SOURCE_PREFIX}{observation.key}",
                )
                edges.insert(self._edge_payload(membership, observation.timestamp.isoformat()))

            result = nodes.insert(self._entity_payload(observation), return_new=True)
            for key in linked_keys:
                link = ArchitectureLink(
                    source_key=observation.key,
                    target_key=key,
                    relationship_type="about" if key in observation.subject_entity_keys else "related_to",
                    source=f"{_OBSERVATION_SOURCE_PREFIX}{observation.key}",
                    confidence=observation.confidence,
                )
                edges.insert(self._edge_payload(link, observation.timestamp.isoformat()))
            return Observation.model_validate(result["new"])

    def index_existing_capture(self, project, key, repository, commit, index):
        """Fill a legacy capture once, only for the same scoped Git object."""
        list(self._database().aql.execute("""
            FOR node IN @@nodes
                FILTER node._key == @key AND node.source == "commit"
                FILTER node.metadata.capture_project == @project
                LET change = node.metadata.change_details
                FILTER change.repository_key == @repo AND change.revision == @commit
                FILTER !HAS(change, "line_index")
                UPDATE node WITH {metadata: {change_details: {line_index: @index}}} IN @@nodes
        """, bind_vars={"@nodes": self._entities, "key": key, "project": project,
                        "repo": repository, "commit": commit, "index": index}))

    def confirm_github_commit(self, project: str, key: str, url: str) -> None:
        # Local capture can win the race. Add upstream evidence to that event.
        list(self._database().aql.execute(
            """
            FOR node IN @@nodes
                FILTER node._key == @key AND node.entity_type == "Observation" AND node.source == "commit"
                FILTER node.metadata.capture_project == @project AND node.metadata.github_commit_url != @url
                UPDATE node WITH { metadata: { github_commit_url: @url } } IN @@nodes
            """,
            bind_vars={"@nodes": self._entities, "project": project, "key": key, "url": url},
        ))

    def count_capture_records(self, project_key: str, source: str, keys: list[str]) -> int:
        rows = self._database().aql.execute(
            """
            FOR key IN @keys
                LET record = DOCUMENT(@entities, key)
                FILTER record.entity_type == "Observation" AND record.source == @source
                FILTER record.metadata.capture_project == @project
                COLLECT WITH COUNT INTO total
                RETURN total
            """,
            bind_vars={"entities": self._entities, "keys": keys, "project": project_key, "source": source},
        )
        return next(iter(rows), 0)

    def capture_repository_status(self, project_key: str) -> list[RepositoryCaptureStatus]:
        results = []
        for repository in self.project_source_repositories(project_key):
            rows = self._database().aql.execute(
                """
                FOR item IN @@nodes
                    FILTER item.entity_type == "Observation" AND item.source == "commit"
                    FILTER item.metadata.capture_project == @project
                    LET details = item.metadata.change_details
                    LET legacy = item.metadata.event_id
                    FILTER details.repository_key == @repo OR STARTS_WITH(legacy || "", @prefix)
                    LET sha = details.revision || SPLIT(legacy || "", ":")[-1]
                    FILTER REGEX_TEST(sha || "", "^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
                    SORT DATE_TIMESTAMP(item.timestamp) DESC, item._key DESC
                    LIMIT 1
                    RETURN {sha, timestamp: item.timestamp, branch: details.branch}
                """,
                bind_vars={
                    "@nodes": self._entities, "project": project_key, "repo": repository.key,
                    "prefix": f"{repository.key}:",
                },
            )
            row = next(iter(rows), None)
            indexed = repository.source_revision
            results.append(RepositoryCaptureStatus(
                key=repository.key, name=repository.name,
                captured=CaptureRevision.model_validate(row) if row else None,
                indexed=CaptureRevision(sha=indexed.commit, timestamp=repository.last_indexed_at)
                if indexed and indexed.repository_key == repository.key else None,
            ))
        return results

    def last_index_revision(self, repository_key: str) -> str | None:
        row = self._database().collection(self._entities).get(repository_key)
        return row.get("last_indexed_at") if row else None

    def capture_goal_support(self, changed_keys: list[str], goal_keys: list[str]) -> dict[str, list[str]]:
        if not changed_keys or not goal_keys:
            return {}
        rows = self._database().aql.execute(
            """
            FOR edge IN @@edges
                FILTER edge.relationship_type == "supports_goal"
                FILTER edge.source_key IN @changed AND edge.target_key IN @goals
                COLLECT goal = edge.target_key INTO sources = edge.source_key
                RETURN {goal, sources: UNIQUE(sources)}
            """,
            bind_vars={"@edges": self._edges, "changed": changed_keys, "goals": goal_keys},
        )
        return {row["goal"]: row["sources"] for row in rows}

    def capture_conversations(self, entity_keys: list[str]) -> list[ConversationSummary]:
        rows = self._database().aql.execute(
            """
            FOR node IN @@entities
                FILTER node.entity_type == "ConversationSummary"
                LET outcomes = UNION_DISTINCT(node.decision_keys, node.risk_keys, node.task_keys)
                FILTER LENGTH(outcomes) > 0
                FILTER LENGTH(MINUS(outcomes, @keys)) == 0
                RETURN node
            """,
            bind_vars={"@entities": self._entities, "keys": entity_keys},
        )
        return [ConversationSummary.model_validate(row) for row in rows]

    def claim_capture_lease(
        self, key: str, owner: str, lifetime_ms: int, *, renew: bool = False,
    ) -> bool:
        with self._transaction(with_events=True, with_entities=False) as tx:
            events = tx.collection(self._events)
            current = events.get(key)
            now = next(iter(tx.aql.execute("RETURN DATE_NOW()")))
            active = current is not None and current["expires_at_ms"] > now
            if renew:
                if not active or current["owner"] != owner:
                    return False
            elif active:
                return False
            events.insert({
                "_key": key, "event_type": "capture.lease",
                "owner": owner, "expires_at_ms": now + lifetime_ms,
            }, overwrite_mode="replace")
        return True

    def release_capture_lease(self, key: str, owner: str) -> None:
        with self._transaction(with_events=True, with_entities=False) as tx:
            events = tx.collection(self._events)
            current = events.get(key)
            if current is not None and current["owner"] == owner:
                events.delete(key)

    def read_capture_checkpoint(
        self, project: str, scope: str, stream: CaptureStream,
    ) -> CaptureCheckpoint:
        key = architecture_key("capture-checkpoint", project, scope, stream)
        row = self._database().collection(self._events).get(key)
        return CaptureCheckpoint.model_validate(row["payload"]) if row else CaptureCheckpoint(stream=stream)

    def save_capture_checkpoint(
        self, project: str, scope: str, checkpoint: CaptureCheckpoint, *, lease_owner: str | None = None,
    ) -> CaptureCheckpoint:
        key = architecture_key("capture-checkpoint", project, scope, checkpoint.stream)
        with self._transaction(with_events=True, with_entities=False) as transaction:
            events = transaction.collection(self._events)
            if lease_owner is not None:
                lease = events.get(architecture_key("capture-worker", project, scope, checkpoint.stream))
                now = next(iter(transaction.aql.execute("RETURN DATE_NOW()")))
                if lease is None or lease["owner"] != lease_owner or lease["expires_at_ms"] <= now:
                    raise ArchitectureGraphError("Capture worker no longer owns this stream")
            row = events.get(key)
            revision = row["payload"]["revision"] if row else 0
            if revision != checkpoint.revision:
                raise ArchitectureGraphError("Capture checkpoint changed concurrently")
            updated = checkpoint.model_copy(update={"revision": revision + 1})
            events.insert({
                "_key": key, "event_type": "capture.checkpoint", "project_key": project,
                "payload": {
                    **updated.model_dump(mode="json"),
                    "snapshot_fingerprints": updated.snapshot_fingerprints,
                },
            }, overwrite_mode="replace")
        return updated

    def capture_journal_lag(self, project_key: str, since: datetime | None = None) -> tuple[int, datetime | None]:
        rows = self._database().aql.execute(
            """
            FOR event IN @@events
                FILTER event.project_key == @project
                FILTER event.event_type == "test.run.finished" OR event.outcome == "applied"
                FILTER @since == null OR DATE_TIMESTAMP(event.recorded_at) >= DATE_TIMESTAMP(@since)
                FILTER DOCUMENT(@entities, CONCAT("capture-", event._key)) == null
                COLLECT AGGREGATE count = LENGTH(1), oldest = MIN(event.recorded_at)
                RETURN {count, oldest}
            """,
            bind_vars={"@events": self._events, "entities": self._entities, "project": project_key,
                       "since": since.isoformat() if since else None},
        )
        row = next(iter(rows), {"count": 0, "oldest": None})
        return row["count"], datetime.fromisoformat(row["oldest"]) if row["oldest"] else None

    def capture_journal(self, project_key: str, limit: int, since: datetime | None = None) -> list[dict]:
        return list(self._database().aql.execute(
            """
            FOR event IN @@events
                FILTER event.project_key == @project
                FILTER event.event_type == "test.run.finished" OR event.outcome == "applied"
                FILTER @since == null OR DATE_TIMESTAMP(event.recorded_at) >= DATE_TIMESTAMP(@since)
                FILTER DOCUMENT(@entities, CONCAT("capture-", event._key)) == null
                SORT event.recorded_at, event._key
                LIMIT @limit
                RETURN event
            """,
            bind_vars={
                "@events": self._events, "entities": self._entities,
                "project": project_key, "limit": limit,
                "since": since.isoformat() if since else None,
            },
        ))

    def capture_review(
        self, project_key: str | None, limit: int, as_of: str | None, *, allowed_projects: list[str] | None = None, allowed_entity_keys: list[str] | None = None,
    ) -> list[CaptureReviewItem]:
        rows = self._database().aql.execute(
            """
            FOR node IN @@entities
                FILTER node.entity_type == "Observation" AND LENGTH(node.suggestions) > 0
                LET project = node.metadata.capture_project
                FILTER IS_STRING(project) AND (@project == null OR project == @project)
                FILTER @as_of == null OR LEFT(node.timestamp, 10) <= @as_of
                FILTER @projects == null OR project IN @projects
                FILTER @entities_allowed == null OR node._key IN @entities_allowed
                FOR link IN node.suggestions
                    FILTER @entities_allowed == null OR
                        (link.source_key IN @entities_allowed AND link.target_key IN @entities_allowed)
                    LET identity = SHA256(CONCAT_SEPARATOR("|", project, link.source_key,
                                                           link.relationship_type, link.target_key))
                    FILTER DOCUMENT(@events, CONCAT("inference-", identity)) == null
                    COLLECT suggestion_id = identity INTO candidates = {
                        key: node._key, project_key: project, summary: node.summary,
                        timestamp: node.timestamp, suggestion: link
                    }
                    LET latest = FIRST(
                        FOR candidate IN candidates
                            SORT DATE_TIMESTAMP(candidate.timestamp) DESC, candidate.key DESC
                            LIMIT 1
                            RETURN candidate
                    )
                    SORT DATE_TIMESTAMP(latest.timestamp) DESC, suggestion_id
                    LIMIT @limit
                    RETURN latest
            """,
            bind_vars={
                "@entities": self._entities, "project": project_key, "events": self._events,
                "limit": limit, "as_of": as_of, "projects": allowed_projects,
                "entities_allowed": allowed_entity_keys,
            },
        )
        items = {}
        for row in rows:
            item = items.setdefault(row["key"], {**row, "suggestions": []})
            item["suggestions"].append(row["suggestion"])
        return [CaptureReviewItem.model_validate(item) for item in items.values()]

    def suggestion_resolutions(self, project: str, *, limit: int = 20) -> list[SuggestionResolution]:
        keys = {project, *(node.key for node in self.project_scope(project, strict_scope=True).entities)}
        rows = self._database().aql.execute(
            """
            FOR row IN @@events
                FILTER row.event_type == "capture.suggestion.resolved" AND row.project_key == @project
                LET entry = row.payload
                FILTER entry.observation_key IN @keys
                    AND entry.suggestion.source_key IN @keys AND entry.suggestion.target_key IN @keys
                FILTER entry.decision.replacement == null OR (
                    entry.decision.replacement.source_key IN @keys AND entry.decision.replacement.target_key IN @keys
                )
                SORT DATE_TIMESTAMP(entry.resolved_at) DESC, row._key DESC
                LIMIT @limit
                RETURN entry
            """,
            bind_vars={"@events": self._events, "project": project, "limit": limit, "keys": sorted(keys)},
        )
        return [SuggestionResolution.model_validate(row) for row in rows]

    def resolve_suggestion(
        self, project: str, observation: str, decision: SuggestionDecision, reviewer: str,
    ) -> SuggestionResolution:
        identity = "|".join((project, decision.source_key, decision.relationship_type, decision.target_key))
        key = "inference-" + sha256(identity.encode()).hexdigest()
        with self._transaction(with_events=True, write_edges=True) as tx:
            nodes = tx.collection(self._entities)
            note = self._require_entity_type(nodes, observation, "Observation")
            keys = {project, *(node.key for node in self.project_scope(
                project, strict_scope=True, database=tx,
            ).entities)}
            if observation not in keys or note.get("metadata", {}).get("capture_project") != project:
                raise ArchitectureGraphError("Observation is outside this project")
            suggestion = next((
                item for item in Observation.model_validate(note).suggestions
                if (item.source_key, item.target_key, item.relationship_type)
                == (decision.source_key, decision.target_key, decision.relationship_type)
            ), None)
            if suggestion is None:
                raise ArchitectureGraphError("Suggestion was not found on this observation")
            chosen = decision.replacement or decision
            if {decision.source_key, decision.target_key, chosen.source_key, chosen.target_key} - keys:
                raise ArchitectureGraphError("Both relationships must stay within this project")
            journal = tx.collection(self._events)
            previous = journal.get(key)
            if previous:
                saved = SuggestionResolution.model_validate(previous["payload"])
                if saved.decision == decision and saved.observation_key == observation and saved.reviewer == reviewer:
                    return saved
                raise ArchitectureGraphError("This suggestion has already been resolved")

            now = datetime.now(UTC)
            relationship_key = None
            if decision.action != "reject":
                link = ArchitectureLink(
                    source_key=chosen.source_key, target_key=chosen.target_key,
                    relationship_type=chosen.relationship_type, source="reviewed-inference",
                    confidence=suggestion.confidence if decision.action == "accept" else 1,
                )
                payload = self._edge_payload(link, now.isoformat())
                edges = tx.collection(self._edges)
                matching = edges.find({field: payload[field] for field in ("_from", "_to", "relationship_type")})
                existing = next((edge for edge in matching if edge["source"] != _STATIC_SOURCE), None)
                relationship_key = existing["_key"] if existing else payload["_key"]
                if existing is None:
                    payload["cited_code"] = []
                    for endpoint in (chosen.source_key, chosen.target_key):
                        location = _ENTITY.validate_python(nodes.get(endpoint)).code_location()
                        if location:
                            payload["cited_code"].append(location.model_dump(mode="json", exclude={"url"}))
                    edges.insert(payload)
            resolution = SuggestionResolution(
                project_key=project, observation_key=observation, suggestion=suggestion,
                decision=decision, reviewer=reviewer, resolved_at=now, relationship_key=relationship_key,
            )
            journal.insert({"_key": key, "event_type": "capture.suggestion.resolved",
                            "project_key": project, "payload": resolution.model_dump(mode="json")})
            return resolution

    def save_project_goal(self, goal: Goal) -> Goal:
        if goal.project_key is None:
            raise ArchitectureGraphError("A project goal requires a project")
        source = f"{_GOAL_SOURCE_PREFIX}{goal.key}"
        supporting: tuple[tuple[EntityType, list[str]], ...] = (
            ("ADR", goal.adr_keys),
            ("Service", goal.service_keys),
            ("Task", goal.task_keys),
        )
        with self._transaction() as transaction:
            nodes = transaction.collection(self._entities)
            existing = nodes.get(goal.key)
            if existing and (existing["entity_type"] != "Goal" or existing.get("index_state")):
                raise ArchitectureGraphError(f"Entity key '{goal.key}' is already in use")
            self._require_entity_type(nodes, goal.project_key, "Project")
            links = [
                ArchitectureLink(
                    source_key=goal.project_key,
                    target_key=goal.key,
                    relationship_type="has_project_member",
                    source=source,
                )
            ]
            for kind, keys in supporting:
                for key in keys:
                    self._require_entity_type(nodes, key, kind)
                    links.append(
                        ArchitectureLink(
                            source_key=key,
                            target_key=goal.key,
                            relationship_type="supports_goal",
                            source=source,
                        )
                    )
            result = nodes.insert(
                self._entity_payload(goal), return_new=True, overwrite_mode="replace"
            )
            self._replace_managed_links(transaction, goal.key, source, links)
            return Goal.model_validate(result["new"])

    def save_architectural_constraint(self, draft: ConstraintInput) -> Constraint:
        source = f"{_CONSTRAINT_SOURCE_PREFIX}{draft.key}"
        with self._transaction() as transaction:
            nodes = transaction.collection(self._entities)
            existing = nodes.get(draft.key)
            if existing and (
                existing["entity_type"] != "Constraint" or existing.get("index_state")
            ):
                raise ArchitectureGraphError(f"Entity key '{draft.key}' is already in use")

            links = []
            for key in draft.constrained_entity_keys:
                if key == draft.key:
                    raise ArchitectureGraphError("A constraint cannot constrain itself")
                if not nodes.has(key):
                    raise ArchitectureGraphError(f"Architecture entity '{key}' was not found")
                links.append(
                    ArchitectureLink(
                        source_key=draft.key,
                        target_key=key,
                        relationship_type="constrains",
                        source=source,
                    )
                )
            for key in draft.test_suite_keys:
                self._require_entity_type(nodes, key, "TestSuite")
                links.append(
                    ArchitectureLink(
                        source_key=draft.key,
                        target_key=key,
                        relationship_type="validated_by",
                        source=source,
                    )
                )

            if existing is None:
                constraint = Constraint.model_validate(draft.model_dump())
                result = nodes.insert(self._entity_payload(constraint), return_new=True)
            else:
                result = nodes.update(
                    {"_key": draft.key, **draft.model_dump(mode="json")},
                    return_new=True,
                )
            self._replace_managed_links(transaction, draft.key, source, links)
            return Constraint.model_validate(result["new"])

    def add_conversation_summary(self, conversation: ConversationSummary) -> ConversationSummary:
        outcomes: tuple[tuple[EntityType, RelationshipType, list[str]], ...] = (
            ("ADR", "produced", conversation.decision_keys),
            ("Risk", "identified", conversation.risk_keys),
            ("Task", "created", conversation.task_keys),
        )
        source = f"{_CONVERSATION_SOURCE_PREFIX}{conversation.key}"
        with self._transaction() as transaction:
            nodes = transaction.collection(self._entities)
            existing = nodes.get(conversation.key)
            if existing:
                if existing["entity_type"] == "ConversationSummary":
                    previous = ConversationSummary.model_validate(existing)
                    if previous.model_dump(exclude={"timestamp"}) == conversation.model_dump(
                        exclude={"timestamp"}
                    ):
                        return previous
                raise ArchitectureGraphError(f"Entity key '{conversation.key}' is already in use")

            links = []
            for kind, relation, keys in outcomes:
                for key in keys:
                    self._require_entity_type(nodes, key, kind)
                    links.append(
                        ArchitectureLink(
                            source_key=conversation.key,
                            target_key=key,
                            relationship_type=relation,
                            source=source,
                        )
                    )
            result = nodes.insert(self._entity_payload(conversation), return_new=True)
            edges = transaction.collection(self._edges)
            for link in links:
                edges.insert(self._edge_payload(link, conversation.timestamp.isoformat()))
            return ConversationSummary.model_validate(result["new"])

    @staticmethod
    def _require_entity_type(nodes, key: str, expected: EntityType) -> dict:
        node = nodes.get(key)
        if node is None or node["entity_type"] != expected:
            raise ArchitectureGraphError(
                f"Architecture entity '{key}' must exist as type {expected}"
            )
        return node

    def _replace_managed_links(
        self,
        transaction: TransactionDatabase,
        owner_key: str,
        source: str,
        links: list[ArchitectureLink],
    ) -> None:
        edges = transaction.collection(self._edges)
        now = datetime.now(UTC).isoformat()
        previous = {
            edge["_key"]
            for endpoint in ("_from", "_to")
            for edge in edges.find({"source": source, endpoint: f"{self._entities}/{owner_key}"})
        }
        for link in links:
            payload = self._edge_payload(link, now)
            key = payload["_key"]
            if key in previous:
                previous.remove(key)
            else:
                edges.insert(payload)
        for key in previous:
            edges.delete(key)

    def recent_tracker_activity(self, project_key: str, limit: int) -> list[TrackerActivity]:
        rows = self._database().aql.execute(
            """
            WITH @@entities
            FOR row IN @@events
                FILTER row.project_key == @project
                FILTER row.event_type IN ["task.upserted", "task.completed"]
                SORT DATE_TIMESTAMP(row.recorded_at) DESC, row._key DESC
                LIMIT @limit
                LET task_name = FIRST(
                    FOR task, edge IN 1..1 ANY @seed @@edges
                        FILTER task._key == row.task_key AND task.entity_type == "Task"
                        FILTER edge.relationship_type IN ["defines", "related_to", "references", "belongs_to_project"]
                        LIMIT 1
                        RETURN task.name
                )
                RETURN MERGE(KEEP(row, [
                    "event_id", "event_type", "task_key", "occurred_at", "recorded_at", "outcome"
                ]), {task_name})
            """,
            bind_vars={
                "@events": self._events, "@entities": self._entities, "@edges": self._edges,
                "project": project_key, "seed": f"{self._entities}/{project_key}", "limit": limit,
            },
        )
        return [TrackerActivity.model_validate(row) for row in rows]

    def get_event(self, source: str, project_key: str, event_id: str) -> GraphEventReceipt:
        key = architecture_key("tracker-event", source, project_key, event_id)
        row = self._database().collection(self._events).get(key)
        if row is None:
            raise ArchitectureGraphError(f"Event '{event_id}' was not found")
        return GraphEventReceipt.model_validate(row)

    def _direct_projects(self, nodes, edges, task_key: str) -> set[str]:
        task_id = f"{self._entities}/{task_key}"
        owners = set()
        for endpoint, other in (("_from", "target_key"), ("_to", "source_key")):
            for edge in edges.find({endpoint: task_id}):
                if edge["relationship_type"] not in {"defines", "related_to", "references", "belongs_to_project"}:
                    continue
                node = nodes.get(edge[other])
                if node and node["entity_type"] == "Project":
                    owners.add(node["_key"])
        return owners

    def github_issue_task_links(self, project: str, repository: str) -> dict[int, str]:
        rows = self._database().collection(self._events).find({
            "event_type": "github_issue_link", "project_key": project, "repository": repository,
        })
        return {row["issue_number"]: row["task_key"] for row in rows if row["issue_number"] is not None}

    def save_github_issue_task_link(
        self, project: str, repository: str, task: str, actor: str, configured: dict[int, str],
        number: int | None = None, *, allow_reserved: bool = False,
    ) -> int | None:
        key = architecture_key("github-issue-link", project, repository, task)
        with self._transaction(with_events=True, read_edges=True) as tx:
            nodes = tx.collection(self._entities)
            self._require_entity_type(nodes, task, "Task")
            if self._direct_projects(nodes, tx.collection(self._edges), task) != {project}:
                raise ArchitectureGraphError("Task is outside the configured tracker project")
            if number and number in configured and configured[number] != task:
                raise ArchitectureGraphError("GitHub issue is already linked to another task")
            existing_number = next((n for n, target in configured.items() if target == task), None)
            journal = tx.collection(self._events)
            previous = journal.get(key)
            if existing_number is None and previous:
                existing_number = previous["issue_number"]
            if existing_number is not None:
                if existing_number == number:
                    return number
                raise ArchitectureGraphError("Task already has a GitHub issue")
            if previous and (number is None or not allow_reserved):
                raise ArchitectureGraphError("An issue creation was requested. Find its GitHub issue and link it here.")
            if number is not None and any(journal.find({
                "event_type": "github_issue_link", "project_key": project,
                "repository": repository, "issue_number": number,
            })):
                raise ArchitectureGraphError("GitHub issue is already linked to another task")
            journal.insert({
                "_key": key, "event_type": "github_issue_link", "project_key": project,
                "repository": repository, "task_key": task, "issue_number": number, "recorded_by": actor,
                "recorded_at": datetime.now(UTC).isoformat(),
            }, overwrite_mode="replace")
            return number

    def cancel_github_issue_reservation(self, project: str, repository: str, task: str) -> None:
        key = architecture_key("github-issue-link", project, repository, task)
        with self._transaction(with_events=True, with_entities=False) as tx:
            journal = tx.collection(self._events)
            row = journal.get(key)
            if row and row["issue_number"] is None:
                journal.delete(key)

    def ingest_event(
        self, source: str, project_key: str, event: GraphEvent, *, attribution_only: bool = False,
    ) -> GraphEventReceipt:
        if attribution_only and not isinstance(event, TaskUpserted):
            raise ArchitectureGraphError("Tracker attribution requires a task upsert")
        if event.project_key != project_key:
            raise ArchitectureGraphError(
                "Event project does not match the configured tracker project"
            )
        key = architecture_key("tracker-event", source, project_key, event.event_id)
        # Preserve the journal payload of legacy events and retain explicit clears.
        payload = event.model_dump(mode="json", exclude=TRACKER_TASK_FIELDS - event.model_fields_set)
        with self._transaction(with_events=True, write_edges=True) as transaction:
            journal = transaction.collection(self._events)
            previous_event = journal.get(key)
            if previous_event is not None:
                if previous_event["payload"] != payload:
                    raise ArchitectureGraphError("This event ID already has a different payload")
                return GraphEventReceipt.model_validate(previous_event)

            nodes = transaction.collection(self._entities)
            edges = transaction.collection(self._edges)
            self._require_entity_type(nodes, project_key, "Project")
            task = nodes.get(event.task_key)
            if attribution_only and task is None:
                raise ArchitectureGraphError("Tracker attribution requires an existing task")
            if task is not None and (
                task["entity_type"] != "Task"
                or self._direct_projects(nodes, edges, event.task_key) != {project_key}
            ):
                raise ArchitectureGraphError("Task is not exclusively linked to the tracker project")

            latest = next(iter(transaction.aql.execute(
                """
                FOR row IN @@events
                    FILTER row.event_type IN ["task.upserted", "task.completed"]
                    FILTER row.source == @source AND row.project_key == @project
                    FILTER row.task_key == @task AND row.outcome == "applied"
                    SORT row.occurred_at_us DESC
                    LIMIT 1
                    RETURN row.occurred_at_us
                """,
                bind_vars={
                    "@events": self._events, "source": source,
                    "project": project_key, "task": event.task_key,
                },
            )), None)
            stale = latest is not None and event.occurred_at_us <= latest
            now = datetime.now(UTC)
            affected = []
            if not stale:
                affected.append(event.task_key)
                if isinstance(event, TaskUpserted):
                    updates = event.model_dump(include=TRACKER_TASK_FIELDS, exclude_unset=True)
                    if not attribution_only:
                        updates.update(event.model_dump(
                            include={"name", "description", "status"}, exclude_none=True,
                        ))
                    if "status" in updates:
                        previous = Task.model_validate(task) if task else Task(
                            key=event.task_key, name=event.name
                        )
                        updates.update(previous.status_changes(updates["status"], event.occurred_at))
                    if task is None:
                        nodes.insert(self._entity_payload(Task(key=event.task_key, created_at=event.occurred_at, **updates)))
                        link = ArchitectureLink(
                            source_key=project_key, target_key=event.task_key,
                            relationship_type="has_project_member", source="project-tracker",
                        )
                        edges.insert(self._edge_payload(link, now.isoformat()))
                        affected.append(project_key)
                    else:
                        nodes.update({
                            "_key": event.task_key,
                            **Task.model_validate(task).model_copy(update=updates).model_dump(
                                mode="json", include=set(updates)
                            ),
                        })
                else:
                    if task is None:
                        raise ArchitectureGraphError(f"Task '{event.task_key}' was not found")
                    previous = Task.model_validate(task)
                    changes = previous.status_changes("done", event.occurred_at)
                    nodes.update({
                        "_key": event.task_key,
                        **previous.model_copy(update=changes).model_dump(
                            mode="json", include=set(changes)
                        ),
                    })

            receipt = GraphEventReceipt(
                event_id=event.event_id, event_type=event.event_type,
                source=source, project_key=project_key, task_key=event.task_key,
                occurred_at=event.occurred_at, recorded_at=now,
                affected_entity_keys=affected, outcome="ignored_stale" if stale else "applied",
            )
            journal.insert({
                **receipt.model_dump(mode="json"), "_key": key,
                "payload": payload, "occurred_at_us": event.occurred_at_us,
            })
            return receipt

    def record_keycloak_access_audit(self, events: list[KeycloakAccessAuditEvent], projects: set[str]) -> int:
        """Record one bounded batch atomically with immutable provider identity."""
        inserted = 0
        recorded_at = datetime.now(UTC).isoformat()
        with self._transaction(with_events=True) as tx:
            nodes = tx.collection(self._entities)
            journal = tx.collection(self._events)
            for project in sorted(projects):
                self._require_entity_type(nodes, project, "Project")
            for event in events:
                if event.project_key not in projects:
                    raise ArchitectureGraphError("Keycloak event does not have a configured project")
                data = {
                    "event_type": KEYCLOAK_AUDIT_EVENT,
                    **event.model_dump(mode="json"),
                }
                key = architecture_key("keycloak-admin-event", event.realm_id, str(event.provider_event_id))
                existing = journal.get(key)
                if existing is not None:
                    if any(existing.get(field) != value for field, value in data.items()):
                        raise ArchitectureGraphError("A Keycloak event already has different audit evidence")
                    continue
                journal.insert({"_key": key, **data, "recorded_at": recorded_at})
                inserted += 1
        return inserted

    def project_audit_events(self, project, start, end):
        database = self._database()
        self._require_entity_type(database.collection(self._entities), project, "Project")
        # One bounded cursor captures the export window without paging across requests.
        rows = list(database.aql.execute(
            """
            FOR event IN @@events
                FILTER event.project_key == @project AND event.event_type IN @types
                LET github_link = event.event_type == "github_issue_link"
                FILTER !github_link OR event.issue_number != null
                LET guidance = event.event_type == "project.guidance.published"
                LET ci = event.event_type == "test.run.finished"
                LET keycloak = event.event_type == @keycloak
                LET at = DATE_TIMESTAMP(keycloak ? event.occurred_at : guidance ? event.published_at : event.recorded_at)
                FILTER at >= DATE_TIMESTAMP(@start) AND at < DATE_TIMESTAMP(@end)
                SORT at ASC, event._key ASC
                LIMIT @limit
                LET export = event.event_type == "project.audit.exported"
                LET detail = event.event_type == @retention
                    ? {actor_id: event.actor_id, batch_id: event.batch_id, outcome: "applied",
                       targets: (FOR target IN event.targets RETURN KEEP(target, ["kind", "key"]))}
                    : event.event_type == @hold
                    ? {actor_id: event.actor_id, batch_id: event.batch_id, outcome: "applied",
                       action: event.held ? "set" : "release", target: KEEP(event.target, ["kind", "key"])}
                    : github_link
                    ? {actor_id: event.recorded_by, task_key: event.task_key, repository: event.repository,
                       issue_number: event.issue_number, outcome: "applied"}
                    : export
                    ? {
                        actor_id: event.actor_id,
                        outcome: event.outcome,
                        start: event.start,
                        end: event.end,
                        records: event.records
                    }
                    : keycloak
                    ? {
                        source: "keycloak",
                        provider_event_id: event.provider_event_id,
                        realm_id: event.realm_id,
                        actor_realm_id: event.actor_realm_id,
                        actor_id: event.actor_id,
                        target_id: event.target_id,
                        group_id: event.group_id,
                        action: event.action,
                        permission: event.permission,
                        outcome: "applied"
                    }
                    : guidance
                    ? {actor_id: event.approved_by, guidance_version: event.version}
                    : ci
                        ? {
                            run_id: event.payload.run_id,
                            repository_key: event.payload.repository_key,
                            commit: event.payload.commit,
                            outcome: event.payload.status
                        }
                        : {task_key: event.task_key, outcome: event.outcome}
                RETURN MERGE({
                    id: event._key,
                    type: event.event_type,
                    at: DATE_ISO8601(at)
                }, detail)
            """,
            bind_vars={
                "@events": self._events,
                "project": project,
                "types": list(AUDIT_EVENT_TYPES),
                "keycloak": KEYCLOAK_AUDIT_EVENT,
                "retention": RETENTION_DELETED_EVENT,
                "hold": RETENTION_HOLD_EVENT,
                "start": start.isoformat() + "T00:00:00Z",
                "end": end.isoformat() + "T00:00:00Z",
                "limit": AUDIT_EXPORT_LIMIT + 1,
            },
        ))
        if len(rows) > AUDIT_EXPORT_LIMIT:
            raise ArchitectureGraphError("Audit window contains too many events. Use a shorter window.")
        return rows

    def record_audit_export(self, project, window, actor, request_id, outcome, records=None):
        with self._transaction(with_events=True) as tx:
            self._require_entity_type(tx.collection(self._entities), project, "Project")
            tx.collection(self._events).insert({
                "_key": f"audit-export-{request_id}",
                "event_type": "project.audit.exported",
                "project_key": project,
                "actor_id": actor,
                **window.model_dump(mode="json"),
                "outcome": outcome,
                "records": records,
                "recorded_at": datetime.now(UTC).isoformat(),
            })

    def project_retention_report(self, project, *, status=None, offset=0, limit=50):
        return self._retention_report(self._database(), project, status, offset, limit)

    def _retention_report(self, database, project, status, offset, limit, targets=None):
        self._require_entity_type(database.collection(self._entities), project, "Project")
        return next(database.aql.execute(
            """
            LET now = DATE_NOW()
            LET observationCutoff = DATE_TIMESTAMP(DATE_SUBTRACT(now, 180, "days"))
            LET usageCutoff = DATE_TIMESTAMP(DATE_SUBTRACT(now, 90, "days"))
            LET observations = (
                FOR edge IN @@edges
                    FILTER edge._from == @project_id OR edge._to == @project_id
                    FILTER edge.relationship_type IN [null, "belongs_to_project", "defines", "related_to", "about"]
                    LET id = edge._from == @project_id ? edge._to : edge._from
                    COLLECT entityId = id
                    LET node = DOCUMENT(@@entities, PARSE_IDENTIFIER(entityId).key)
                    FILTER node != null AND node._id == entityId AND node.entity_type == "Observation"
                    LET owners = (
                        FOR membership IN @@edges
                            FILTER membership._from == entityId AND membership.relationship_type == "belongs_to_project"
                            RETURN membership._to
                    )
                    FILTER LENGTH(owners) == 0 OR @project_id IN owners
                    LET at = IS_STRING(node.timestamp) AND IS_DATESTRING(node.timestamp)
                        ? DATE_TIMESTAMP(node.timestamp) : null
                    LET linked = FIRST(
                        FOR reference IN @@edges
                            FILTER reference._from == entityId OR reference._to == entityId
                            FILTER reference._from != @project_id AND reference._to != @project_id
                            LIMIT 1
                            RETURN true
                    )
                    LET reasons = APPEND(node.metadata.retention_hold ? ["explicit_hold"] : [],
                                         linked ? ["linked_record"] : [])
                    LET state = LENGTH(reasons) > 0 ? "protected" : at == null ? "unknown_age"
                        : at < observationCutoff ? "aged" : "within_window"
                    RETURN {kind: "observation", key: node._key, name: node.name,
                            timestamp: at == null ? null : DATE_ISO8601(at), state, reasons}
            )
            LET usage = (
                FOR event IN @@events
                    FILTER event.project_key == @project AND event.event_type == "retrieval.usage"
                    LET at = IS_STRING(event.timestamp) AND IS_DATESTRING(event.timestamp)
                        ? DATE_TIMESTAMP(event.timestamp) : null
                    LET reasons = event.retention_hold ? ["explicit_hold"] : []
                    LET state = LENGTH(reasons) > 0 ? "protected" : at == null ? "unknown_age"
                        : at < usageCutoff ? "aged" : "within_window"
                    RETURN {kind: "retrieval_usage", key: event._key, name: null,
                            timestamp: at == null ? null : DATE_ISO8601(at), state, reasons}
            )
            LET buckets = ["protected", "unknown_age", "aged", "within_window"]
            LET rows = (
                FOR record IN APPEND(observations, usage)
                    FILTER @status != null AND (@status == "all" OR record.state == @status)
                    FILTER @targets == null OR KEEP(record, ["kind", "key"]) IN @targets
                    SORT record.timestamp == null, record.timestamp, record.kind, record.key
                    LIMIT @offset, @limit
                    RETURN record
            )
            RETURN {
                as_of: DATE_ISO8601(now),
                mode: "report_only",
                windows_days: {observations: 180, retrieval_usage: 90},
                observations: MERGE(FOR bucket IN buckets RETURN {
                    [bucket]: LENGTH(FOR record IN observations FILTER record.state == bucket RETURN 1)
                }),
                retrieval_usage: MERGE(FOR bucket IN buckets RETURN {
                    [bucket]: LENGTH(FOR record IN usage FILTER record.state == bucket RETURN 1)
                }),
                records: rows
            }
            """,
            bind_vars={
                "@entities": self._entities, "@edges": self._edges, "@events": self._events,
                "project": project, "project_id": f"{self._entities}/{project}",
                "status": status, "offset": offset, "limit": limit, "targets": targets,
            },
        ))

    @staticmethod
    def _retention_batch_key(project, batch_id):
        return architecture_key("retention-batch-v1", project, str(batch_id))

    @staticmethod
    def _retention_batch_from_event(event):
        return RetentionBatch.model_validate({
            field: event[field] for field in RetentionBatch.model_fields
        })

    def read_retention_batch(self, project: str, batch_id: UUID) -> RetentionBatch:
        event = self._database().collection(self._events).get(self._retention_batch_key(project, batch_id))
        if not event or event.get("event_type") != RETENTION_DELETED_EVENT:
            raise ArchitectureGraphError("Retention batch was not found")
        return self._retention_batch_from_event(event)

    @staticmethod
    def _retention_fingerprint(record):
        data = {key: value for key, value in record.items() if key not in {"_id", "_rev"}}
        return sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    def _retention_collection(self, transaction, kind):
        return transaction.collection(self._entities if kind == "observation" else self._events)

    def _remove_retention_target(self, transaction, project, target):
        if target.kind == "observation":
            project_id = f"{self._entities}/{project}"
            target_id = f"{self._entities}/{target.key}"
            list(transaction.aql.execute(
                """
                FOR edge IN @@edges
                    FILTER (edge._from == @project AND edge._to == @target)
                        OR (edge._from == @target AND edge._to == @project)
                    REMOVE edge IN @@edges
                """,
                bind_vars={"@edges": self._edges, "project": project_id, "target": target_id},
            ))
        self._retention_collection(transaction, target.kind).delete(target.key)

    def _write_retention_event(self, transaction, batch):
        transaction.collection(self._events).insert({
            "_key": self._retention_batch_key(batch.project_key, batch.batch_id),
            "event_type": RETENTION_DELETED_EVENT,
            **batch.model_dump(mode="json"),
        })

    def apply_retention_batch(self, project: str, batch_id: UUID, actor: str, limit: int, *, prepare=None) -> RetentionBatch:
        if not 1 <= limit <= RETENTION_BATCH_LIMIT:
            raise ValueError(f"Retention batch limit must be 1 to {RETENTION_BATCH_LIMIT}")
        with self._transaction(with_events=True, write_edges=True) as transaction:
            journal = transaction.collection(self._events)
            existing = journal.get(self._retention_batch_key(project, batch_id))
            if existing is not None:
                if existing["event_type"] != RETENTION_DELETED_EVENT:
                    raise ArchitectureGraphError("Retention operation ID already belongs to a hold change")
                batch = self._retention_batch_from_event(existing)
                if batch.actor_id != actor:
                    raise ArchitectureGraphError("Retention batch already belongs to another operator")
                if prepare is not None:
                    prepare(batch)
                return batch

            preview = self._retention_report(transaction, project, "aged", 0, limit)
            targets = []
            for row in preview["records"]:
                record = self._retention_collection(transaction, row["kind"]).get(row["key"])
                targets.append(RetentionTarget(
                    kind=row["kind"], key=row["key"], fingerprint=self._retention_fingerprint(record),
                ))
            batch = RetentionBatch(
                project_key=project, batch_id=batch_id, actor_id=actor,
                recorded_at=datetime.fromisoformat(preview["as_of"]), targets=targets,
            )
            if prepare is not None:
                prepare(batch)
            for target in batch.targets:
                self._remove_retention_target(transaction, project, target)
            self._write_retention_event(transaction, batch)
            return batch

    def replay_retention_batch(self, batch: RetentionBatch) -> int:
        project = batch.project_key
        with self._transaction(with_events=True, write_edges=True) as transaction:
            journal = transaction.collection(self._events)
            existing = journal.get(self._retention_batch_key(project, batch.batch_id))
            if existing is not None and (
                existing["event_type"] != RETENTION_DELETED_EVENT or self._retention_batch_from_event(existing) != batch
            ):
                raise ArchitectureGraphError("Retention recovery batch conflicts with the stored audit event")

            targets = [{"kind": target.kind, "key": target.key} for target in batch.targets]
            preview = self._retention_report(transaction, project, "aged", 0, RETENTION_BATCH_LIMIT, targets)
            eligible = {(row["kind"], row["key"]) for row in preview["records"]}
            restored = []
            for target in batch.targets:
                record = self._retention_collection(transaction, target.kind).get(target.key)
                if record is None:
                    continue
                if (target.kind, target.key) not in eligible or self._retention_fingerprint(record) != target.fingerprint:
                    raise ArchitectureGraphError("Restored retention target changed or is protected; recovery stopped")
                restored.append(target)
            for target in restored:
                self._remove_retention_target(transaction, project, target)
            if existing is None:
                self._write_retention_event(transaction, batch)
            return len(restored)

    def _retention_hold_record(self, tx, project, kind, key):
        report = self._retention_report(tx, project, "all", 0, 1, [{"kind": kind, "key": key}])
        if not report["records"]:
            raise ArchitectureGraphError("Retention hold target was not found in the project")
        if kind == "observation":
            projects = list(tx.aql.execute(
                """
                FOR edge IN @@edges
                    FILTER edge._from == @target OR edge._to == @target
                    LET owner = DOCUMENT(edge._from == @target ? edge._to : edge._from)
                    FILTER owner.entity_type == "Project"
                    RETURN DISTINCT owner._key
                """,
                bind_vars={"@edges": self._edges, "target": f"{self._entities}/{key}"},
            ))
            if projects != [project]:
                raise ArchitectureGraphError("Retention holds require an exclusively owned observation")
        return self._retention_collection(tx, kind).get(key)

    def _write_retention_hold(self, tx, change):
        target = change.target
        collection = self._retention_collection(tx, target.kind)
        field = {"metadata": {"retention_hold": change.held}} if target.kind == "observation" else {
            "retention_hold": change.held,
        }
        collection.update({"_key": target.key, **field})
        tx.collection(self._events).insert({
            "_key": self._retention_batch_key(change.project_key, change.batch_id),
            "event_type": RETENTION_HOLD_EVENT, **change.model_dump(mode="json"),
        })

    def _existing_retention_hold(self, tx, project, batch_id):
        event = tx.collection(self._events).get(self._retention_batch_key(project, batch_id))
        if event is None:
            return None
        if event["event_type"] != RETENTION_HOLD_EVENT:
            raise ArchitectureGraphError("Retention operation ID already belongs to a deletion")
        return RetentionHoldChange.model_validate({
            field: event[field] for field in RetentionHoldChange.model_fields
        })

    def change_retention_hold(self, project, batch_id, actor, kind, key, held, *, prepare):
        with self._transaction(with_events=True, write_edges=True) as tx:
            change = self._existing_retention_hold(tx, project, batch_id)
            if change is not None:
                if (change.actor_id, change.target.kind, change.target.key, change.held) != (actor, kind, key, held):
                    raise ArchitectureGraphError("Retention operation ID has different hold details")
                prepare(change)
                return change
            record = self._retention_hold_record(tx, project, kind, key)
            change = RetentionHoldChange(
                project_key=project, batch_id=batch_id, actor_id=actor, held=held,
                recorded_at=datetime.now(UTC),
                target=RetentionTarget(kind=kind, key=key, fingerprint=self._retention_fingerprint(record)),
            )
            prepare(change)
            self._write_retention_hold(tx, change)
            return change

    def replay_retention_hold(self, change: RetentionHoldChange) -> bool:
        project, target = change.project_key, change.target
        with self._transaction(with_events=True, write_edges=True) as tx:
            existing = self._existing_retention_hold(tx, project, change.batch_id)
            if existing is not None:
                if existing != change:
                    raise ArchitectureGraphError("Stored retention hold conflicts with recovery journal")
                return False
            record = self._retention_hold_record(tx, project, target.kind, target.key)
            if self._retention_fingerprint(record) != target.fingerprint:
                raise ArchitectureGraphError("Restored hold target changed; recovery stopped")
            self._write_retention_hold(tx, change)
            return True

    def known_test_run_ids(self, repository_key: str, run_ids: list[str]) -> set[str]:
        if not run_ids:
            return set()
        ids_by_key = {
            architecture_key("test-run", "github-actions", repository_key, run_id): run_id
            for run_id in run_ids
        }
        existing = self._database().aql.execute(
            """
            FOR key IN @keys
                LET event = DOCUMENT(@collection, key)
                FILTER event.event_type == "test.run.finished"
                RETURN key
            """,
            bind_vars={"collection": self._events, "keys": list(ids_by_key)},
        )
        return {ids_by_key[key] for key in existing}

    def publish_test_run_node(self, transaction, key: str, run: TestRun) -> None:
        node = TestRunNode(
            key=key, name=f"CI run {run.run_id}", project_key=run.project_key,
            revision=CodeRevision(repository_key=run.repository_key, commit=run.commit),
            run_id=run.run_id, status=run.status, finished_at=run.finished_at,
            evidence_url=run.evidence_url, revision_basis=run.revision_basis,
        )
        self.put_delivery_node(transaction, node, run.repository_key, run.finished_at)
        if run.status != "passed" or run.revision_basis == "pr_head":
            return
        # A run can arrive after the task records the deployment.
        deployments = list(transaction.aql.execute(
            """FOR node IN @@nodes
               FILTER node.entity_type == "Deployment" AND node.project_key == @project
               FILTER node.revision.repository_key == @repository AND node.revision.commit == @commit
               RETURN node._key""",
            bind_vars={"@nodes": self._entities, "project": run.project_key,
                       "repository": run.repository_key, "commit": run.commit},
        ))
        edges = transaction.collection(self._edges)
        for deployment in deployments:
            edges.insert(self._edge_payload(ArchitectureLink(
                source_key=deployment, target_key=key, relationship_type="validated_by",
                source="project-workspace",
            ), run.finished_at.isoformat()), overwrite_mode="ignore")

    def put_delivery_node(self, transaction, node, repository_key, timestamp):
        transaction.collection(self._entities).insert(
            self._entity_payload(node), overwrite_mode="update",
        )
        edges = transaction.collection(self._edges)
        for source, relation in ((node.project_key, "has_project_member"), (repository_key, "references")):
            payload = self._edge_payload(
                ArchitectureLink(source_key=source, target_key=node.key,
                                 relationship_type=relation, source="delivery-evidence"),
                timestamp.isoformat(),
            )
            edges.insert(payload, overwrite_mode="ignore")

    def put_test_run(self, run: TestRun) -> TestRun:
        key = architecture_key("test-run", run.source, run.repository_key, run.run_id)
        payload = run.model_dump(mode="json")
        with self._transaction(with_events=True, write_edges=True) as transaction:
            events = transaction.collection(self._events)
            existing = events.get(key)
            if existing is not None:
                previous = TestRun.model_validate(existing["payload"])
                if run.adds_artifact_to(previous):
                    artifact_tests = {(item.name, item.source_path): item for item in run.named_tests}
                    reviewed = {(item.name, item.source_path): item for item in previous.named_tests if item.evidence_url}
                    if any(artifact_tests[key].status != reviewed[key].status for key in artifact_tests.keys() & reviewed.keys()):
                        raise ArchitectureGraphError("Artifact conflicts with a reviewed named result")
                    named = [*reviewed.values(), *(item for key, item in artifact_tests.items() if key not in reviewed)]
                    previous = TestRun.model_validate({**payload, "named_tests": named[:2000]})
                    events.update({"_key": key, "payload": previous.model_dump(mode="json")})
                elif previous.model_copy(update={"named_tests": [
                    item for item in previous.named_tests if item.evidence_url is None
                ]}) != run and previous != run and not previous.adds_artifact_to(run):
                    raise ArchitectureGraphError("This test run ID already has a different payload")
                self.publish_test_run_node(transaction, key, previous)
                return previous
            nodes = transaction.collection(self._entities)
            self._require_entity_type(nodes, run.project_key, "Project")
            repository = self._require_entity_type(nodes, run.repository_key, "Repository")
            linked = next(iter(transaction.aql.execute(
                """
                WITH @@entities
                FOR repo, edge IN 1..1 ANY @project @@edges
                    FILTER repo._key == @repository AND edge.relationship_type != "uses"
                    LIMIT 1
                    RETURN true
                """,
                bind_vars={
                    "@entities": self._entities, "@edges": self._edges,
                    "project": f"{self._entities}/{run.project_key}",
                    "repository": run.repository_key,
                },
            )), False)
            if repository.get("role") != "source" or not linked:
                raise ArchitectureGraphError("The source repository must be linked to the project")
            events.insert({
                "_key": key,
                "event_type": "test.run.finished",
                "source": run.source,
                "project_key": run.project_key,
                "occurred_at_us": int(run.finished_at.timestamp() * 1_000_000),
                "recorded_at": datetime.now(UTC).isoformat(),
                "affected_entity_keys": [run.project_key, run.repository_key],
                "payload": payload,
            })
            self.publish_test_run_node(transaction, key, run)
        return run

    def read_fix_workflow(
        self, project_key: str, run_id: str, issue_type: str, issue_index: int,
    ) -> FixWorkflow | None:
        key = architecture_key("ci-fix-workflow", project_key, run_id, issue_type, str(issue_index))
        row = self._database().collection(self._events).get(key)
        return FixWorkflow.model_validate(row["payload"]) if row else None

    def save_fix_workflow(self, workflow: FixWorkflow) -> FixWorkflow:
        issue = workflow.issue
        key = architecture_key(
            "ci-fix-workflow", workflow.project_key, issue.run_id, issue.issue_type,
            str(issue.failure_index),
        )
        with self._transaction(with_events=True) as transaction:
            events = transaction.collection(self._events)
            existing = events.get(key)
            revision = existing["payload"]["revision"] if existing else 0
            if revision != workflow.revision:
                raise ArchitectureGraphError("The saved fix workflow changed. Reopen the issue.")
            updated = workflow.model_copy(update={"revision": revision + 1})
            events.insert({
                "_key": key, "event_type": "test.fix.workflow", "project_key": workflow.project_key,
                "affected_entity_keys": [workflow.project_key],
                "payload": updated.model_dump(mode="json"),
            }, overwrite_mode="replace")
        return updated

    def latest_test_run(self, project_key: str) -> TestRunDetail | None:
        return self._read_test_run(project_key, None)

    def latest_passing_test_run(self, project_key: str) -> TestRunDetail | None:
        return self._read_test_run(project_key, None, passed_only=True)

    def read_test_run(self, project_key: str, run_id: str) -> TestRunDetail | None:
        return self._read_test_run(project_key, run_id)

    def list_test_runs(
        self, project_key: str, limit: int, cursor: str | None,
    ) -> TestRunHistory:
        rows = list(self._database().aql.execute(
            """
            LET boundary = @cursor == null ? null : DOCUMENT(@events, @cursor)
            FOR event IN @@events
                FILTER event.event_type == "test.run.finished" AND event.project_key == @key
                FILTER @cursor == null OR (
                    boundary != null AND boundary.project_key == @key
                    AND boundary.event_type == "test.run.finished"
                    AND (event.occurred_at_us < boundary.occurred_at_us
                        OR (event.occurred_at_us == boundary.occurred_at_us
                            AND event._key < boundary._key))
                )
                SORT event.occurred_at_us DESC, event._key DESC
                LIMIT @limit
                RETURN {cursor: event._key, run: KEEP(event.payload, [
                    "run_id", "commit", "finished_at", "status", "passed", "failed", "skipped",
                    "warning_count", "build_status", "counts_reported", "revision_basis"
                ])}
            """,
            bind_vars={
                "@events": self._events, "events": self._events, "key": project_key,
                "cursor": cursor, "limit": limit + 1,
            },
        ))
        return TestRunHistory(
            runs=[row["run"] for row in rows[:limit]],
            next_cursor=rows[limit - 1]["cursor"] if len(rows) > limit else None,
        )

    def recurring_test_failures(self, project_key: str, limit: int) -> RecurringTestFailures:
        rows = list(self._database().aql.execute(
            """
            FOR event IN @@events
                FILTER event.event_type == "test.run.finished" AND event.project_key == @key
                SORT event.occurred_at_us DESC, event._key DESC
                LIMIT @limit
                RETURN KEEP(event.payload, ["run_id", "finished_at", "failures"])
            """,
            bind_vars={"@events": self._events, "key": project_key, "limit": limit},
        ))
        groups: dict[tuple[str, str | None], dict[str, FailingAttempt]] = {}
        for row in rows:
            attempt = FailingAttempt.model_validate(row)
            for failure in row["failures"]:
                key = (failure["name"], failure.get("source_path"))
                groups.setdefault(key, {})[attempt.run_id] = attempt
        failures = [
            RecurringTestFailure(name=name, source_path=path, attempts=list(attempts.values()))
            for (name, path), attempts in groups.items() if len(attempts) >= 2
        ]
        failures.sort(
            key=lambda failure: (-len(failure.attempts), failure.name, failure.source_path or "")
        )
        return RecurringTestFailures(
            window_size=limit, attempts_examined=len(rows), failures=failures,
        )

    def read_test_run_for_commit(
        self, project_key: str, repository_key: str, commit: str,
    ) -> TestRun | None:
        rows = self._database().aql.execute(
            """
            FOR event IN @@events
                FILTER event.event_type == "test.run.finished" AND event.project_key == @project
                FILTER event.payload.repository_key == @repository AND event.payload.commit == @commit
                SORT event.occurred_at_us DESC, event._key DESC
                LIMIT 1
                RETURN event.payload
            """,
            bind_vars={
                "@events": self._events, "project": project_key,
                "repository": repository_key, "commit": commit,
            },
        )
        row = next(iter(rows), None)
        return TestRun.model_validate(row) if row else None

    def _read_test_run(
        self, project_key: str, run_id: str | None, *, passed_only: bool = False,
    ) -> TestRunDetail | None:
        database = self._database()
        payload = next(iter(database.aql.execute(
            """
            FOR event IN @@events
                FILTER event.event_type == "test.run.finished" AND event.project_key == @key
                FILTER @run_id == null OR event.payload.run_id == @run_id
                FILTER !@passed_only OR (
                    event.payload.status == "passed" AND NOT_NULL(event.payload.revision_basis, "artifact") == "artifact"
                    AND event.payload.counts_reported != false AND event.payload.passed > 0
                )
                SORT event.occurred_at_us DESC, event._key DESC
                LIMIT 1
                RETURN event.payload
            """,
            bind_vars={
                "@events": self._events, "key": project_key,
                "run_id": run_id, "passed_only": passed_only,
            },
        )), None)
        if payload is None:
            return None
        run = TestRun.model_validate(payload)
        paths = sorted({failure.source_path for failure in run.failures if failure.source_path})
        links: dict[str, list[TestValidationLink]] = {}
        if paths:
            rows = database.aql.execute(
                """
                WITH @@entities
                LET repo = DOCUMENT(@repository)
                FOR suite IN @@entities
                    FILTER repo != null AND suite.entity_type == "TestSuite"
                    FILTER (suite.repository_key == repo._key OR
                        (suite.repository_key == null AND suite.repository == repo.name))
                        AND suite.source_path IN @paths
                    FOR target, edge IN 1..1 INBOUND suite._id @@edges
                        FILTER edge.relationship_type == "validated_by"
                        FILTER target.entity_type IN ["ADR", "Constraint"]
                        SORT target.entity_type, target.name, target._key
                        RETURN DISTINCT {path: suite.source_path, link: {
                            key: target._key, name: target.name, entity_type: target.entity_type,
                            memory_key: target.memory_key
                        }}
                """,
                bind_vars={
                    "@entities": self._entities, "@edges": self._edges,
                    "repository": f"{self._entities}/{run.repository_key}", "paths": paths,
                },
            )
            for row in rows:
                links.setdefault(row["path"], []).append(TestValidationLink.model_validate(row["link"]))
        return TestRunDetail(
            **run.model_dump(exclude={"failures"}),
            failures=[
                TestFailureDetail(**failure.model_dump(), validations=links.get(failure.source_path, []))
                for failure in run.failures
            ],
        )

    def put_link(
        self, link: ArchitectureLink, *, required_revision: CodeRevision | None = None,
        revision_entity: str | None = None, project_key: str | None = None,
    ) -> ArchitectureRelationship:
        if project_key is not None and (
            link.relationship_type != "supports_goal" or link.source_key == link.target_key
        ):
            raise ArchitectureGraphError("Project goal links require two different goals and the supports_goal relationship")
        if link.source in {_STATIC_SOURCE, "reviewed-inference"} or link.source_revision is not None:
            raise ArchitectureGraphError(
                "The static-analysis source is reserved for Python ingestion"
            )
        if link.source.startswith(
            (
                _OBSERVATION_SOURCE_PREFIX,
                _GOAL_SOURCE_PREFIX,
                _CONSTRAINT_SOURCE_PREFIX,
                _CONVERSATION_SOURCE_PREFIX,
            )
        ):
            raise ArchitectureGraphError("This relationship source prefix is reserved")
        payload = self._edge_payload(link, datetime.now(UTC).isoformat())
        with self._transaction() as transaction:
            nodes = transaction.collection(self._entities)
            edges = transaction.collection(self._edges)
            locations = []
            endpoints = {}
            for key in (link.source_key, link.target_key):
                row = nodes.get(key)
                if project_key is not None and (
                    row is None or row["entity_type"] != "Goal" or row.get("project_key") not in (None, project_key)
                    or self._direct_projects(nodes, edges, key) != {project_key}
                ):
                    raise ArchitectureGraphError("Both goals must belong exclusively to the selected project")
                if row is None:
                    raise ArchitectureGraphError(f"Architecture entity '{key}' was not found")
                node = _ENTITY.validate_python(row)
                if required_revision is not None and key == revision_entity and (
                    node.index_state != "current" or node.source_revision != required_revision
                ):
                    raise ArchitectureGraphError("The selected evidence revision changed. Refresh and try again")
                endpoints[key] = row
                location = node.code_location()
                if location is not None:
                    locations.append(location.model_dump(mode="json", exclude={"url"}))
            left = endpoints[payload["source_key"]]
            right = endpoints[payload["target_key"]]
            kind = payload["relationship_type"]
            if kind == "validated_by" and left["entity_type"] == "Deployment":
                left_revision, right_revision = left["revision"], right.get("revision", {})
                if (right["entity_type"] != "TestRun" or right.get("status") != "passed"
                        or right.get("revision_basis") == "pr_head"
                        or left["project_key"] != right["project_key"]
                        or any(left_revision[field] != right_revision.get(field)
                               for field in ("repository_key", "commit"))):
                    raise ArchitectureGraphError("A deployment requires passing CI for its exact project and revision")
            required_types = {
                "belongs_to_project": (None, "Project"),
                "deploys": ("Deployment", "RuntimeComponent"),
                "depends_on": ("RuntimeComponent", "RuntimeComponent"),
                "blocked_by": ("Task", "Task"),
                "about": ("Observation", None),
            }
            if kind in required_types and any(
                expected is not None and node["entity_type"] != expected
                for node, expected in zip((left, right), required_types[kind])
            ):
                raise ArchitectureGraphError(f"Invalid endpoint types for {kind}")
            previous = edges.get(payload["_key"])
            if previous:
                payload["created_at"] = previous["created_at"]
            payload["cited_code"] = (previous or {}).get("cited_code", []) or locations
            result = edges.insert(payload, overwrite_mode="replace", return_new=True)
        return ArchitectureRelationship.model_validate(result["new"]).model_copy(
            update={
                "source_key": link.source_key,
                "target_key": link.target_key,
                "relationship_type": link.relationship_type,
            }
        )

    def replace_index(
        self, index: ArchitectureIndex, *, capture_order: str | None = None,
    ) -> int:
        entities = [
            {**self._entity_payload(node), "repository": index.repository, "index_state": "current"}
            for node in index.entities
        ]
        keys = {node["_key"] for node in entities}
        if len(keys) != len(entities) or any(
            link.source_key not in keys
            or link.target_key not in keys
            or link.source != _STATIC_SOURCE
            for link in index.links
        ):
            raise ArchitectureGraphError(
                "An index must contain unique entities and all static link endpoints"
            )
        roots = [
            node for node in entities
            if node["entity_type"] == "Repository" and node.get("role") == "source"
        ]
        if (len(roots) != 1 or roots[0]["_key"] != index.repository_key
                or roots[0]["name"] != index.repository):
            raise ArchitectureGraphError("An index must contain its source repository")
        root, = roots
        root_key = index.repository_key
        now = datetime.now(UTC).isoformat()
        root["last_indexed_at"] = now
        edges = {}
        for link in index.links:
            payload = self._edge_payload(link, now)
            edges[payload["_key"]] = {
                **payload, "index_repository": index.repository, "index_repository_key": root_key,
            }

        with self._transaction() as transaction:
            previous = transaction.collection(self._entities).get(root_key)
            previous_order = (previous or {}).get("capture_index_order", "")
            if capture_order and previous and (
                previous_order > capture_order or previous["name"] != index.repository
            ):
                return 0
            if capture_order or previous_order:
                root["capture_index_order"] = capture_order or previous_order
            # For the first upgrade of a legacy index, use its original namespace
            # to migrate only rows whose ownership was previously stored by name.
            legacy = index.namespace if (
                previous and previous.get("index_state") and not previous.get("repository_key")
                and previous.get("repository") == index.namespace
            ) else None
            collision = list(
                transaction.aql.execute(
                    """
                FOR node IN @@entities
                    FILTER node._key IN @keys
                    FILTER !(node._key == @root_key AND node.entity_type == "Repository"
                        AND node.role == "source")
                    FILTER node.index_state == null OR (
                        node.repository_key != @root_key AND
                        !(node.repository_key == null AND @legacy != null AND node.repository == @legacy)
                    )
                    LIMIT 1
                    RETURN node._key
                """,
                    bind_vars={
                        "@entities": self._entities,
                        "keys": sorted(keys),
                        "legacy": legacy,
                        "root_key": root_key,
                    },
                )
            )
            if collision:
                raise ArchitectureGraphError(
                    f"Indexed key '{collision[0]}' is owned by another source"
                )

            for start in range(0, len(entities), _BATCH_SIZE):
                list(
                    transaction.aql.execute(
                        """
                    FOR node IN @nodes
                        INSERT node IN @@entities OPTIONS {overwriteMode: "replace"}
                    """,
                        bind_vars={
                            "@entities": self._entities,
                            "nodes": entities[start : start + _BATCH_SIZE],
                        },
                    )
                )
            edge_rows = list(edges.values())
            for start in range(0, len(edge_rows), _BATCH_SIZE):
                list(
                    transaction.aql.execute(
                        """
                    FOR link IN @links
                        UPSERT {_key: link._key}
                            INSERT link
                            UPDATE UNSET(link, "created_at") IN @@edges
                    """,
                        bind_vars={
                            "@edges": self._edges,
                            "links": edge_rows[start : start + _BATCH_SIZE],
                        },
                    )
                )
            list(
                transaction.aql.execute(
                    """
                FOR edge IN @@edges
                    FILTER edge.source == @source AND (
                        edge.index_repository_key == @root_key OR
                        (edge.index_repository_key == null AND @legacy != null
                            AND edge.index_repository == @legacy)
                    )
                    FILTER edge._key NOT IN @keys
                    REMOVE edge IN @@edges
                """,
                    bind_vars={
                        "@edges": self._edges,
                        "root_key": root_key,
                        "legacy": legacy,
                        "source": _STATIC_SOURCE,
                        "keys": list(edges),
                    },
                )
            )
            list(
                transaction.aql.execute(
                    """
                FOR node IN @@entities
                    FILTER node.index_state == "current" AND (
                        node.repository_key == @root_key OR
                        (node.repository_key == null AND @legacy != null AND node.repository == @legacy)
                    )
                    FILTER node._key NOT IN @keys
                    UPDATE node WITH {index_state: "stale", repository_key: @root_key,
                                      repository: @repository} IN @@entities
                """,
                    bind_vars={
                        "@entities": self._entities,
                        "repository": index.repository,
                        "root_key": root_key,
                        "legacy": legacy,
                        "keys": sorted(keys),
                    },
                )
            )
        return len(edges)

    def read_entity(self, key: str) -> ArchitectureEntity | None:
        row = self._database().collection(self._entities).get(key)
        return _ENTITY.validate_python(row) if row is not None else None

    def find_memory_entities(self, key: str) -> list[ArchitectureEntity]:
        rows = self._database().aql.execute(
            """
            FOR node IN @@entities
                FILTER node.memory_key == @key AND node.entity_type IN ["ADR", "DomainConcept"]
                FILTER node.index_state != "stale"
                SORT node._key
                RETURN node
            """,
            bind_vars={"@entities": self._entities, "key": key},
        )
        return [_ENTITY.validate_python(row) for row in rows]

    def project_source_repositories(self, key: str) -> list[Repository]:
        rows = self._database().aql.execute(
            """
            WITH @@entities
            FOR node, edge IN 1..1 ANY @seed @@edges
                FILTER node.entity_type == "Repository" AND node.role == "source"
                FILTER node.index_state != "stale" AND edge.relationship_type != "uses"
                SORT LOWER(node.name), node._key
                RETURN DISTINCT node
            """,
            bind_vars={
                "@entities": self._entities, "@edges": self._edges,
                "seed": f"{self._entities}/{key}",
            },
        )
        return [Repository.model_validate({**row, "key": row["_key"]}) for row in rows]

    def change_impact(self, project: str, repository: str, paths: list[str]) -> ChangeImpact:
        scope = self.project_scope(project, strict_scope=True, include_details=False)
        allowed = {entity.key for entity in scope.entities}
        if repository not in allowed:
            return ChangeImpact()
        repo = self.read_entity(repository)
        rows = self._database().aql.execute(
            """
            WITH @@nodes
            LET code = (
                FOR node IN @@nodes
                    FILTER node._key IN @allowed AND node.source_path IN @paths AND node.index_state == "current"
                    FILTER node.repository_key == @repository OR (node.repository_key == null AND node.repository == @name)
                    RETURN node
            )
            LET endpoints = UNION_DISTINCT(
                (FOR node IN code FILTER node.entity_type == "ApiEndpoint" RETURN node._id),
                (FOR edge IN @@edges
                    FILTER edge._from IN code[*]._id AND edge.relationship_type == "implements"
                    LET endpoint = DOCUMENT(edge._to)
                    FILTER endpoint._key IN @allowed AND endpoint.entity_type == "ApiEndpoint"
                    FILTER endpoint.index_state != "stale"
                    RETURN edge._to)
            )
            LET components = (
                FOR edge IN @@edges
                    FILTER edge._to IN endpoints AND edge.relationship_type == "defines"
                    LET node = DOCUMENT(edge._from)
                    FILTER node._key IN @allowed AND node.entity_type == "RuntimeComponent"
                    RETURN DISTINCT node._id
            )
            LET related = UNION_DISTINCT(code[*]._id, endpoints, components)
            LET callers = (
                FOR edge IN @@edges
                    FILTER edge._to IN code[*]._id AND edge._from NOT IN related
                    FILTER edge.relationship_type == "uses"
                    RETURN DISTINCT edge._from
            )
            LET rules = (
                FOR edge IN @@edges
                    FILTER edge._from IN related AND edge.relationship_type IN ["implements", "constrained_by"]
                    LET node = DOCUMENT(edge._to)
                    FILTER node._key IN @allowed AND node.entity_type IN ["ADR", "Constraint"]
                    RETURN DISTINCT node._id
            )
            LET coverage = (
                FOR edge IN @@edges
                    FILTER edge._from IN UNION_DISTINCT(rules, related) AND edge.relationship_type == "validated_by"
                    LET suite = DOCUMENT(edge._to)
                    FILTER suite.entity_type == "TestSuite"
                    RETURN DISTINCT edge._to
            )
            LET groups = (
                FOR ids IN [callers, components, rules, coverage]
                    RETURN (
                        FOR id IN ids
                            LET node = DOCUMENT(id)
                            FILTER node._key IN @allowed AND node.index_state != "stale"
                            SORT LOWER(node.name), node._key
                            LIMIT 31
                            RETURN {key: node._key, name: node.name,
                                    entity_type: node.entity_type, source_path: node.source_path}
                    )
            )
            RETURN {matched_paths: SORTED_UNIQUE(code[*].source_path),
                    indexed_commits: SORTED_UNIQUE(REMOVE_VALUE(code[*].source_revision.commit, null)),
                    callers: groups[0], components: groups[1], rules: groups[2],
                    coverage: groups[3]}
            """,
            bind_vars={"@nodes": self._entities, "@edges": self._edges, "allowed": sorted(allowed),
                       "repository": repository, "name": repo.name if repo else "", "paths": paths},
        )
        row = next(iter(rows))
        group_names = ("callers", "components", "rules", "coverage")
        truncated = any(len(row[name]) > 30 for name in group_names)
        for name in group_names:
            row[name] = row[name][:30]
        return ChangeImpact.model_validate({
            **row, "indexed_at": getattr(repo, "last_indexed_at", None), "truncated": truncated,
        })

    def captured_change_files(self, project: str, repository: str, commit: str) -> tuple[list[ChangeFile], bool]:
        rows = self._database().aql.execute(
            """
            FOR node IN @@nodes
                FILTER node.source == "commit" AND node.metadata.capture_project == @project
                LET change = node.metadata.change_details
                FILTER change.repository_key == @repository AND change.revision == @commit
                SORT change.truncated ASC, node.timestamp DESC
                LIMIT 1
                LET url = FIRST(FOR evidence IN APPEND(node.evidence || [], [node.metadata.github_commit_url])
                    FILTER IS_STRING(evidence) AND STARTS_WITH(evidence, "https://github.com/")
                    AND RIGHT(evidence, LENGTH(@commit) + 8) == CONCAT("/commit/", @commit)
                    LIMIT 1 RETURN evidence)
                RETURN MERGE(change, {published_commit_url: url})
            """,
            bind_vars={"@nodes": self._entities, "project": project, "repository": repository, "commit": commit},
        )
        change = next(iter(rows), None) or {}
        paths = change.get("changed_files") or []
        statuses = change.get("file_changes") or {}
        files = []
        for path in paths[:300]:
            index = (change.get("line_index") or {}).get(path, [])
            ranges = [(lo, hi) for lo, hi, _ in index] or (change.get("line_ranges") or {}).get(path, [])
            files.append(ChangeFile(path=path, status=statuses.get(path), line_ranges=ranges, line_index=index,
                                    published_commit_url=change.get("published_commit_url")))
        return files, bool(change.get("truncated") or len(paths) > 300)

    def timeline_change_evidence(self, project: str, repository: str, shas: list[str], paths: list[str]) -> dict:
        scope = self.project_scope(project, strict_scope=True, include_details=False)
        allowed = [entity.key for entity in scope.entities]
        if repository not in allowed:
            return {"tasks": [], "decisions": [], "runs": [], "captures": []}
        rows = self._database().aql.execute(
            """
            LET code = (
              FOR node IN @@nodes
                FILTER node._key IN @allowed AND node.source_path IN @paths
                FILTER node.repository_key == @repository OR (node.repository_key == null AND node.repository == @name)
                RETURN node._id
            )
            LET decisions = (
              FOR edge IN @@edges
                FILTER edge.relationship_type IN ["implements", "implemented_by", "validates", "validated_by"]
                FILTER edge._from IN code OR edge._to IN code
                LET adr = DOCUMENT(edge._from IN code ? edge._to : edge._from)
                FILTER adr._key IN @allowed AND adr.entity_type == "ADR"
                COLLECT key = adr._key, name = adr.name
                SORT name
                RETURN {key, name}
            )
            LET tasks = (
              FOR node IN @@nodes
                FILTER node._key IN @allowed AND node.entity_type == "Task"
                LET revisions = (
                  FOR commit IN NOT_NULL(node.metadata.task_completion.commits, [])
                    FILTER commit.repository_key == @repository AND commit.sha IN @shas
                    RETURN DISTINCT commit.sha
                )
                FILTER LENGTH(revisions) > 0
                RETURN {key:node._key, name:node.name, revisions}
            )
            LET captures = (
              FOR node IN @@nodes
                FILTER node._key IN @allowed AND node.source == "commit" AND node.metadata.capture_project == @project
                LET item = node.metadata.change_details
                FILTER item.repository_key == @repository AND item.revision IN @shas
                RETURN {key:node._key, sha:item.revision}
            )
            LET runs = (
              FOR event IN @@events
                FILTER event.project_key == @project AND event.event_type == "test.run.finished"
                LET run = event.payload
                FILTER run.repository_key == @repository AND run.commit IN @shas
                SORT event.occurred_at_us DESC, event._key DESC
                RETURN KEEP(run, ["run_id", "commit", "status", "counts_reported", "revision_basis", "passed", "failed", "skipped"])
            )
            RETURN {tasks, decisions, runs, captures}
            """,
            bind_vars={"@nodes": self._entities, "@events": self._events, "@edges": self._edges,
                       "project": project, "repository": repository, "shas": shas, "paths": paths,
                       "allowed": allowed, "name": next((entity.name for entity in scope.entities
                                                        if entity.key == repository), "")},
        )
        return next(iter(rows))

    def change_test_runs(
        self, project: str, repository: str, commits: list[str],
    ) -> dict[str, TestRun]:
        rows = self._database().aql.execute(
            """
            FOR event IN @@events
                FILTER event.event_type == "test.run.finished" AND event.project_key == @project
                FILTER event.payload.repository_key == @repository AND event.payload.commit IN @shas
                FILTER event.payload.revision_basis != "pr_head"
                SORT event.occurred_at_us DESC, event._key DESC
                RETURN event.payload
            """,
            bind_vars={
                "@events": self._events, "project": project,
                "repository": repository, "shas": commits,
            },
        )
        runs: dict[str, TestRun] = {}
        for row in rows:
            if row["commit"] not in runs:
                runs[row["commit"]] = TestRun.model_validate(row)
        return runs

    def record_reviewed_named_test(self, project, repository, commit, run_id, result: NamedTestResult):
        """Attach independently reviewed required-check evidence to an existing exact run."""
        key = architecture_key("test-run", "github-actions", repository, run_id)
        with self._transaction(with_events=True, with_entities=False) as transaction:
            events = transaction.collection(self._events)
            event = events.get(key)
            if event is None:
                raise ArchitectureGraphError("Import the exact CI run before adding named evidence")
            run = TestRun.model_validate(event["payload"])
            if (run.project_key, run.repository_key, run.commit, run.run_id) != (
                project, repository, commit, run_id,
            ) or run.revision_basis == "pr_head" or run.status != "passed":
                raise ArchitectureGraphError("Named evidence requires the exact passing project run")
            run_url = (run.evidence_url or "").split("/attempts/", 1)[0]
            if not run_url or not result.evidence_url or not result.evidence_url.startswith(run_url + "/job/"):
                raise ArchitectureGraphError("Named evidence must link a job from the imported run")
            identity = (result.name, result.source_path)
            existing = next((item for item in run.named_tests if (item.name, item.source_path) == identity), None)
            if existing:
                if existing.status != result.status or existing.evidence_url not in (None, result.evidence_url):
                    raise ArchitectureGraphError("Named evidence conflicts with the stored test outcome")
                return existing
            updated = TestRun.model_validate({
                **run.model_dump(), "named_tests": [*run.named_tests, result],
            })
            events.update({"_key": key, "payload": updated.model_dump(mode="json")})
            return result

    def change_branch_cleanups(self, project: str, urls: list[str]) -> dict[str, BranchCleanup]:
        rows = self._database().aql.execute(
            """
            FOR event IN @@events
                FILTER event.event_type == "test.fix.workflow" AND event.project_key == @project
                LET fix = event.payload
                FILTER fix.publication.url IN @urls AND fix.branch_deleted_at != null
                SORT fix.branch_deleted_at DESC, event._key DESC
                RETURN { url: fix.publication.url, branch: fix.fix_branch.branch,
                         deleted_at: fix.branch_deleted_at }
            """,
            bind_vars={"@events": self._events, "project": project, "urls": urls},
        )
        cleanups: dict[str, BranchCleanup] = {}
        for row in rows:
            if row["url"] not in cleanups:
                cleanups[row["url"]] = BranchCleanup.model_validate(row)
        return cleanups

    def record_usage(self, receipt: UsageReceipt, owner: str, session: str | None) -> None:
        self._database().collection(self._events).insert({
            "_key": f"usage-{receipt.request_id}", "event_type": "retrieval.usage",
            "owner": owner, "usage_session": session, **receipt.model_dump(mode="json"),
        })

    def read_usage(self, request_id: str, owner: str) -> UsageReceipt | None:
        row = self._database().collection(self._events).get(f"usage-{request_id}")
        if not row or row.get("owner") != owner or row.get("event_type") != "retrieval.usage":
            return None
        return UsageReceipt.model_validate(row)

    def report_usage(self, request_id: str, owner: str, outcome: UsageOutcome) -> UsageReceipt | None:
        key = f"usage-{request_id}"
        with self._transaction(with_events=True) as transaction:
            journal = transaction.collection(self._events)
            row = journal.get(key)
            if not row or row.get("owner") != owner or row.get("event_type") != "retrieval.usage":
                return None
            result = UsageReceipt.model_validate(row)
            result.outcome = outcome
            result.response_tokens = outcome.response_tokens
            result.total_tokens = result.query_tokens + result.context_tokens + (outcome.response_tokens or 0)
            if result.savings_tokens is not None:
                result.naive_rag_tokens = result.total_tokens + result.savings_tokens
            journal.update({"_key": key, **result.model_dump(mode="json")})
            return result

    def query_usage(
        self, scope: UsageScope, project: str | None, session: str | None, *, allowed_projects: list[str] | None = None,
    ) -> tuple[list[dict], list[UsageReceipt]]:
        if (scope == "session" and not session) or (scope == "project" and not project):
            return [], []
        database = self._database()
        bindings = {"@events": self._events, "scope": scope, "project": project, "session": session, "allowed": allowed_projects}
        selection = """
        FOR row IN @@events
            FILTER row.event_type == "retrieval.usage"
            FILTER @allowed == null OR row.project_key IN @allowed
            FILTER @scope != "project" OR row.project_key == @project
            FILTER @scope != "session" OR row.usage_session == @session
        """
        groups = list(database.aql.execute(selection + """
            COLLECT day = LEFT(row.timestamp, 10), method = row.method
                AGGREGATE requests = COUNT(row),
                    query_tokens = SUM(row.query_tokens),
                    context_tokens = SUM(row.context_tokens),
                    response_tokens = SUM(NOT_NULL(row.response_tokens, 0)),
                    total_tokens = SUM(row.total_tokens),
                    savings_tokens = SUM(NOT_NULL(row.savings_tokens, 0)),
                    measured_savings_requests = SUM(row.savings_tokens == null ? 0 : 1),
                    reported_outcomes = SUM(row.outcome == null ? 0 : 1),
                    successful_completions = SUM(row.outcome.completed == true ? 1 : 0),
                    retries = SUM(NOT_NULL(row.outcome.follow_up_retries, 0))
            RETURN {day, method, requests, query_tokens, context_tokens, response_tokens,
                    total_tokens, savings_tokens, measured_savings_requests, reported_outcomes,
                    successful_completions, retries}
        """, bind_vars=bindings))
        recent = database.aql.execute(selection + """
            SORT row.timestamp DESC, row.request_id DESC
            LIMIT 20
            RETURN row
        """, bind_vars=bindings)
        return groups, [UsageReceipt.model_validate(row) for row in recent]

    def save_development_outcome(self, outcome: DevelopmentOutcome, actor: str) -> OutcomeReceipt:
        key = architecture_key("development-outcome", outcome.project_key, outcome.repository_key, outcome.change_id)
        with self._transaction(with_events=True, read_edges=True) as transaction:
            journal = transaction.collection(self._events)
            existing = journal.get(key)
            if existing is not None:
                previous = OutcomeReceipt.model_validate(existing)
                if previous.outcome != outcome:
                    raise ArchitectureGraphError("A different outcome already exists for this change")
                return previous
            nodes = transaction.collection(self._entities)
            self._require_entity_type(nodes, outcome.project_key, "Project")
            repo = self._require_entity_type(nodes, outcome.repository_key, "Repository")
            edges = transaction.collection(self._edges)
            if repo.get("role") != "source" or outcome.project_key not in self._direct_projects(
                nodes, edges, outcome.repository_key,
            ):
                raise ArchitectureGraphError("Source repository is outside the project")
            if outcome.task_key:
                self._require_entity_type(nodes, outcome.task_key, "Task")
                if self._direct_projects(nodes, edges, outcome.task_key) != {outcome.project_key}:
                    raise ArchitectureGraphError("Task is outside the project")
            for rule in outcome.violated_constraints:
                constraint = self._require_entity_type(nodes, rule, "Constraint")
                if constraint.get("repository") != repo["name"] and not (
                    outcome.project_key in self._direct_projects(nodes, edges, rule)
                    or self._constraint_governs_repository(nodes, edges, rule, repo["name"])
                ):
                    raise ArchitectureGraphError("Constraint is outside the project and repository")
            receipt = OutcomeReceipt(
                key=key, outcome=outcome, recorded_at=datetime.now(UTC), recorded_by=actor,
            )
            journal.insert({
                "_key": key, "event_type": "development.outcome",
                "project_key": outcome.project_key,
                **receipt.model_dump(mode="json"),
            })
            return receipt

    def _constraint_governs_repository(self, nodes, edges, rule: str, repository: str) -> bool:
        handle = f"{self._entities}/{rule}"
        for edge in edges.find({"_to": handle, "relationship_type": "constrained_by"}):
            target = nodes.get(edge["source_key"])
            if target and target.get("repository") == repository and target.get("index_state") != "stale":
                return True
        return False

    def effectiveness_graph(
        self, project: str, allowed: list[str], repositories: list[str], repository: str | None, *,
        repository_key: str | None = None, strict_scope: bool = False,
    ) -> dict:
        rows = self._database().aql.execute(
            """
            WITH @@entities
            LET owned = (
                FOR node IN @@entities
                    FILTER !@strict AND node.repository IN @repositories AND node.index_state == "stale"
                    RETURN node._key
            )
            LET seeds = @repository == null ? @allowed : (
                FOR node IN @@entities
                    FILTER node._key IN @allowed
                    FILTER node._key == @repository_key OR (@repository_key != null AND node.repository_key == @repository_key)
                        OR (node.repository_key == null AND node.repository == @repository)
                        OR (node.entity_type == "Task" AND @repository_key IN
                            NOT_NULL(node.metadata.task_completion.commits[*].repository_key, []))
                    RETURN node._key
            )
            LET nearby = (
                FOR key IN seeds
                    FOR node, edge IN 1..1 ANY CONCAT(@entities_name, "/", key) @@edges
                        FILTER node.index_state != "stale"
                        FILTER node.metadata.capture_project == null OR node.metadata.capture_project == @project
                        FILTER (node._key IN @allowed AND node.entity_type IN
                                ["ADR", "Constraint", "Goal", "Observation", "Task", "TestSuite"]
                                AND edge.relationship_type != "uses")
                            OR (!@strict AND node.entity_type IN ["ADR", "Constraint", "Goal"] AND edge.relationship_type IN
                                ["implements", "constrained_by", "supports_goal", "validated_by"])
                        RETURN node._key
            )
            LET keys = UNION_DISTINCT(seeds, nearby, @repository == null ? [@project] : [])
            LET nodes = (
                FOR key IN keys
                    LET node = DOCUMENT(@entities_name, key)
                    FILTER node != null AND node.index_state != "stale"
                    RETURN {key, name: node.name, type: node.entity_type, kind: node.role, memory_key: node.memory_key,
                            status: node.status, started_at: node.started_at, ended_at: node.ended_at,
                            completion_commits: (
                                FOR commit IN (node.entity_type == "Task"
                                    ? NOT_NULL(node.metadata.task_completion.commits, []) : [])
                                    FILTER @repository_key == null OR commit.repository_key == @repository_key
                                    RETURN KEEP(commit, ["repository_key", "sha", "change_actor"])
                            ),
                            enforcement: node.enforcement_status,
                            documented: (IS_STRING(node.rule) AND LENGTH(node.rule) > 0
                                AND IS_STRING(node.authority) AND LENGTH(node.authority) > 0)
                                OR (node.entity_type == "Goal" AND LENGTH(node.success_criteria) > 0),
                            automatic: node.metadata.capture_project == @project AND node.source != "agent_reflection",
                            suggestions: LENGTH(node.suggestions)}
            )
            LET links = (
                FOR edge IN @@edges
                    FILTER edge.source_key IN keys AND edge.target_key IN keys
                    RETURN {source: edge.source_key, target: edge.target_key,
                        type: edge.relationship_type, inferred: edge.source == "static-analysis" AND edge.confidence < 1}
            )
            RETURN {nodes, links, stale: LENGTH(owned)}
            """,
            bind_vars={
                "@entities": self._entities, "@edges": self._edges, "entities_name": self._entities,
                "strict": strict_scope, "project": project, "allowed": allowed, "repositories": repositories, "repository": repository, "repository_key": repository_key,
            },
        )
        return next(iter(rows))

    def project_runtime_impact(self, project: str, component: str | None) -> RuntimeImpact | None:
        rows = self._database().aql.execute(
            """
            WITH @@nodes
            LET owner = DOCUMENT(@project_id)
            FILTER owner != null AND owner.entity_type == "Project"
            LET components = (
                FOR node, edge IN 1..1 ANY @project_id @@edges
                    FILTER node.entity_type == "RuntimeComponent" AND node.index_state != "stale"
                    FILTER edge.relationship_type IN ["belongs_to_project", "defines"]
                    COLLECT key = node._key, name = node.name
                    SORT LOWER(name), key
                    RETURN {key, name}
            )
            LET selected = @component == null ? FIRST(components).key : @component
            FILTER selected == null OR selected IN components[*].key
            LET links = (
                FOR edge IN @@edges
                    FILTER edge.relationship_type == "depends_on"
                    FILTER edge.source_key IN components[*].key AND edge.target_key IN components[*].key
                    SORT edge.source_key, edge.target_key, edge.confidence DESC, edge.updated_at DESC, edge._key
                    RETURN KEEP(edge, ["source_key", "target_key", "source", "confidence", "updated_at"])
            )
            LET outages = (
                FOR obs IN @@nodes
                    FILTER selected != null AND obs.entity_type == "Observation"
                    FILTER obs.runtime_outage.project_key == @project
                    FILTER selected IN NOT_NULL(obs.subject_entity_keys, [])
                    SORT DATE_TIMESTAMP(NOT_NULL(obs.runtime_outage.started_at, obs.timestamp)) DESC, obs._key
                    LIMIT 26
                    RETURN MERGE(KEEP(obs, ["name", "source", "summary", "timestamp", "evidence", "runtime_outage"]),
                                 {key: obs._key})
            )
            RETURN {components, selected, links, outages}
            """,
            bind_vars={"@nodes": self._entities, "@edges": self._edges, "project": project,
                       "project_id": f"{self._entities}/{project}", "component": component},
        )
        row = next(iter(rows), None)
        if row is None:
            return None
        links = [RuntimeDependency.model_validate(link) for link in row["links"]]
        selected = row["selected"]
        return RuntimeImpact(
            components=row["components"], selected=selected,
            dependencies=[link for link in links if link.source_key == selected],
            dependent_paths=dependent_paths(selected, links) if selected else [],
            outages=row["outages"][:25], outages_truncated=len(row["outages"]) > 25,
        )

    def project_delivery_evidence(self, project: str, revision: str | None = None,
                                  repository: str | None = None, *,
                                  include_inventory: bool = False) -> ProjectDeliveryEvidence | None:
        rows = self._database().aql.execute(
            """
            WITH @@entities
            LET owner = DOCUMENT(@project_id)
            FILTER owner != null AND owner.entity_type == "Project"
            LET components = (
                FOR node, edge IN 1..1 ANY @project_id @@edges
                    FILTER node.entity_type == "RuntimeComponent" AND node.index_state != "stale"
                    FILTER edge.relationship_type IN ["belongs_to_project", "defines"]
                    RETURN DISTINCT {key: node._key, name: node.name}
            )
            LET deployments = (
                FOR node IN @@entities
                    FILTER node.entity_type == "Deployment" AND node.project_key == @project
                    FILTER @revision == null OR node.revision.commit == @revision
                    FILTER @repository == null OR node.revision.repository_key == @repository
                    SORT DATE_TIMESTAMP(node.verified_at) DESC, node._key
                    LET targets = (
                        FOR component, edge IN 1..1 OUTBOUND node._id @@edges
                            FILTER edge.relationship_type == "deploys"
                            FILTER component._key IN components[*].key
                            FILTER @repository == null OR component._key IN (node.component_receipts || [])[*].component_key
                            RETURN DISTINCT component._key
                    )
                    LET linked = (
                        FOR run, edge IN 1..1 OUTBOUND node._id @@edges
                            FILTER edge.relationship_type == "validated_by"
                            RETURN DISTINCT run._key
                    )
                    LET exact = (
                        FOR run IN @@entities
                            FILTER run.entity_type == "TestRun" AND run.project_key == @project
                            FILTER run.revision.repository_key == node.revision.repository_key
                            FILTER run.revision.commit == node.revision.commit
                            FILTER run.revision_basis != "pr_head"
                            SORT DATE_TIMESTAMP(run.finished_at) DESC, run._key
                            RETURN run
                    )
                    LET passing = FIRST(FOR run IN exact FILTER run.status == "passed" AND run._key IN linked RETURN run)
                    LET failure = FIRST(FOR run IN exact FILTER run.status == "failed" RETURN run)
                    LET unexpected = LENGTH(MINUS(linked, (
                        FOR run IN exact FILTER run.status == "passed" RETURN run._key
                    ))) > 0
                    RETURN {
                        targets,
                        evidence: {
                            deployment: @include_inventory ? node : MERGE(node, {component_receipts: (
                                FOR receipt IN (node.component_receipts || []) RETURN UNSET(receipt, "inventory")
                            )}),
                            ci_status: unexpected ? "conflicting" : passing ? "verified" : failure ? "failed" : "missing",
                            ci_run: unexpected ? null : (passing ? passing : failure)
                        }
                    }
            )
            LET unassigned = (
                FOR item IN deployments FILTER LENGTH(item.targets) == 0 RETURN item.evidence
            )
            RETURN {
                components: (
                    FOR component IN components
                        SORT LOWER(component.name), component.key
                        LET latest = FIRST(FOR item IN deployments
                            FILTER component.key IN item.targets RETURN item.evidence)
                        LET receipts = (
                            FOR item IN deployments
                                FILTER component.key IN item.targets AND item.evidence.deployment.environment != null
                                COLLECT environment = item.evidence.deployment.environment INTO entries = item.evidence
                                LET newest = FIRST(FOR entry IN entries
                                    SORT DATE_TIMESTAMP(entry.deployment.verified_at) DESC, entry.deployment.key
                                    RETURN entry)
                                SORT environment
                                RETURN newest
                        )
                        RETURN MERGE(component, {evidence: latest, receipts})
                ),
                unassigned: SLICE(unassigned, 0, 25),
                unassigned_count: LENGTH(unassigned)
            }
            """,
            bind_vars={"@entities": self._entities, "@edges": self._edges,
                       "project_id": f"{self._entities}/{project}", "project": project, "revision": revision,
                       "repository": repository, "include_inventory": include_inventory},
        )
        row = next(iter(rows), None)
        return ProjectDeliveryEvidence.model_validate(row) if row is not None else None

    def rule_evidence_links(
        self, project: str, key: str, record: bool = False,
    ) -> tuple[RuleEvidenceNode, list[RuleEvidenceLink]] | None:
        if not isinstance(self.read_entity(project), Project):
            return None
        scope = self.project_scope(project, strict_scope=True, include_details=False)
        keys = [item.key for item in scope.entities]
        if record:
            matches = sorted(item.key for item in scope.entities
                             if item.entity_type == "ADR" and item.memory_key == key)
            if not matches:
                return None
            key = matches[0]
        if key not in keys:
            return None
        node = self.read_entity(key)
        if not isinstance(node, (ArchitectureADR, Constraint)):
            return None
        rows = self._database().aql.execute(
            """
            WITH @@nodes
            FOR target, edge IN 1..1 ANY @rule @@edges
                FILTER target._key IN @keys
                LET relationship = edge.target_key == @key
                    ? (edge.relationship_type == "implements" ? "implemented_by"
                        : edge.relationship_type == "constrained_by" ? "constrains" : null)
                    : (edge.relationship_type == "validated_by" ? "validated_by" : null)
                FILTER relationship == "validated_by" ? target.entity_type == "TestSuite"
                    : relationship != null AND target.entity_type IN @code
                LET known = FIRST(
                    FOR code IN NOT_NULL(edge.cited_code, [])
                        FILTER code.entity_key == target._key AND code.revision.repository_key IN @keys
                        RETURN code
                )
                LET revision = edge.source_revision.repository_key IN @keys ? edge.source_revision : null
                SORT LOWER(target.name), target._key, edge.source
                RETURN {
                    node: MERGE(KEEP(target, ["name", "entity_type", "source_path"]),
                        {key: target._key,
                         repository_key: target.repository_key IN @keys ? target.repository_key : null,
                         source_revision: target.source_revision.repository_key IN @keys ? target.source_revision : null}),
                    relationship, source: edge.source, confidence: edge.confidence, location: known, revision
                }
            """,
            bind_vars={"@nodes": self._entities, "@edges": self._edges, "rule": f"{self._entities}/{key}",
                       "keys": keys, "key": key, "code": IMPLEMENTING_CODE},
        )
        rule = RuleEvidenceNode(key=node.key, name=node.name, entity_type=node.entity_type)
        return rule, [RuleEvidenceLink.model_validate(row) for row in rows]

    def rule_evidence_candidates(
        self, project: str, rule: str, repository: str, commit: str, query: str, target: str | None = None,
    ) -> list[RuleEvidenceNode]:
        scope = self.project_scope(project, strict_scope=True, include_details=False)
        keys = [item.key for item in scope.entities]
        if rule not in keys or repository not in keys:
            return []
        rows = self._database().aql.execute(
            """
            FOR node IN @@nodes
                FILTER node._key IN @keys AND node.index_state == "current"
                FILTER node.entity_type IN @types
                FILTER node.source_revision.repository_key == @repository AND node.source_revision.commit == @commit
                FILTER @target == null OR node._key == @target
                FILTER @query == "" OR CONTAINS(LOWER(node.name), @query) OR CONTAINS(LOWER(node.source_path), @query)
                SORT LOWER(node.name), node._key
                LIMIT 25
                RETURN MERGE(KEEP(node, ["name", "entity_type", "source_path", "repository_key", "source_revision"]),
                             {key: node._key})
            """,
            bind_vars={"@nodes": self._entities, "keys": keys, "types": [*IMPLEMENTING_CODE, "TestSuite"],
                       "repository": repository, "commit": commit, "query": query.casefold(), "target": target},
        )
        return [RuleEvidenceNode.model_validate(row) for row in rows]

    def attach_rule_evidence(self, project: str, rule: str, attachment: RuleEvidenceAttachment, actor: str):
        scoped = self.rule_evidence_links(project, rule)
        if scoped is None:
            return None
        rule_node, _ = scoped
        candidates = self.rule_evidence_candidates(
            project, rule, attachment.repository_key, attachment.commit, "", attachment.entity_key,
        )
        if not candidates:
            raise ArchitectureGraphError("The evidence must be indexed in this project for the selected commit")
        candidate, = candidates
        suite = candidate.entity_type == "TestSuite"
        kind = "validated_by" if suite else "implements" if rule_node.entity_type == "ADR" else "constrained_by"
        source, target = (rule, candidate.key) if suite else (candidate.key, rule)
        return self.put_link(
            ArchitectureLink(source_key=source, target_key=target, relationship_type=kind,
                             source=f"reviewed-evidence:{attachment.commit}:{actor}"[:500]),
            required_revision=candidate.source_revision, revision_entity=candidate.key,
        )

    def project_observation_subjects(self, project: str, revision: str | None) -> ObservationSubjects | None:
        if not isinstance(self.read_entity(project), Project):
            return None
        scope = self.project_scope(project, strict_scope=True, include_details=False)
        rows = list(self._database().aql.execute(
            """
            WITH @@nodes
            FOR observation_key IN @keys
                LET obs = DOCUMENT(@node_collection, observation_key)
                FILTER obs.entity_type == "Observation"
                LET revision = obs.source_revision.repository_key IN @keys ? obs.source_revision : null
                FILTER @revision == null OR revision.commit == @revision
                SORT DATE_TIMESTAMP(obs.timestamp) DESC, obs._key
                LET subjects = (
                    FOR subject, edge IN 1..1 OUTBOUND obs._id @@edges
                        FILTER edge.relationship_type == "about" AND (subject._key == @project OR subject._key IN @keys)
                        COLLECT key = subject._key, name = subject.name, type = subject.entity_type
                        SORT LOWER(name), key
                        RETURN {key, name, entity_type: type}
                )
                FILTER LENGTH(subjects) > 0
                LIMIT 51
                RETURN MERGE(KEEP(obs, ["name", "summary", "source", "timestamp", "evidence"]),
                             {key: observation_key, subjects, source_revision: revision})
            """,
            bind_vars={"@nodes": self._entities, "@edges": self._edges, "node_collection": self._entities,
                       "keys": [item.key for item in scope.entities], "revision": revision, "project": project},
        ))
        return ObservationSubjects(
            observations=[ObservationSubject.model_validate(row) for row in rows[:50]],
            truncated=len(rows) > 50,
        )

    def project_relationship(
        self, project: str, source: str, target: str, kind: RelationshipType, provenance: str | None,
    ) -> ArchitectureNeighborhood | None:
        if not isinstance(self.read_entity(project), Project):
            return None
        scope = self.project_scope(project, strict_scope=True, include_details=False)
        keys = {project, *(node.key for node in scope.entities)}
        if source not in keys or target not in keys:
            return None
        row = next(iter(self._database().aql.execute(
            """
            FOR edge IN @@edges
                FILTER edge.source_key == @source AND edge.target_key == @target
                FILTER edge.relationship_type == @kind
                FILTER @provenance == null OR edge.source == @provenance
                SORT edge.confidence DESC, edge.updated_at DESC, edge._key
                LIMIT 1
                RETURN edge
            """,
            bind_vars={"@edges": self._edges, "source": source, "target": target,
                       "kind": kind, "provenance": provenance},
        )), None)
        center, other = self.read_entity(source), self.read_entity(target)
        if row is None or center is None or other is None:
            return None
        path = ArchitecturePath(entity=other, nodes=[center, other], relationships=[row])
        return ArchitectureNeighborhood(center=center, paths=[path], truncated=False)

    def project_timeline(
        self, project: str, allowed: list[str], query: ProjectTimelineQuery, document_entries: list[dict],
    ) -> ProjectTimeline:
        result, = self._database().aql.execute(
            """
            LET ci_days = (
              FOR event IN @@events
                FILTER @include_health AND event.project_key == @project
                FILTER event.event_type == "test.run.finished"
                LET day = LEFT(DATE_ISO8601(event.payload.finished_at), 10)
                FILTER day != null AND (@start == null OR day >= @start) AND (@end == null OR day <= @end)
                COLLECT date = day INTO runs = {payload:event.payload, time:event.occurred_at_us, key:event._key}
                LET latest = FIRST(
                  FOR run IN runs
                    SORT run.time DESC, run.key DESC
                    LIMIT 1
                    RETURN run.payload
                )
                RETURN {day:date, ci_runs:LENGTH(runs), latest_run:latest}
            )
            LET latest_test = FIRST(FOR day IN ci_days SORT day.day DESC LIMIT 1 RETURN day.latest_run)
            LET graph_items = (
              FOR node IN @@nodes
                FILTER !@health_only OR @include_health
                FILTER node._key IN @allowed
                FILTER node.metadata.capture_project == null OR node.metadata.capture_project == @project
                FILTER node.metadata.workspace_project == null OR node.metadata.workspace_project == @project
                LET observation_kind = node.source IN ["commit", "pull_request", "index"] ? node.source : "observation"
                LET architecture_kind = node.entity_type == "ADR" AND node.memory_key IN @dated_records
                  ? null : @architecture[node.entity_type]
                LET revision = node.source == "commit" ? node.metadata.event_id : null
                FILTER !@related_only OR node._key IN @related_keys OR revision IN @related_revisions
                FILTER @include_health OR architecture_kind == null OR LENGTH(@kinds) == 0 OR architecture_kind IN @kinds
                LET repository_indexed_at = architecture_kind != null AND node.index_state == "current"
                  ? (node.entity_type == "Repository" ? node.last_indexed_at
                     : node.repository_key IN @allowed ? DOCUMENT(@nodes_name, node.repository_key).last_indexed_at
                     : null) : null
                LET indexed_at = repository_indexed_at != null ? repository_indexed_at
                  : architecture_kind != null AND node.index_state == "current" ? MAX(
                    FOR edge IN @@edges
                      FILTER edge._from == node._id OR edge._to == node._id
                      FILTER edge.source == @static AND IS_STRING(edge.updated_at)
                      LET other = edge._from == node._id ? edge.target_key : edge.source_key
                      FILTER other IN @allowed
                      RETURN edge.updated_at
                  ) : null
                LET ownership = architecture_kind != null AND indexed_at == null AND node.created_at == null
                  ? FIRST(
                    FOR edge IN @@edges
                      FILTER edge._from == node._id OR edge._to == node._id
                      FILTER IS_STRING(edge.created_at)
                      LET other = edge._from == node._id ? edge._to : edge._from
                      LET from_project = other == @project_id
                      LET owner = from_project ? null : DOCUMENT(other)
                      FILTER from_project OR (edge._to == node._id AND edge.relationship_type == "defines"
                        AND owner.entity_type == "Repository" AND owner._key IN @allowed)
                      SORT DATE_TIMESTAMP(edge.created_at)
                      LIMIT 1
                      RETURN {date:edge.created_at, from_project}
                  ) : null
                LET milestones = (
                  node.entity_type == "Task" ? [
                    {kind:"task", action:"Created", time:node.created_at, basis:"recorded"},
                    {kind:"task", action:"Started", time:node.started_at, basis:"occurred"},
                    {kind:"task", action:node.status == "cancelled" ? "Cancelled" : "Completed", time:node.ended_at, basis:"occurred"}
                  ] :
                  node.entity_type == "Observation" && node.source != "ci" ? [
                    {kind:observation_kind, action:"Captured", time:node.timestamp, basis:"occurred"}
                  ] :
                  node.entity_type IN ["Constraint", "Goal", "Risk"] ? [
                    {kind:LOWER(node.entity_type), action:"Recorded", time:node.created_at, basis:"recorded"},
                    {kind:LOWER(node.entity_type), action:"Updated", time:node.updated_at != node.created_at ? node.updated_at : null, basis:"recorded"}
                  ] : architecture_kind != null ? [{
                    kind:architecture_kind, action:indexed_at != null ? "Indexed"
                      : node.created_at != null ? "Recorded"
                      : ownership.from_project ? "Linked to project" : "Linked to repository",
                    time:NOT_NULL(indexed_at, node.created_at, ownership.date), basis:"recorded"
                  }] : []
                )
                FOR item IN milestones
                  FILTER item.time != null AND (@include_health OR LENGTH(@kinds) == 0 OR item.kind IN @kinds)
                  RETURN {id:CONCAT(node._key, ":", item.action), kind:item.kind, title:node.name,
                          action:item.action, timestamp:item.time, basis:item.basis,
                          source:node.source, destination:"entities", key:node._key,
                          revision_match:revision IN @related_revisions}
            )
            LET deliveries = (
              FOR node IN @@nodes
                FILTER @include_health OR LENGTH(@kinds) == 0 OR "deployment" IN @kinds
                FILTER node._key IN @allowed AND node.entity_type == "Observation"
                FILTER node.metadata.workspace_project == @project
                FILTER !@related_only OR node._key IN @related_keys
                FOR commit IN NOT_NULL(node.metadata.task_completion.commits, [])
                  FILTER commit.delivery == "deployed" AND commit.delivery_url != null
                  RETURN {id:CONCAT(node._key, ":deployment:", commit.repository_key, ":", commit.sha),
                          kind:"deployment", title:node.name, action:"Deployment reported", timestamp:node.timestamp,
                          basis:"recorded", source:"Task completion evidence", destination:"entities", key:node._key}
            )
            LET journal_items = (
              FOR event IN @@events
                FILTER event.project_key == @project
                LET item = (
                  event.event_type == "test.run.finished" ? {
                    kind:"test_run", title:CONCAT("CI run ", event.payload.run_id), action:event.payload.status,
                    time:event.payload.finished_at, basis:"occurred", destination:"Testing", source:event.source,
                    run_id:event.payload.run_id, revision:CONCAT(event.payload.repository_key, ":", event.payload.commit)
                  } :
                  event.event_type == "project.guidance.published" ? {
                    kind:"guidance", title:CONCAT("Project guidance v", event.version), action:"Published",
                    time:event.published_at, basis:"recorded", destination:"Guidance", source:"Project guidance"
                  } :
                  event.event_type IN ["task.completed", "task.upserted"] && event.outcome == "applied"
                    && event.task_key IN @allowed ? {
                    kind:"task", title:NOT_NULL(event.payload.name, DOCUMENT(@nodes_name, event.task_key).name),
                    action:event.event_type == "task.completed" ? "Tracker completion" : "Tracker update",
                    time:event.occurred_at, basis:"occurred", destination:"entities", key:event.task_key, source:event.source
                  } :
                  event.event_type == "development.outcome" && event.outcome.memory_evaluation != null ? {
                    kind:"evaluation", title:event.outcome.memory_evaluation.pair_id,
                    action:event.outcome.memory_evaluation.condition == "memorygraph" ? "Memory-assisted trial" : "Repository-only trial",
                    time:event.outcome.occurred_at, basis:"occurred", destination:"Effectiveness", source:"Codex evaluation"
                  } : null
                )
                FILTER item != null AND item.title != null AND item.time != null
                FILTER !@related_only OR item.key IN @related_keys OR item.run_id IN @related_runs
                  OR item.revision IN @related_revisions
                FILTER @include_health OR LENGTH(@kinds) == 0 OR item.kind IN @kinds
                RETURN {id:event._key, kind:item.kind, title:item.title, action:item.action,
                        timestamp:item.time, basis:item.basis, source:item.source,
                        destination:item.destination, key:item.key, run_id:item.run_id,
                        revision_match:item.revision IN @related_revisions}
            )
            LET check_reports = (
              FOR node IN @@nodes
                FILTER @include_health OR LENGTH(@kinds) == 0 OR "test_check" IN @kinds
                FILTER node._key IN @allowed AND node.entity_type == "Observation"
                FILTER node.metadata.workspace_project == @project
                FILTER !@related_only OR node._key IN @related_keys
                LET checks = node.metadata.task_completion.checks
                FILTER IS_ARRAY(checks) AND LENGTH(checks) > 0
                LET time = DATE_ISO8601(node.timestamp)
                LET day = LEFT(time, 10)
                FILTER day != null AND (@start == null OR day >= @start) AND (@end == null OR day <= @end)
                SORT time DESC, node._key ASC
                RETURN {key:node._key, timestamp:time, checks}
            )
            LET check_days = (
              FOR report IN check_reports
                FILTER @include_health
                COLLECT day = LEFT(report.timestamp, 10) INTO reports = report
                RETURN {day, reports}
            )
            LET check_items = (
              FOR report IN check_reports
                FOR i IN 0..LENGTH(report.checks)-1
                  LET check = report.checks[i]
                  RETURN {id:CONCAT(report.key, ":check:", i), kind:"test_check", title:check.command,
                          action:check.result, timestamp:report.timestamp, basis:"recorded",
                          source:"Task completion report", destination:"entities", key:report.key}
            )
            LET items = (
              FOR item IN UNION(graph_items, deliveries, journal_items, @documents, check_items)
                FILTER !@related_only OR item.destination != "records" OR item.key IN @related_keys
                LET millis = DATE_TIMESTAMP(item.timestamp)
                FILTER millis != null
                LET timestamp = DATE_ISO8601(millis)
                LET day = LEFT(timestamp, 10)
                FILTER (@start == null OR day >= @start) AND (@end == null OR day <= @end)
                RETURN MERGE(item, {timestamp})
            )
            LET totals = (
              FOR item IN items
                FILTER @include_health
                COLLECT kind = item.kind WITH COUNT INTO total
                RETURN {kind, total}
            )
            LET counts = ZIP(totals[*].kind, totals[*].total)
            LET commit_files = (
              FOR node IN @@nodes
                FILTER @include_health AND node._key IN @allowed
                FILTER node.entity_type == "Observation" AND node.source == "commit"
                FILTER node.metadata.capture_project == @project
                LET details = node.metadata.change_details
                FILTER details.repository_key IN @allowed AND IS_ARRAY(details.changed_files)
                LET repo = DOCUMENT(@nodes_name, details.repository_key)
                LET timestamp = DATE_ISO8601(node.timestamp)
                LET day = LEFT(timestamp, 10)
                FILTER day != null AND (@start == null OR day >= @start) AND (@end == null OR day <= @end)
                LET evidence = FIRST(NOT_NULL(node.evidence, []))
                LET candidate = NOT_NULL(node.metadata.github_commit_url, evidence, "")
                LET github_url = STARTS_WITH(candidate, "https://github.com/") ? candidate : null
                LET origin = github_url != null ? "github"
                  : STARTS_WITH(NOT_NULL(evidence, ""), "git commit ") ? "local" : "unknown"
                FOR path IN UNIQUE(details.changed_files)
                  RETURN {path, repository:repo.name, repository_key:repo._key, timestamp, source:origin, source_url:github_url,
                          action:NOT_NULL(details.file_changes[path], "changed"), key:node._key,
                          revision:details.revision, branch:details.branch}
            )
            LET code = (
              FOR item IN commit_files
                COLLECT repository = item.repository, repository_key = item.repository_key, path = item.path INTO events = item
                LET ordered = (
                  FOR event IN events
                    SORT event.timestamp ASC, event.key ASC
                    RETURN event
                )
                LET commit_date = LAST(ordered).timestamp
                SORT commit_date DESC, repository, path
                RETURN {repository, repository_key, path, events:ordered}
            )
            LET rows = (
              FOR item IN items
                FILTER !@health_only AND (LENGTH(@kinds) == 0 OR item.kind IN @kinds)
                SORT item.timestamp DESC, item.id ASC
                LIMIT @offset, @fetch
                RETURN item
            )
            RETURN {rows, latest_test, counts, code, ci_days, check_days,
                    check_report:@include_health ? FIRST(check_reports) : null}
            """,
            bind_vars={
                "@nodes": self._entities, "@events": self._events, "nodes_name": self._entities,
                "@edges": self._edges, "project_id": f"{self._entities}/{project}",
                "project": project, "allowed": allowed, "kinds": query.selected_kinds,
                "start": query.start.isoformat() if query.start else None,
                "end": query.end.isoformat() if query.end else None,
                "offset": query.offset, "fetch": query.limit + 1,
                "architecture": ARCHITECTURE_KINDS, "static": _STATIC_SOURCE,
                "dated_records": list({entry["key"] for entry in document_entries}),
                "related_only": query.related_only,
                "related_keys": query.related_keys, "related_runs": query.related_runs,
                "related_revisions": query.related_revisions,
                "include_health": query.offset == 0 and not query.related_only, "health_only": query.health_only, "documents": document_entries,
            },
        )
        rows = result["rows"]
        latest = TestRunSummary.model_validate(result["latest_test"]) if result["latest_test"] else None
        checks = {row["day"]: row["reports"] for row in result["check_days"]}
        days = {}
        for item in result["ci_days"]:
            run = TestRunSummary.model_validate(item["latest_run"])
            days[item["day"]] = TimelineTestDay(
                **item, reports=checks.pop(item["day"], []), health=ci_run_health(run),
            )
        days.update({day: TimelineTestDay(day=day, ci_runs=0, reports=reports) for day, reports in checks.items()})
        return ProjectTimeline(
            entries=rows[:query.limit], test_days=[days[day] for day in sorted(days)],
            counts=result["counts"], code=result["code"], check_report=result["check_report"],
            test_result=latest, test_health=ci_run_health(latest),
            next_offset=query.offset + query.limit if len(rows) > query.limit else None,
        )

    def effectiveness_events(
        self, project: str, repository: str | None, start: str | None, end: str | None,
    ) -> list[dict]:
        return list(self._database().aql.execute(
            """
            FOR row IN @@events
                FILTER row.project_key == @project
                LET outcome = IS_OBJECT(row.outcome) ? row.outcome : {}
                LET repo = NOT_NULL(outcome.repository_key, row.repository_key, row.payload.repository_key)
                FILTER @repository == null OR repo == @repository
                LET at = NOT_NULL(outcome.occurred_at, row.occurred_at, row.timestamp, row.payload.finished_at, row.recorded_at)
                LET day = at == null ? null : LEFT(DATE_ISO8601(at), 10)
                FILTER row.event_type == "development.outcome"
                    OR ((@start == null OR day >= @start) AND (@end == null OR day <= @end))
                FILTER row.event_type IN ["development.outcome", "task.completed", "task.upserted", "retrieval.usage", "test.run.finished"]
                RETURN KEEP(row, ["event_type", "outcome", "payload", "task_key", "comparison",
                    "occurred_at", "recorded_at"])
            """,
            bind_vars={
                "@events": self._events, "project": project, "repository": repository,
                "start": start, "end": end,
            },
        ))

    def read_agent_registry(self) -> dict:
        return self._database().collection(self._events).get("agent-registry") or {
            "revision": 0, "agents": {},
        }

    def save_agent_registry(self, agent: str, config: dict, revision: int, actor: str) -> None:
        with self._transaction(with_events=True) as tx:
            journal = tx.collection(self._events)
            previous = journal.get("agent-registry") or {"revision": 0, "agents": {}}
            if previous["revision"] != revision:
                raise ArchitectureGraphError("Agent settings changed. Reload before saving.")
            active = tx.aql.execute(
                """
                FOR job IN @@entities
                    FILTER job.entity_type == "Execution" AND job.agent == @agent
                    FILTER job.state IN ["READY", "RUNNING", "BLOCKED", "CANCEL_REQUESTED"]
                    LIMIT 1 RETURN true
                """,
                bind_vars={"@entities": self._entities, "agent": agent},
            )
            if next(iter(active), False):
                raise ArchitectureGraphError("Wait for active executions for this agent to finish.")
            journal.insert({
                "_key": "agent-registry", "event_type": "agent.settings",
                "revision": revision + 1, "agents": previous["agents"] | {agent: config},
                "updated_by": actor, "updated_at": datetime.now(UTC).isoformat(),
            }, overwrite_mode="replace")

    def link_task_commit_evidence(self, project, repository, sha, capture_key):
        outcomes = list(self._database().aql.execute(
            """
            FOR outcome IN @@nodes
                FILTER outcome.entity_type == "Observation" AND outcome.source == "project-workspace"
                FILTER outcome.metadata.workspace_project == @project
                LET commits = NOT_NULL(outcome.metadata.task_completion.commits, [])
                LET matches = (FOR commit IN commits
                    FILTER commit.repository_key == @repository AND commit.sha == @sha RETURN 1)
                FILTER LENGTH(matches) > 0
                RETURN outcome._key
            """,
            bind_vars={"@nodes": self._entities, "project": project, "repository": repository, "sha": sha},
        ))
        for outcome in outcomes:
            self.put_link(ArchitectureLink(
                source_key=outcome, target_key=capture_key, relationship_type="references",
                source="project-workspace",
            ))

    def register_automatic_project(self, project_key: str, text: str) -> None:
        """Grant enrollment access and seed published guidance together."""
        registration = architecture_key("codex-enrollment", project_key)
        with self._transaction(with_events=True) as transaction:
            self._require_entity_type(transaction.collection(self._entities), project_key, "Project")
            journal = transaction.collection(self._events)
            if journal.get(registration):
                return
            state = GuidanceState.model_validate(journal.get(_guidance_key(project_key)) or {})
            if state.revision == 0 and not state.draft and not state.published:
                now = datetime.now(UTC)
                state.revision = 1
                state.published = PublishedGuidance(
                    text=text, edited_by="codex-enrollment", edited_at=now,
                    approved_by="codex-enrollment", published_at=now, version=1,
                )
                self.insert_guidance_version(journal, project_key, state.published)
                self.write_guidance_state(journal, project_key, state)
            journal.insert({"_key": registration, "event_type": "codex.project.enrolled",
                            "project_key": project_key})

    def automatic_project_keys(self) -> list[str]:
        return list(self._database().aql.execute(
            "FOR e IN @@events FILTER e.event_type == 'codex.project.enrolled' RETURN e.project_key",
            bind_vars={"@events": self._events},
        ))

    def read_guidance_state(self, project_key: str | None) -> GuidanceState:
        key = _guidance_key(project_key)
        return GuidanceState.model_validate(
            self._database().collection(self._events).get(key) or {},
        )

    def list_guidance_versions(
        self, project_key: str | None, before: int, limit: int,
    ) -> list[PublishedGuidance]:
        rows = self._database().aql.execute(
            """
            FOR event IN @@events
                FILTER event.event_type == @event_type
                FILTER event.project_key == @project AND event.version < @before
                SORT event.version DESC
                LIMIT @limit
                RETURN event
            """,
            bind_vars={
                "@events": self._events, "project": project_key, "before": before, "limit": limit,
                "event_type": _guidance_event_type(project_key, "published"),
            },
        )
        return [PublishedGuidance.model_validate(row) for row in rows]

    def save_guidance_draft(
        self, project_key: str | None, revision: int, text: str, actor: str,
    ) -> None:
        self._change_guidance(project_key, revision, actor, text=text)

    def approve_guidance(self, project_key: str | None, revision: int, actor: str) -> None:
        self._change_guidance(project_key, revision, actor, text=None)

    def _change_guidance(
        self, project_key: str | None, revision: int, actor: str, *, text: str | None,
    ) -> None:
        key = _guidance_key(project_key)
        with self._transaction(with_events=True) as transaction:
            if project_key is not None:
                self._require_entity_type(transaction.collection(self._entities), project_key, "Project")
            journal = transaction.collection(self._events)
            state = GuidanceState.model_validate(journal.get(key) or {})
            if revision != state.revision:
                raise ArchitectureGraphError("Guidance changed. Reload it before continuing.")
            state.revision += 1
            now = datetime.now(UTC)
            if text is not None:
                state.draft = GuidanceDraft(text=text, edited_by=actor, edited_at=now)
            else:
                if state.draft is None:
                    raise ArchitectureGraphError("Save a draft before approving it.")
                version = (state.published.version if state.published else 0) + 1
                state.published = PublishedGuidance(
                    **state.draft.model_dump(), version=version, approved_by=actor, published_at=now,
                )
                self.insert_guidance_version(journal, project_key, state.published)
                state.draft = None
            self.write_guidance_state(journal, project_key, state)

    @staticmethod
    def insert_guidance_version(
        journal, project_key: str | None, published: PublishedGuidance,
    ) -> None:
        journal.insert({
            "_key": _guidance_key(project_key, published.version),
            "event_type": _guidance_event_type(project_key, "published"),
            "project_key": project_key,
            **published.model_dump(mode="json"),
        })

    @staticmethod
    def write_guidance_state(journal, project_key: str | None, state: GuidanceState) -> None:
        journal.insert({
            "_key": _guidance_key(project_key),
            "event_type": _guidance_event_type(project_key, "state"),
            "project_key": project_key,
            **state.model_dump(mode="json"),
        }, overwrite_mode="replace")

    def guidance_scope(self, project_key: str) -> GuidanceScope:
        rows = self._database().aql.execute(
            """
            WITH @@entities
            LET direct = (
                FOR node, edge IN 1..1 ANY @seed @@edges
                    FILTER node.index_state != "stale" AND node.entity_type != "Project"
                    FILTER edge.relationship_type != "uses"
                    RETURN DISTINCT node._key
            )
            LET repositories = (
                FOR key IN direct
                    LET node = DOCUMENT(@entity_collection, key)
                    FILTER node.entity_type == "Repository" AND node.role == "source"
                    RETURN node
            )
            LET defined = (
                FOR repo IN repositories
                    FOR node, edge IN 1..1 OUTBOUND repo._id @@edges
                        FILTER edge.relationship_type == "defines" AND node.index_state != "stale"
                        RETURN DISTINCT node._key
            )
            LET owned = (
                FOR node IN @@entities
                    FILTER node.index_state != "stale" AND (
                        node.repository_key IN repositories[*]._key OR
                        (node.repository_key == null AND node.repository IN repositories[*].name)
                    )
                    RETURN node._key
            )
            LET keys = UNION_DISTINCT(direct, defined, owned)
            LET adr_keys = (
                FOR key IN keys
                    LET node = DOCUMENT(@entity_collection, key)
                    FILTER node.entity_type == "ADR" AND node.memory_key != null
                    SORT node.memory_key
                    RETURN DISTINCT node.memory_key
            )
            RETURN {entity_keys: PUSH(keys, @key, true), adr_keys}
            """,
            bind_vars={
                "@entities": self._entities, "@edges": self._edges,
                "seed": f"{self._entities}/{project_key}", "key": project_key,
                "entity_collection": self._entities,
            },
        )
        return GuidanceScope.model_validate(next(iter(rows)))

    def task_adr_revision_evidence(
        self, project: str, adr_key: str, revision: GuidanceRevision,
    ) -> list[GuidanceRevisionEvidence]:
        rows = self._database().aql.execute(
            """
            WITH @@entities
            FOR outcome, link IN 1..1 INBOUND @adr @@edges
                FILTER link.relationship_type == "references" AND link.source == "project-workspace"
                    AND link.confidence == 1
                FILTER outcome.entity_type == "Observation" AND outcome.source == "project-workspace"
                    AND outcome.metadata.workspace_project == @project
                LET matches = FIRST(
                    FOR commit IN NOT_NULL(outcome.metadata.task_completion.commits, [])
                        FILTER commit.repository_key == @repository AND commit.sha == @commit
                            AND @adr_key IN NOT_NULL(commit.implemented_adr_keys, [])
                        RETURN true
                )
                FILTER matches == true
                RETURN DISTINCT {entity_key: outcome._key, name: outcome.name, source: link.source}
            """,
            bind_vars={
                "@entities": self._entities, "@edges": self._edges, "project": project,
                "adr": f"{self._entities}/{adr_key}", "adr_key": adr_key,
                "repository": revision.repository_key, "commit": revision.commit,
            },
        )
        return [GuidanceRevisionEvidence.model_validate(row) for row in rows]

    def guidance_constraints(self, scoped_keys: list[str]) -> list[Constraint]:
        rows = self._database().aql.execute(
            """
            WITH @@entities
            FOR node IN @@entities
                FILTER node.entity_type == "Constraint" AND node.index_state != "stale"
                FILTER node.enforcement_status IN ["unenforced", "partially_enforced", "enforced"]
                FILTER node.rule != null
                FILTER node._key IN @keys OR LENGTH(
                    FOR target, edge IN 1..1 INBOUND node._id @@edges
                        FILTER edge.relationship_type == "constrained_by" AND target._key IN @keys
                        LIMIT 1
                        RETURN 1
                ) > 0
                SORT LOWER(node.name), node._key
                RETURN MERGE(node, {key: node._key})
            """,
            bind_vars={"@entities": self._entities, "@edges": self._edges, "keys": scoped_keys},
        )
        return [Constraint.model_validate(row) for row in rows]

    def project_access_keys(self) -> list[str]:
        return list(self._database().aql.execute(
            "FOR node IN @@entities FILTER node.entity_type == 'Project' RETURN node._key",
            bind_vars={"@entities": self._entities},
        ))

    def project_scope(
        self, key: str, *, strict_scope: bool = False, include_details: bool = True,
        database: TransactionDatabase | None = None,
    ) -> ProjectScope:
        query = """
            WITH @@entities
            LET direct = (
                FOR node, edge IN 1..1 ANY @seed @@edges
                    FILTER node.index_state != "stale" AND node.entity_type != "Project"
                    FILTER @strict ? edge.relationship_type IN ["defines", "related_to", "references", "belongs_to_project"]
                        : edge.relationship_type != "uses"
                    RETURN DISTINCT node._key
            )
            LET repositories = (
                FOR key IN direct
                    LET node = DOCUMENT(@entities, key)
                    FILTER node.entity_type == "Repository" AND node.role == "source"
                    RETURN node
            )
            LET repository_names = UNIQUE(repositories[*].name)
            LET legacy_names = (
                FOR name IN repository_names
                    FILTER LENGTH(
                        FOR candidate IN @@entities
                            FILTER candidate.entity_type == "Repository" AND candidate.role == "source"
                                AND candidate.name == name
                            LIMIT 2
                            RETURN true
                    ) == 1
                    RETURN name
            )
            LET defined = (
                FOR repo IN repositories
                    FOR node, edge IN 1..1 OUTBOUND repo._id @@edges
                        FILTER edge.relationship_type == "defines" AND node.index_state != "stale"
                        FILTER !@strict OR node.entity_type != "Project"
                        RETURN DISTINCT node._key
            )
            LET owned = (
                FOR node IN @@entities
                    FILTER node.index_state != "stale" AND (
                        node.repository_key IN repositories[*]._key OR
                        (node.repository_key == null AND node.repository IN legacy_names)
                    )
                    FILTER !@strict OR node.entity_type != "Project"
                    RETURN node._key
            )
            LET scoped = (
                FOR key IN UNION_DISTINCT(direct, defined, owned)
                    LET node = DOCUMENT(@entities, key)
                    FILTER !@strict OR (
                        (node.metadata.capture_project == null OR node.metadata.capture_project == @key)
                        AND (node.project_key == null OR node.project_key == @key)
                    )
                    RETURN key
            )
        """
        bind_vars = {
            "@entities": self._entities, "strict": strict_scope, "@edges": self._edges,
            "entities": self._entities, "seed": f"{self._entities}/{key}", "key": key,
        }
        if include_details:
            query += """
            LET project_keys = APPEND(scoped, @key)
            LET project_members = ZIP(project_keys, project_keys)
            LET record_dates = (
                FOR key IN project_keys
                    LET node = DOCUMENT(@entities, key)
                    FOR value IN [node.created_at, node.updated_at, node.timestamp,
                                  node.last_indexed_at]
                        FILTER IS_STRING(value)
                        RETURN LEFT(value, 10)
            )
            LET edge_dates = (
                FOR key IN project_keys
                    LET node = DOCUMENT(@entities, key)
                    FOR target, edge IN 1..1 OUTBOUND node._id @@edges
                        FILTER HAS(project_members, target._key)
                        RETURN {created: LEFT(edge.created_at, 10),
                                updated: LEFT(edge.updated_at, 10),
                                index_repo: edge.source == @static ? edge.index_repository : null}
            )
            LET index_dates = (
                FOR repo IN repositories
                    RETURN repo.last_indexed_at != null ? LEFT(repo.last_indexed_at, 10) : MAX(
                        FOR edge IN edge_dates
                            FILTER edge.index_repo == repo.name
                            RETURN edge.updated
                    )
            )
            LET entities = (
                FOR key IN scoped
                    LET node = DOCUMENT(@entities, key)
                    LET decision_links = (
                        FOR adr IN (node.entity_type == "ADR" ? [node] : [])
                        FOR related, edge IN 1..1 ANY adr._id @@edges
                            FILTER related.index_state != "stale"
                            FILTER (edge.relationship_type == "implements" AND edge._to == adr._id)
                                OR (edge.relationship_type == "validated_by"
                                    AND edge._from == adr._id)
                            RETURN DISTINCT {
                                key: related._key, name: related.name,
                                relationship: edge.relationship_type == "implements"
                                    ? "implemented_by" : "validated_by"
                            }
                    )
                    LET parent_key = FIRST(
                        FOR symbol IN (node.entity_type IN ["Class", "Function"] ? [node] : [])
                        FOR parent, edge IN 1..1 INBOUND symbol._id @@edges
                            FILTER edge.relationship_type == "defines" AND edge.source == @static
                            FILTER parent.entity_type IN ["Class", "Function"]
                            FILTER HAS(project_members, parent._key) AND parent._key != @key
                                AND parent.source_path == symbol.source_path
                            SORT parent._key
                            LIMIT 1
                            RETURN parent._key
                    )
                    LET task_created_at = node.entity_type == "Task" && node.created_at == null
                        ? FIRST(
                            FOR owner, edge IN 1..1 ANY node._id @@edges
                                FILTER owner.entity_type == "Project"
                                FILTER edge.relationship_type IN ["defines", "belongs_to_project"]
                                    AND edge.source IN ["project-workspace", "project-tracker"]
                                FILTER IS_STRING(edge.created_at)
                                SORT DATE_TIMESTAMP(edge.created_at)
                                LIMIT 1
                                RETURN edge.created_at
                        ) : node.created_at
                    SORT node.entity_type, LOWER(node.name), key
                    RETURN MERGE(KEEP(node, [
                        "name", "entity_type", "source_path", "memory_key",
                        "repository", "repository_key", "role", "qualified_name", "status",
                        "started_at", "ended_at", "position", "owner", "priority"
                    ]), {
                        key, decision_links, parent_key, created_at: task_created_at,
                        reason: key IN direct ? "Linked to project"
                            : key IN defined ? "Defined in a linked repository"
                            : CONCAT("Indexed in ", node.repository)
                    })
            )
            LET dependencies = (
                FOR key IN APPEND(scoped, @key)
                    LET owner = DOCUMENT(@entities, key)
                    FOR target, link IN 1..1 OUTBOUND owner._id @@edges
                        FILTER link.relationship_type == "uses" AND target.index_state != "stale"
                        FILTER !HAS(project_members, target._key)
                        FILTER target.repository != null
                            OR target.entity_type IN ["Project", "Repository"]
                        COLLECT target_key = target._key
                        LET node = DOCUMENT(@entities, target_key)
                        SORT LOWER(node.name), target_key
                        RETURN MERGE(
                            KEEP(node, ["name", "entity_type", "source_path", "memory_key"]),
                            {key: target_key, reason: "Used by a project entity"}
                        )
            )
            LET dates = APPEND(record_dates, APPEND(edge_dates[*].created, edge_dates[*].updated))
            RETURN {entities, dependencies, repository_names,
                    earliest_record: MIN(dates), latest_record: MAX(dates),
                    last_index_date: MAX(index_dates)}
            """
            bind_vars["static"] = _STATIC_SOURCE
        else:
            query += """
            LET entities = (
                FOR key IN scoped
                    LET node = DOCUMENT(@entities, key)
                    SORT node.entity_type, LOWER(node.name), key
                    RETURN MERGE(KEEP(node, ["name", "entity_type", "memory_key", "repository_key",
                                             "status", "created_at", "started_at", "ended_at", "position",
                                             "owner", "priority"]),
                                 {key, reason: "Project scope"})
            )
            RETURN {entities, dependencies: [], repository_names}
            """
        rows = (self._database() if database is None else database).aql.execute(query, bind_vars=bind_vars)
        return ProjectScope.model_validate(next(iter(rows)))

    def count_by_entity_type(
        self, *, source_repositories_only: bool = False, allowed_entity_keys: list[str] | None = None
    ) -> dict[EntityType, int]:
        rows = self._database().aql.execute(
            """
            FOR node IN @@entities
                FILTER !@source_repositories_only
                    OR node.entity_type != "Repository" OR node.role == "source"
                COLLECT entity_type = node.entity_type WITH COUNT INTO total
                RETURN {entity_type, total}
            """,
            bind_vars={
                "@entities": self._entities, "allowed": allowed_entity_keys,
                "source_repositories_only": source_repositories_only,
            },
        )
        return {row["entity_type"]: row["total"] for row in rows}

    def search(self, request: ArchitectureSearch, *, allowed_entity_keys: list[str] | None = None) -> list[ArchitectureEntity]:
        query = """
        FOR node IN @@entities
            FILTER @allowed == null OR node._key IN @allowed
            FILTER @include_stale OR node.index_state != "stale"
            FILTER @entity_type == null OR node.entity_type == @entity_type
            FILTER @query == "" OR CONTAINS(LOWER(node.name), @query)
                OR CONTAINS(LOWER(NOT_NULL(node.qualified_name, "")), @query)
                OR CONTAINS(LOWER(NOT_NULL(node.source_path, "")), @query)
                OR CONTAINS(LOWER(NOT_NULL(node.description, "")), @query)
                OR CONTAINS(LOWER(NOT_NULL(node.summary, "")), @query)
                OR CONTAINS(LOWER(NOT_NULL(node.rule, "")), @query)
                OR CONTAINS(LOWER(NOT_NULL(node.scope, "")), @query)
                OR CONTAINS(LOWER(NOT_NULL(node.authority, "")), @query)
                OR CONTAINS(LOWER(NOT_NULL(node.memory_key, "")), @query)
            SORT LOWER(node.name), node._key
            LIMIT @limit
            RETURN node
        """
        rows = self._database().aql.execute(
            query,
            bind_vars={
                "@entities": self._entities, "allowed": allowed_entity_keys,
                "query": request.query.strip().lower(),
                "entity_type": request.entity_type,
                "include_stale": request.include_stale,
                "limit": request.limit,
            },
        )
        return [_ENTITY.validate_python(row) for row in rows]

    def trace(self, request: ArchitectureTrace, *, allowed_entity_keys: list[str] | None = None) -> list[ArchitecturePath]:
        database = self._database()
        if not database.collection(self._entities).has(request.key):
            raise ArchitectureGraphError(f"Architecture entity '{request.key}' was not found")
        uniqueness = "global" if request.shortest_paths else "path"
        query = """
        WITH @@entities
        FOR entity, edge, path IN @min_depth..@depth ANY @seed @@edges
            PRUNE @allowed != null AND entity._key NOT IN @allowed
            OPTIONS {order: "bfs", uniqueVertices: @uniqueness}
            FILTER @allowed == null OR entity._key IN @allowed
            FILTER LENGTH(@entity_types) == 0 OR entity.entity_type IN @entity_types
            LET relationships = (
                FOR i IN 0..LENGTH(path.edges) - 1
                    LET link = path.edges[i]
                    LET from = path.vertices[i]
                    LET to = path.vertices[i + 1]
                    RETURN MERGE(link, {
                        source_key: from._key,
                        target_key: to._key,
                        relationship_type: link._from == from._id
                            ? link.relationship_type : @inverse[link.relationship_type]
                    })
            )
            FILTER LENGTH(@types) == 0 OR LAST(relationships).relationship_type IN @types
        """
        if request.prioritize:
            query += """
                LET kind = LAST(relationships).relationship_type
                LET priority = kind IN ["implements", "implemented_by", "validates",
                    "validated_by", "supersedes", "superseded_by"] ? 0
                    : kind IN ["constrains", "constrained_by", "persists_to", "persisted_by",
                        "uses", "used_by", "depends_on", "depended_on_by", "deploys", "deployed_by"] ? 1
                    : kind == "related_to" ? 3 : 2
                SORT priority, edge.confidence DESC, entity._key, edge._key
            """
        query += """
            LIMIT @limit
            RETURN {entity, nodes: path.vertices, relationships}
        """
        rows = database.aql.execute(
            query,
            bind_vars={
                "@entities": self._entities, "allowed": allowed_entity_keys,
                "@edges": self._edges,
                "seed": f"{self._entities}/{request.key}",
                "depth": request.depth,
                "min_depth": request.min_depth,
                "uniqueness": uniqueness,
                "inverse": INVERSE_RELATIONSHIPS,
                "types": request.relationship_types,
                "entity_types": request.entity_types,
                "limit": request.limit,
            },
        )
        return [ArchitecturePath.model_validate(row) for row in rows]



def _guidance_key(project_key: str | None, version: int | None = None) -> str:
    scope = ("global-guidance",) if project_key is None else ("project-guidance", project_key)
    prefix, *parts = scope
    if version is None:
        return architecture_key(prefix, *parts)
    return architecture_key(f"{prefix}-version", *parts, str(version))


def _guidance_event_type(project_key: str | None, event: str) -> str:
    scope = "global" if project_key is None else "project"
    return f"{scope}.guidance.{event}"
