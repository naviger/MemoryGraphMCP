import httpx
import pytest

from app.config.settings import Settings
from app.domain.architecture import Project, Repository
from app.domain.delivery_evidence import ProjectDeliveryEvidence
from app.domain.project_changes import BranchCleanup
from app.domain.test_runs import NamedTestResult, TestFailure, TestRun
from app.services import project_changes

_MERGE = "a" * 40
_HEAD = "b" * 40
_DATE = "2026-11-22T12:00:00Z"


async def test_changes_use_read_only_github_and_match_exact_repository_and_commit(monkeypatch):
    class Graph:
        def read_entity(self, key):
            return Project(key=key, name="Example") if key == "project" else None

        def project_source_repositories(self, key):
            return [
                Repository(key="primary", name="Primary", role="source"),
                Repository(key="secondary", name="Secondary", role="source"),
            ]

        def change_test_runs(self, project, repository, commits):
            assert (project, repository, commits) == ("project", "primary", [_MERGE])
            return {_MERGE: TestRun(
                project_key=project, repository_key=repository, commit=_MERGE,
                run_id="72:1", finished_at=_DATE, status="passed",
                passed=4, failed=0, skipped=0, failures=[],
            )}

        def change_branch_cleanups(self, project, urls):
            assert project == "project" and urls == ["https://github.com/example/primary/pull/2"]
            return {urls[0]: BranchCleanup(
                branch="fix/test-example-aaaaaaaaaaaa", deleted_at=_DATE,
            )}

    requests = []

    def respond(request):
        assert request.method == "GET"
        assert request.headers["authorization"] == "Bearer read-only-token"
        requests.append(request.url.path)
        if request.url.path.endswith("/pulls"):
            assert request.url.params["state"] == "all"
            return httpx.Response(200, json=[{
                "number": 2, "title": "Fix test", "merged_at": _DATE,
                "merge_commit_sha": _MERGE, "head": {"sha": _HEAD}, "state": "closed",
            }])
        return httpx.Response(200, json=[{
            "sha": _MERGE, "commit": {"message": "Fix test", "author": {"date": _DATE}},
        }])

    client = httpx.AsyncClient
    monkeypatch.setattr(project_changes.httpx, "AsyncClient", lambda **kwargs: client(
        transport=httpx.MockTransport(respond), **kwargs,
    ))
    service = project_changes.ProjectChangesService(Settings(
        _env_file=None, auth_required=False, ci_project_key="project", ci_repository_key="primary",
        ci_github_repository="example/primary", ci_github_read_token="read-only-token",
        ci_github_publish_token="different-token",
        github_change_repositories="secondary=example/secondary",
    ), Graph())

    history = await service.history("project", "pulls", "primary")
    assert [repo.key for repo in history.repositories] == ["primary", "secondary"]
    pr = history.changes[0]
    assert (pr.number, pr.status, pr.commit, pr.ci.status) == (2, "merged", _MERGE, "passed")
    assert pr.ci.url.endswith("/72/attempts/1") and pr.cleanup.branch.startswith("fix/")
    commits = await service.history("project", "commits", "primary")
    assert commits.changes[0].url.endswith(f"/commit/{_MERGE}")
    assert commits.changes[0].cleanup is None
    assert requests == ["/repos/example/primary/pulls", "/repos/example/primary/commits"]
    with pytest.raises(LookupError):
        await service.history("project", "pulls", "another-project")


async def test_change_review_keeps_linked_coverage_separate_from_exact_ci():
    from app.domain.project_changes import ChangeFile, ChangeImpact, ChangeImpactEntity

    class Graph:
        def read_entity(self, key):
            return Project(key=key, name="Example")

        def project_source_repositories(self, key):
            return [Repository(key="primary", name="Primary", role="source")]

        def captured_change_files(self, project, repository, commit):
            return [ChangeFile(path="app/main.py")], False

        def change_impact(self, project, repository, paths):
            assert paths == ["app/main.py"]
            return ChangeImpact(coverage=[ChangeImpactEntity(key="suite", name="Unit tests", entity_type="TestSuite")])

        def change_test_runs(self, project, repository, commits):
            assert commits == [_HEAD]
            return {_HEAD: TestRun(project_key=project, repository_key=repository, commit=_HEAD,
                                   run_id="42:1", finished_at=_DATE, status="passed",
                                   passed=0, failed=0, skipped=0, failures=[], counts_reported=False,
                                   revision_basis=self.basis)}

    graph = Graph()
    service = project_changes.ProjectChangesService(Settings(
        _env_file=None, auth_required=False, github_change_repositories="primary=example/primary",
    ), graph)
    graph.basis = "pr_head"
    review = await service.review("project", "primary", _HEAD)
    assert review.file_source == "capture"
    assert review.impact.coverage[0].key == "suite"
    assert review.exact_ci is None
    graph.basis = "workflow_head"
    review = await service.review("project", "primary", _HEAD)
    assert review.exact_ci.run_id == "42:1" and not review.exact_ci.counts_reported


