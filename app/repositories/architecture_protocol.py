from datetime import datetime
from typing import Protocol

from app.domain.project_timeline import ProjectTimeline, ProjectTimelineQuery
from app.domain.architecture import (
    ArchitectureEntity,
    ArchitectureIndex,
    ArchitectureLink,
    ArchitectureNeighborhood,
    ArchitecturePath,
    ArchitectureRelationship,
    ArchitectureSearch,
    ArchitectureTrace,
    Constraint,
    ConstraintInput,
    ConversationSummary,
    EntityType,
    Goal,
    Observation,
    Repository,
    RelationshipType,
)
from app.domain.architecture_events import GraphEvent, GraphEventReceipt, TrackerActivity
from app.domain.delivery_evidence import ProjectDeliveryEvidence
from app.domain.evidence_queries import ObservationSubjects
from app.domain.knowledge_capture import CaptureReviewItem
from app.domain.project_changes import BranchCleanup, ChangeFile, ChangeImpact
from app.domain.project_guidance import (
    GuidanceRevision, GuidanceRevisionEvidence, GuidanceScope, GuidanceState, PublishedGuidance,
)
from app.domain.review_details import ProjectScope
from app.domain.rule_evidence import RuleEvidenceAttachment, RuleEvidenceLink, RuleEvidenceNode
from app.domain.runtime_impact import RuntimeImpact
from app.domain.test_drafts import FixWorkflow
from app.domain.test_runs import RecurringTestFailures, TestRun, TestRunDetail, TestRunHistory


class ArchitectureRepository(Protocol):
    def ensure_storage_ready(self) -> None: ...

    def project_scope(self, key: str, *, include_details: bool = True) -> ProjectScope: ...

    def project_runtime_impact(self, project: str, component: str | None) -> RuntimeImpact | None: ...

    def project_delivery_evidence(self, project: str, revision: str | None = None) -> ProjectDeliveryEvidence | None: ...

    def project_observation_subjects(self, project: str, revision: str | None) -> ObservationSubjects | None: ...

    def project_relationship(
        self, project: str, source: str, target: str, kind: RelationshipType, provenance: str | None,
    ) -> ArchitectureNeighborhood | None: ...

    def rule_evidence_links(
        self, project: str, key: str, record: bool = False,
    ) -> tuple[RuleEvidenceNode, list[RuleEvidenceLink]] | None: ...

    def rule_evidence_candidates(
        self, project: str, rule: str, repository: str, commit: str, query: str, target: str | None = None,
    ) -> list[RuleEvidenceNode]: ...

    def attach_rule_evidence(
        self, project: str, rule: str, attachment: RuleEvidenceAttachment, actor: str,
    ) -> ArchitectureRelationship | None: ...

    def project_source_repositories(self, key: str) -> list[Repository]: ...

    def change_impact(self, project: str, repository: str, paths: list[str]) -> ChangeImpact: ...

    def captured_change_files(self, project: str, repository: str, commit: str) -> tuple[list[ChangeFile], bool]: ...

    def change_test_runs(
        self, project: str, repository: str, commits: list[str],
    ) -> dict[str, TestRun]: ...

    def change_branch_cleanups(self, project: str, urls: list[str]) -> dict[str, BranchCleanup]: ...

    def read_guidance_state(self, project_key: str | None) -> GuidanceState: ...

    def list_guidance_versions(
        self, project_key: str | None, before: int, limit: int,
    ) -> list[PublishedGuidance]: ...

    def save_guidance_draft(
        self, project_key: str | None, revision: int, text: str, actor: str,
    ) -> None: ...

    def approve_guidance(self, project_key: str | None, revision: int, actor: str) -> None: ...

    def guidance_scope(self, project_key: str) -> GuidanceScope: ...

    def task_adr_revision_evidence(
        self, project: str, adr_key: str, revision: GuidanceRevision,
    ) -> list[GuidanceRevisionEvidence]: ...

    def guidance_constraints(self, scoped_keys: list[str]) -> list[Constraint]: ...

    def put_entity(self, entity: ArchitectureEntity) -> ArchitectureEntity: ...

    def add_observation(self, observation: Observation, *, replay: bool = False) -> Observation: ...

    def last_index_revision(self, repository_key: str) -> str | None: ...

    def confirm_github_commit(self, project: str, key: str, url: str) -> None: ...

    def capture_goal_support(self, changed_keys: list[str], goal_keys: list[str]) -> dict[str, list[str]]: ...

    def capture_conversations(self, entity_keys: list[str]) -> list[ConversationSummary]: ...

    def capture_journal(self, project_key: str, limit: int, since: datetime | None = None) -> list[dict]: ...

    def capture_review(
        self, project_key: str | None, limit: int, as_of: str | None,
    ) -> list[CaptureReviewItem]: ...

    def save_architectural_constraint(self, draft: ConstraintInput) -> Constraint: ...

    def save_project_goal(self, goal: Goal) -> Goal: ...

    def add_conversation_summary(
        self, conversation: ConversationSummary
    ) -> ConversationSummary: ...

    def recent_tracker_activity(self, project_key: str, limit: int) -> list[TrackerActivity]: ...

    def get_event(self, source: str, project_key: str, event_id: str) -> GraphEventReceipt: ...

    def ingest_event(
        self, source: str, project_key: str, event: GraphEvent,
    ) -> GraphEventReceipt: ...

    def known_test_run_ids(self, repository_key: str, run_ids: list[str]) -> set[str]: ...

    def put_test_run(self, run: TestRun) -> TestRun: ...

    def read_fix_workflow(
        self, project_key: str, run_id: str, issue_type: str, issue_index: int,
    ) -> FixWorkflow | None: ...

    def save_fix_workflow(self, workflow: FixWorkflow) -> FixWorkflow: ...

    def latest_test_run(self, project_key: str) -> TestRunDetail | None: ...

    def read_test_run_for_commit(
        self, project_key: str, repository_key: str, commit: str,
    ) -> TestRun | None: ...

    def latest_passing_test_run(self, project_key: str) -> TestRunDetail | None: ...

    def read_test_run(self, project_key: str, run_id: str) -> TestRunDetail | None: ...

    def list_test_runs(
        self, project_key: str, limit: int, cursor: str | None,
    ) -> TestRunHistory: ...

    def recurring_test_failures(self, project_key: str, limit: int) -> RecurringTestFailures: ...

    def put_link(self, link: ArchitectureLink) -> ArchitectureRelationship: ...

    def replace_index(
        self, index: ArchitectureIndex, *, capture_order: str | None = None,
    ) -> int: ...

    def project_timeline(
        self, project: str, allowed: list[str], query: ProjectTimelineQuery, document_entries: list[dict],
    ) -> ProjectTimeline: ...

    def read_entity(self, key: str) -> ArchitectureEntity | None: ...

    def find_memory_entities(self, key: str) -> list[ArchitectureEntity]: ...

    def search(self, request: ArchitectureSearch) -> list[ArchitectureEntity]: ...

    def count_by_entity_type(
        self, *, source_repositories_only: bool = False
    ) -> dict[EntityType, int]: ...

    def trace(self, request: ArchitectureTrace) -> list[ArchitecturePath]: ...
