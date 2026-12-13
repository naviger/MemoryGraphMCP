import re
from collections import defaultdict
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.domain.architecture import GitCommit, TaskStatus
from app.domain.models import MemoryKey
from app.domain.project_workspace import TaskCIEvidence, TaskCommitEvidence, VerificationCheck


class CompletionRepository(BaseModel):
    key: MemoryKey
    name: str
    github_repository: str | None = None


class CompletionPrerequisite(BaseModel):
    key: MemoryKey
    name: str
    status: TaskStatus
    source: Literal["graph", "task_record"] = "graph"


class CompletionOutcome(BaseModel):
    key: MemoryKey
    summary: str


class CompletionExecution(BaseModel):
    key: MemoryKey
    state: str
    summary: str | None = None


class CompletionCI(TaskCIEvidence):
    evidence_url: str | None = None


class CompletionDeployment(BaseModel):
    key: MemoryKey
    name: str
    repository_key: MemoryKey
    commit: GitCommit
    environment: str | None = None
    verified_at: datetime
    evidence_url: str | None = None
    component_count: int
    linked_to_task: bool


class CompletionIssue(BaseModel):
    kind: Literal["missing", "failed", "conflicting"]
    message: str


class TaskCompletionReview(BaseModel):
    can_complete: bool = False
    active_execution: bool = False
    repositories: list[CompletionRepository]
    prerequisites: list[CompletionPrerequisite] = Field(default_factory=list)
    unavailable_prerequisites: bool = False
    recorded_outcome: CompletionOutcome | None = None
    latest_execution: CompletionExecution | None = None
    proposed_outcome: str | None = None
    commits: list[TaskCommitEvidence] = Field(default_factory=list)
    checks: list[VerificationCheck] = Field(default_factory=list)
    ci_runs: list[CompletionCI] = Field(default_factory=list)
    deployments: list[CompletionDeployment] = Field(default_factory=list)
    evidence_gap: str | None = None
    issues: list[CompletionIssue] = Field(default_factory=list)


def declared_prerequisite_keys(description: str | None, stored: object) -> list[str]:
    """Read explicit task references from the existing prerequisite sections."""
    headings = {"prerequisites", "execution prerequisites", "additional prerequisites"}
    links = {heading: [] for heading in headings}
    explicit = [key for key in stored if isinstance(key, str)] if isinstance(stored, list) else []
    current = ""
    fence = None
    for line in (description or "").splitlines():
        stripped = line.strip()
        marker = re.match(r"^(`{3,}|~{3,})", stripped)
        if marker:
            if fence is None:
                fence = marker[1]
            elif stripped and set(stripped) == {fence[0]} and len(stripped) >= len(fence):
                fence = None
            continue
        if fence:
            continue
        heading = re.fullmatch(r"#{1,6}\s+(.+?)\s*#*", stripped)
        if heading:
            current = heading[1].rstrip(":").casefold()
        elif current in headings:
            links[current].extend(re.findall(r"\]\(/entities/([a-zA-Z0-9_-]+)(?:[?#][^ )]*)?\)", line))
    explicit.extend(links["execution prerequisites"] or links["prerequisites"])
    explicit.extend(links["additional prerequisites"])
    return list(dict.fromkeys(explicit))[:100]


def assess_completion(review: TaskCompletionReview) -> list[CompletionIssue]:
    issues = []
    if not review.recorded_outcome and not review.proposed_outcome:
        issues.append(CompletionIssue(kind="missing", message="No outcome supplied."))
    if not review.commits:
        issues.append(CompletionIssue(kind="missing", message="No implementation commit supplied."))
    executed = [check for check in review.checks if check.result in {"passed", "failed"}]
    if not executed and not any(run.status in {"passed", "failed"} for run in review.ci_runs):
        issues.append(CompletionIssue(kind="missing", message="No executed checks or exact-commit CI results."))
    if any(not check.tested_commit for check in executed):
        issues.append(CompletionIssue(kind="missing", message="A reported check has no tested commit."))
    if any(check.result in {"blocked", "skipped"} for check in review.checks):
        issues.append(CompletionIssue(kind="missing", message="One or more reported checks were skipped or blocked."))

    check_results = defaultdict(set)
    for check in executed:
        check_results[check.command, check.tested_commit].add(check.result)
    for (command, sha), results in check_results.items():
        if results == {"passed", "failed"} and sha:
            issues.append(CompletionIssue(kind="conflicting", message=f"Both pass and fail reported for {command} at {sha[:12]}."))
        elif "failed" in results:
            issues.append(CompletionIssue(kind="failed", message=f"Reported check failed: {command}."))

    ci = defaultdict(set)
    for run in review.ci_runs:
        ci[run.repository_key, run.commit].add(run.status)
    for commit in review.commits:
        outcomes = ci[commit.repository_key, commit.sha]
        label = f"{commit.repository_name} {commit.sha[:12]}"
        # A commit hash shared by two linked repositories cannot attribute a
        # manually reported check to either repository.
        unique_sha = sum(other.sha == commit.sha for other in review.commits) == 1
        manual = unique_sha and any(check.tested_commit == commit.sha for check in executed)
        if not outcomes.intersection({"passed", "failed"}) and not manual:
            issues.append(CompletionIssue(kind="missing", message=f"No executed check or exact-commit CI for {label}."))
        if {"passed", "failed"} <= outcomes:
            issues.append(CompletionIssue(kind="conflicting", message=f"Independent exact-commit CI runs disagree for {label}."))
        elif "failed" in outcomes:
            issues.append(CompletionIssue(kind="failed", message=f"Exact-commit CI failed for {label}."))
        if commit.delivery == "deployed" and not any(
            item.component_count and (item.repository_key, item.commit) == (commit.repository_key, commit.sha)
            for item in review.deployments
        ):
            issues.append(CompletionIssue(kind="missing", message=f"No component deployment receipt for {label}."))

    if review.latest_execution and review.latest_execution.state == "FAILED":
        issues.append(CompletionIssue(kind="failed", message="The latest task execution failed."))
    return issues
