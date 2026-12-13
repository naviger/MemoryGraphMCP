"""Verify a running, labeled Compose deployment and record its graph receipt."""

import argparse
from datetime import UTC, datetime
import json
from pathlib import PurePosixPath
import re
import subprocess
from urllib.parse import urlsplit
from urllib.request import urlopen

REVISION_LABEL = "org.opencontainers.image.revision"


def inspect(kind, identifier):
    result, = json.loads(subprocess.check_output(["docker", kind, "inspect", identifier], text=True))
    return result


def verified_container(name, revision):
    container = inspect("container", name)
    image = inspect("image", container["Image"])
    if (not container["State"]["Running"] or image["Id"] != container["Image"]
            or (image["Config"].get("Labels") or {}).get(REVISION_LABEL) != revision
            or (container["Config"].get("Labels") or {}).get(REVISION_LABEL) != revision):
        raise ValueError(f"{name} is not running an image labeled with {revision}")
    workdir = PurePosixPath(container["Config"].get("WorkingDir") or "/")
    for mount in container["Mounts"]:
        target = PurePosixPath(mount["Destination"])
        if target.is_relative_to(workdir) or workdir.is_relative_to(target):
            raise ValueError(f"{name} has a mount that can override files in its image working directory")
    return {"container_id": container["Id"], "image_id": image["Id"]}


def capture(project, repository, revision, environment, components):
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", revision):
        raise ValueError("Provide a complete Git commit SHA")
    snapshots = []
    for component, container, url in components:
        parsed = urlsplit(url)
        if (parsed.scheme not in {"http", "https"} or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}
                or parsed.username is not None or parsed.query or parsed.fragment):
            raise ValueError("Health checks require a loopback HTTP URL without credentials, query, or fragment")
        snapshot = verified_container(container, revision)
        with urlopen(url, timeout=5) as response:
            if response.status != 200 or response.geturl() != url:
                raise ValueError(f"Health check did not return a direct HTTP 200 for {container}")
        snapshots.append((container, {"component": component, "health_url": url, **snapshot}))
    for container, snapshot in snapshots:
        current = verified_container(container, revision)
        if any(snapshot[key] != value for key, value in current.items()):
            raise ValueError(f"{container} changed during verification")
    return {
        "project_key": project, "revision": {"repository_key": repository, "commit": revision},
        "environment": environment, "verified_at": datetime.now(UTC).isoformat(),
        "components": [snapshot for _, snapshot in snapshots],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, help="Project graph key")
    parser.add_argument("--repository", required=True, help="Source repository graph key")
    parser.add_argument("--revision", required=True, help="Full deployed Git commit SHA")
    parser.add_argument("--environment", required=True)
    parser.add_argument("--component", nargs=3, action="append", required=True,
                        metavar=("GRAPH_NAME_OR_KEY", "CONTAINER", "HEALTH_URL"))
    parser.add_argument("--graph-container", default="memorygraphmcp")
    args = parser.parse_args()
    receipt = capture(args.project, args.repository, args.revision, args.environment, args.component)
    subprocess.run(["docker", "exec", "-i", args.graph_container,
                    "python", "-m", "app.services.record_deployment_receipt"],
                   input=json.dumps(receipt), text=True, check=True)


if __name__ == "__main__":
    main()
