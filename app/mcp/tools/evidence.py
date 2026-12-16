"""Small, project-scoped evidence responses for engineering agents."""

import re
from datetime import UTC, date, datetime
from typing import Annotated, Literal
from urllib.parse import unquote

import anyio
from fastmcp.exceptions import ToolError
from pydantic import BaseModel, Field, StringConstraints

from app.auth.project_access import current_project_access
from app.domain.architecture import Project
from app.domain.keys import MemoryKey
from app.domain.project_changes import CommitSHA, SourceExcerptTarget
from app.domain.security_evidence import PackageURL, RepositoryPath
from app.services.security_evidence import package_exposure
from app.mcp.tools.context_usage import request_or_none
from app.services.token_usage import document_baseline, retrieval_comparison


Question = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=500)]


class CommitEvidenceRequest(BaseModel):
    kind: Literal["ci", "deployment", "adr"]
    component: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)] | None = None
    adr_question: Question | None = None
    as_of: date | None = None


_REVIEW_SPAN = re.compile(
    r"https://github\.com/[^/]+/[^/]+/blob/([a-f0-9]{40})/([^?#]+)#L([1-9]\d{0,6})(?:-L([1-9]\d{0,6}))?"
)


def _review_targets(decisions, commit):
    targets = []
    seen = set()
    for decision in decisions:
        for review in decision.get("implementation_reviews", []):
            match = _REVIEW_SPAN.fullmatch(review.get("url") or "")
            if not match or match[1] != commit:
                continue
            path, start, end = unquote(match[2]), int(match[3]), int(match[4] or match[3])
            if (path, start, end) in seen or len(path) > 500 or not 0 <= end - start < 48:
                continue
            spans = range(start, end + 1, 24)
            if len(targets) + len(spans) > 2:
                continue
            seen.add((path, start, end))
            for line in spans:
                targets.append(SourceExcerptTarget(path=path, start=line, end=min(line + 23, end)))
            if len(targets) == 2:
                return targets
    return targets


async def assemble_commit_evidence(commit, request, path, search, record, read):
    if request is None:
        return await search()
    if request.kind == "deployment" and not request.component:
        raise ToolError("Supply a component name or key for deployment evidence.")
    evidence = await record(request)
    if request.kind == "adr":
        decisions = evidence.get("decisions", [])
        reviewed = next((decision for decision in decisions if _review_targets([decision], commit)), None)
        document = reviewed.get("document_source") if reviewed else None
        targets = _review_targets(decisions, commit) if not path else []
        if targets and document:
            targets.append(SourceExcerptTarget(path=document["path"], start=1, end=document["end"]))
        if targets:
            rows = (await read(targets))["excerpts"]
            implementation = rows[:-1] if document else rows
            if len(rows) == len(targets) and all(row.get("status") == "verified" for row in implementation):
                if document and rows[-1].get("status") == "verified":
                    excerpt = rows[-1]
                    if excerpt["text"].split("\n", 1)[0] == document["heading"]:
                        reviewed["document_excerpt"] = excerpt
                for decision in decisions:
                    decision.pop("document_source", None)
                return {"commit": commit, "status": "verified", "excerpts": implementation, "adr": evidence}
        for decision in decisions:
            decision.pop("document_source", None)
    return {**await search(), request.kind: evidence}


def _authorize(project):
    access = current_project_access.get()
    if access is not None:
        access.require(project)


def _body(document):
    if document.content:
        return document.content
    fields = ("decision", "rationale", "consequences")
    return "\n".join(value for field in fields if (value := getattr(document, field, None))) or document.title


def _passage(document, question):
    query = question.casefold()
    terms = set(re.findall(r"\w+", query))
    text = _body(document)

    def score(start):
        window = text[start:start + 320].casefold()
        return query in window, len(terms.intersection(re.findall(r"\w+", window)))

    offset = max(range(0, len(text), 240), key=score, default=0)
    return dict(key=document.key, title=document.title, passage=text[offset:offset + 320], offset=offset,
                source=document.source, source_id=document.source_id, effective_date=document.effective_date)


def _documents(changes, project_key):
    if not isinstance(changes.graph.read_entity(project_key), Project):
        raise ToolError("Project not found")
    scope = changes.graph.project_scope(project_key, include_details=False)
    linked = [item.memory_key or item.key for item in scope.entities
              if item.entity_type == "ADR" or item.memory_key]
    return changes.memory.project_documents(project_key, scope.repository_names, linked, "", None)


