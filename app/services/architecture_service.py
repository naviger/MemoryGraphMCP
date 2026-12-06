from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import anyio

from app.domain.architecture import (
    ArchitectureADR,
    ArchitectureEntity,
    ArchitectureIndexResult,
    CodeRevision,
    ArchitectureSearch,
    ArchitectureTrace,
    GitCommit,
    Constraint,
    ConstraintInput,
    ConversationSummary,
    ConversationSummaryInput,
    DomainConcept,
    Goal,
    Observation,
    ObservationInput,
    Project,
    ProjectGoalInput,
    Repository,
    architecture_key,
)
from app.domain.exceptions import ArchitectureGraphError
from app.domain.project_guidance import (
    GuidanceConstraint, GuidanceDecision, GuidanceRevision, GuidanceRevisionEvidence,
    ProjectGuidance, UnknownGuidanceDecision,
)
from app.repositories.architecture_protocol import ArchitectureRepository
from app.repositories.protocol import MemoryRepository
from app.services.python_architecture import PythonArchitectureIndexer


class ArchitectureService:
    def __init__(self, repository: ArchitectureRepository, memory: MemoryRepository) -> None:
        self.repository = repository
        self.memory = memory
        self.indexer = PythonArchitectureIndexer()

    async def get_project_guidance(
        self, project_key: str, repository_key: str | None = None, commit: GitCommit | None = None,
        include_unknown_details: bool = False,
    ) -> ProjectGuidance:
        if (repository_key is None) != (commit is None):
            raise ArchitectureGraphError("Provide both repository_key and commit for revision-aware guidance")
        revision = GuidanceRevision(repository_key=repository_key, commit=commit) if repository_key and commit else None
        return await anyio.to_thread.run_sync(self._project_guidance, project_key, revision, include_unknown_details)

    def _project_guidance(
        self, project_key: str, revision: GuidanceRevision | None = None, include_unknown_details: bool = False,
    ) -> ProjectGuidance:
        project = self.repository.read_entity(project_key)
        if not isinstance(project, Project):
            raise ArchitectureGraphError("Project not found")
        as_of = datetime.now(UTC).date()
        scope = self.repository.guidance_scope(project_key)
        unknown = []
        if revision:
            repositories = self.repository.project_source_repositories(project_key)
            repository = next((repo for repo in repositories if repo.key == revision.repository_key), None)
            if repository is None:
                raise ArchitectureGraphError("Repository is not a source repository linked to this project")
            decisions = []
            scoped_entities = set(scope.entity_keys)
            for decision in self.memory.read_guidance_decisions(scope.adr_keys, None):
                evidence = self._exact_revision_evidence(decision, revision, scoped_entities, project_key, repository)
                if evidence:
                    decisions.append(decision.model_copy(update={"revision_evidence": evidence}))
                else:
                    unknown.append(UnknownGuidanceDecision(
                        record_key=decision.record_key, title=decision.title,
                    ))
            return ProjectGuidance(
                project_key=project_key, project_name=project.name, as_of=as_of,
                revision=revision, decisions=decisions, constraints=[],
                unknown_decision_count=len(unknown),
                unknown_decisions=unknown if include_unknown_details else [],
                answer_basis="revision_confirmed_adrs" if decisions else "pinned_checkout",
                revision_note=(
                    "Lead with the policy and behavior supported by the pinned checkout. Cite its paths and SHA. "
                    "Use only confirmed ADRs from decisions as governing ADRs. If it is empty, say no ADR is confirmed "
                    "for this revision and establish the answer from the checkout. Do not lead with or substitute "
                    "current guidance or unknown ADRs. Unknown details, when requested, are diagnostic only."
                ),
            )
        decisions = self.memory.read_guidance_decisions(scope.adr_keys, as_of)
        constraints = []
        for constraint in self.repository.guidance_constraints(scope.entity_keys):
            if not constraint.rule or constraint.enforcement_status not in {
                "unenforced", "partially_enforced", "enforced",
            }:
                continue
            constraints.append(GuidanceConstraint(
                entity_key=constraint.key, name=constraint.name, rule=constraint.rule,
                scope=constraint.scope, authority=constraint.authority,
                enforcement_status=constraint.enforcement_status,
                constrained_entity_keys=constraint.constrained_entity_keys,
                validating_test_keys=constraint.test_suite_keys,
            ))
        return ProjectGuidance(
            project_key=project_key, project_name=project.name, as_of=as_of,
            decisions=decisions, constraints=constraints,
            global_guidance=self.repository.read_guidance_state(None).published,
            published_guidance=self.repository.read_guidance_state(project_key).published,
        )

    def _exact_revision_evidence(
        self, decision: GuidanceDecision, revision: GuidanceRevision, scope: set[str],
        project_key: str, repository: Repository,
    ) -> list[GuidanceRevisionEvidence]:
        evidence = {}
        for node in self.repository.find_memory_entities(decision.record_key):
            if not isinstance(node, ArchitectureADR) or node.key not in scope:
                continue
            for path in self.repository.trace(ArchitectureTrace(
                key=node.key, depth=1, limit=100, relationship_types=["implemented_by"],
                entity_types=["Service", "Module", "Class", "Function", "SourceFile", "ApiEndpoint"],
            )):
                target = path.entity
                if target.key not in scope:
                    continue
                link, = path.relationships
                cited = link.source_revision
                if (link.confidence != 1 or cited is None or cited.repository_key != revision.repository_key
                        or cited.commit != revision.commit):
                    continue
                # Only use the current node's path if it belongs to the same pinned snapshot.
                source_path = target.source_path if target.source_revision == cited else None
                evidence[(target.key, link.source)] = GuidanceRevisionEvidence(
                    entity_key=target.key, name=target.name, source=link.source,
                    path=source_path, url=cited.url(source_path),
                )
            for path in self.repository.trace(ArchitectureTrace(
                key=node.key, depth=1, min_depth=1, limit=100, relationship_types=["referenced_by"],
                entity_types=["Observation"],
            ), allowed_entity_keys=list(scope)):
                outcome = path.entity
                link, = path.relationships
                if (not isinstance(outcome, Observation) or outcome.source != "project-workspace"
                        or link.source != "project-workspace" or link.confidence != 1
                        or outcome.metadata.get("workspace_project") != project_key):
                    continue
                completion = outcome.metadata.get("task_completion", {})
                for commit in completion.get("commits", []):
                    if (commit["repository_key"] == revision.repository_key and commit["sha"] == revision.commit
                            and node.key in commit.get("implemented_adr_keys", [])):
                        cited = CodeRevision(
                            repository_key=revision.repository_key, commit=revision.commit,
                            github_repository=(repository.source_revision.github_repository
                                               if repository.source_revision else None),
                        )
                        evidence[(outcome.key, link.source)] = GuidanceRevisionEvidence(
                            entity_key=outcome.key, name=outcome.name, source=link.source,
                            url=cited.url(),
                        )
        return list(evidence.values())

    async def add_observation(
        self,
        draft: ObservationInput,
        recorded_by: str | None,
    ) -> Observation:
        observation = Observation(
            key=draft.key or uuid4().hex,
            name=draft.summary[:120],
            source=draft.source,
            summary=draft.summary,
            confidence=draft.confidence,
            timestamp=datetime.now(UTC),
            related_entity_keys=sorted(set(draft.related_entity_keys)),
            recorded_by=recorded_by,
        )
        return await anyio.to_thread.run_sync(self.repository.add_observation, observation)

    async def save_architectural_constraint(self, draft: ConstraintInput) -> Constraint:
        normalized = draft.model_copy(
            update={
                "constrained_entity_keys": sorted(set(draft.constrained_entity_keys)),
                "test_suite_keys": sorted(set(draft.test_suite_keys)),
            }
        )
        return await anyio.to_thread.run_sync(
            self.repository.save_architectural_constraint,
            normalized,
        )

    async def save_project_goal(self, draft: ProjectGoalInput) -> Goal:
        goal = Goal(
            **draft.model_dump(exclude={"adr_keys", "service_keys", "task_keys"}),
            adr_keys=sorted(set(draft.adr_keys)),
            service_keys=sorted(set(draft.service_keys)),
            task_keys=sorted(set(draft.task_keys)),
        )
        return await anyio.to_thread.run_sync(self.repository.save_project_goal, goal)

    async def add_conversation_summary(
        self,
        draft: ConversationSummaryInput,
        recorded_by: str | None,
    ) -> ConversationSummary:
        conversation = ConversationSummary(
            key=draft.key or uuid4().hex,
            name=draft.summary[:120],
            source=draft.source,
            summary=draft.summary,
            timestamp=datetime.now(UTC),
            recorded_by=recorded_by,
            decision_keys=sorted(set(draft.decision_keys)),
            risk_keys=sorted(set(draft.risk_keys)),
            task_keys=sorted(set(draft.task_keys)),
        )
        return await anyio.to_thread.run_sync(
            self.repository.add_conversation_summary, conversation
        )

    async def index_python(
        self, repository: str, files: dict[str, str], *,
        repository_key: str | None = None, revision: CodeRevision | None = None,
    ) -> ArchitectureIndexResult:
        return await anyio.to_thread.run_sync(
            self._index_python, repository, files, repository_key, revision,
        )

    def _index_python(
        self, repository: str, files: dict[str, str],
        repository_key: str | None, revision: CodeRevision | None,
    ) -> ArchitectureIndexResult:
        name = repository.strip()
        if repository_key is not None:
            root = self.repository.read_entity(repository_key)
            if not isinstance(root, Repository) or root.role != "source":
                raise ArchitectureGraphError("Source repository was not found")
        else:
            candidates = self.repository.search(
                ArchitectureSearch(query=name, entity_type="Repository", limit=100, include_stale=True)
            )
            roots = [
                node for node in candidates
                if isinstance(node, Repository) and node.role == "source" and node.name == name
            ]
            if len(roots) > 1:
                raise ArchitectureGraphError(f"Multiple source repositories named '{name}'")
            root = roots[0] if roots else None
        index = self.indexer.build(name, files, root=root, revision=revision)
        count = self.repository.replace_index(index)
        return ArchitectureIndexResult(
            repository=index.repository,
            repository_key=index.repository_key,
            files_indexed=len(files),
            entities_indexed=len(index.entities),
            relationships_indexed=count,
            source_revision=index.revision,
        )

    async def import_memory(self, key: str) -> ArchitectureEntity:
        return await anyio.to_thread.run_sync(self._import_memory, key)

    def _import_memory(self, key: str) -> ArchitectureEntity:
        document = self.memory.read_document(key)
        if document is None or document.kind not in {"adr", "domain-concept"}:
            raise ArchitectureGraphError(f"Memory '{key}' is not an ADR or domain concept")
        kind = ArchitectureADR if document.kind == "adr" else DomainConcept
        entity = kind(
            key=architecture_key("memory", document.kind, key),
            memory_key=key,
            name=document.title,
            description=document.content,
        )
        return self.repository.put_entity(entity)
