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
import tempfile
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from urllib.parse import urlsplit

from capture_commit import envelope, git, write_envelope

# Desktop installations ship the same policy alongside this script.
try:
    from capture_paths import is_persistent_git_directory
except ModuleNotFoundError:
    sys.path.append(str(Path(__file__).resolve().parents[1] / "app" / "domain"))
    from capture_paths import is_persistent_git_directory


def repository_identity(git_directory: Path) -> str:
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
    return str(git_directory)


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


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def check_access(project: str, helper: Path) -> str:
    """Confirm the local desktop credential has project access without exposing it."""
    try:
        headers = json.loads(subprocess.check_output([helper], timeout=2))
        if not re.fullmatch(r"[A-Za-z0-9_:-]+", project):
            return "Invalid project key from local binding."
        opener = build_opener(ProxyHandler({}), NoRedirect())
        request = Request(f"http://127.0.0.1:3100/api/review/projects/{project}/guidance",
                          headers=headers)
        for attempt in range(6):
            try:
                with opener.open(request, timeout=2) as response:
                    editor = json.load(response)
                return "Writer access verified." if editor["can_edit"] else "Read access only."
            except HTTPError as exc:
                if exc.code not in {403, 404}:
                    return f"Guidance check returned HTTP {exc.code}."
                if attempt < 5:
                    sleep(1)
        return "Project access is pending or denied. Retry guidance before relying on write access."
    except (OSError, ValueError, KeyError, subprocess.SubprocessError, URLError):
        return "Guidance check was unavailable."


def run(spool: Path, event: dict, *, post_commit: bool, helper: Path | None = None) -> None:
    if not post_commit:
        os.chdir(event["cwd"])
    probe = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True,
                           text=True, timeout=10, check=False)
    if probe.returncode:
        return
    os.chdir(probe.stdout.strip())
    git_directory = Path(git("rev-parse", "--git-common-dir").decode().strip()).resolve()
    starting = event.get("hook_event_name") == "SessionStart"
    if (not is_persistent_git_directory(str(git_directory))
            or git_directory.is_relative_to(Path(tempfile.gettempdir()).resolve())):
        if starting:
            print("MemoryGraphMCP capture skipped: Git repository is in temporary storage.")
        return
    repo = repository_identity(git_directory)
    name = (Path(repo).name if not repo.startswith("/") else Path(repo).parent.name)[:120]
    identity = sha256(repo.encode()).hexdigest()
    item = {"identity": identity, "name": name, "git_directory": str(git_directory)}
    state = Path(git("rev-parse", "--git-path", "mgmcp-capture-head").decode().strip())
    with state.with_suffix(".lock").open("a") as lock:
        flock(lock, LOCK_EX)
        queue_commits(spool, item, state, post_commit=post_commit, starting=starting)
    if starting:
        install_commit_hook(spool)
        bindings_path = spool / "bindings.json"
        bindings = json.loads(bindings_path.read_text()) if bindings_path.exists() else {}
        project = bindings.get(identity, {}).get("project", key("codex-project", identity))
        status = check_access(project, helper) if helper else "Project access was not checked."
        print(f"MemoryGraphMCP project key: {project}. {status} Call get_project_guidance and "
              "check existing tasks before editing. Use this project to track work, record material "
              "decisions. Close tasks with complete_project_task after verification and include "
              "implementation commits and the checks actually run or skipped. Explain unavailable "
              "or inapplicable evidence in evidence_gap.")


def queue_commits(
    spool: Path, item: dict, state: Path, *, post_commit: bool, starting: bool
) -> None:
    identity = item["identity"]
    head = subprocess.run(["git", "rev-parse", "--verify", "HEAD"], capture_output=True,
                          text=True, timeout=10, check=False).stdout.strip()
    previous = json.loads(state.read_text())["head"] if state.exists() else None
    if previous is None or starting:
        write_envelope(spool, f"{identity}.enrollment", item)
    revisions = []
    if head and post_commit:
        # The native hook sees exactly the commit Git just created.
        revisions = [head]
    elif head and previous and previous != head:
        # Codex fallback for repositories with custom hooks. A fetch, merge
        # fast-forward or checkout can advance HEAD without creating a commit.
        # Only replay local commit operations newer than the saved checkpoint.
        entries = git("reflog", "--format=%H%x00%gs", "HEAD").decode(errors="replace").splitlines()
        for entry in entries:
            revision, _, operation = entry.partition("\0")
            if revision == previous:
                break
            if operation.startswith(("commit:", "commit (", "cherry-pick:")):
                revisions.append(revision)
        else:
            revisions.clear()
        revisions.reverse()
    for revision in dict.fromkeys(revisions):
        commit = envelope(revision)["commit"]
        write_envelope(spool, f"{identity}-{revision}.enrollment", {**item, "commit": commit})
    if previous != head:
        # Git gives each linked worktree its own checkpoint.
        write_envelope(state.parent, state.name, {"head": head})


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("spool", type=Path)
    parser.add_argument("--commit", action="store_true")
    parser.add_argument("--credential-helper", type=Path)
    args = parser.parse_args()
    try:
        run(
            args.spool.resolve(), {} if args.commit else json.load(sys.stdin),
            post_commit=args.commit, helper=args.credential_helper,
        )
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        print("MemoryGraphMCP capture could not queue evidence; it will retry on the next Codex event.",
              file=sys.stderr)


if __name__ == "__main__":
    main()
