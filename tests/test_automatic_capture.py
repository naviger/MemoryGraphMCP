import json
import subprocess
import sys
from pathlib import Path

from app.domain.architecture import architecture_key
from app.services.automatic_capture import AutomaticCapture

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "codex_capture.py"


def test_enroll_and_capture_without_replacing_existing_hook(tmp_path):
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
    hook = repo / ".git/hooks/post-commit"
    original = "#!/bin/sh\nexit 0\n"
    hook.write_text(original)
    hook.chmod(0o755)

    def event(name):
        return subprocess.check_output(
            [sys.executable, SCRIPT, spool], text=True,
            input=json.dumps({"cwd": str(repo), "hook_event_name": name}),
        )

    output = event("SessionStart")
    (request,) = spool.glob("*.enrollment")
    identity = json.loads(request.read_text())["identity"]
    assert architecture_key("codex-project", identity) in output
    assert hook.read_text() == original
    assert "commit" not in json.loads(request.read_text())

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
