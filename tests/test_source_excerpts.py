import httpx
import pytest

from app.domain.project_changes import ChangeFile
from app.services import source_excerpts


@pytest.mark.asyncio
async def test_verified_excerpts_use_published_revision_and_preserve_exact_lines(monkeypatch):
    sha = "a" * 40
    slug = "org/repo"
    url = f"https://github.com/{slug}/commit/{sha}"
    file = ChangeFile(path="client/Flight Form.tsx", published_commit_url=url)
    seen = []

    async def read(client, source_url, headers=None):
        seen.append(source_url)
        return "first\n  <option>Flight</option>\nlast\n"

    monkeypatch.setattr(source_excerpts, "read_source", read)
    foreign = file.model_copy(update={"published_commit_url": "https://github.com/elsewhere/repo/commit/" + sha})
    results = await source_excerpts.verified_excerpts(slug, sha, [(foreign, 1, 1)], "option")
    assert results == [] and seen == []
    results = await source_excerpts.verified_excerpts(slug, sha, [(file, 2, 2), (file, 9, 15)], "option")
    assert seen == [f"https://raw.githubusercontent.com/{slug}/{sha}/client/Flight%20Form.tsx"]
    assert [(row.text, row.start, row.end) for row in results] == [("  <option>Flight</option>", 2, 2)]
    assert results[0].url.endswith("/client/Flight%20Form.tsx#L2-L2")


@pytest.mark.asyncio
async def test_unavailable_binary_and_oversize_responses_have_no_excerpt():
    for status, content in [(404, b"missing"), (200, b"x\x00y"), (200, b"x" * 512_001)]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(status, content=content)
        )) as client:
            assert await source_excerpts.read_source(client, "https://example.org/source") is None
