"""Bounded source discovery in an immutable GitHub commit archive."""

import ast
import gzip
import io
import math
import re
import tarfile
from collections import Counter
from pathlib import PurePosixPath
from urllib.parse import quote, urlsplit

import anyio
import httpx

from app.domain.project_changes import VerifiedSourceExcerpt
from app.services.changed_lines import search_terms
from app.services.source_excerpts import read_published_sources, targeted_path

_ARCHIVE_LIMIT = 8 * 1024 * 1024
_UNPACKED_LIMIT = 40 * 1024 * 1024
_FILE_LIMIT = 512_000
_MEMBER_LIMIT = 2500
_WINDOW = 14
_MAX_SPAN = 28
_BUDGET = 5600
_LOCKFILES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "uv.lock", "poetry.lock", "cargo.lock"}
_QUERY_STOP = set("also exact git commit revision source file code line cite recorded project evidence lookup find "
                  "show verify return read implementation requirement behavior what which explain answer".split())


async def _download(client, url, headers=None):
    async with client.stream("GET", url, headers=headers) as response:
        if response.is_redirect:
            return None, response.headers.get("location")
        if response.status_code != 200:
            return None, None
        payload = bytearray()
        async for chunk in response.aiter_bytes():
            if len(payload) + len(chunk) > _ARCHIVE_LIMIT:
                return None, None
            payload.extend(chunk)
        return bytes(payload), None


async def fetch_archive(slug, commit, token):
    async with httpx.AsyncClient(timeout=8) as client:
        try:
            archive, _ = await _download(client, f"https://codeload.github.com/{slug}/tar.gz/{commit}")
            if archive is None and token:
                archive, redirect = await _download(client, f"https://api.github.com/repos/{slug}/tarball/{commit}",
                                                    {"Authorization": f"Bearer {token.get_secret_value()}"})
                location = urlsplit(redirect or "")
                if archive is None and location.scheme == "https" and location.netloc == "codeload.github.com":
                    archive, _ = await _download(client, redirect)
        except (httpx.HTTPError, ValueError):
            return None
    return archive


def archive_sources(archive):
    total = 0
    files = {}
    # Bound expanded bytes before tarfile reads headers or member metadata.
    with gzip.GzipFile(fileobj=io.BytesIO(archive)) as compressed:
        expanded = compressed.read(_UNPACKED_LIMIT + 1)
    if len(expanded) > _UNPACKED_LIMIT:
        return None
    with tarfile.open(fileobj=io.BytesIO(expanded), mode="r:") as stream:
        for number, member in enumerate(stream, 1):
            total += member.size
            if number > _MEMBER_LIMIT or member.size < 0 or total > _UNPACKED_LIMIT:
                return None
            _, _, path = member.name.partition("/")
            if not (member.isfile() and 0 < member.size <= _FILE_LIMIT and targeted_path(path)):
                continue
            if PurePosixPath(path).name.lower() in _LOCKFILES:
                continue
            body = stream.extractfile(member).read(_FILE_LIMIT + 1)
            if b"\0" in body:
                continue
            try:
                files[path] = body.decode("utf-8").removesuffix("\n").split("\n")
            except UnicodeDecodeError:
                continue
    return files


def source_terms(text):
    terms = search_terms(text)
    # Match common action words in questions to their inflected code identifiers.
    for word in list(terms):
        if word.endswith("ing") and len(word) > 6:
            terms.add(word[:-3])
        elif word.endswith("ed") and len(word) > 5:
            terms.add(word[:-2])
    if terms & {"order", "ordered", "ordering"}:
        terms.add("sort")
    return terms


def python_context(lines, query):
    try:
        tree = ast.parse("\n".join(lines))
    except (SyntaxError, ValueError, RecursionError):
        return {}, {}
    scopes = sorted((node for node in ast.walk(tree)
                     if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))),
                    key=lambda node: node.end_lineno - node.lineno, reverse=True)
    context = {}
    for node in scopes:
        matched = source_terms(node.name) & query
        if matched:
            for index in range(node.lineno - 1, node.end_lineno):
                context[index] = (node.lineno, matched)
    blocks = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.If, ast.With, ast.AsyncWith, ast.FunctionDef, ast.AsyncFunctionDef)):
            start, end = node.lineno - 1, node.end_lineno
            if 5 <= end - start <= _MAX_SPAN:
                for index in range(start, end):
                    blocks.setdefault(index, []).append((start, end))
    return context, blocks


def short_sort_helper(lines, start, end):
    """Find one short local helper used by the selected return expression."""
    try:
        tree = ast.parse("\n".join(lines))
    except (SyntaxError, ValueError, RecursionError):
        return None
    helpers = {node.name: node for node in tree.body
               if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
               and node.end_lineno - node.lineno < 8}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Return) or not start < node.lineno <= end:
            continue
        for call in ast.walk(node):
            if isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id in helpers:
                helper = helpers[call.func.id]
                return helper.lineno - 1, helper.end_lineno
    return None


