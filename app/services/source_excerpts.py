"""Read bounded excerpts from the published, commit-pinned source of ranked changes."""

import ast
import asyncio
import re
from pathlib import PurePosixPath
from urllib.parse import quote

import httpx

from app.domain.project_changes import VerifiedSourceExcerpt
from app.services.changed_lines import is_implementation_path, search_terms

_MAX_FILE_BYTES = 512_000
_MAX_TEXT = 4800
_WINDOW = 12


async def read_source(client, url, headers=None):
    try:
        async with client.stream("GET", url, headers=headers) as response:
            response.raise_for_status()
            body = bytearray()
            async for chunk in response.aiter_bytes():
                if len(body) + len(chunk) > _MAX_FILE_BYTES:
                    return None
                body.extend(chunk)
            if b"\0" not in body:
                return body.decode("utf-8")
    except (httpx.HTTPError, UnicodeError):
        pass
    return None


def best_window(lines, lo, hi, query, definitions):
    if hi - lo < _WINDOW:
        return lo, hi
    terms = [search_terms(line) & query for line in lines[lo - 1:hi]]
    spans = []
    for start in range(lo, hi + 1):
        end = min(hi, start + _WINDOW - 1)
        spans.append((start, end))
    for fn in definitions:
        if lo <= fn.lineno <= fn.end_lineno <= hi and fn.end_lineno - fn.lineno < _WINDOW:
            spans.append((fn.lineno, fn.end_lineno))
    compact = {(fn.lineno, fn.end_lineno) for fn in definitions if fn.end_lineno - fn.lineno < _WINDOW}

    def score(span):
        start, end = span
        window = terms[start - lo:end - lo + 1]
        crosses = any(start < fn.lineno <= end for fn in definitions)
        return (len(set().union(*window)) + 2 * (span in compact) - 2 * crosses, sum(map(len, window)))

    return max(spans, key=score)


def related_window(defs, lo, hi, query):
    """Follow one local call in either direction, preferring a question-relevant caller."""
    owner = next((n for n in sorted(defs, key=lambda n: n.end_lineno - n.lineno)
                  if n.lineno <= lo <= n.end_lineno), None)
    if owner is None:
        return None
    callees = [n.func.attr if isinstance(n.func, ast.Attribute) else n.func.id
               for n in sorted(ast.walk(owner), key=lambda node: getattr(node, "lineno", 0)) if isinstance(n, ast.Call) and lo <= n.lineno <= hi
               and isinstance(n.func, (ast.Name, ast.Attribute))]
    choices = []
    for fn in defs:
        if fn is owner:
            continue
        affinity = len(search_terms(fn.name) & query)
        if fn.name in callees:
            choices.append((affinity, 1 / (1 + callees.index(fn.name)), fn.lineno, min(fn.end_lineno, fn.lineno + _WINDOW - 1)))
        if not affinity:
            continue
        for call in ast.walk(fn):
            if isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == owner.name:
                choices.append((affinity, 0, max(fn.lineno, call.lineno - 2), min(fn.end_lineno, call.lineno + 2)))
    if choices:
        _, _, start, end = max(choices, key=lambda x: x[:2])
        return start, end


async def read_published_sources(slug, commit, paths, token):
    async with httpx.AsyncClient(timeout=5) as client:
        async def load(path):
            encoded = quote(path)
            source = await read_source(client, f"https://raw.githubusercontent.com/{slug}/{commit}/{encoded}")
            if source is None and token:
                source = await read_source(client, f"https://api.github.com/repos/{slug}/contents/{encoded}?ref={commit}",
                                           {"Accept": "application/vnd.github.raw+json",
                                            "Authorization": f"Bearer {token.get_secret_value()}"})
            return source
        return dict(zip(paths, await asyncio.gather(*(load(path) for path in paths))))


def targeted_path(path):
    # Require a source or documentation file in the scoped repository.
    parts = path.split("/")
    return (
        all(part not in {"", ".", ".."} and "\\" not in part and part.isprintable() for part in parts)
        and all(not part.startswith(".") or part == ".github" for part in parts)
        and (is_implementation_path(path) or PurePosixPath(path).suffix.lower() in {".md", ".rst"})
    )