def _adr_reference(decision):
    row = {"record": decision.record_key, "title": decision.title,
           "implementation": [item.url or item.path or item.entity_key for item in decision.implementation]}
    if decision.status:
        row["status"] = decision.status
    if decision.decision:
        row["decision"] = decision.decision
    if source := getattr(decision, "document_source", None):
        row["document_source"] = source.model_dump()
    reviews = [{"url": item.url, **item.review.model_dump(mode="json")}
               for item in decision.implementation if item.review]
    if reviews:
        row["implementation_reviews"] = reviews
    return row


def register_evidence_tools(mcp, changes, usage):
    @mcp.tool(annotations={"readOnlyHint": True})
    async def get_change_security_guidance(
        project_key: MemoryKey, repository_key: MemoryKey, commit: CommitSHA,
        paths: Annotated[list[RepositoryPath], Field(min_length=1, max_length=100)],
        as_of: date | None = None,
    ):
        """Read commit-pinned security rules and decisions for planned files and check exact-commit named tests."""
        _authorize(project_key)
        try:
            result = await changes.security_guidance(project_key, repository_key, commit, paths, as_of)
        except LookupError as exc:
            raise ToolError(str(exc)) from exc
        return result.model_dump(mode="json")

    @mcp.tool(annotations={"readOnlyHint": True})
    async def find_deployed_package(
        project_keys: Annotated[list[MemoryKey], Field(min_length=1, max_length=20)], package: PackageURL,
    ):
        """Look up a Package URL across authorized projects' latest recorded deployments per environment."""
        projects = list(dict.fromkeys(project_keys))
        for project in projects:
            _authorize(project)

        def read():
            results = []
            for project in projects:
                delivery = changes.graph.project_delivery_evidence(project, include_inventory=True)
                if delivery is None:
                    raise ToolError("Project not found")
                results.append({"project_key": project, "components": [
                    item.model_dump(mode="json") for item in package_exposure(project, delivery, package)
                ], "unassigned_deployments": delivery.unassigned_count})
            return {"package": package, "projects": results}

        return await anyio.to_thread.run_sync(read)

    @mcp.tool
    async def search_project_passages(project_key: MemoryKey, question: Question,
                                      as_of: date | None = None,
                                      limit: Annotated[int, Field(ge=1, le=10)] = 3):
        """Search project documents for cited passages. Expand a hit by record key."""
        _authorize(project_key)

        def search():
            docs = _documents(changes, project_key)
            hits = changes.memory.search_question_documents(
                question, as_of or datetime.now(UTC).date(), limit, document_keys=[doc.key for doc in docs],
            )
            rows = [_passage(doc, question) for doc in hits]
            return rows, document_baseline(hits)

        rows, baseline = await anyio.to_thread.run_sync(search)
        await usage.record(request_or_none(), "Lexical", question, rows, project=project_key,
                           entities=len(rows), baseline=baseline, path="search_project_passages",
                           comparison=retrieval_comparison("document", baseline, rows))
        return rows

    @mcp.tool
    async def read_project_passage(project_key: MemoryKey, record_key: MemoryKey,
                                   offset: Annotated[int, Field(ge=0)] = 0):
        """Read up to 1600 characters of a scoped record, starting at a character offset."""
        _authorize(project_key)

        def read():
            if record_key not in {doc.key for doc in _documents(changes, project_key)}:
                raise ToolError("Record not found")
            doc = changes.memory.read_document(record_key)
            if doc is None:
                raise ToolError("Record not found")
            body = _body(doc)
            end = offset + 1600
            return dict(key=record_key, title=doc.title, passage=body[offset:end],
                        source=doc.source, source_id=doc.source_id, next_offset=end if end < len(body) else None)

        return await anyio.to_thread.run_sync(read)

    @mcp.tool(annotations={"readOnlyHint": True})
    async def get_deployment_receipts(
        project_key: MemoryKey, repository_key: MemoryKey, commit: CommitSHA,
        component: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)],
    ):
        """Find recorded deployments for the exact commit and runtime component name or key."""
        _authorize(project_key)
        try:
            return await changes.deployment_receipts(project_key, repository_key, commit, component)
        except LookupError as exc:
            raise ToolError(str(exc)) from exc

    @mcp.tool(annotations={"readOnlyHint": True})
    async def get_exact_commit_ci(project_key: MemoryKey, repository_key: MemoryKey, commit: CommitSHA):
        """Read only the project's recorded CI status and run link for an exact commit."""
        _authorize(project_key)
        try:
            ci = await changes.exact_commit_ci(project_key, repository_key, commit)
        except LookupError as exc:
            raise ToolError(str(exc)) from exc
        return {"commit": commit, "ci": ci.model_dump(mode="json", exclude_none=True)
                if ci else {"status": "no_exact_run"}}

    @mcp.tool(annotations={"readOnlyHint": True})
    async def search_commit_source(
        project_key: MemoryKey, repository_key: MemoryKey, commit: CommitSHA,
        question: Question, limit: Annotated[int, Field(ge=1, le=8)] = 3,
        path: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)] | None = None,
        evidence: CommitEvidenceRequest | None = None,
    ):
        """Read verbatim, numbered source at an exact commit, including unchanged files and CI workflows.

        Start here for read-only questions at a known commit. Supply evidence.kind (ci,
        deployment, or adr) when the question also asks for that record. Deployment needs
        evidence.component. ADR requests use exact reviewed lines when available and can set
        evidence.adr_question. Cite the ADR's document_excerpt for its rationale and consequences,
        and the implementation excerpts for code behavior. Keep question focused on the source behavior. The returned
        lines are direct citations. For a gap, search a known path or read a specific span.
        """
        _authorize(project_key)
        async def search():
            excerpts = await changes.search_commit_source(project_key, repository_key, commit, question, limit, path)
            return {"commit": commit, "status": ("source_unavailable" if excerpts is None
                                                 else "verified" if excerpts else "no_match"),
                    "excerpts": [item.model_dump() for item in excerpts or []]}

        async def record(request):
            if request.kind == "adr":
                return await get_commit_adr_evidence(
                    project_key, repository_key, commit, request.adr_question or question, request.as_of,
                )
            if request.kind == "deployment":
                return await get_deployment_receipts(project_key, repository_key, commit, request.component)
            return await get_exact_commit_ci(project_key, repository_key, commit)

        async def read(targets):
            return await read_source_excerpts(project_key, repository_key, commit, targets)

        try:
            return await assemble_commit_evidence(commit, evidence, path, search, record, read)
        except LookupError as exc:
            raise ToolError(str(exc)) from exc

    @mcp.tool(annotations={"readOnlyHint": True})
    async def read_source_excerpts(
        project_key: MemoryKey, repository_key: MemoryKey, commit: CommitSHA,
        targets: Annotated[list[SourceExcerptTarget], Field(min_length=1, max_length=4)],
    ):
        """Read up to four exact-commit code or documentation excerpts instead of broad Git reads.

        Each target takes a repository-relative path and either inclusive start/end lines
        or a unique case-sensitive literal match. The result includes original line numbers
        and a commit URL, including for lines outside the diff.
        """
        _authorize(project_key)
        try:
            excerpts = await changes.read_source_excerpts(project_key, repository_key, commit, targets)
        except LookupError as exc:
            raise ToolError(str(exc)) from exc
        return {"commit": commit, "excerpts": excerpts}

    @mcp.tool(annotations={"readOnlyHint": True})
    async def get_commit_adr_evidence(
        project_key: MemoryKey, repository_key: MemoryKey, commit: CommitSHA,
        question: Question, as_of: date | None = None,
    ):
        """Get the recorded decision, ADR status, and exact-commit review without fetching source again."""
        _authorize(project_key)
        try:
            brief = await changes.exact_commit_adrs(project_key, repository_key, commit, question, as_of)
        except LookupError as exc:
            raise ToolError(str(exc)) from exc
        if brief is None:
            raise ToolError("ADR evidence is unavailable")
        return {"commit": commit, "as_of": brief.as_of.isoformat(),
                "decisions": [_adr_reference(item) for item in brief.decisions],
                "conflicting_records": brief.conflicting_records}

    @mcp.tool
    async def get_change_evidence(project_key: MemoryKey, repository_key: MemoryKey, commit: CommitSHA,
                                  question: Question, as_of: date | None = None,
                                  test_name: Annotated[str, StringConstraints(strip_whitespace=True,
                                                                            min_length=1, max_length=300)] | None = None):
        """Get exact CI, source excerpts, and ADR statuses, implementation links and recorded reviews."""
        _authorize(project_key)
        try:
            review = await changes.evidence(project_key, repository_key, commit, question=question,
                                          as_of=as_of, test_name=test_name)
        except LookupError as exc:
            raise ToolError(str(exc)) from exc
        if review is None:
            raise ToolError("Project not found")
        brief = review["evidence_brief"]
        ci = review["exact_ci"]
        result = {
            "commit": commit,
            "as_of": brief.as_of.isoformat(),
            "changed_lines": review["changed_lines"],
            "decisions": [_adr_reference(decision) for decision in brief.decisions],
            "ci": {"status": ci.status, "url": ci.url} if ci else {"status": "no_exact_run"},
        }
        if brief.source_excerpts:
            result["source_excerpts"] = [item.model_dump() for item in brief.source_excerpts]
        if brief.conflicting_records:
            result["conflicting_records"] = brief.conflicting_records
        if brief.named_test:
            result["named_test"] = brief.named_test.model_dump(exclude_none=True, exclude_defaults=True)
        return result
