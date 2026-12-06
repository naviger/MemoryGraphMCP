"""Read repository history for the project UI without changing capture state."""

from asyncio import gather
from datetime import UTC, date, datetime
from typing import Literal

import httpx
from pydantic import AwareDatetime, BaseModel

HistoryKind = Literal["pull", "commit"]
PAGE_SIZE = 100
HISTORY_PAGES = 10
FILE_PAGES = 3


class GitHubHistoryEvent(BaseModel):
    kind: HistoryKind
    ref: str
    title: str
    timestamp: AwareDatetime
    url: str
    number: int | None = None


class GitHubGraphCommit(BaseModel):
    sha: str
    parents: list[str]
    title: str
    timestamp: AwareDatetime
    url: str
    pull_number: int | None = None


class GitHubHistory(BaseModel):
    branch: str
    events: list[GitHubHistoryEvent]
    graph: list[GitHubGraphCommit]
    truncated: bool


class GitHubFile(BaseModel):
    path: str
    previous_path: str | None = None
    status: str
    additions: int
    deletions: int


class GitHubFiles(BaseModel):
    files: list[GitHubFile]
    truncated: bool


async def _pages(client: httpx.AsyncClient, path: str, params: dict, pages: int, *, field: str | None = None):
    items = []
    for page in range(1, pages + 1):
        response = await client.get(path, params={**params, "page": page, "per_page": PAGE_SIZE})
        response.raise_for_status()
        payload = response.json()
        items.extend(payload[field] if field else payload)
        if "next" not in response.links:
            return items, False
    return items, True


async def read_history(
    client: httpx.AsyncClient, repository: str, branch: str, start: date | None, end: date | None,
) -> GitHubHistory:
    (pulls, more_pulls), (commits, more_commits) = await gather(
        _pages(client, "pulls", {"state": "closed", "base": branch, "sort": "updated"}, HISTORY_PAGES),
        _pages(client, "commits", {"sha": branch}, HISTORY_PAGES),
    )

    def in_range(timestamp: datetime) -> bool:
        day = timestamp.astimezone(UTC).date()
        return (start is None or day >= start) and (end is None or day <= end)

    github = f"https://github.com/{repository}"
    events = []
    merged_pulls = {}
    for pull in pulls:
        if not pull.get("merged_at"):
            continue
        number = pull["number"]
        merged_pulls[pull.get("merge_commit_sha")] = number
        timestamp = datetime.fromisoformat(pull["merged_at"])
        if in_range(timestamp):
            events.append(GitHubHistoryEvent(
                kind="pull", ref=str(number), title=pull["title"], timestamp=timestamp,
                url=f"{github}/pull/{number}", number=number,
            ))

    # Follow the branch's first parent and use the PR event for known merges.
    # Feature-branch ancestors returned by GitHub's commit list stay under the PR.
    by_sha = {row["sha"]: row for row in commits}
    sha = commits[0]["sha"] if commits else None
    while sha in by_sha:
        row = by_sha.pop(sha)
        timestamp = datetime.fromisoformat(row["commit"]["committer"]["date"])
        if sha not in merged_pulls and in_range(timestamp):
            events.append(GitHubHistoryEvent(
                kind="commit", ref=sha, title=row["commit"]["message"].split("\n", 1)[0],
                timestamp=timestamp, url=f"{github}/commit/{sha}",
            ))
        sha = row["parents"][0]["sha"] if row["parents"] else None

    graph = []
    for row in commits:
        timestamp = datetime.fromisoformat(row["commit"]["committer"]["date"])
        if in_range(timestamp):
            graph.append(GitHubGraphCommit(
                sha=row["sha"], parents=[parent["sha"] for parent in row["parents"]],
                title=row["commit"]["message"].split("\n", 1)[0], timestamp=timestamp,
                url=f"{github}/commit/{row['sha']}", pull_number=merged_pulls.get(row["sha"]),
            ))

    return GitHubHistory(branch=branch, events=sorted(events, key=lambda event: event.timestamp), graph=graph,
                         truncated=more_pulls or more_commits or sha is not None)


async def read_files(client: httpx.AsyncClient, kind: HistoryKind, ref: str) -> GitHubFiles:
    path = f"pulls/{ref}/files" if kind == "pull" else f"commits/{ref}"
    rows, truncated = await _pages(client, path, {}, FILE_PAGES, field="files" if kind == "commit" else None)
    return GitHubFiles(files=[
        GitHubFile(path=row["filename"], previous_path=row.get("previous_filename"),
                   status=row["status"], additions=row["additions"], deletions=row["deletions"])
        for row in rows
    ], truncated=truncated)
