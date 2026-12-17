"""Read GitHub history and join it to the project's imported CI and cleanup evidence."""

import asyncio
import re
from datetime import UTC, date, datetime
from pathlib import PurePosixPath
from urllib.parse import quote, unquote

import anyio
import httpx
from pydantic import ValidationError

from app.services.source_excerpts import read_published_sources, read_source, targeted_excerpts, targeted_path, verified_excerpts
from app.services.changed_lines import capture_index, ranked_ranges
from app.services.commit_source_search import diagnose_github_source, search_published_commit
from app.config.settings import Settings
from app.domain.architecture import Project, Repository
from app.domain.context_usage import ContextQuery
from app.domain.models import markdown_adr_status
from app.domain.project_guidance import GuidanceRevisionEvidence, ImplementationReview
from app.domain.project_changes import (
    ChangeCI,
    ChangeEvidenceBrief,
    DecisionEvidence,
    SourceDocumentRange,
    NamedTestEvidence,
    ChangeFile,
    ChangeReview,
    ChangeSecurityDecision,
    ChangeSecurityEvidence,
    ChangeSecurityRule,
    ExactChangeCI,
    ChangeRepository,
    ChangeView,
    ProjectChange,
    ProjectChanges,
)
from app.domain.engineering import EngineeringRepository, ProjectEngineering
from app.domain.security_evidence import POLICY_PATH, SecurityPolicy, matched_paths
from app.repositories.architecture_protocol import ArchitectureRepository
from app.services.context_package import decision_parts
from app.services.github_history import read_files
from app.services.architecture_service import ArchitectureService

_LIMIT = 25
_SLUG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*/[A-Za-z0-9_][A-Za-z0-9_.-]*")


