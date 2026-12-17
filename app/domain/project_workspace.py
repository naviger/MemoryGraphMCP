"""Project workspace commands and adapter results."""

from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, HttpUrl, StringConstraints, model_validator

from app.domain.architecture import EntityName, GitCommit, Task, TaskStatus
from app.domain.execution_usage import ExecutionUsage
from app.domain.models import MemoryKey
from app.domain.repair_contract import RegressionProof, RepairContract, RepairVerification

WorkType = Literal["Task", "Goal", "Risk", "Constraint"]
AgentName = Literal["local", "codex", "claude-code", "openhands"]
ExecutionMode = Literal["PLAN_ONLY", "IMPLEMENT", "REVIEW", "FULL_LIFECYCLE"]
WorkText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]


class GitHubIssueCreate(BaseModel):
    action: Literal["create"]
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)]
    body: str = Field(default="", max_length=8000)


class GitHubIssueLink(BaseModel):
    action: Literal["link"]
    number: int = Field(gt=0, le=2_147_483_647)


GitHubIssueAction = Annotated[GitHubIssueCreate | GitHubIssueLink, Field(discriminator="action")]


class WorkDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: WorkType
    name: EntityName
    description: WorkText
    scope: EntityName | None = None
    authority: EntityName | None = None

    @model_validator(mode="after")
    def check_constraint(self):
        if self.kind == "Constraint" and (
            len(self.description) > 4000 or not self.scope or not self.authority
        ):
            raise ValueError(
                "Constraints require scope, authority, and a rule of at most 4,000 characters"
            )
        return self


class AssistDraft(BaseModel):
    kind: WorkType
    brief: WorkText


class ConformanceFinding(BaseModel):
    key: MemoryKey
    name: EntityName
    summary: str
    category: Literal["adr", "project"] = "adr"
    adr_key: MemoryKey | None = None
    adr_name: EntityName | None = None
    evidence: list[str]
    task_key: MemoryKey | None = None


class FindingGroup(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: EntityName
    finding_keys: list[MemoryKey] = Field(min_length=2, max_length=8)

    @model_validator(mode="after")
    def unique_findings(self):
        if len(self.finding_keys) != len(set(self.finding_keys)):
            raise ValueError("Each finding can appear once in a group")
        return self


class FindingGroupSuggestion(FindingGroup):
    rationale: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class FindingGrouping(BaseModel):
    model_config = ConfigDict(extra="forbid")
    groups: list[FindingGroupSuggestion] = Field(max_length=20)


class StartExecution(BaseModel):
    request_id: MemoryKey
    agent: AgentName
    mode: ExecutionMode
    patch_execution_key: MemoryKey | None = None
    guided_repair: bool = False
    repair_review_key: MemoryKey | None = None
    repair_prompt: WorkText | None = None
    repair_direction: WorkText | None = None
    repair_contract: RepairContract | None = None
    approve_review_attempt: bool = False
    additional_review_tokens: int | None = Field(default=None, ge=1, le=20_000_000)


class TaskCommit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    repository_key: MemoryKey
    sha: GitCommit
    change_actor: Literal["agent", "human"] | None = None
    implemented_adr_keys: list[MemoryKey] = Field(default_factory=list, max_length=30)
    branch: EntityName | None = None
    delivery: Literal["local", "merged", "deployed"] = "local"
    delivery_url: HttpUrl | None = None

    @model_validator(mode="after")
    def require_delivery_source(self):
        if self.delivery != "local" and self.delivery_url is None:
            raise ValueError("Merged or deployed status requires an evidence URL")
        return self


class VerificationCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")

    command: EntityName
    result: Literal["passed", "failed", "skipped", "blocked"]
    tested_commit: GitCommit | None = None
    details: WorkText | None = None
    evidence_url: HttpUrl | None = None


class TaskCommitEvidence(TaskCommit):
    repository_name: str
    implementation_adr_names: dict[MemoryKey, EntityName] = Field(default_factory=dict)
    capture_status: Literal["linked", "awaiting_capture", "unlinked"]
    capture_key: MemoryKey | None = None


class TaskCIEvidence(BaseModel):
    repository_key: MemoryKey
    commit: GitCommit
    run_id: str
    source: str
    status: str
    passed: int
    failed: int
    skipped: int
    counts_reported: bool = True


class TaskCompletionEvidence(BaseModel):
    outcome_key: MemoryKey | None = None
    outcome: str | None = None
    evidence_gap: str | None = None
    commits: list[TaskCommitEvidence] = Field(default_factory=list)
    checks: list[VerificationCheck] = Field(default_factory=list)
    ci_runs: list[TaskCIEvidence] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)


