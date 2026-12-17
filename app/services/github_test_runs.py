"""Pull completed test runs into the local architecture journal."""

import re
from hashlib import sha256
from io import BytesIO
from time import monotonic
from urllib.parse import quote
from zipfile import BadZipFile, ZipFile

import anyio
import httpx
import structlog
from arango.exceptions import ArangoError
from pydantic import ValidationError

from app.config.settings import Settings
from app.domain.exceptions import ArchitectureGraphError
from app.domain.test_runs import TestRun, TestRunInput
from app.repositories.architecture_protocol import ArchitectureRepository

_MAX_BYTES = 2_000_000
_LOG = structlog.get_logger(__name__)


class GitHubBranchHead:
    def __init__(self) -> None:
        self._snapshot: tuple[str, float] | None = None

    def remember(self, commit: str) -> None:
        if not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise ValueError("Invalid GitHub commit SHA")
        self._snapshot = (commit, monotonic())

    def current(self) -> str | None:
        if self._snapshot and monotonic() - self._snapshot[1] < 600:
            return self._snapshot[0]
        return None


def _eligible_run(run: dict, repository: str, exact_branches: set[str], include_workflow: bool) -> bool:
    if (run.get("head_repository") or {}).get("full_name", "").casefold() != repository.casefold():
        return False
    return (run["event"] == "push" and run["head_branch"] in exact_branches
            or include_workflow and run["event"] == "pull_request")


async def pull_test_runs(
    settings: Settings, graph: ArchitectureRepository, head: GitHubBranchHead | None = None,
    *, revision: str | None = None,
) -> None:
    repo = settings.ci_github_repository
    branch = settings.ci_github_branch
    headers = {"Accept": "application/vnd.github+json"}
    if settings.ci_github_read_token:
        headers["Authorization"] = (
            f"Bearer {settings.ci_github_read_token.get_secret_value()}"
        )
    async with httpx.AsyncClient(
        base_url=f"https://api.github.com/repos/{repo}/",
        headers=headers,
        follow_redirects=True,
        timeout=20,
    ) as client:
        if head is not None:
            try:
                branch_url = f"branches/{quote(branch, safe='')}"
                response = await client.get(branch_url)
                if response.status_code in {403, 404} and settings.ci_github_read_token:
                    async with httpx.AsyncClient(timeout=5) as public:
                        response = await public.get(f"https://api.github.com/repos/{repo}/{branch_url}")
                response.raise_for_status()
                head.remember(response.json()["commit"]["sha"])
            except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
                _LOG.warning("github_branch_head_unavailable", error=type(exc).__name__)
        include_workflow = settings.ci_import_workflow_results
        params = {"status": "completed", "per_page": 100 if include_workflow else 10}
        if revision is not None:
            params.update(head_sha=revision, event="push")
        elif not include_workflow:
            params.update(branch=branch, event="push")
        response = await client.get(f"actions/workflows/{quote(settings.ci_github_workflow, safe='')}/runs", params=params)
        response.raise_for_status()
        exact_branches = {branch, *(settings.ci_github_evidence_branches if include_workflow else [])}
        if revision is not None:
            exact_branches = {run["head_branch"] for run in response.json()["workflow_runs"]
                              if run["head_sha"] == revision and run["event"] == "push"}
        candidates = [
            (f"{run['id']}:{attempt}", run, attempt)
            for run in reversed(response.json()["workflow_runs"])
            if _eligible_run(run, repo, exact_branches, include_workflow)
            and (revision is None or (run["head_sha"] == revision and run["event"] == "push"))
            for attempt in (range(1, run["run_attempt"] + 1) if include_workflow else [run["run_attempt"]])
        ]
        known = await anyio.to_thread.run_sync(
            graph.known_test_run_ids, settings.ci_repository_key, [run_id for run_id, _, _ in candidates],
        )
        for run_id, run, attempt in candidates:
            if run_id in known:
                continue
            try:
                if attempt != run["run_attempt"]:
                    response = await client.get(f"actions/runs/{run['id']}/attempts/{attempt}")
                    response.raise_for_status()
                    old = response.json()
                    if old["head_sha"] != run["head_sha"] or old["run_attempt"] != attempt:
                        raise ValueError("GitHub attempt identity mismatch")
                    run = old
                try:
                    data = await _read_artifact(client, run)
                except httpx.HTTPStatusError as exc:
                    if not include_workflow or exc.response.status_code not in {401, 403, 404}:
                        raise
                    data = None
                if data is not None:
                    report = TestRunInput.model_validate_json(data)
                elif include_workflow:
                    report = _workflow_result(run_id, run)
                else:
                    continue
                if report.run_id != run_id or report.commit != run["head_sha"]:
                    raise ValueError("Artifact identity does not match the GitHub workflow run")
                record = TestRun(
                    **report.model_dump(), project_key=settings.ci_project_key, repository_key=settings.ci_repository_key,
                    evidence_url=f"https://github.com/{repo}/actions/runs/{run['id']}/attempts/{attempt}",
                )
                await anyio.to_thread.run_sync(graph.put_test_run, record)
                _LOG.info("github_test_run_imported", run_id=run_id, commit=report.commit)
            except (
                ArchitectureGraphError, BadZipFile, httpx.HTTPError, KeyError, ValidationError, ValueError,
            ) as exc:
                _LOG.warning("github_test_run_import_failed", run_id=run_id, error=type(exc).__name__)


