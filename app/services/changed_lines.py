"""Extract post-image line ranges from complete, single-file unified diff hunks."""

import re
from collections import Counter
from hashlib import blake2s
from math import fsum, log1p
from pathlib import PurePosixPath

_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_SOURCE_EXTENSIONS = {".py", ".js", ".jsx", ".ts", ".tsx", ".go", ".rs", ".sql", ".sh",
               ".yaml", ".yml", ".toml", ".java", ".kt", ".cs", ".cpp", ".c", ".h", ".rb"}


_STOP = set("a an and are as at be by can did do does for from how if in into is it its of "
            "on or the this to what when which with".split())


def is_implementation_path(path):
    name = PurePosixPath(path)
    return (name.suffix.lower() in _SOURCE_EXTENSIONS or name.name == "Dockerfile"
            or name.name.startswith("Dockerfile."))


def search_terms(text):
    text = re.sub(r"([a-z])([A-Z])", r"\1 \2", text).lower()
    tokens = re.findall(r"[a-z]{2,32}", text)
    terms = set()
    for word in tokens:
        if word in _STOP:
            continue
        if word.endswith("ation") and len(word) > 6:
            word = word[:-5] + "ate"
        elif word.endswith("ies") and len(word) > 4:
            word = word[:-3] + "y"
        elif word.endswith("s") and not word.endswith(("ss", "us")):
            word = word[:-1]
        terms.add(word)
    return terms



def term_key(term):
    return blake2s(term.encode(), digest_size=8).hexdigest()


def changed_line_index(patch):
    ranges = []
    start = None
    for line in [*patch.split("\n"), "@@"]:
        if line.startswith("@@"):
            if start is not None and old == new == 0:
                ranges.extend(pending)
            match = _HUNK.match(line)
            start = int(match[3]) if match else None
            if start is not None:
                old, new = int(match[2] or 1), int(match[4] or 1)
                cursor, pending = start, []
        elif start is not None and line:
            prefix = line[0]
            if prefix == "\\":
                continue
            if prefix not in "+- ":
                start = None
                continue
            if prefix == "+" and cursor > 0:
                if pending and pending[-1][1] == cursor - 1 and cursor - pending[-1][0] < 64:
                    pending[-1][1] = cursor
                else:
                    pending.append([cursor, cursor, set()])
                pending[-1][2].update(search_terms(line[1:]))
            if prefix in "+ ":
                new -= 1
                cursor += 1
            if prefix in "- ":
                old -= 1
    return [(lo, hi, sorted(term_key(word) for word in words)) for lo, hi, words in ranges]


def capture_index(diff, paths):
    allowed = {p for p in paths if is_implementation_path(p)}
    result = {}
    for section in re.split(r"(?m)^diff --git ", diff)[1:]:
        header, sep, hunks = section.partition("\n@@ ")
        target = re.search(r"^\+\+\+ b/([^\n]+)$", header, re.M)
        if re.search(r"(?m)^(?:new file mode|new mode|index [^ ]+) (?:120000|160000)$", header):
            continue
        if sep and target and target[1] in allowed:
            ranges = changed_line_index("@@ " + hunks)
            if ranges:
                result[target[1]] = ranges
    return result


def ranked_ranges(files, question, limit=8):
    """Prefer relevant ranges and spread a short result across the question's topics."""
    parts = re.split(r"[?!.;]+|\b(?:and|or)\s+(?=what|where|when|which|how|why|who)\b", question, flags=re.I)
    clauses = [search_terms(part) for part in parts if part.strip()]
    # Match the vocabulary of rendered form controls as well as their labels.
    for clause in clauses:
        if clause & {"selectable", "dropdown", "selector"}:
            clause.update({"option", "select"})
    query = set().union(*clauses)
    keys = {term_key(term): term for term in query}
    candidates = []
    for file in files:
        path_terms = search_terms(file.path)
        for start, end, terms in file.line_index:
            matches = {keys[key] for key in terms if key in keys}
            candidates.append((file, start, end, matches, query & path_terms))
        if not file.line_index:
            for start, end in file.line_ranges:
                candidates.append((file, start, end, set(), query & path_terms))
    frequencies = Counter(term for _, _, _, body, path in candidates for term in body | path)
    weights = {term: min(2.0, log1p(len(candidates) / count)) for term, count in frequencies.items()}
    seen = Counter()
    selected = []
    file_hits = Counter()
    while candidates and len(selected) < limit:
        # Give each part a turn, then discount evidence already supplied for it.
        clause = clauses[len(selected) % len(clauses)] if clauses else set()

        def score(item):
            file, _, _, body, path = item
            value = fsum(weights[t] / (1 + seen[t]) for t in body)
            value += 2 * fsum(weights[t] / (1 + seen[t]) for t in body & clause)
            value += fsum(0.4 * weights[t] / (1 + seen[t]) for t in path)
            if "test" not in query and "test" in search_terms(file.path):
                value *= 0.5
            return value / (1 + file_hits[file.path]) ** 0.5

        best = max(range(len(candidates)), key=lambda i: score(candidates[i]))
        file, start, end, body, path = candidates.pop(best)
        selected.append((file, start, end))
        seen.update(body | path)
        file_hits[file.path] += 1
    return selected
