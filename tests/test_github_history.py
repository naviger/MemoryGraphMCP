from datetime import date

import httpx
import pytest

from app.services.github_history import read_files, read_history


@pytest.mark.anyio
async def test_history_uses_pr_merge_dates_and_skips_feature_branch_commits():
    def commit(sha, day, *parents):
        return {"sha": sha, "parents": [{"sha": parent} for parent in parents],
                "commit": {"committer": {"date": f"2026-11-{day}T11:00:00Z"}, "message": sha}}

    def respond(request):
        assert request.method == "GET"
        if request.url.path.endswith("/pulls"):
            assert request.url.params["base"] == "main"
            return httpx.Response(200, json=[
                {"number": 3, "title": "Release", "merged_at": "2026-11-25T13:00:00Z", "merge_commit_sha": "merge"},
                {"number": 4, "title": "Closed", "merged_at": None},
            ])
        if request.url.path.endswith("/branches"):
            return httpx.Response(200, json=[
                {"name": "main", "commit": {"sha": "merge"}}, {"name": "other", "commit": {"sha": "other"}},
            ])
        if "/compare/" in request.url.path:
            return httpx.Response(200, json={"commits": [commit("other", "23", "base")]})
        if request.url.path.endswith("/pulls/3/commits"):
            return httpx.Response(200, json=[commit("pr-only", "24", "base")])
        if request.url.path.endswith("/pulls/4/commits"):
            return httpx.Response(200, json=[])
        assert request.url.path.endswith("/commits")
        if request.url.params["page"] == "1":
            return httpx.Response(200, headers={"Link": '<https://api.github.com/commits?page=2>; rel="next"'},
                                  json=[commit("merge", "25", "base", "feature"), commit("feature", "24", "base")])
        return httpx.Response(200, json=[commit("base", "20")])

    async with httpx.AsyncClient(base_url="https://api.github.com/repos/example/sextant/",
                                 transport=httpx.MockTransport(respond)) as client:
        history = await read_history(client, "example/sextant", "main", date(2026, 11, 20), date(2026, 11, 25))
        earlier = await read_history(client, "example/sextant", "main", None, date(2026, 11, 24))
    assert [(event.kind, event.ref) for event in history.events] == [("commit", "base"), ("pull", "3")]
    assert [(commit.sha, commit.parents) for commit in history.graph] == [
        ("merge", ["base", "feature"]), ("feature", ["base"]), ("base", []),
        ("pr-only", ["base"]), ("other", ["base"]),
    ]
    assert history.graph[0].pull_number == 3
    assert history.graph[-2].pull_numbers == [3]
    assert history.graph[-1].branches == ["other"]
    assert [(link.head, link.result) for link in history.pull_connections] == [("pr-only", "merge")]
    assert history.events[-1].url == "https://github.com/example/sextant/pull/3"
    assert [event.ref for event in earlier.events] == ["base"]
    assert not history.truncated


@pytest.mark.anyio
async def test_pull_file_list_preserves_rename_and_diff_counts():
    def respond(request):
        assert request.method == "GET"
        assert request.url.path.endswith("/pulls/3/files")
        return httpx.Response(200, json=[
            {"filename": "b.py", "previous_filename": "a.py", "status": "renamed", "additions": 4, "deletions": 2},
        ])

    async with httpx.AsyncClient(base_url="https://api.github.com/repos/example/sextant/",
                                 transport=httpx.MockTransport(respond)) as client:
        result = await read_files(client, "pull", "3")
    file, = result.files
    assert (file.previous_path, file.path, file.additions, file.deletions) == ("a.py", "b.py", 4, 2)