class ProjectChangesService:
    def __init__(self, settings: Settings, graph: ArchitectureRepository, context_packages=None, memory=None):
        self.settings = settings
        self.graph = graph
        self.context_packages = context_packages
        self.memory = memory
        self.github_repositories = dict(
            (key.strip(), slug.strip())
            for entry in settings.github_change_repositories.split(",")
            for key, sep, slug in [entry.partition("=")]
            if sep
        )

    def _repositories(self, project: str) -> list[ChangeRepository] | None:
        if not isinstance(self.graph.read_entity(project), Project):
            return None
        repositories = []
        for node in self.graph.project_source_repositories(project):
            slug = self.github_repositories.get(node.key)
            if (
                project == self.settings.ci_project_key
                and node.key == self.settings.ci_repository_key
            ):
                slug = self.settings.ci_github_repository or slug
            if not slug and node.source_revision:
                slug = node.source_revision.github_repository
            repositories.append(ChangeRepository(
                key=node.key,
                name=node.name,
                github=slug if isinstance(slug, str) and _SLUG.fullmatch(slug) else None,
            ))
        return repositories

    async def engineering(self, project: str) -> ProjectEngineering | None:
        repositories = await anyio.to_thread.run_sync(self._repositories, project)
        if repositories is None:
            return None
        delivery = await anyio.to_thread.run_sync(self.graph.project_delivery_evidence, project)
        if delivery is None:
            return None
        token = self.settings.ci_github_read_token
        headers = {"Accept": "application/vnd.github+json"}
        if token and token.get_secret_value():
            headers["Authorization"] = f"Bearer {token.get_secret_value()}"

        limiter = asyncio.Semaphore(4)
        async with httpx.AsyncClient(base_url="https://api.github.com/repos/", headers=headers, timeout=5) as github:
            async def read(repo):
                async with limiter:
                    commit = await self._default_branch_head(github, repo.github) if repo.github else None
                    ci = None
                    if commit:
                        runs = await anyio.to_thread.run_sync(self.graph.change_test_runs, project, repo.key, [commit])
                        _, ci = self._recorded_ci(project, repo, commit, runs)
                    return EngineeringRepository(**repo.model_dump(), head_commit=commit, ci=ci)

            current = await asyncio.gather(*(read(repo) for repo in repositories))
        repository_keys = {repo.key for repo in repositories}
        environments = [env for env in self.settings.engineering_environments.get(project, [])
                        if env.repository_key in repository_keys]
        return ProjectEngineering(repositories=current, environments=environments, delivery=delivery)

    @staticmethod
    async def _default_branch_head(github, slug):
        try:
            response = await github.get(f"{slug}/commits", params={"per_page": 1})
            response.raise_for_status()
            commit = response.json()[0]["sha"]
            return commit if isinstance(commit, str) and re.fullmatch(r"[a-f0-9]{40}", commit) else None
        except (httpx.HTTPError, ValueError, IndexError, KeyError, TypeError):
            return None

    async def history(
        self, project: str, view: ChangeView, repository: str | None,
    ) -> ProjectChanges | None:
        repos = await anyio.to_thread.run_sync(self._repositories, project)
        if repos is None:
            return None
        selected = [repo for repo in repos if repository is None or repo.key == repository]
        if repository and not selected:
            raise LookupError("Repository is not linked to this project.")
        headers = {"Accept": "application/vnd.github+json"}
        token = self.settings.ci_github_read_token
        if token and token.get_secret_value():
            headers["Authorization"] = f"Bearer {token.get_secret_value()}"
        unavailable = []
        limiter = asyncio.Semaphore(4)
        async with httpx.AsyncClient(
            base_url="https://api.github.com/repos/", headers=headers, timeout=10,
        ) as github:
            async def read(repo: ChangeRepository) -> list[ProjectChange]:
                if not repo.github:
                    return []
                async with limiter:
                    try:
                        return await self._history(github, project, view, repo)
                    except (httpx.HTTPError, KeyError, TypeError, ValueError):
                        unavailable.append(repo.key)
                        return []

            groups = await asyncio.gather(*(read(repo) for repo in selected))
        changes = sorted(
            (row for group in groups for row in group),
            key=lambda row: (row.date, row.url), reverse=True,
        )
        return ProjectChanges(
            repositories=repos, changes=changes,
            unavailable_repositories=sorted(unavailable), limit_per_repository=_LIMIT,
        )

    async def review(
        self, project: str, repository: str, commit: str, *,
        question: str | None = None, as_of: date | None = None, test_name: str | None = None,
    ) -> ChangeReview | None:
        repo = await self._review_repository(project, repository)
        if repo is None:
            return None
        files, partial = await anyio.to_thread.run_sync(
            self.graph.captured_change_files, project, repo.key, commit,
        )
        captured_files, capture_partial = files, partial
        source = "capture" if files else "unavailable"
        if repo.github and (not files or partial):
            headers = {"Accept": "application/vnd.github+json"}
            token = self.settings.ci_github_read_token
            if token and token.get_secret_value():
                headers["Authorization"] = f"Bearer {token.get_secret_value()}"
            async with httpx.AsyncClient(
                base_url=f"https://api.github.com/repos/{repo.github}/", headers=headers, timeout=10,
            ) as github:
                try:
                    response = await read_files(github, "commit", commit)
                except (httpx.HTTPError, KeyError, TypeError, ValueError):
                    pass
                else:
                    files = [ChangeFile.model_validate(item.model_dump()) for item in response.files]
                    source, partial = "github", response.truncated
        paths = sorted({path for item in files for path in (item.path, item.previous_path) if path})
        impact, runs, policy = await asyncio.gather(
            anyio.to_thread.run_sync(self.graph.change_impact, project, repo.key, paths),
            anyio.to_thread.run_sync(self.graph.change_test_runs, project, repo.key, [commit]),
            self._security_policy(repo, commit),
        )
        ci, brief = await self._evidence(project, repo, commit, question, as_of, test_name, runs)
        if brief is not None:
            brief.changed_lines, brief.source_excerpts = await self._locations(repo, commit, question, captured_files, capture_partial)
        run, _ = self._recorded_ci(project, repo, commit, runs)
        security = self._security_evidence(policy, paths, run, source != "unavailable" and not partial,
                                           as_of or datetime.now(UTC).date())
        return ChangeReview(commit=commit, repository=repo, file_source=source, files=files,
                            files_truncated=partial, impact=impact, exact_ci=ci, evidence_brief=brief,
                            security=security)

    async def _security_policy(self, repo, commit):
        slug = await self._github_slug(repo)
        if not slug:
            return None, None
        files = await read_published_sources(slug, commit, [POLICY_PATH], self.settings.ci_github_read_token)
        return files[POLICY_PATH], f"https://github.com/{slug}/blob/{commit}/{POLICY_PATH}"

    async def security_guidance(self, project, repository, commit, paths, as_of=None):
        repo = await self._review_repository(project, repository)
        if repo is None:
            raise LookupError("Project not found")
        policy, runs = await asyncio.gather(
            self._security_policy(repo, commit),
            anyio.to_thread.run_sync(self.graph.change_test_runs, project, repo.key, [commit]),
        )
        run, _ = self._recorded_ci(project, repo, commit, runs)
        # An agent supplies candidate paths, which may be only a subset of its eventual change.
        return self._security_evidence(policy, sorted(set(paths)), run, False, as_of or datetime.now(UTC).date())

    def _security_evidence(self, source, paths, run, files_complete, as_of):
        raw, url = source
        status = dict(files_complete=files_complete, policy_changed=POLICY_PATH in paths)
        if raw is None:
            return ChangeSecurityEvidence(status="unavailable", **status)
        try:
            policy = SecurityPolicy.model_validate_json(raw)
        except ValidationError:
            return ChangeSecurityEvidence(status="invalid", source_url=url, **status)
        rules = []
        decisions = []
        for rule in policy.rules:
            if matched := matched_paths(rule.paths, paths):
                tests = [self._named_test(run, test) for test in rule.tests]
                rules.append(ChangeSecurityRule(**rule.model_dump(), matched_paths=matched, test_evidence=tests))
        for decision in policy.decisions:
            if matched := matched_paths(decision.paths, paths):
                state = "upcoming" if as_of < decision.effective_on else "active"
                if decision.expires_on and as_of >= decision.expires_on:
                    state = "expired"
                decisions.append(ChangeSecurityDecision(**decision.model_dump(), matched_paths=matched, status=state))
        return ChangeSecurityEvidence(status="available", source_url=url, **status,
                                      rules=rules, decisions=decisions)

    async def _review_repository(self, project, repository):
        repos = await anyio.to_thread.run_sync(self._repositories, project)
        if repos is None:
            return None
        repo = next((item for item in repos if item.key == repository), None)
        if repo is None:
            raise LookupError("Repository is not linked to this project.")
        return repo

    async def deployment_receipts(self, project, repository, commit, component):
        repo = await self._review_repository(project, repository)
        if repo is None:
            raise LookupError("Project not found")
        delivery = await anyio.to_thread.run_sync(self.graph.project_delivery_evidence, project, commit, repo.key)
        if delivery is None:
            raise LookupError("Project not found")
        matches = [row for row in delivery.components
                   if row.key == component or row.name.casefold() == component.casefold()]
        if len(matches) > 1:
            raise LookupError("Component name is ambiguous. Supply its runtime component key.")
        receipts = []
        if matches:
            match = matches[0]
            candidates = {item.deployment.key: item for item in [*match.receipts, match.evidence] if item}
            for item in candidates.values():
                deployment = item.deployment
                if (deployment.project_key != project or deployment.revision.repository_key != repo.key
                        or deployment.revision.commit != commit
                        or not any(proof.component_key == match.key for proof in deployment.component_receipts)):
                    continue
                receipts.append({
                    "receipt_key": deployment.key, "environment": deployment.environment,
                    "verified_at": deployment.verified_at.isoformat(), "ci_status": item.ci_status,
                    "evidence_url": deployment.evidence_url,
                })
        return {"project_key": project, "repository_key": repo.key, "commit": commit,
                "component": matches[0].name if matches else component, "receipts": receipts}

    async def evidence(self, project, repository, commit, question, as_of=None, test_name=None):
        repo = await self._review_repository(project, repository)
        if repo is None:
            return None
        runs = await anyio.to_thread.run_sync(self.graph.change_test_runs, project, repo.key, [commit])
        ci, brief = await self._evidence(project, repo, commit, question, as_of, test_name, runs)
        files, partial = await anyio.to_thread.run_sync(self.graph.captured_change_files, project, repo.key, commit)
        locations, excerpts = await self._locations(repo, commit, question, files, partial)
        if brief is not None:
            brief.source_excerpts = excerpts
        return {"commit": commit, "exact_ci": ci, "evidence_brief": brief, "changed_lines": locations}

    async def exact_commit_ci(self, project, repository, commit):
        repo = await self._review_repository(project, repository)
        if repo is None:
            raise LookupError("Project not found")
        runs = await anyio.to_thread.run_sync(self.graph.change_test_runs, project, repo.key, [commit])
        _, ci = self._recorded_ci(project, repo, commit, runs)
        return ci

    async def _published_source_repository(self, project, repository):
        repo = await self._review_repository(project, repository)
        if repo is None:
            raise LookupError("Project not found")
        slug = await self._github_slug(repo)
        if not slug:
            raise LookupError(
                "github_source_unbound: Ask the deployment administrator to bind the linked repository "
                "in MGMCP_GITHUB_CHANGE_REPOSITORIES using graph-repository-key=owner/repo."
            )
        return slug

    async def search_commit_source(self, project, repository, commit, question, limit, path=None):
        slug = await self._published_source_repository(project, repository)
        token = self.settings.ci_github_read_token
        excerpts = await search_published_commit(slug, commit, question, limit, token, path)
        if excerpts is None and (path is None or targeted_path(path)):
            await diagnose_github_source(slug, commit, token)
        return excerpts

    async def read_source_excerpts(self, project, repository, commit, targets):
        slug = await self._published_source_repository(project, repository)
        token = self.settings.ci_github_read_token
        excerpts = await targeted_excerpts(slug, commit, targets, token)
        if all(item["status"] == "source_unavailable" for item in excerpts) and any(
            targeted_path(item.path) for item in targets
        ):
            await diagnose_github_source(slug, commit, token)
        return excerpts

    async def _github_slug(self, repo):
        if repo.github:
            return repo.github
        root = await anyio.to_thread.run_sync(self.graph.read_entity, repo.key)
        slug = root.source_revision.github_repository if isinstance(root, Repository) and root.source_revision else None
        return slug if slug and _SLUG.fullmatch(slug) else None

    async def _locations(self, repo, commit, question, files, partial):
        slug = await self._github_slug(repo)
        locations = []
        ranked = ranked_ranges(files, question)
        if slug and _SLUG.fullmatch(slug) and (partial or not ranked):
            published = await self._published_ranges(slug, commit)
            if published:
                indexed = {file.path: file for file in files if file.line_index or file.line_ranges}
                indexed.update((file.path, file) for file in published)
                ranked = ranked_ranges(indexed.values(), question)
        for file, start, end in ranked:
            reference = f"{quote(file.path)}#L{start}-L{end}"
            if slug and _SLUG.fullmatch(slug) and file.published_commit_url == f"https://github.com/{slug}/commit/{commit}":
                reference = f"https://github.com/{slug}/blob/{commit}/{reference}"
            locations.append(reference)
        excerpts = await verified_excerpts(slug, commit, ranked, question, self.settings.ci_github_read_token) if slug and _SLUG.fullmatch(slug) else []
        return locations, excerpts

    async def _published_ranges(self, slug, commit):
        if not re.fullmatch(r"[0-9a-f]{40}", commit):
            return []
        url = f"https://github.com/{slug}/commit/{commit}"
        async with httpx.AsyncClient(timeout=5) as github:
            diff = await read_source(github, url + ".diff")
            token = self.settings.ci_github_read_token
            if diff is None and token:
                diff = await read_source(
                    github, f"https://api.github.com/repos/{slug}/commits/{commit}",
                    {"Accept": "application/vnd.github.diff", "Authorization": f"Bearer {token.get_secret_value()}"},
                )
        if not diff:
            return []
        paths = re.findall(r"^\+\+\+ b/([^\n]+)$", diff, re.M)
        return [ChangeFile(path=path, line_index=index, published_commit_url=url)
                for path, index in capture_index(diff, paths).items()]

    @staticmethod
    def _recorded_ci(project, repo, commit, runs):
        run = runs.get(commit)
        ci = None
        if run and (run.project_key != project or run.repository_key != repo.key
                    or run.commit != commit or run.revision_basis == "pr_head"):
            run = None
        if run:
            run_id, attempt = run.run_id.split(":")
            url = run.evidence_url or (f"https://github.com/{repo.github}/actions/runs/{run_id}/attempts/{attempt}"
                                       if repo.github else None)
            ci = ExactChangeCI(
                run_id=run.run_id, status=run.status, url=url, finished_at=run.finished_at,
                counts_reported=run.counts_reported, passed=run.passed, failed=run.failed, skipped=run.skipped,
            )
        return run, ci

    async def exact_commit_adrs(self, project, repository, commit, question, as_of):
        repo = await self._review_repository(project, repository)
        if repo is None:
            raise LookupError("Project not found")
        return await self._decision_brief(project, repo, commit, question, as_of, None, None, include_decision=True)

    async def _decision_brief(self, project, repo, commit, question, as_of, run, test_name, *, include_decision=False):
        if not question or self.context_packages is None:
            return None
        package, _, _ = await self.context_packages.build(
            ContextQuery(project_key=project, question=question, as_of=as_of, max_context_tokens=900)
        )
        return await anyio.to_thread.run_sync(
            self._brief, project, repo, commit, question, package, run, test_name, include_decision,
        )

    async def _evidence(self, project, repo, commit, question, as_of, test_name, runs):
        run, ci = self._recorded_ci(project, repo, commit, runs)
        brief = await self._decision_brief(project, repo, commit, question, as_of, run, test_name)
        return ci, brief

    def _brief(self, project, repository, commit, question, package, run, test_name, include_decision=False):
        source = self.graph.read_entity(repository.key)
        architecture = ArchitectureService(self.graph, self.memory)
        github = repository.github or (
            source.source_revision.github_repository if isinstance(source, Repository) and source.source_revision else None
        )
        conflicts = sorted({key for conflict in package.conflicts
                            for key in (conflict.original_key, conflict.competing_key)})
        decisions = []
        for item in package.relevant_adrs[:4]:
            record = self.memory.read_document(item.key) if self.memory is not None else None
            status = (record.status or markdown_adr_status(record.content)) if record and record.kind == "adr" else None
            implementation = {}
            if isinstance(source, Repository) and item.key not in conflicts:
                for row in architecture.revision_implementation_for_record(project, item.key, source, commit):
                    implementation[row.url or row.entity_key] = row
                for row in self._reviewed_implementation(record, item.key, github, commit):
                    implementation[row.url] = row
            parts = decision_parts(record, package.as_of) if include_decision and record else None
            decision = parts.decision if parts else None
            if decision and len(decision) > 480:
                decision = decision[:479].rsplit(" ", 1)[0] + "…"
            decisions.append(DecisionEvidence(record_key=item.key, title=item.title, status=status, decision=decision,
                                              document_source=self._adr_document_source(record) if include_decision else None,
                                              implementation=sorted(implementation.values(), key=lambda row: row.review is None)[:8]))
        named = self._named_test(run, test_name) if test_name else None
        return ChangeEvidenceBrief(question=question, as_of=package.as_of, decisions=decisions,
                                   conflicting_records=conflicts, named_test=named)

    @staticmethod
    def _adr_document_source(record):
        if not record or record.kind != "adr" or not record.source or len(record.source) > 500:
            return None
        source = record.source
        if not source.lower().endswith((".md", ".rst")) or not targeted_path(source) or ":" in source:
            return None
        lines = record.content.splitlines()
        if not lines or not lines[0].startswith("# "):
            return None
        return SourceDocumentRange(path=source, heading=lines[0], end=min(len(lines), 18))

    def _reviewed_implementation(self, record, record_key, github, commit):
        if not github or record is None or record.kind != "adr":
            return []
        prefix = f"Implementation evidence: https://github.com/{github}/blob/{commit}/"
        evidence = []
        for validation in sorted(record.validation_history, key=lambda entry: entry.checked_at):
            for citation in validation.evidence:
                if not citation.startswith(prefix):
                    continue
                match = re.fullmatch(r"([^?#\s]+)#L[1-9]\d*(?:-L[1-9]\d*)?", citation[len(prefix):])
                if not match:
                    continue
                path = PurePosixPath(unquote(match[1]))
                if path.is_absolute() or ".." in path.parts or not path.name:
                    continue
                evidence.append(GuidanceRevisionEvidence(
                    entity_key=record_key, name=path.name, path=path.as_posix(),
                    source=f"Reviewed by {validation.reviewer}", url=citation.removeprefix("Implementation evidence: "),
                    review=ImplementationReview(reviewer=validation.reviewer, checked_at=validation.checked_at),
                ))
        return evidence

    @staticmethod
    def _named_test(run, name):
        if run is None:
            return NamedTestEvidence(name=name, status="no_exact_run")
        matches = [item for item in run.named_tests if item.name == name]
        if not matches:
            matches = [item for item in run.named_tests if item.name.endswith(f".{name}")]
        if len(matches) > 1:
            return NamedTestEvidence(name=name, status="ambiguous")
        if matches:
            item = matches[0]
            return NamedTestEvidence(name=item.name, status=item.status, source_path=item.source_path,
                                     url=item.evidence_url or run.evidence_url)
        failures = [item for item in run.failures if item.name == name or item.name.endswith(f".{name}")]
        return NamedTestEvidence(
            name=name, status="reported_failure" if failures else "not_reported",
            failure_paths=sorted({item.source_path for item in failures if item.source_path}),
        )

    async def _history(
        self, github: httpx.AsyncClient, project: str, view: ChangeView, repo: ChangeRepository,
    ) -> list[ProjectChange]:
        params = {"per_page": str(_LIMIT)}
        if view == "pulls":
            params.update(state="all", sort="updated", direction="desc")
        response = await github.get(f"{repo.github}/{view}", params=params)
        if view == "commits" and response.status_code == 409:
            return []
        response.raise_for_status()
        base = f"https://github.com/{repo.github}"
        rows = [
            self._pull(repo.key, base, item) if view == "pulls"
            else self._commit(repo.key, base, item)
            for item in response.json()
        ]
        commits = list({row.commit for row in rows if row.commit})
        runs = await anyio.to_thread.run_sync(
            self.graph.change_test_runs, project, repo.key, commits,
        ) if commits else {}
        fixes = {}
        if view == "pulls" and (
            project == self.settings.ci_project_key
            and repo.key == self.settings.ci_repository_key
        ):
            fixes = await anyio.to_thread.run_sync(
                self.graph.change_branch_cleanups, project, [row.url for row in rows],
            )
        for row in rows:
            run = runs.get(row.commit)
            if run:
                run_id, attempt = run.run_id.split(":")
                row.ci = ChangeCI(
                    run_id=run.run_id, status=run.status,
                    url=f"{base}/actions/runs/{run_id}/attempts/{attempt}",
                )
            if row.url in fixes:
                row.cleanup = fixes[row.url]
        return rows

    @staticmethod
    def _pull(key: str, base: str, item: dict) -> ProjectChange:
        merged = item["merged_at"]
        status = item["state"]
        if merged:
            status = "merged"
        elif status == "open" and item["draft"]:
            status = "draft"
        number = int(item["number"])
        return ProjectChange(
            repository_key=key, number=number, title=item["title"], url=f"{base}/pull/{number}",
            author=(item.get("user") or {}).get("login"), date=merged or item["created_at"],
            status=status, commit=item["merge_commit_sha"] if merged else item["head"]["sha"],
        )

    @staticmethod
    def _commit(key: str, base: str, item: dict) -> ProjectChange:
        sha = item["sha"]
        commit = item["commit"]
        author = commit.get("author") or {}
        return ProjectChange(
            repository_key=key, commit=sha, url=f"{base}/commit/{sha}", title=commit["message"],
            author=(item.get("author") or {}).get("login") or author.get("name"),
            date=(commit.get("committer") or {}).get("date") or author["date"],
        )