async def targeted_excerpts(slug, commit, targets, token):
    paths = dict.fromkeys(item.path for item in targets if targeted_path(item.path))
    contents = await read_published_sources(slug, commit, paths, token) if paths else {}
    results = []
    remaining = _MAX_TEXT
    for item in targets:
        row = {"path": item.path}
        source = contents.get(item.path)
        if source is None:
            results.append({**row, "status": "source_unavailable"})
            continue
        lines = source.removesuffix("\n").split("\n")
        lo, hi = item.start, item.end
        if item.match is not None:
            matches = [number for number, line in enumerate(lines, 1) if item.match in line]
            if len(matches) != 1:
                results.append({**row, "status": "ambiguous_match" if matches else "no_match",
                                "matching_lines": matches[:12]})
                continue
            lo, hi = max(1, matches[0] - 4), min(len(lines), matches[0] + 7)
        if hi > len(lines):
            results.append({**row, "status": "out_of_range"})
            continue
        text = "\n".join(lines[lo - 1:hi])
        if len(text) > min(remaining, 1800):
            results.append({**row, "status": "excerpt_too_large", "start": lo, "end": hi})
            continue
        remaining -= len(text)
        results.append({**row, "status": "verified", "start": lo, "end": hi, "text": text,
                        "url": f"https://github.com/{slug}/blob/{commit}/{quote(item.path)}#L{lo}-L{hi}"})
    return results


async def verified_excerpts(slug, commit, ranked, question, token=None):
    if not re.fullmatch(r"[a-f0-9]{40}", commit) or not slug:
        return []
    paths = {}
    for file, _, _ in ranked:
        path = file.path
        if (file.published_commit_url == f"https://github.com/{slug}/commit/{commit}"
                and all(part not in {"", ".", ".."} for part in path.split("/")) and "\\" not in path):
            paths[path] = None
    if not paths:
        return []
    contents = await read_published_sources(slug, commit, paths, token)
    query = search_terms(question)
    query.update(word[:-1] for word in list(query) if word.endswith("ed"))
    excerpts = []
    remaining = _MAX_TEXT
    seen = set()
    def add(path, lines, lo, hi):
        nonlocal remaining
        key = (path, lo, hi)
        text = "\n".join(lines[lo - 1:hi])
        if text and key not in seen and len(text) <= min(1400, remaining):
            url = f"https://github.com/{slug}/blob/{commit}/{quote(path)}#L{lo}-L{hi}"
            excerpts.append(VerifiedSourceExcerpt(path=path, start=lo, end=hi, text=text, url=url))
            remaining -= len(text)
            seen.add(key)
    sources = {path: source.split("\n") for path, source in contents.items() if source}
    definitions = {}
    for path in sources:
        if path.endswith(".py"):
            try:
                tree = ast.parse(contents[path])
                definitions[path] = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
            except (SyntaxError, ValueError, RecursionError):
                pass
    # Identical short edits in different files can name a subject the question describes indirectly.
    parallel = {}
    for file, lo, hi in ranked:
        lines = sources.get(file.path)
        if lines and lo == hi and 1 <= lo <= len(lines):
            parallel.setdefault(lines[lo - 1].strip(), set()).add(file.path)
    for line, paths in parallel.items():
        if len(paths) > 1:
            query.update(search_terms(line))
    followed = set()
    file_counts = {}
    for file, lo, hi in ranked:
        path = file.path
        lines = sources.get(path)
        if not lines or not 1 <= lo <= hi <= len(lines):
            continue
        if file_counts.get(path, 0) == 2 or ("test" in search_terms(path) and "test" not in query):
            continue
        file_counts[path] = file_counts.get(path, 0) + 1
        defs = definitions.get(path, [])
        lo, hi = best_window(lines, lo, hi, query, defs)
        add(path, lines, lo, hi)
        if defs and path not in followed:
            followed.add(path)
            span = related_window(defs, lo, hi, query)
            if span:
                add(path, lines, *span)
    return excerpts
