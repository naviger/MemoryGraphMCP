import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.domain.architecture import architecture_key
from app.services.automatic_capture import AutomaticCapture, Enrollment

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "codex_capture.py"


def test_enroll_and_capture_without_replacing_existing_hook(tmp_path, monkeypatch):
    repo = tmp_path / "new-project"
    repo.mkdir()
    spool = tmp_path / "queue"

    def git(*args):
        return subprocess.check_output(["git", "-C", repo, *args], text=True).strip()

    git("init")
    git("config", "user.email", "capture@example.invalid")
    git("config", "user.name", "Capture test")
    git("config", "remote.origin.url", "git@github.com:Example/New-Project.git")
    git("commit", "--allow-empty", "-m", "Before enrollment")
    baseline = git("rev-parse", "HEAD")
    git("commit", "--allow-empty", "-m", "Preexisting remote commit")
    remote_head = git("rev-parse", "HEAD")
    git("reset", "--hard", baseline)
    hook = repo / ".git/hooks/post-commit"
    original = "#!/bin/sh\nexit 0\n"
    hook.write_text(original)
    hook.chmod(0o755)

    def event(name):
        return subprocess.check_output(
            [sys.executable, SCRIPT, spool], text=True,
            input=json.dumps({"cwd": str(repo), "hook_event_name": name}),
        )

    assert "temporary storage" in event("SessionStart")
    assert not spool.exists()
    assert not (repo / ".git/mgmcp-capture-head").exists()

    # Keep all test writes isolated while modeling a worktree whose shared Git
    # directory is on a persistent path.
    binaries = tmp_path / "bin"
    binaries.mkdir()
    shim = binaries / "git"
    real_git = shlex.quote(shutil.which("git"))
    shim.write_text(
        '#!/bin/sh\nif [ "$*" = "rev-parse --git-common-dir" ]; then\n'
        '  printf "%s\\n" /Users/developer/projects/new-project/.git\n'
        '  exit 0\nfi\n'
        f'exec {real_git} "$@"\n'
    )
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", str(binaries) + os.pathsep + os.environ["PATH"])

    output = event("SessionStart")
    (request,) = spool.glob("*.enrollment")
    identity = json.loads(request.read_text())["identity"]
    startup = json.loads(output)["hookSpecificOutput"]
    assert startup["hookEventName"] == "SessionStart"
    assert architecture_key("codex-project", identity) in startup["additionalContext"]
    assert architecture_key("codex-repository", identity) in startup["additionalContext"]
    assert git("rev-parse", "HEAD") in startup["additionalContext"]
    assert hook.read_text() == original
    assert "commit" not in json.loads(request.read_text())

    git("merge", "--ff-only", remote_head)
    event("Stop")
    assert list(spool.glob("*.enrollment")) == [request]

    git("commit", "--allow-empty", "-m", "After enrollment")
    event("Stop")
    items = [json.loads(file.read_text()) for file in spool.glob("*.enrollment")]
    assert [x["commit"]["sha"] for x in items if "commit" in x] == [git("rev-parse", "HEAD")]

    class Graph:
        def __init__(self):
            self.nodes = {}
            self.links = []
            self.guidance = {}

        def read_entity(self, key):
            return self.nodes.get(key)

        def put_entity(self, node):
            self.nodes[node.key] = node

        def project_source_repositories(self, project):
            return [self.nodes[link.target_key] for link in self.links if link.source_key == project]

        def register_automatic_project(self, project, guidance):
            self.guidance.setdefault(project, guidance)

        def put_link(self, link):
            self.links.append(link)

    class Capture:
        graph = Graph()
        commits = []

        def commit(self, project, repository, commit):
            assert project in self.graph.nodes and repository in self.graph.nodes
            self.commits.append(commit.sha)

    capture = Capture()
    worker = AutomaticCapture(spool, capture)
    worker.poll()
    worker.poll()
    assert len(capture.graph.nodes) == 2
    assert len(capture.graph.links) == 1
    assert "At startup, read project guidance" in capture.graph.guidance[
        architecture_key("codex-project", identity)
    ]
    assert capture.commits == [git("rev-parse", "HEAD")]
    assert not list(spool.glob("*.enrollment"))


@pytest.mark.parametrize("directory", [
    None, "relative/.git", "/tmp/test/.git", "/private/tmp/test/.git",
    "/private/var/folders/ab/cache/T/repo/.git", "/home/example/../../tmp/repo/.git",
])
def test_worker_rejects_temporary_or_missing_git_directory(directory):
    payload = {"identity": "a" * 64, "name": "Verification"}
    if directory is not None:
        payload["git_directory"] = directory
    with pytest.raises(ValidationError):
        Enrollment.model_validate(payload)


def test_bound_project_status_counts_pending_and_failed_items(tmp_path):
    identity = "a" * 64
    (tmp_path / "bindings.json").write_text(json.dumps({
        identity: {"project": "sextant", "repository": "sextant-repo"},
    }))
    for filename in (
        f"{identity}.enrollment", f"{identity}.failed",
        f"{identity}-other.invalid", f"{'b' * 64}.enrollment",
    ):
        (tmp_path / filename).touch()

    class Graph:
        def automatic_project_keys(self):
            return []

    class Capture:
        graph = Graph()

    worker = AutomaticCapture(tmp_path, Capture())
    status = worker.status("sextant")
    assert status.active and status.stream == "codex"
    assert status.pending_count == 1
    assert status.failed_count == 2
    assert status.oldest_pending is not None
    assert worker.status("other") is None


def test_checkout_guidance_calls_mcp_with_repository_and_exact_sha(monkeypatch, tmp_path):
    from email.message import Message
    from io import BytesIO

    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    from codex_capture import checkout_guidance

    sha = "a" * 40
    response_headers = Message()
    response_headers["Content-Type"] = "text/event-stream"
    monkeypatch.setattr(subprocess, "check_output", lambda *args, **kwargs: b'{"Authorization":"Bearer example"}')
    requests = []
    response_revision = {"repository_key": "repo", "commit": sha}

    class Opener:
        def open(self, request, timeout):
            requests.append(json.loads(request.data))
            payload = {"result": {"structuredContent": {
                "project_key": "project", "revision": response_revision,
                "answer_basis": "pinned_checkout", "decisions": [], "unknown_decision_count": 1,
            }}}
            stream = BytesIO(b"event: message\ndata: " + json.dumps(payload).encode() + b"\n\n")
            stream.headers = response_headers
            return stream

    monkeypatch.setattr("codex_capture.build_opener", lambda *args: Opener())
    output = checkout_guidance("project", "repo", sha, tmp_path / "helper")
    assert requests == [{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "get_project_guidance", "arguments": {"project_key": "project", "repository_key": "repo", "commit": sha},
    }}]
    assert "pinned_checkout" in output and "Bearer" not in output
    assert "start with search_commit_source" in output
    assert "unpublished or working-tree changes" in output
    response_revision["commit"] = "b" * 40
    mismatched = checkout_guidance("project", "repo", sha, tmp_path / "helper")
    assert "did not confirm the requested checkout" in mismatched
    assert "search_commit_source" not in mismatched
    assert "no Git commit" in checkout_guidance("project", "repo", "", tmp_path / "helper")
    assert len(requests) == 2