class TaskHistoryEntry(BaseModel):
    timestamp: AwareDatetime
    label: str
    actor: str | None = None


class TaskBlocker(BaseModel):
    key: MemoryKey
    name: EntityName
    status: TaskStatus


class FindingTaskSummary(BaseModel):
    name: EntityName
    status: TaskStatus
    owner: EntityName | None
    priority: EntityName | None
    blockers: list[TaskBlocker]
    unavailable_blockers: bool


class TaskWorkspaceDetail(BaseModel):
    blockers: list[TaskBlocker]
    unavailable_blockers: bool
    can_change_state: bool
    history: list[TaskHistoryEntry]
    tokens: int
    attempts_with_usage: int
    attempts_without_usage: int
    priced_attempts: int
    estimated_cost_usd: float


class TaskUpdate(BaseModel):
    status: TaskStatus
    outcome: WorkText | None = None
    commits: list[TaskCommit] = Field(default_factory=list, max_length=20)
    checks: list[VerificationCheck] = Field(default_factory=list, max_length=30)
    evidence_gap: EntityName | None = None

    @model_validator(mode="after")
    def validate_completion(self):
        if self.status != "done" and (self.commits or self.checks or self.evidence_gap):
            raise ValueError("Commit and check evidence belongs to task completion")
        if len({(commit.repository_key, commit.sha) for commit in self.commits}) != len(self.commits):
            raise ValueError("List each implementation commit only once per repository")
        return self


class TaskEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: EntityName
    description: Annotated[str, StringConstraints(strip_whitespace=True, max_length=8000)]


NativeTaskPriority = Literal["P0", "P1", "P2", "P3"]


class ProjectTaskCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: EntityName
    description: WorkText
    idempotency_key: EntityName
    goal_key: MemoryKey | None = None
    priority: NativeTaskPriority | None = None
    acceptance_criteria: list[EntityName] = Field(default_factory=list, max_length=50)


class ProjectTaskPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
    name: EntityName | None = None
    description: Annotated[str, StringConstraints(strip_whitespace=True, max_length=8000)] | None = None
    status: Literal["open", "in_progress", "cancelled"] | None = None
    priority: NativeTaskPriority | None = None
    acceptance_criteria: list[EntityName] | None = Field(default=None, max_length=50)
    dependency_keys: list[MemoryKey] | None = Field(default=None, max_length=50)

    @model_validator(mode="after")
    def validate_fields(self):
        if any(getattr(self, field) is None for field in self.model_fields_set - {"priority"}):
            raise ValueError("Omit fields to preserve them. Use an empty list to clear a list.")
        if self.dependency_keys and len(set(self.dependency_keys)) != len(self.dependency_keys):
            raise ValueError("List each dependency once")
        return self


class ProjectTaskRecord(BaseModel):
    task: Task
    version: str
    acceptance_criteria: list[EntityName] = Field(default_factory=list)


class ProjectTaskPage(BaseModel):
    items: list[ProjectTaskRecord]
    next_after: MemoryKey | None = None


class ProjectTaskDetail(ProjectTaskRecord):
    goal_keys: list[MemoryKey]
    dependency_keys: list[MemoryKey]
    completion: TaskCompletionEvidence | None = None


class TaskMove(BaseModel):
    task_key: MemoryKey
    anchor_key: MemoryKey
    placement: Literal["before", "after"]


class AgentArtifact(BaseModel):
    name: EntityName
    reference: WorkText
    sha256: str | None = None


class AgentResult(BaseModel):
    summary: WorkText
    plan: WorkText | None = None
    files_modified: list[WorkText] = Field(default_factory=list, max_length=50)
    pull_request: WorkText | None = None
    review_comments: list[WorkText] = Field(default_factory=list, max_length=50)
    logs: list[WorkText] = Field(default_factory=list, max_length=50)
    artifacts: list[AgentArtifact] = Field(default_factory=list, max_length=50)
    tests: list[WorkText] = Field(default_factory=list, max_length=50)
    lesson: WorkText | None = None
    related_keys: list[MemoryKey] = Field(default_factory=list, max_length=50)
    completed: bool = False
    usage: ExecutionUsage | None = None

    review_verdict: Literal["passed", "blocking"] | None = None
    reviewed_target: dict[str, str] | None = None
    repaired_target: dict[str, str] | None = None
    verification: RepairVerification | None = None
    applied_commit: dict[str, str] | None = None
    regression_proof: RegressionProof | None = None
    generated_contract: RepairContract | None = None


class RecommendAgent(BaseModel):
    mode: ExecutionMode
