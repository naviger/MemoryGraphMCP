"""Deploy a clean checkout of GitHub main to the existing local Compose stack."""

import argparse
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit
from urllib.request import urlopen

DEFAULT_COMPOSE = (
    Path.home() / "Library/Application Support/MemoryGraphMCP/api-key-deploy/compose.json"
)
REVISION_LABEL = "org.opencontainers.image.revision"
SERVICES = {
    "memorygraphmcp": ("memorygraphmcp-api", "memorygraphmcp", ""),
    "review-ui": ("memorygraphmcp-review-ui", "memorygraphmcp-review-ui-1", ":review-ui"),
}


def output(*command):
    return subprocess.check_output(command, text=True).strip()


def git_revisions():
    local = output("git", "rev-parse", "HEAD")
    remote = output("git", "ls-remote", "--exit-code", "origin", "refs/heads/main").split()[0]
    return local, remote


def running_revisions():
    revisions = {}
    for service, (_, container, _) in SERVICES.items():
        result = subprocess.run(
            ["docker", "inspect", container], capture_output=True, text=True, check=False
        )
        if result.returncode == 0:
            record, = json.loads(result.stdout)
            if record["State"]["Running"]:
                revisions[service] = record["Config"]["Labels"].get(REVISION_LABEL)
                continue
        revisions[service] = None
    return revisions


def report(local, remote):
    print("Local HEAD:", local)
    print("origin/main (remote):", remote)
    revisions = running_revisions()
    for service, revision in revisions.items():
        print(f"{service}: {revision or 'no running revision label'}")
    return local == remote and all(revision == remote for revision in revisions.values())


