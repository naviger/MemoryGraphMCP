"""Bounded source discovery in an immutable GitHub commit archive."""

import gzip
import io
import math
import tarfile
from collections import Counter
from pathlib import PurePosixPath
from urllib.parse import quote, urlsplit

import anyio
import httpx

from app.domain.project_changes import VerifiedSourceExcerpt
from app.services.changed_lines import search_terms
from app.services.source_excerpts import targeted_path

_ARCHIVE_LIMIT = 8 * 1024 * 1024
_UNPACKED_LIMIT = 40 * 1024 * 1024
_FILE_LIMIT = 512_000
_MEMBER_LIMIT = 2500
_WINDOW = 14
_BUDGET = 5600
_LOCKFILES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "uv.lock", "poetry.lock", "cargo.lock"}
_QUERY_STOP = set("also exact git commit revision source file code line cite recorded project evidence status lookup find "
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


def rank_source_windows(files, question, slug, commit, limit):
    query = search_terms(question) - _QUERY_STOP
    if not query:
        return []
    row_matches = {}
    frequency = Counter()
    for path, lines in files.items():
        hits = {i: matched for i, line in enumerate(lines)
                if (matched := search_terms(line) & query)}
        if hits:
            row_matches[path] = hits
            frequency.update(set().union(*hits.values()))
    weight = {term: math.log1p(len(row_matches) / count) for term, count in frequency.items()}
    candidates = []
    for path, hits in row_matches.items():
        lines = files[path]
        path_match = search_terms(path) & query
        test = "test" in search_terms(path)
        for anchor in hits:
            start = max(0, anchor - 4)
            end = min(len(lines), start + _WINDOW)
            matched = set().union(*(hits.get(i, set()) for i in range(start, end)))
            text = "\n".join(lines[start:end])
            if len(text) > 1600:
                continue
            score = sum(weight[t] for t in sorted(matched))
            score += 0.25 * len(path_match) + 0.15 * len(hits[anchor])
            if test and "test" not in query:
                score *= 0.6
            candidates.append((score, path, start, end, matched, text))
    candidates.sort(key=lambda row: (-row[0], row[1], row[2]))
    selected = []
    budget = _BUDGET
    covered = set()
    while candidates and len(selected) < limit:
        best = max(range(len(candidates)),
                   key=lambda i: candidates[i][0] + 0.6 * sum(weight[t] for t in sorted(candidates[i][4] - covered)))
        _, path, start, end, matched, text = candidates.pop(best)
        if len(text) > budget:
            continue
        covered.update(matched)
        budget -= len(text)
        selected.append(VerifiedSourceExcerpt(
            path=path, start=start + 1, end=end, text=text,
            url=f"https://github.com/{slug}/blob/{commit}/{quote(path)}#L{start + 1}-L{end}",
        ))
        candidates = [row for row in candidates if row[1] != path or end <= row[2] or row[3] <= start]
    return selected


def _search(archive, question, slug, commit, limit):
    try:
        files = archive_sources(archive)
    except (tarfile.TarError, OSError, EOFError, ValueError):
        return None
    return rank_source_windows(files, question, slug, commit, limit) if files is not None else None


async def search_published_commit(slug, commit, question, limit, token):
    archive = await fetch_archive(slug, commit, token)
    if archive is None:
        return None
    return await anyio.to_thread.run_sync(_search, archive, question, slug, commit, limit)
