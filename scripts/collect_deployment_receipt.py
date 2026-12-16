"""Verify a running, labeled Compose deployment and record its graph receipt."""

import argparse
from base64 import b64decode
from binascii import Error as Base64Error
from datetime import UTC, datetime
import json
from hashlib import sha256
from pathlib import Path, PurePosixPath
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


def matches_sbom_image(metadata, image_id, image):
    if metadata.get("imageID") == image_id:
        return True
    # Docker may identify an OCI index while Syft catalogs one platform in it.
    if not image or image.get("Id") != image_id:
        return False
    registry_ids = metadata.get("repoDigests")
    if not isinstance(registry_ids, list):
        return False
    index_refs = {ref for ref in image.get("RepoDigests") or [] if ref.endswith("@" + image_id)}
    if not any(isinstance(ref, str) and ref in index_refs for ref in registry_ids):
        return False
    if (metadata.get("os"), metadata.get("architecture")) != (image.get("Os"), image.get("Architecture")):
        return False
    try:
        config = json.loads(b64decode(metadata["config"], validate=True))
        layers = config["rootfs"]["diff_ids"]
    except (Base64Error, KeyError, TypeError, UnicodeError, ValueError):
        return False
    return isinstance(layers, list) and layers == image.get("RootFS", {}).get("Layers")


def read_sbom(path, image_id, image=None):
    """Read Syft's native image SBOM, retaining only package identifiers and source identity."""
    with Path(path).open("rb") as source:
        raw = source.read(64_000_001)
    if len(raw) > 64_000_000:
        raise ValueError("The SBOM exceeds the 64 MB import limit")
    document = json.loads(raw)
    if not isinstance(document, dict):
        raise ValueError("Provide a Syft JSON image SBOM")
    source = document.get("source")
    artifacts = document.get("artifacts")
    if (not isinstance(source, dict) or source.get("type") != "image"
            or not isinstance(source.get("metadata"), dict)
            or not matches_sbom_image(source["metadata"], image_id, image) or not isinstance(artifacts, list)):
        raise ValueError("The SBOM must describe the same image ID as the running container")
    packages = set()
    unidentified = 0
    for item in artifacts:
        purl = item.get("purl") if isinstance(item, dict) else None
        if isinstance(purl, str) and len(purl) <= 500 and re.fullmatch(r"pkg:[a-z0-9.+-]+/[^\s]+", purl):
            packages.add(purl)
        else:
            unidentified += 1
    if len(packages) > 12_000:
        raise ValueError("The SBOM exceeds the 12,000 unique Package URL import limit")
    return {"image_id": image_id, "sbom_sha256": "sha256:" + sha256(raw).hexdigest(),
            "packages": sorted(packages), "unidentified_components": unidentified}


def capture(project, repository, revision, environment, components, sboms=None, sbom_urls=None):
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", revision):
        raise ValueError("Provide a complete Git commit SHA")
    sboms = sboms or {}
    sbom_urls = sbom_urls or {}
    if set(sboms) - {container for _, container, _ in components} or set(sbom_urls) - set(sboms):
        raise ValueError("Each SBOM must identify a selected container and each URL must identify an imported SBOM")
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
        if container in sboms:
            image = inspect("image", snapshot["image_id"])
            inventory = read_sbom(sboms[container], snapshot["image_id"], image)
            if container in sbom_urls:
                inventory["source_url"] = sbom_urls[container]
            snapshot["inventory"] = inventory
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
    parser.add_argument("--sbom", nargs=2, action="append", default=[], metavar=("CONTAINER", "SYFT_JSON"))
    parser.add_argument("--sbom-url", nargs=2, action="append", default=[], metavar=("CONTAINER", "ARTIFACT_URL"))
    parser.add_argument("--graph-container", default="memorygraphmcp")
    args = parser.parse_args()
    sboms, urls = dict(args.sbom), dict(args.sbom_url)
    if len(sboms) != len(args.sbom) or len(urls) != len(args.sbom_url):
        parser.error("Provide at most one SBOM file and URL per container")
    receipt = capture(args.project, args.repository, args.revision, args.environment, args.component, sboms, urls)
    subprocess.run(["docker", "exec", "-i", args.graph_container,
                    "python", "-m", "app.services.record_deployment_receipt"],
                   input=json.dumps(receipt), text=True, check=True)


if __name__ == "__main__":
    main()
