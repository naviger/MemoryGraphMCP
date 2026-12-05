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
    assert architecture_key("codex-project", identity) in output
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
