"""Copy assignee and priority from explicitly mapped GitHub issues."""

from datetime import UTC, datetime
from functools import partial

import anyio
import httpx
import structlog
from arango.exceptions import ArangoError
from pydantic import AwareDatetime, BaseModel, ValidationError

from app.config.settings import Settings
from app.domain.architecture_events import GitHubIssueSyncStatus, TaskUpserted
from app.domain.exceptions import ArchitectureGraphError
from app.repositories.architecture_protocol import ArchitectureRepository

logger = structlog.get_logger(__name__)


class _Assignee(BaseModel):
    login: str


class _Label(BaseModel):
    name: str


class _Issue(BaseModel):
    id: int
    number: int
    title: str
    html_url: str
    updated_at: AwareDatetime
    assignees: list[_Assignee]
    labels: list[_Label]


class GitHubIssueSync:
    def __init__(self, settings: Settings, graph: ArchitectureRepository, repository: str, project_key: str):
        self.settings = settings
        self.graph = graph
        self.project_key = project_key
        self.source = f"github-issues:{repository.lower()}"
        self.status = GitHubIssueSyncStatus(repository=repository, mapped_issues=len(settings.github_issue_task_map))

    async def poll(self, client: httpx.AsyncClient) -> None:
        checked = errors = 0
        for number, task_key in sorted(self.settings.github_issue_task_map.items()):
            try:
                response = await client.get(f"issues/{number}")
                response.raise_for_status()
                data = response.json()
                issue = _Issue.model_validate(data)
                expected = f"https://github.com/{self.status.repository}/issues/{number}"
                if "pull_request" in data or issue.number != number or issue.html_url.lower() != expected.lower():
                    raise ValueError("Response is not the mapped GitHub issue")
                priorities = {label.name.partition(":")[2].strip() for label in issue.labels
                              if label.name.lower().startswith("priority:")}
                priority_fields = {}
                ambiguous_priority = len(priorities) > 1 or "" in priorities
                if ambiguous_priority:
                    logger.warning("github_issue_priority_ambiguous", issue_number=number)
                else:
                    priority_fields["priority"] = next(iter(priorities), None)
                event = TaskUpserted(
                    event_type="task.upserted", task_key=task_key, project_key=self.project_key,
                    event_id=f"github-issue:{issue.id}:{task_key}:{issue.updated_at.isoformat()}",
                    occurred_at=issue.updated_at, name=issue.title,
                    owner=", ".join(sorted({assignee.login for assignee in issue.assignees}, key=str.lower)) or None,
                    **priority_fields,
                )
                await anyio.to_thread.run_sync(partial(
                    self.graph.ingest_event, self.source, self.project_key, event, attribution_only=True,
                ))
                checked += 1
                errors += int(ambiguous_priority)
            except (httpx.HTTPError, ArangoError, ArchitectureGraphError, ValidationError, ValueError) as exc:
                errors += 1
                logger.warning("github_issue_sync_failed", issue_number=number, error=type(exc).__name__)
        self.status = self.status.model_copy(update={
            "last_poll_at": datetime.now(UTC), "issues_checked": checked, "issues_with_errors": errors,
        })

    async def run(self) -> None:
        headers = {"Accept": "application/vnd.github+json"}
        if self.settings.ci_github_read_token:
            headers["Authorization"] = f"Bearer {self.settings.ci_github_read_token.get_secret_value()}"
        async with httpx.AsyncClient(
            base_url=f"https://api.github.com/repos/{self.status.repository}/", headers=headers, timeout=20,
        ) as client:
            while True:
                await self.poll(client)
                await anyio.sleep(self.settings.github_issue_tracker_interval)
