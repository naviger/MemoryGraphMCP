"""Read repository history for the project UI without changing capture state."""

from asyncio import Semaphore, gather
from datetime import UTC, date, datetime
from typing import Literal
from urllib.parse import quote

import httpx
from pydantic import AwareDatetime, BaseModel

HistoryKind = Literal["pull", "commit"]
PAGE_SIZE = 100
HISTORY_PAGES = 10
FILE_PAGES = 3
GRAPH_PULLS = 24
GRAPH_BRANCHES = 16
GRAPH_PAGES = 3


class GitHubHistoryEvent(BaseModel):
    kind: HistoryKind
    ref: str
    title: str
    timestamp: AwareDatetime
    url: str
    number: int | None = None
    revisions: list[str] = []


class GitHubGraphCommit(BaseModel):
    sha: str
    parents: list[str]
    title: str
    timestamp: AwareDatetime
    url: str
    pull_number: int | None = None
    pull_numbers: list[int]
    branches: list[str]


class GitHubPullConnection(BaseModel):
    number: int
    head: str
    result: str


class GitHubHistory(BaseModel):
    branch: str
    events: list[GitHubHistoryEvent]
    graph: list[GitHubGraphCommit]
    pull_connections: list[GitHubPullConnection]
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
        _pages(client, "pulls", {"state": "all", "base": branch, "sort": "updated"}, HISTORY_PAGES),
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
                revisions=list(dict.fromkeys(filter(None, [pull.get("head", {}).get("sha"), pull.get("merge_commit_sha")]))),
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
                timestamp=timestamp, url=f"{github}/commit/{sha}", revisions=[sha],
            ))
        sha = row["parents"][0]["sha"] if row["parents"] else None

    graph_rows, memberships, branch_heads, connections, partial_graph = await _expand_graph(
        client, branch, pulls, commits,
    )
    graph = []
    for row in graph_rows.values():
        timestamp = datetime.fromisoformat(row["commit"]["committer"]["date"])
        if in_range(timestamp):
            graph.append(GitHubGraphCommit(
                sha=row["sha"], parents=[parent["sha"] for parent in row["parents"]],
                title=row["commit"]["message"].split("\n", 1)[0], timestamp=timestamp,
                url=f"{github}/commit/{row['sha']}", pull_number=merged_pulls.get(row["sha"]),
                pull_numbers=sorted(memberships.get(row["sha"], [])), branches=branch_heads.get(row["sha"], []),
            ))

    return GitHubHistory(branch=branch, events=sorted(events, key=lambda event: event.timestamp), graph=graph,
                         pull_connections=connections,
                         truncated=more_pulls or more_commits or partial_graph or sha is not None)


async def _expand_graph(client, branch, pulls, commits):
    semaphore = Semaphore(4)

    async def fetch(path, *, field=None):
        async with semaphore:
            try:
                return await _pages(client, path, {}, GRAPH_PAGES, field=field)
            except httpx.HTTPError:
                # A deleted or inaccessible ref should not hide the default branch.
                return [], True

    branches, partial = await fetch("branches")
    secondary = [ref for ref in branches if ref["name"] != branch]
    partial = partial or len(pulls) > GRAPH_PULLS or len(secondary) > GRAPH_BRANCHES
    selected_pulls = pulls[:GRAPH_PULLS]
    secondary = secondary[:GRAPH_BRANCHES]
    pull_batches, branch_batches = await gather(
        gather(*(fetch(f"pulls/{pull['number']}/commits") for pull in selected_pulls)),
        gather(*(fetch(f"compare/{quote(branch, safe='')}...{ref['commit']['sha']}", field="commits") for ref in secondary)),
    )

    rows = {row["sha"]: row for row in commits}
    branches_by_sha = {}
    for ref in branches:
        branches_by_sha.setdefault(ref["commit"]["sha"], []).append(ref["name"])
    memberships = {}
    links = []
    for pull, (batch, truncated) in zip(selected_pulls, pull_batches):
        partial = partial or truncated or len(batch) >= 250
        number = pull["number"]
        head = pull.get("head", {}).get("sha") or (batch[-1]["sha"] if batch else None)
        result = pull.get("merge_commit_sha")
        if pull.get("merged_at") and head and result and head != result:
            links.append(GitHubPullConnection(number=number, head=head, result=result))
        for row in reversed(batch):
            rows.setdefault(row["sha"], row)
            memberships.setdefault(row["sha"], set()).add(number)
    for batch, truncated in branch_batches:
        partial = partial or truncated
        for row in reversed(batch):
            rows.setdefault(row["sha"], row)
    return rows, memberships, branches_by_sha, links, partial


async def read_files(client: httpx.AsyncClient, kind: HistoryKind, ref: str) -> GitHubFiles:
    path = f"pulls/{ref}/files" if kind == "pull" else f"commits/{ref}"
    rows, truncated = await _pages(client, path, {}, FILE_PAGES, field="files" if kind == "commit" else None)
    return GitHubFiles(files=[
        GitHubFile(path=row["filename"], previous_path=row.get("previous_filename"),
                   status=row["status"], additions=row["additions"], deletions=row["deletions"])
        for row in rows
    ], truncated=truncated)