@pytest.mark.anyio
async def test_evidence_brief_refuses_wrong_revision_and_flags_missing_named_test(monkeypatch):
    from datetime import date
    from types import SimpleNamespace

    from app.domain.context_usage import ContextItem, ContextPackage
    from app.domain.project_changes import ChangeImpact
    from app.domain.project_guidance import GuidanceRevisionEvidence

    project = Project(key="project", name="Example")
    repo = Repository(key="repo", name="Repo", role="source")
    run = TestRun(project_key="project", repository_key="repo", commit=_MERGE,
                  run_id="42:1", finished_at=_DATE, status="passed",
                  passed=12, failed=0, skipped=0, failures=[])

    class Graph:
        def read_entity(self, key):
            return {"project": project, "repo": repo}.get(key)

        def project_source_repositories(self, key):
            return [repo]

        def captured_change_files(self, *args):
            return [], False

        def change_impact(self, *args):
            return ChangeImpact()

        def change_test_runs(self, project, repository, commits):
            return {commits[0]: run}

    class Context:
        async def build(self, query):
            assert (query.project_key, query.question, query.as_of) == (
                "project", "How is the rule implemented?", date(2026, 12, 14),
            )
            return ContextPackage(
                summary="fixture", as_of=query.as_of,
                relevant_adrs=[ContextItem(key="adr", title="Keep changes scoped", destination="records")],
            ), None, 0

    def implementation(project, record, repository, commit):
        assert (project, record, repository, commit) == ("project", "adr", repo, _HEAD)
        return [GuidanceRevisionEvidence(entity_key="code", name="Implementation", source="fixture",
                                         path="app/main.py", url=f"https://example.com/{commit}/app/main.py")]

    monkeypatch.setattr(project_changes, "ArchitectureService", lambda *args: SimpleNamespace(
        revision_implementation_for_record=implementation,
    ))
    service = project_changes.ProjectChangesService(Settings(_env_file=None, auth_required=False), Graph(), Context())
    options = dict(question="How is the rule implemented?", as_of=date(2026, 12, 14), test_name="test_rule")
    review = await service.review("project", "repo", _HEAD, **options)
    assert review.exact_ci is None
    assert review.evidence_brief.named_test.status == "no_exact_run"
    assert review.evidence_brief.decisions[0].implementation[0].url == f"https://example.com/{_HEAD}/app/main.py"

    run.commit = _HEAD
    review = await service.review("project", "repo", _HEAD, **options)
    assert review.exact_ci.status == "passed"
    assert review.evidence_brief.named_test.status == "not_reported"
    brief = await service.evidence("project", "repo", _HEAD, **options)
    assert brief == {"commit": _HEAD, "exact_ci": review.exact_ci, "evidence_brief": review.evidence_brief, "changed_lines": []}
    run.status = "failed"
    run.failed = 1
    run.failures = [TestFailure(name="test_rule", source_path="tests/test_rule.py", kind="failure")]
    review = await service.review("project", "repo", _HEAD, **options)
    assert review.exact_ci.status == "failed"
    assert review.evidence_brief.named_test.status == "reported_failure"
    assert review.evidence_brief.named_test.failure_paths == ["tests/test_rule.py"]


def test_reviewed_implementation_citation_requires_exact_repository_and_sha():
    from types import SimpleNamespace

    records = SimpleNamespace(read_document=lambda _: SimpleNamespace(kind="adr", validation_history=[
        SimpleNamespace(reviewer="reviewer", checked_at=_DATE, evidence=[
            f"Implementation evidence: https://github.com/example/repo/blob/{_HEAD}/app/main.py#L7-L10",
            f"Implementation evidence: https://github.com/example/repo/blob/{_MERGE}/app/old.py#L1",
            f"Implementation evidence: https://github.com/example/other/blob/{_HEAD}/app/other.py#L1",
            f"https://github.com/example/repo/blob/{_HEAD}/app/context.py#L1",
        ])
    ]))
    service = project_changes.ProjectChangesService(Settings(_env_file=None, auth_required=False), None, memory=records)
    [proof] = service._reviewed_implementation(records.read_document("adr"), "adr", "example/repo", _HEAD)
    assert proof.review.reviewer == "reviewer" and proof.review.checked_at.isoformat() == "2026-11-22T12:00:00+00:00"
    assert (proof.path, proof.url) == ("app/main.py", f"https://github.com/example/repo/blob/{_HEAD}/app/main.py#L7-L10")