def rank_source_windows(files, question, slug, commit, limit):
    full_query = source_terms(question)
    query = full_query - _QUERY_STOP
    if not query:
        return []
    if {"same", "name"} <= query:
        query.update(("ambiguous", "duplicate"))
    row_matches = {}
    frequency = Counter()
    for path, lines in files.items():
        hits = {i: matched for i, line in enumerate(lines)
                if (matched := source_terms(line) & query)}
        if hits:
            row_matches[path] = hits
            frequency.update(set().union(*hits.values()))
    weight = {term: math.log1p(len(row_matches) / count) for term, count in frequency.items()}
    candidates = []
    wants_docs = bool(query & {"guidance", "instruction", "policy", "documentation"})
    wants_ci = bool(query & {"ci", "workflow"})
    wants_mismatch = bool(query & {"different", "mismatch"} or {"belong", "another"} <= query)
    operation_queries = query & {"filter", "sort"}
    paired_operations = operation_queries if len(operation_queries) > 1 else set()
    for path, hits in row_matches.items():
        lines = files[path]
        path_terms = source_terms(path)
        path_match = path_terms & query
        name_match = source_terms(PurePosixPath(path).stem) & full_query
        test = "test" in path_terms
        python = path.endswith(".py")
        scopes, blocks = python_context(lines, query) if python else ({}, {})
        documentation = path.endswith((".md", ".rst"))
        backend = bool(path_terms & {"api", "backend", "server", "route"})
        expects_backend = bool(query & {"api", "backend", "endpoint", "route"})
        for anchor in hits:
            start = max(0, anchor - 4)
            end = min(len(lines), start + (_WINDOW + 4 if len(name_match) > 1 and not paired_operations else _WINDOW))
            if not paired_operations:
                spans = [(lo, hi) for lo, hi in blocks.get(anchor, ())
                         if len("\n".join(lines[lo:hi])) <= 1600]
                if spans:
                    lo, hi = max(spans, key=lambda span: (
                        len(set().union(*(hits.get(index, set()) for index in range(*span)))),
                        span[1] - span[0],
                    ))
                    if hi - lo >= _WINDOW or (start <= lo and hi <= end):
                        start, end = lo, hi
            matched = set().union(*(hits.get(i, set()) for i in range(start, end)))
            text = "\n".join(lines[start:end])
            if len(text) > 1600:
                continue
            score = sum(weight[t] for t in sorted(matched))
            score += 0.25 * len(path_match) + 0.15 * len(hits[anchor])
            if len(name_match) > 1:
                score += sum(weight.get(term, 1.0) for term in sorted(name_match))
            scope_line, scope_terms = scopes.get(anchor, (None, set()))
            scope = scope_terms - matched
            score += 0.65 * sum(weight.get(t, 0) for t in sorted(scope))
            if documentation and not wants_docs:
                score *= 0.77
            if wants_ci and path.startswith(".github/workflows/"):
                score *= 1.5
            compound_guard = wants_mismatch and backend and python and any(
                line.lstrip().startswith("or ") and "!=" in line for line in lines[start:end]
            ) and "raise " in text
            if wants_mismatch and backend and len(matched) >= 3 and "!=" in text and "raise " in text:
                score *= 1.65
                if compound_guard:
                    score *= 1.2
            if python and all(not line.strip() or line.lstrip().startswith(("#", "import ", "from ", '"""'))
                              for line in lines[start:end]):
                score *= 0.4
            if expects_backend:
                score *= 1.35 if backend else 0.85
            if test and "test" not in query:
                score *= 0.6
            operation_matches = set()
            if backend and path.endswith((".py", ".js", ".ts", ".go", ".rs", ".sql")):
                operation_matches = hits[anchor] & paired_operations
                if operation_matches:
                    score += sum(weight[t] for t in sorted(hits[anchor]))
                if "filter" in operation_matches:
                    predicates = set().union(*(hits.get(i, set()) for i in range(start, end)
                                               if lines[i].lstrip().startswith(("if ", "and ", "or "))))
                    score += 1.25 * sum(weight[t] for t in sorted(predicates))
            operation_scope = (path, scope_line) if scope_line is not None else None
            candidates.append((score, path, start, end, matched, text, operation_matches, operation_scope, compound_guard))
    candidates.sort(key=lambda row: (-row[0], row[1], row[2]))
    selected = []
    budget = _BUDGET
    covered = set()
    remaining_operations = paired_operations.copy()
    pending_helper = None
    paired_scope = None
    while candidates and len(selected) < limit:
        # Preserve room for separate operations in a short response, even when
        # repeated domain nouns would otherwise favor neighboring excerpts.
        best = max(range(len(candidates)), key=lambda i: (
            bool(candidates[i][6] & remaining_operations),
            bool(candidates[i][6] & remaining_operations and paired_scope is not None and candidates[i][7] == paired_scope),
            candidates[i][0] + 1.45 * sum(weight[t] for t in sorted(candidates[i][4] - covered)),
        ))
        _, path, start, end, matched, text, operations, scope, compound_guard = candidates.pop(best)
        if len(text) > budget:
            continue
        if "sort" in operations and pending_helper is None and path.endswith(".py"):
            span = short_sort_helper(files[path], start, end)
            if span:
                pending_helper = (path, *span)
        if operations and paired_scope is None:
            paired_scope = scope
        remaining_operations.difference_update(operations)
        covered.update(matched)
        budget -= len(text)
        selected.append(VerifiedSourceExcerpt(
            path=path, start=start + 1, end=end, text=text,
            url=f"https://github.com/{slug}/blob/{commit}/{quote(path)}#L{start + 1}-L{end}",
        ))
        candidates = [row for row in candidates if row[1] != path or end <= row[2] or row[3] <= start]
        if compound_guard and len(selected) == 1 and limit > 1:
            span = short_guard_callers(files[path], start, end)
            if span:
                lo, hi = span
                caller_text = "\n".join(files[path][lo:hi])
                if len(caller_text) <= min(budget, 1600):
                    selected.append(VerifiedSourceExcerpt(
                        path=path, start=lo + 1, end=hi, text=caller_text,
                        url=f"https://github.com/{slug}/blob/{commit}/{quote(path)}#L{lo + 1}-L{hi}",
                    ))
                    budget -= len(caller_text)
                    candidates = [row for row in candidates if row[1] != path or hi <= row[2] or row[3] <= lo]
        if pending_helper and not remaining_operations and len(selected) < limit:
            helper_path, lo, hi = pending_helper
            pending_helper = None
            helper_text = "\n".join(files[helper_path][lo:hi])
            if len(helper_text) <= min(budget, 1600) and all(
                excerpt.path != helper_path or excerpt.end <= lo or hi < excerpt.start for excerpt in selected
            ):
                selected.append(VerifiedSourceExcerpt(
                    path=helper_path, start=lo + 1, end=hi, text=helper_text,
                    url=f"https://github.com/{slug}/blob/{commit}/{quote(helper_path)}#L{lo + 1}-L{hi}",
                ))
                budget -= len(helper_text)
                candidates = [row for row in candidates if row[1] != helper_path or hi <= row[2] or row[3] <= lo]
    return selected


