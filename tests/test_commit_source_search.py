import io
import tarfile
from types import SimpleNamespace

import httpx
from pydantic import SecretStr
import pytest

from app.services import commit_source_search
from app.services.commit_source_search import archive_sources, rank_source_windows


def test_commit_archive_search_reads_unchanged_source_and_ignores_unusable_members():
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w:gz") as stream:
        for path, text in [
            ("repo/api/service.py", "\n".join(["# Header"] * 20 + ["def filter_roadmap(category):",
                    "    return sorted(roadmap_entries, key=lambda entry: entry.start_date or '')"])),
            ("repo/docs/adr/example.md", "Roadmap dates are optional."),
            ("repo/../escape.py", "Out of scope"),
            ("repo/.env", "Hidden settings"),
            ("repo/package-lock.json", "Generated lockfile"),
        ]:
            member = tarfile.TarInfo(path)
            body = text.encode()
            member.size = len(body)
            stream.addfile(member, io.BytesIO(body))
        link = tarfile.TarInfo("repo/linked.py")
        link.type, link.linkname = tarfile.SYMTYPE, "/outside.py"
        stream.addfile(link)

    files = archive_sources(archive.getvalue())
    assert set(files) == {"api/service.py", "docs/adr/example.md"}
    sha = "a" * 40
    [excerpt] = rank_source_windows(files, "How do we sort roadmap entries by start date?", "org/repo", sha, 1)
    assert excerpt.path == "api/service.py"
    assert excerpt.start <= 21 < 22 <= excerpt.end
    assert excerpt.text == "\n".join(files[excerpt.path][excerpt.start-1:excerpt.end])
    assert excerpt.url == f"https://github.com/org/repo/blob/{sha}/api/service.py#L{excerpt.start}-L{excerpt.end}"


def test_api_search_keeps_filter_predicates_and_final_order_in_initial_results():
    path = "api/routes/administration.py"
    files = {
        path: [
            "def format_date(value):",
            "    return value.isoformat() if value else None",
            *[""] * 20,
            "def get_capability_roadmap(status, category, items):",
            "    filtered_capabilities = [",
            "        item for item in items",
            "        if (not status or item.status == status)",
            "        and (not category or item.category == category)",
            "    ]",
            *[""] * 20,
            "    for item in filtered_capabilities:",
            "        assessment = sorted(item.assessments, key=lambda row: row.date)",
            *[""] * 20,
            "    return sorted(roadmap, key=lambda entry: format_date(entry.start_date) or '')",
        ],
        "app/src/pages/Capabilities.tsx": [
            "const roadmap = filterCapabilities(category, status)",
            "const ordered = roadmap.sort((a, b) => a.startDate.localeCompare(b.startDate))",
        ],
        "docs/api.md": [
            "The roadmap API filters capabilities by category and status.",
            "The roadmap sorts entries by start date.",
        ],
    }
    excerpts = rank_source_windows(files, "roadmap API filter capabilities status category sort start_date",
                                   "org/repo", "a" * 40, 3)
    backend = [excerpt for excerpt in excerpts if excerpt.path == path]
    assert any("item.status == status" in item.text and "item.category == category" in item.text
               for item in backend)
    assert any("return sorted(roadmap" in item.text for item in backend)
    assert any("def format_date(value)" in item.text for item in backend)


def test_mismatch_search_prefers_compound_backend_guard():
    path = "api/routes/administration.py"
    files = {
        path: [
            "def _get_objective(objective, cycle_id, corporate_id):",
            "    if (not objective or objective.get('planning_cycle_id') != cycle_id",
            "            or objective.get('owner_organization_id') != corporate_id):",
            "        raise HTTPException(status_code=404, detail='Shared objective not found')",
            "    return objective",
            *[""] * 13,
            "@router.get('/objective')",
            "def get_objective():",
            "    return _get_objective(objective, cycle_id, corporate_id)",
            "",
            "@router.put('/objective')",
            "def put_objective():",
            "    return _get_objective(objective, cycle_id, corporate_id)",
        ],
        "docs/domain/organization.md": [
            "An objective belongs to a planning cycle and has a Corporate owner.",
            "Each planning cycle may contain a different objective with a different Corporate owner.",
        ],
    }
    excerpt, callers = rank_source_windows(
        files, "What happens when the objective belongs to a different planning cycle or Corporate owner?",
        "org/repo", "a" * 40, 2,
    )
    assert excerpt.path == path
    assert "planning_cycle_id" in excerpt.text and "owner_organization_id" in excerpt.text
    assert "status_code=404" in excerpt.text
    assert callers.path == path and "@router.get(" in callers.text and "@router.put(" in callers.text


@pytest.mark.asyncio
async def test_path_search_reads_only_requested_pinned_file_and_keeps_transaction_together(monkeypatch):
    path = "app/retention.py"
    sha = "b" * 40
    source = "\n".join([
        "def delete_expired_records(store):",
        "    with store.transaction():",
        "        targets = store.expired_candidates()",
        "        for target in targets:",
        "            store.delete(target)",
        *[f"        # Step {index}" for index in range(12)],
        "        store.journal_receipt(targets)",
    ])

    async def read(slug, commit, paths, token):
        assert (slug, commit, paths, token) == ("org/repo", sha, [path], None)
        return {path: source}

    async def unexpected_archive(*args):
        pytest.fail("A file-scoped search must not download the repository archive")

    monkeypatch.setattr(commit_source_search, "read_published_sources", read)
    monkeypatch.setattr(commit_source_search, "fetch_archive", unexpected_archive)
    [excerpt] = await commit_source_search.search_published_commit(
        "org/repo", sha, "delete expired candidates journal receipt in transaction", 1, None, path,
    )
    assert excerpt.text == source
    assert excerpt.url == f"https://github.com/org/repo/blob/{sha}/{path}#L1-L18"
    assert await commit_source_search.search_published_commit(
        "org/repo", sha, "journal receipt", 1, None, "../retention.py",
    ) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("repo_status", "commit_status", "code"), [
    (404, None, "github_source_inaccessible"),
    (200, 403, "github_source_inaccessible"),
    (200, 404, "github_revision_unknown"),
    (200, 200, None),
    (429, None, None),
])
async def test_failed_source_reads_distinguish_github_access_and_revision(
    monkeypatch, repo_status, commit_status, code,
):
    sha = "b" * 40
    root = "/repos/fixture/private"
    requests = []

    def github(request):
        assert request.headers["authorization"] == "Bearer fixture-token"
        requests.append(request.url.path)
        if request.url.path == root:
            return httpx.Response(repo_status, headers={"x-github-request-id": "AB:123"})
        assert request.url.path == f"{root}/git/commits/{sha}"
        return httpx.Response(commit_status, headers={"x-github-request-id": "CD:456"})

    monkeypatch.setattr(commit_source_search, "httpx", SimpleNamespace(
        AsyncClient=lambda **kwargs: httpx.AsyncClient(transport=httpx.MockTransport(github), **kwargs),
        HTTPError=httpx.HTTPError,
    ))
    if code:
        with pytest.raises(LookupError, match=f"{code}:") as error:
            await commit_source_search.diagnose_github_source("fixture/private", sha, SecretStr("fixture-token"))
        assert ("CD:456" if repo_status == 200 else "AB:123") in str(error.value)
        assert "fixture-token" not in str(error.value)
    else:
        await commit_source_search.diagnose_github_source("fixture/private", sha, SecretStr("fixture-token"))
    assert requests == ([root, f"{root}/git/commits/{sha}"] if repo_status == 200 else [root])
