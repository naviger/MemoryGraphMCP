"""Enroll Git workspaces and queue new commits from Codex lifecycle hooks."""
from __future__ import annotations

import argparse
from fcntl import LOCK_EX, flock
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
from urllib.parse import urlsplit

from capture_commit import envelope, git, write_envelope


def repository_identity() -> str:
    remote = subprocess.run(
        ["git", "config", "--get", "remote.origin.url"],
        capture_output=True, text=True, timeout=10,
    ).stdout.strip()
    if remote and "://" not in remote:
        ssh = re.fullmatch(r"(?:[^@/]+@)?([^:/]+):(.+)", remote)
        if ssh:
            remote = f"ssh://{ssh[1]}/{ssh[2]}"
    parsed = urlsplit(remote)
    if parsed.hostname:
        path = parsed.path.strip("/").removesuffix(".git")
        if parsed.hostname.lower() == "github.com":
            path = path.lower()
        port = f":{parsed.port}" if parsed.port not in {None, 22, 80, 443} else ""
        return f"{parsed.hostname.lower()}{port}/{path}"
    return str(Path(git("rev-parse", "--git-common-dir").decode().strip()).resolve())


def key(*parts: str) -> str:
    return sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()


def install_commit_hook(spool: Path) -> None:
    configured = subprocess.run(["git", "config", "--get", "core.hooksPath"],
                                capture_output=True, check=False, timeout=10)
    if configured.returncode == 0:
        return
    hook = Path(git("rev-parse", "--git-path", "hooks/post-commit").decode().strip())
    if hook.exists() or hook.is_symlink():
        return
    hook.parent.mkdir(parents=True, exist_ok=True)
    command = shlex.join([sys.executable, str(Path(__file__).resolve()), str(spool), "--commit"])
    try:
        with hook.open("x") as handle:
            handle.write(f'#!/bin/sh\n{command} >/dev/null 2>&1 || :\n')
    except FileExistsError:
        return
    hook.chmod(0o755)


def run(spool: Path, event: dict, *, post_commit: bool) -> None:
    if not post_commit:
        os.chdir(event["cwd"])
    probe = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True,
                           text=True, timeout=10, check=False)
    if probe.returncode:
        return
    os.chdir(probe.stdout.strip())
    repo = repository_identity()
    name = (Path(repo).name if not repo.startswith("/") else Path(repo).parent.name)[:120]
    identity = sha256(repo.encode()).hexdigest()
    item = {"identity": identity, "name": name}
    state = Path(git("rev-parse", "--git-path", "mgmcp-capture-head").decode().strip())
    with state.with_suffix(".lock").open("a") as lock:
        flock(lock, LOCK_EX)
        queue_commits(spool, item, state, post_commit=post_commit)
    if event.get("hook_event_name") == "SessionStart":
        install_commit_hook(spool)
        bindings_path = spool / "bindings.json"
        bindings = json.loads(bindings_path.read_text()) if bindings_path.exists() else {}
        project = bindings.get(identity, {}).get("project", key("codex-project", identity))
        print("MemoryGraphMCP project key: " + project + ". Record material decisions, test results, "
              "and unfinished work under this project when your MCP credential has write access. "
              "New Git commits are captured automatically.")


def queue_commits(spool: Path, item: dict, state: Path, *, post_commit: bool) -> None:
    identity = item["identity"]
    head = subprocess.run(["git", "rev-parse", "--verify", "HEAD"], capture_output=True,
                          text=True, timeout=10, check=False).stdout.strip()
    previous = json.loads(state.read_text())["head"] if state.exists() else None
    if previous is None:
        write_envelope(spool, f"{identity}.enrollment", item)
    if head and (post_commit or previous is not None and previous != head):
        if previous:
            merge_base = subprocess.run(["git", "merge-base", "--is-ancestor", previous, head],
                                        capture_output=True, timeout=10, check=False)
            if merge_base.returncode == 0:
                revisions = git("rev-list", "--reverse", "--first-parent", head, "^" + previous).decode().splitlines()
            else:
                # A checkout or rebase can move HEAD to another history.
                revisions = [head] if post_commit else []
        else:
            revisions = [head] if post_commit else git("rev-list", "--reverse", head).decode().splitlines()
        for revision in revisions:
            commit = envelope(revision)["commit"]
            write_envelope(spool, f"{identity}-{revision}.enrollment", {**item, "commit": commit})
    if previous != head:
        # Git gives each linked worktree its own checkpoint.
        write_envelope(state.parent, state.name, {"head": head})


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("spool", type=Path)
    parser.add_argument("--commit", action="store_true")
    args = parser.parse_args()
    try:
        run(args.spool.resolve(), {} if args.commit else json.load(sys.stdin), post_commit=args.commit)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        print("MemoryGraphMCP capture could not queue evidence; it will retry on the next Codex event.",
              file=sys.stderr)


if __name__ == "__main__":
    main()