def short_guard_callers(lines, start, end):
    """Keep nearby route handlers that return through the selected guard."""
    try:
        tree = ast.parse("\n".join(lines))
    except (SyntaxError, ValueError, RecursionError):
        return None
    functions = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
    guard = next((node for node in functions if node.lineno <= start + 1 <= node.end_lineno), None)
    if guard is None:
        return None
    callers = [
        node for node in functions
        if node.lineno > end and node.lineno - guard.end_lineno <= _MAX_SPAN
        and node.decorator_list
        and any(isinstance(statement, ast.Return) and isinstance(statement.value, ast.Call)
                and isinstance(statement.value.func, ast.Name) and statement.value.func.id == guard.name
                for statement in node.body)
    ]
    if callers:
        lo = callers[0].decorator_list[0].lineno - 1
        hi = callers[-1].end_lineno
        if lo >= end and hi - lo <= _MAX_SPAN:
            return lo, hi
    return None


def _search(archive, question, slug, commit, limit):
    try:
        files = archive_sources(archive)
    except (tarfile.TarError, OSError, EOFError, ValueError):
        return None
    return rank_source_windows(files, question, slug, commit, limit) if files is not None else None


async def diagnose_github_source(slug, commit, token):
    """On a failed source read, distinguish GitHub access from a missing revision."""
    headers = {"Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"Bearer {token.get_secret_value()}"
    url = f"https://api.github.com/repos/{slug}"
    try:
        async with httpx.AsyncClient(timeout=5, headers=headers) as client:
            repository = await client.get(url)
            if repository.status_code in {401, 403, 404}:
                response = repository
            elif repository.status_code == 200:
                response = await client.get(f"{url}/git/commits/{commit}")
            else:
                return
    except httpx.HTTPError:
        return

    request_id = response.headers.get("x-github-request-id", "")
    correlation = f" GitHub request ID: {request_id}." if re.fullmatch(r"[A-Fa-f0-9:]{1,64}", request_id) else ""
    if response.status_code == 429 or response.headers.get("x-ratelimit-remaining") == "0":
        return
    if response.status_code in {401, 403} or (response is repository and response.status_code == 404):
        raise LookupError(
            "github_source_inaccessible: Check that the deployment's GitHub credential is authorized "
            "for this repository and has Contents read permission." + correlation
        )
    if response.status_code == 404:
        raise LookupError(
            "github_revision_unknown: GitHub did not find this commit in the linked repository. "
            "Check the full published commit SHA." + correlation
        )


async def search_published_commit(slug, commit, question, limit, token, path=None):
    if path is not None:
        if not targeted_path(path):
            return None
        source = (await read_published_sources(slug, commit, [path], token))[path]
        if source is None:
            return None
        files = {path: source.removesuffix("\n").split("\n")}
        return await anyio.to_thread.run_sync(rank_source_windows, files, question, slug, commit, limit)
    archive = await fetch_archive(slug, commit, token)
    if archive is None:
        return None
    return await anyio.to_thread.run_sync(_search, archive, question, slug, commit, limit)
