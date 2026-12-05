"""Write commit evidence to the configured local capture spool."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", *args], timeout=60)


def envelope(revision: str = "HEAD", index_branch: str | None = None) -> dict:
    sha, date, message = git("show", "-s", "--format=%H%x00%cI%x00%s", revision).decode().split("\0", 2)
    common = ("show", "--format=", "--first-parent", "--diff-merges=first-parent", "--root", sha)
    status_rows = git(*common, "--no-renames", "--name-status", "-z").decode(
        "utf-8", errors="replace",
    ).rstrip("\0").split("\0")
    changes = {path: {"A": "created", "D": "deleted"}.get(status, "changed")
               for status, path in zip(status_rows[::2], status_rows[1::2])}
    files = list(changes)
    patch = git("-c", "core.quotePath=false", *common, "--no-ext-diff", "--no-textconv", "--no-color", "--src-prefix=a/", "--dst-prefix=b/").decode(
        "utf-8", errors="replace",
    )
    timestamp = datetime.now(timezone.utc)
    item = {"queued_at": timestamp.isoformat(), "commit": {
        "sha": sha, "timestamp": date, "subject": message.strip()[:500],
        "changed_files": files[:500],
        "file_changes": {path: changes[path] for path in files[:500]}, "diff": patch[:250_000],
        "truncated": len(files) > 500 or len(patch) > 250_000,
    }}
    branch = subprocess.run(["git", "symbolic-ref", "--quiet", "--short", "HEAD"],
                            capture_output=True, text=True, check=False, timeout=10).stdout.strip()
    if branch:
        item["commit"]["branch"] = branch[:500]
    if index_branch and branch == index_branch:
        paths = git("ls-tree", "-rz", "--name-only", sha).decode("utf-8", errors="replace").split("\0")
        snapshots = {}
        total = 0
        for path in paths:
            if path.endswith(".py"):
                content = git("show", f"{sha}:{path}")
                total += len(content)
                if total > 8_000_000:
                    print("MemoryGraphMCP capture: Python snapshot exceeds the limit. Commit evidence queued.")
                    break
                snapshots[path] = content.decode("utf-8", errors="replace")
        else:
            item["python_snapshot"] = snapshots

    return item


def write_envelope(spool: Path, name: str, item: dict) -> None:
    spool.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=spool, mode="w", encoding="utf-8", delete=False) as temp:
        name_temp = Path(temp.name)
        try:
            json.dump(item, temp, ensure_ascii=False)
            temp.flush()
            os.fsync(temp.fileno())
            os.replace(name_temp, spool / name)
        finally:
            name_temp.unlink(missing_ok=True)



def capture(spool: Path, index_branch: str | None) -> None:
    item = envelope(index_branch=index_branch)
    timestamp = datetime.fromisoformat(item["queued_at"])
    sha = item["commit"]["sha"]
    write_envelope(spool, f"{timestamp:%Y%m%d%H%M%S%f}-{sha}.capture", item)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("spool", type=Path)
    parser.add_argument("--index-branch")
    args = parser.parse_args()
    capture(args.spool, args.index_branch)