def test_named_results_preserve_outcome_and_refuse_ambiguous_match():
    run = TestRun(project_key="project", repository_key="repo", commit=_HEAD, run_id="42:1",
                  finished_at=_DATE, status="passed", passed=1, failed=0, skipped=1, failures=[],
                  named_tests=[NamedTestResult(name="test_a.test_policy", status="passed"),
                               NamedTestResult(name="test_b.test_policy", status="skipped")])
    lookup = project_changes.ProjectChangesService._named_test
    assert lookup(run, "test_a.test_policy").status == "passed"
    assert lookup(run, "test_b.test_policy").status == "skipped"
    assert lookup(run, "test_policy").status == "ambiguous"
    assert lookup(run, "test_absent").status == "not_reported"


async def test_historical_change_evidence_uses_the_published_diff_when_ranges_are_missing(monkeypatch):
    from app.domain.project_changes import ChangeFile, ChangeRepository

    class Graph:
        def read_entity(self, key):
            return Repository(key=key, name="Primary", role="source")

    calls = []

    async def read(client, url, headers=None):
        calls.append(url)
        return ("diff --git a/app/main.py b/app/main.py\n--- a/app/main.py\n+++ b/app/main.py\n"
                "@@ -2 +2 @@\n-old()\n+new()\n")

    async def excerpts(*args):
        return []

    monkeypatch.setattr(project_changes, "read_source", read)
    monkeypatch.setattr(project_changes, "verified_excerpts", excerpts)
    svc = project_changes.ProjectChangesService(Settings(_env_file=None, auth_required=False), Graph())
    repo = ChangeRepository(key="primary", name="Primary", github="example/primary")
    for files in ([], [ChangeFile(path="app/main.py")]):
        links, _ = await svc._locations(repo, _HEAD, "new behavior", files, False)
        assert links == [f"https://github.com/example/primary/blob/{_HEAD}/app/main.py#L2-L2"]
    assert calls == [f"https://github.com/example/primary/commit/{_HEAD}.diff"] * 2


async def test_deployment_receipts_match_the_exact_revision_repository_and_component():
    from app.domain.architecture import Deployment, Repository
    from app.domain.delivery_evidence import ComponentDeliveryEvidence, DeploymentEvidence, ProjectDeliveryEvidence

    component = "runtime-api"
    def deployment(key, sha, repo, component_key):
        return DeploymentEvidence(ci_status="missing", deployment=Deployment(
            key=key, name=key, project_key="project", verified_at=_DATE, environment="Local",
            revision={"repository_key": repo, "commit": sha},
            component_receipts=[{"component_key": component_key, "container_id": "a"*64,
                                 "image_id": "sha256:" + "b"*64, "health_url": "http://localhost/health"}],
        ))

    good = deployment("correct-receipt", _HEAD, "repo", component)

    class Graph:
        def read_entity(self, key):
            return Project(key=key, name="Example")

        def project_source_repositories(self, project):
            return [Repository(key="repo", name="Repo", role="source")]

        def project_delivery_evidence(self, project, commit, repository):
            assert (project, commit, repository) == ("project", _HEAD, "repo")
            return ProjectDeliveryEvidence(components=[ComponentDeliveryEvidence(
                key=component, name="Project API", evidence=good, receipts=[
                    good, deployment("wrong-repo", _HEAD, "other", component),
                    deployment("wrong-commit", _MERGE, "repo", component),
                    deployment("wrong-component", _HEAD, "repo", "other-component"),
                ],
            )], unassigned=[], unassigned_count=0)

    svc = project_changes.ProjectChangesService(Settings(_env_file=None, auth_required=False), Graph())
    for query in [component, "project api"]:
        result = await svc.deployment_receipts("project", "repo", _HEAD, query)
        assert [row["receipt_key"] for row in result["receipts"]] == ["correct-receipt"]
    assert not (await svc.deployment_receipts("project", "repo", _HEAD, "unknown"))["receipts"]
    with pytest.raises(LookupError):
        await svc.deployment_receipts("project", "other", _HEAD, component)


async def test_ci_only_reuses_exact_scope_and_skips_source_and_context_queries():
    class Graph:
        def read_entity(self, key):
            return Project(key=key, name="Example")

        def project_source_repositories(self, project):
            return [Repository(key="repo", name="Repo", role="source")]

        def change_test_runs(self, project, repository, commits):
            assert (project, repository, commits) == ("project", "repo", [_HEAD])
            return {_HEAD: run}

    run = TestRun(project_key="project", repository_key="repo", commit=_HEAD,
                  run_id="42:1", finished_at=_DATE, status="passed",
                  passed=2, failed=0, skipped=0, failures=[])
    settings = Settings(_env_file=None, auth_required=False, github_change_repositories="repo=example/repo")
    service = project_changes.ProjectChangesService(settings, Graph())
    result = await service.exact_commit_ci("project", "repo", _HEAD)
    assert (result.status, result.url) == ("passed", "https://github.com/example/repo/actions/runs/42/attempts/1")
    for field, value in [("revision_basis", "pr_head"), ("commit", _MERGE),
                         ("project_key", "elsewhere"), ("repository_key", "other")]:
        original = getattr(run, field)
        setattr(run, field, value)
        assert await service.exact_commit_ci("project", "repo", _HEAD) is None
        setattr(run, field, original)


