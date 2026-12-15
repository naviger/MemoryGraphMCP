"""Extract post-image line ranges from complete, single-file unified diff hunks."""

import re
from pathlib import PurePosixPath

_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_SOURCE_EXTENSIONS = {".py", ".js", ".jsx", ".ts", ".tsx", ".go", ".rs", ".sql", ".sh",
               ".yaml", ".yml", ".toml", ".java", ".kt", ".cs", ".cpp", ".c", ".h", ".rb"}


def is_implementation_path(path):
    name = PurePosixPath(path)
    return (name.suffix.lower() in _SOURCE_EXTENSIONS or name.name == "Dockerfile"
            or name.name.startswith("Dockerfile."))


def changed_line_ranges(patch):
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
                if pending and pending[-1][1] == cursor - 1:
                    pending[-1][1] = cursor
                else:
                    pending.append([cursor, cursor])
            if prefix in "+ ":
                new -= 1
                cursor += 1
            if prefix in "- ":
                old -= 1
    return ranges[:8]


def capture_ranges(diff, paths):
    allowed = {p for p in paths if is_implementation_path(p)}
    result = {}
    for section in re.split(r"(?m)^diff --git ", diff)[1:]:
        header, sep, hunks = section.partition("\n@@ ")
        target = re.search(r"^\+\+\+ b/([^\n]+)$", header, re.M)
        if re.search(r"(?m)^(?:new file mode|new mode|index [^ ]+) (?:120000|160000)$", header):
            continue
        if sep and target and target[1] in allowed:
            ranges = changed_line_ranges("@@ " + hunks)
            if ranges:
                result[target[1]] = ranges
    return result
