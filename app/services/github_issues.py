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
from app.domain.project_workspace import GitHubIssueAction, GitHubIssueCreate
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


def _issue_marker(task: str) -> str:
    return f"<!-- memorygraphmcp-task: {task} -->"


class GitHubIssueSync:
    def __init__(self, settings: Settings, graph: ArchitectureRepository, repository: str, project_key: str):
        self.settings = settings
        self.graph = graph
        self.project_key = project_key
        self.repository = repository
        self.source = f"github-issues:{repository.lower()}"
        self.status = GitHubIssueSyncStatus(repository=repository, mapped_issues=len(settings.github_issue_task_map))

    @property
    def can_create(self) -> bool:
        return bool(self.settings.github_issue_tracker_write_token)

    def _client(self, *, write: bool = False) -> httpx.AsyncClient:
        token = self.settings.github_issue_tracker_write_token if write else self.settings.ci_github_read_token
        headers = {"Accept": "application/vnd.github+json"}
        if token:
            headers["Authorization"] = f"Bearer {token.get_secret_value()}"
        return httpx.AsyncClient(
            base_url=f"https://api.github.com/repos/{self.repository}/", headers=headers, timeout=20,
        )

    def issue_url(self, number: int) -> str:
        return f"https://github.com/{self.repository}/issues/{number}"

    def mappings(self) -> dict[int, str]:
        configured = self.settings.github_issue_task_map
        persisted = self.graph.github_issue_task_links(self.project_key, self.repository.lower())
        return {
            **{n: task for n, task in persisted.items() if n not in configured and task not in configured.values()},
            **configured,
        }

    def workspace_links(self) -> dict[str, dict]:
        return {task: {"number": number, "url": self.issue_url(number)} for number, task in self.mappings().items()}

    def _read_issue(self, response: httpx.Response, number: int | None = None) -> _Issue:
        response.raise_for_status()
        data = response.json()
        issue = _Issue.model_validate(data)
        if ("pull_request" in data or (number is not None and issue.number != number)
                or issue.html_url.lower() != self.issue_url(issue.number).lower()):
            raise ArchitectureGraphError("Select an issue in the configured GitHub repository")
        return issue

    async def _apply(self, issue: _Issue, task_key: str) -> bool:
        priorities = {label.name.partition(":")[2].strip() for label in issue.labels
                      if label.name.lower().startswith("priority:")}
        ambiguous = len(priorities) > 1 or "" in priorities
        priority_fields = {} if ambiguous else {"priority": next(iter(priorities), None)}
        if ambiguous:
            logger.warning("github_issue_priority_ambiguous", issue_number=issue.number)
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
        return ambiguous

    async def save_task_issue(self, task: str, actor: str, request: GitHubIssueAction) -> dict:
        configured = self.settings.github_issue_task_map
        save = partial(
            self.graph.save_github_issue_task_link, self.project_key, self.repository.lower(), task, actor, configured,
        )
        if isinstance(request, GitHubIssueCreate):
            if not self.can_create:
                raise ArchitectureGraphError("GitHub issue creation is not configured")
            await anyio.to_thread.run_sync(save)
            body = "\n\n".join(filter(None, (request.body.strip(), _issue_marker(task))))
            try:
                async with self._client(write=True) as client:
                    issue = self._read_issue(await client.post("issues", json={"title": request.title, "body": body}))
            except httpx.HTTPStatusError as error:
                if error.response.status_code in {400, 401, 403, 404, 422, 429}:
                    await anyio.to_thread.run_sync(
                        self.graph.cancel_github_issue_reservation, self.project_key, self.repository.lower(), task,
                    )
                raise
            await anyio.to_thread.run_sync(partial(save, issue.number, allow_reserved=True))
        else:
            async with self._client() as client:
                response = await client.get(f"issues/{request.number}")
                issue = self._read_issue(response, request.number)
            marker = _issue_marker(task)
            issue_body = response.json().get("body") or ""
            if "<!-- memorygraphmcp-task:" in issue_body and marker not in issue_body:
                raise ArchitectureGraphError("GitHub issue already identifies a different task")
            await anyio.to_thread.run_sync(partial(save, issue.number, allow_reserved=marker in issue_body))
        try:
            await self._apply(issue, task)
        except (ArangoError, ArchitectureGraphError, ValidationError, ValueError) as error:
            logger.warning("github_issue_attribution_deferred", issue_number=issue.number, error=type(error).__name__)
        return {"number": issue.number, "url": issue.html_url}

    async def poll(self, client: httpx.AsyncClient) -> None:
        checked = errors = 0
        mappings = await anyio.to_thread.run_sync(self.mappings)
        for number, task_key in sorted(mappings.items()):
            try:
                issue = self._read_issue(await client.get(f"issues/{number}"), number)
                errors += int(await self._apply(issue, task_key))
                checked += 1
            except (httpx.HTTPError, ArangoError, ArchitectureGraphError, ValidationError, ValueError) as exc:
                errors += 1
                logger.warning("github_issue_sync_failed", issue_number=number, error=type(exc).__name__)
        self.status = self.status.model_copy(update={
            "mapped_issues": len(mappings), "last_poll_at": datetime.now(UTC),
            "issues_checked": checked, "issues_with_errors": errors,
        })

    async def run(self) -> None:
        async with self._client() as client:
            while True:
                try:
                    await self.poll(client)
                except ArangoError as error:
                    logger.warning("github_issue_mapping_read_failed", error=type(error).__name__)
                await anyio.sleep(self.settings.github_issue_tracker_interval)