async def test_commit_adr_only_returns_review_and_decision_without_ci_or_source(monkeypatch):
    from datetime import date
    from types import SimpleNamespace

    from app.domain.context_usage import ContextItem, ContextPackage
    from app.domain.models import MemoryDocument

    class Graph:
        def read_entity(self, key):
            if key == "project":
                return Project(key=key, name="Example")
            return Repository(key=key, name="Repo", role="source")

        def project_source_repositories(self, project):
            return [self.read_entity("repo")]

    class Context:
        async def build(self, query):
            return ContextPackage(summary="", as_of=date(2026, 12, 15), relevant_adrs=[
                ContextItem(key="policy", title="Retention windows", destination="records"),
            ]), None, 0

    url = f"https://github.com/example/repo/blob/{_HEAD}/app/main.py#L1-L3"
    adr = MemoryDocument(key="policy", kind="adr", title="Retention windows",
                         content="Status: Accepted\n\n## Decision\n\nKeep records for 90 days.",
                         validation_history=[{"reviewer": "reviewer", "checked_at": _DATE,
                                              "evidence": [f"Implementation evidence: {url}"]}])
    monkeypatch.setattr(project_changes, "ArchitectureService", lambda *args: SimpleNamespace(
        revision_implementation_for_record=lambda *args: [],
    ))
    settings = Settings(_env_file=None, auth_required=False, github_change_repositories="repo=example/repo")
    svc = project_changes.ProjectChangesService(settings, Graph(), Context(),
                                                 SimpleNamespace(read_document=lambda key: adr))
    brief = await svc.exact_commit_adrs("project", "repo", _HEAD, "retention windows", None)
    [decision] = brief.decisions
    assert decision.decision == "Keep records for 90 days." and decision.status == "accepted"
    assert decision.implementation[0].url == url and decision.implementation[0].review.reviewer == "reviewer"
    assert brief.source_excerpts == []


async def test_engineering_reports_default_branch_only_with_exact_repository_ci(monkeypatch):
    class Graph:
        def read_entity(self, key):
            return Project(key=key, name="Example") if key == "project" else None

        def project_source_repositories(self, project):
            assert project == "project"
            return [
                Repository(key="primary", name="Primary", role="source"),
                Repository(key="secondary", name="Secondary", role="source", source_revision={
                    "repository_key": "secondary", "commit": _MERGE, "github_repository": "example/secondary",
                }),
                Repository(key="offline", name="Offline", role="source"),
            ]

        def project_delivery_evidence(self, project):
            assert project == "project"
            return ProjectDeliveryEvidence(components=[], unassigned=[], unassigned_count=0)

        def change_test_runs(self, project, repository, commits):
            assert (project, repository, commits) == ("project", "primary", [_HEAD])
            return {_HEAD: TestRun(
                project_key=project, repository_key=repository, commit=_HEAD,
                run_id="72:1", finished_at=_DATE, status="failed",
                passed=3, failed=1, skipped=0, failures=[],
            )}

    requests = []

    def respond(request):
        assert request.method == "GET" and request.url.params["per_page"] == "1"
        requests.append(request.url.path)
        if request.url.path.endswith("/primary/commits"):
            return httpx.Response(200, json=[{"sha": _HEAD}])
        return httpx.Response(503)

    client = httpx.AsyncClient
    monkeypatch.setattr(project_changes.httpx, "AsyncClient", lambda **kwargs: client(
        transport=httpx.MockTransport(respond), **kwargs,
    ))
    targets = [
        {"name": "Expected", "repository_key": "primary", "components": [{"key": "api", "name": "API"}]},
        {"name": "Other", "repository_key": "foreign", "components": [{"key": "foreign", "name": "Foreign"}]},
    ]
    settings = Settings(_env_file=None, auth_required=False, github_change_repositories="primary=example/primary",
                        engineering_environments={"project": targets})
    service = project_changes.ProjectChangesService(settings, Graph())
    result = await service.engineering("project")
    assert sorted(requests) == ["/repos/example/primary/commits", "/repos/example/secondary/commits"]
    primary, secondary, offline = result.repositories
    assert (primary.head_commit, primary.ci.status, primary.ci.failed) == (_HEAD, "failed", 1)
    assert secondary.github == "example/secondary" and secondary.head_commit is None and secondary.ci is None
    assert offline.github is None and offline.head_commit is None
    assert [env.name for env in result.environments] == ["Expected"]
    assert result.delivery.components == [] and await service.engineering("unknown") is None