def write_config(path, data):
    fd, name = tempfile.mkstemp(dir=path.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def build_images(revision):
    images = {}
    for service, (repository, _, tree) in SERVICES.items():
        image = f"{repository}:{revision[:12]}"
        with tempfile.TemporaryFile() as archive:
            subprocess.run(["git", "archive", revision + tree], check=True, stdout=archive)
            archive.seek(0)
            subprocess.run(
                ["docker", "build", "--label", f"{REVISION_LABEL}={revision}", "-t", image, "-"],
                stdin=archive,
                check=True,
            )
        images[service] = image
    return images


def verified(revision, expected_embedding_url=None):
    try:
        with urlopen("http://127.0.0.1:3100/readyz", timeout=3) as response:
            ready = json.load(response)["status"] == "ready"
        if expected_embedding_url is not None:
            with urlopen("http://127.0.0.1:3100/healthz", timeout=3) as response:
                embedding = json.load(response)
            ready = (ready and embedding["embedding.status"] == "ready"
                     and embedding["embedding.provider_url"] == expected_embedding_url)
        with urlopen("http://127.0.0.1:3200/", timeout=3) as response:
            ui_ready = response.status == 200
        revisions = running_revisions()
        return ready and ui_ready and all(value == revision for value in revisions.values())
    except (OSError, ValueError, KeyError):
        return False


def embedding_endpoint(value):
    try:
        url = urlsplit(value)
        port = url.port
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Invalid embedding endpoint URL") from exc
    if (url.scheme not in {"http", "https"} or not url.hostname or not port
            or url.username is not None or url.password is not None
            or url.path not in {"", "/"} or url.query or url.fragment):
        raise argparse.ArgumentTypeError("Use an HTTP(S) origin with an explicit port and no credentials")
    return url._replace(path="").geturl()


def deploy(config_path, public_ci=None, github_issues=None, engineering_environments=None,
           github_issue_projects=None, preloaded_embedding_url=None):
    with config_path.with_suffix(".deploy.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        local, remote = git_revisions()
        if output("git", "branch", "--show-current") != "main" or local != remote:
            raise SystemExit("Deploy from local main after fast-forwarding it to origin/main.")
        if output("git", "status", "--porcelain"):
            raise SystemExit("Deploy from a clean checkout.")
        previous = config_path.read_bytes()
        config = json.loads(previous)
        environment = config["services"]["memorygraphmcp"]["environment"]
        endpoint = embedding_endpoint(preloaded_embedding_url) if preloaded_embedding_url else None
        if endpoint:
            environment.update(
                MGMCP_EMBEDDING_BASE_URL=endpoint,
                MGMCP_EMBED_OLLAMA_BASE_URL=endpoint,
                MGMCP_EMBED_AUTO_PULL="false",
            )
        if github_issues:
            environment["MGMCP_GITHUB_ISSUE_TRACKER_REPOSITORY"] = github_issues
        if github_issue_projects:
            trackers = json.loads(environment.get("MGMCP_GITHUB_ISSUE_TRACKERS") or "{}")
            for project, repository in github_issue_projects:
                previous_tracker = trackers.get(project, {})
                if previous_tracker and previous_tracker["repository"].lower() != repository.lower():
                    raise SystemExit("Remove the existing project tracker configuration before changing its repository.")
                trackers[project] = {**previous_tracker, "repository": repository}
            environment["MGMCP_GITHUB_ISSUE_TRACKERS"] = json.dumps(trackers)
        if engineering_environments:
            targets = json.loads(engineering_environments.read_text())
            environment["MGMCP_ENGINEERING_ENVIRONMENTS"] = json.dumps(targets)
        for service, image in build_images(local).items():
            config["services"][service]["image"] = image
        if public_ci:
            repository, project_key, repository_key = public_ci
            config["services"]["memorygraphmcp"]["environment"].update(
                MGMCP_CI_GITHUB_REPOSITORY=repository,
                MGMCP_CI_PROJECT_KEY=project_key,
                MGMCP_CI_REPOSITORY_KEY=repository_key,
                MGMCP_CI_GITHUB_BRANCH="main",
                MGMCP_CI_GITHUB_WORKFLOW="tests.yml",
                MGMCP_CI_GITHUB_READ_TOKEN="",
                MGMCP_CI_IMPORT_WORKFLOW_RESULTS="true",
            )
        if git_revisions() != (local, remote):
            raise SystemExit("Local HEAD or origin/main changed during the build. Sync and rerun.")

        compose = [
            "docker", "compose", "--env-file", "/dev/null", "-p", "memorygraphmcp",
            "-f", str(config_path), "up", "-d", "--no-deps", "--no-build", "--pull", "never",
            *SERVICES,
        ]
        write_config(config_path, (json.dumps(config, indent=2) + "\n").encode())
        try:
            subprocess.run(compose, check=True)
            deadline = time.monotonic() + 45
            while not verified(local, endpoint):
                if time.monotonic() >= deadline:
                    raise RuntimeError("API, UI, embedding endpoint or image revision verification failed.")
                time.sleep(1)
            if not report(*git_revisions()):
                raise RuntimeError("Git and running revisions diverged during deployment.")
        except (Exception, KeyboardInterrupt):
            write_config(config_path, previous)
            subprocess.run(compose, check=True)
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("status", "deploy"))
    parser.add_argument("--compose-file", type=Path, default=DEFAULT_COMPOSE)
    parser.add_argument("--receipt-scope", nargs=2, metavar=("PROJECT_KEY", "REPOSITORY_KEY"),
                        help="Record a verified rollout in the supplied graph project")
    parser.add_argument("--public-ci", nargs=3, metavar=("OWNER/REPO", "PROJECT_KEY", "REPOSITORY_KEY"),
                        help="Configure public Actions polling for the specified project and repository")
    parser.add_argument("--preloaded-embedding-url", type=embedding_endpoint, metavar="URL",
                        help="Use an Ollama server with the configured embedding model already installed")
    parser.add_argument("--github-issues", metavar="OWNER/REPO",
                        help="Enable GitHub Issues sync for the configured tracker project")
    parser.add_argument("--github-issues-project", nargs=2, action="append", metavar=("PROJECT_KEY", "OWNER/REPO"),
                        help="Add a GitHub Issues tracker for a project without changing existing trackers")
    parser.add_argument("--engineering-environments", type=Path,
                        help="Load declared deployment targets from the supplied JSON file")
    args = parser.parse_args()
    if args.command == "status":
        return 0 if report(*git_revisions()) else 1
    deploy(args.compose_file.expanduser().resolve(strict=True), args.public_ci, args.github_issues,
           args.engineering_environments, args.github_issues_project, args.preloaded_embedding_url)
    if args.receipt_scope:
        project, repository = args.receipt_scope
        revision, remote = git_revisions()
        if revision != remote or not verified(revision):
            raise SystemExit("The verified deployment changed before its receipt could be recorded.")
        subprocess.run([
            sys.executable, str(Path(__file__).with_name("collect_deployment_receipt.py")),
            "--project", project, "--repository", repository, "--revision", revision,
            "--environment", "Regular local stack",
            "--component", "MemoryGraphMCP API", SERVICES["memorygraphmcp"][1], "http://127.0.0.1:3100/readyz",
            "--component", "Review UI", SERVICES["review-ui"][1], "http://127.0.0.1:3200/",
        ], check=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