def _workflow_result(run_id: str, run: dict) -> TestRunInput:
    conclusion = run.get("conclusion")
    if conclusion == "success":
        status = "passed"
    elif conclusion in {"failure", "timed_out", "action_required", "startup_failure"}:
        status = "failed"
    else:
        status = "cancelled"
    return TestRunInput(
        run_id=run_id, commit=run["head_sha"], finished_at=run["updated_at"], status=status,
        passed=0, failed=0, skipped=0, failures=[], counts_reported=False,
        revision_basis="pr_head" if run.get("event") == "pull_request" else "workflow_head",
    )


async def _read_artifact(client: httpx.AsyncClient, run: dict) -> bytes | None:
    name = f"memorygraph-test-run-{run['run_attempt']}"
    response = await client.get(f"actions/runs/{run['id']}/artifacts", params={"name": name})
    response.raise_for_status()
    artifact = next((
        item for item in response.json()["artifacts"]
        if item["name"] == name and not item["expired"] and item["size_in_bytes"] <= _MAX_BYTES
    ), None)
    if artifact is None:
        return None

    digest = artifact.get("digest")
    if not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        _LOG.warning("github_test_artifact_unverified", run_id=run["id"], attempt=run["run_attempt"],
                     reason="missing_or_invalid_digest")
        return None

    archive = bytearray()
    async with client.stream("GET", f"actions/artifacts/{artifact['id']}/zip") as download:
        download.raise_for_status()
        async for chunk in download.aiter_bytes():
            archive.extend(chunk)
            if len(archive) > _MAX_BYTES:
                raise ValueError("Artifact exceeds download size limit")
    if digest != f"sha256:{sha256(archive).hexdigest()}":
        _LOG.warning("github_test_artifact_unverified", run_id=run["id"], attempt=run["run_attempt"],
                     reason="digest_mismatch")
        return None
    with ZipFile(BytesIO(archive)) as package:
        member = package.getinfo("test-run.json")
        if member.file_size > _MAX_BYTES:
            raise ValueError("Test report exceeds size limit")
        return package.read(member)


async def poll_test_runs(
    settings: Settings, graph: ArchitectureRepository, head: GitHubBranchHead,
) -> None:
    while True:
        try:
            await pull_test_runs(settings, graph, head)
        except (ArangoError, httpx.HTTPError, KeyError, ValueError) as exc:
            status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
            _LOG.warning("github_test_run_poll_failed", status=status, error=type(exc).__name__)
        await anyio.sleep(120)
