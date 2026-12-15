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


@pytest.mark.asyncio
async def test_targeted_excerpts_include_unchanged_source_and_report_ambiguous_anchors(monkeypatch):
    from app.domain.project_changes import SourceExcerptTarget

    calls = []

    async def read(client, url, headers=None):
        calls.append(url)
        return "header\nfirst match\nsecond match\nlast line\n"

    monkeypatch.setattr(source_excerpts, "read_source", read)
    sha = "b" * 40
    results = await source_excerpts.targeted_excerpts("org/repo", sha, [
        SourceExcerptTarget(path="docs/policy.md", start=2, end=3),
        SourceExcerptTarget(path="docs/policy.md", match="match"),
        SourceExcerptTarget(path="docs/policy.md", start=5, end=6),
        SourceExcerptTarget(path="../other.py", start=1, end=2),
    ], None)
    assert calls == [f"https://raw.githubusercontent.com/org/repo/{sha}/docs/policy.md"]
    assert results[0] == {"path": "docs/policy.md", "status": "verified", "start": 2, "end": 3,
                          "text": "first match\nsecond match",
                          "url": f"https://github.com/org/repo/blob/{sha}/docs/policy.md#L2-L3"}
    assert results[1]["status"] == "ambiguous_match" and results[1]["matching_lines"] == [2, 3]
    assert results[2]["status"] == "out_of_range"
    assert results[3]["status"] == "source_unavailable"


def test_targeted_excerpts_reject_unbounded_or_mixed_selectors():
    from pydantic import ValidationError
    from app.domain.project_changes import SourceExcerptTarget

    with pytest.raises(ValidationError):
        SourceExcerptTarget(path="code.py", start=1, end=25)
    with pytest.raises(ValidationError):
        SourceExcerptTarget(path="code.py", start=1, end=2, match="selector")
