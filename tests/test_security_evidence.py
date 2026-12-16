import json
from base64 import b64encode
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.domain.architecture import Deployment, DeploymentComponentReceipt
from app.domain.delivery_evidence import ProjectDeliveryEvidence
from app.domain.project_changes import ChangeRepository
from app.domain.security_evidence import POLICY_PATH, SecurityPolicy
from app.services.project_changes import ProjectChangesService
from app.services.security_evidence import package_exposure
from scripts.collect_deployment_receipt import read_sbom

IMAGE = "sha256:" + "b" * 64


def test_policy_guidance_and_expired_exception_use_changed_paths():
    policy = SecurityPolicy.model_validate_json(Path(POLICY_PATH).read_text())
    raw = policy.model_dump(mode="json")
    raw["decisions"].append({
        "id": "temporary-registry-exception",
        "paths": ["uv.lock"],
        "decision": "Temporarily approve the mirror",
        "rationale": "Migration window",
        "owner": "Release engineering",
        "approval_url": "https://example.org/decision/1",
        "effective_on": "2026-12-01",
        "expires_on": "2026-12-15",
    })
    service = ProjectChangesService.__new__(ProjectChangesService)
    test = policy.rules[0].tests[0]
    run = SimpleNamespace(
        named_tests=[SimpleNamespace(name=test, status="passed", source_path="tests/example.py", evidence_url=None)],
        failures=[], evidence_url="https://example.org/run/1",
    )
    evidence = service._security_evidence(
        (json.dumps(raw), "https://example.org/policy"), ["uv.lock", "app/auth/check.py"], run, True, date(2026, 12, 15),
    )
    assert evidence.status == "available"
    assert [rule.id for rule in evidence.rules] == ["project-boundaries"]
    assert [test.status for test in evidence.rules[0].test_evidence] == ["passed", "not_reported"]
    assert {item.id: item.status for item in evidence.decisions} == {
        "locked-python-dependencies": "active", "temporary-registry-exception": "expired",
    }
    missing = service._security_evidence((json.dumps(raw), None), ["app/auth/check.py"], None, False, date(2026, 12, 15))
    assert [test.status for test in missing.rules[0].test_evidence] == ["no_exact_run", "no_exact_run"]
    assert not missing.decisions and not missing.files_complete
    assert service._security_evidence(("invalid", None), [], None, False, date(2026, 12, 15)).status == "invalid"


def test_sbom_import_matches_image_and_reports_unknown_components(tmp_path):
    sbom = tmp_path / "sbom.json"
    sbom.write_text(json.dumps({
        "source": {"type": "image", "metadata": {"imageID": IMAGE}},
        "artifacts": [{"purl": "pkg:pypi/fastapi@1.0"}, {"purl": ""}],
    }))
    with pytest.raises(ValueError, match="same image ID"):
        read_sbom(sbom, "sha256:" + "c" * 64)
    inventory = read_sbom(sbom, IMAGE)
    assert inventory["unidentified_components"] == 1
    common = dict(component_key="api", container_id="a" * 64, image_id=IMAGE,
                  health_url="http://127.0.0.1/health")
    with pytest.raises(ValueError, match="receipt image"):
        DeploymentComponentReceipt(**{**common, "image_id": "sha256:" + "c" * 64}, inventory=inventory)
    deployment = Deployment(
        key="release", name="Release", project_key="sample", environment="Test",
        revision={"repository_key": "repo", "commit": "f" * 40}, verified_at="2026-12-15T00:00:00Z",
        component_receipts=[DeploymentComponentReceipt(**common, inventory=inventory)],
    )
    receipt = {"deployment": deployment, "ci_status": "missing"}
    delivery = ProjectDeliveryEvidence(
        components=[{"key": "api", "name": "API", "receipts": [receipt]}, {"key": "ui", "name": "UI"}],
        unassigned=[], unassigned_count=0,
    )
    assert [row.status for row in package_exposure("sample", delivery, "pkg:pypi/fastapi")] == [
        "present", "missing_receipt",
    ]
    assert [row.status for row in package_exposure("sample", delivery, "pkg:pypi/fastapi@2.0")] == [
        "incomplete", "missing_receipt",
    ]


async def test_agent_guidance_fetches_policy_from_linked_repository_at_exact_commit(monkeypatch):
    commit = "d" * 40
    class Graph:
        def change_test_runs(self, project, repository, commits):
            assert (project, repository, commits) == ("sample", "repo", [commit])
            return {}

    async def repository(project, key):
        assert (project, key) == ("sample", "repo")
        return ChangeRepository(key=key, name="Sample repo", github="owner/repo")

    async def read(slug, revision, paths, token):
        assert (slug, revision, paths) == ("owner/repo", commit, [POLICY_PATH])
        return {POLICY_PATH: Path(POLICY_PATH).read_text()}

    service = ProjectChangesService(SimpleNamespace(github_change_repositories="", ci_github_read_token=None), Graph())
    monkeypatch.setattr(service, "_review_repository", repository)
    monkeypatch.setattr("app.services.project_changes.read_published_sources", read)
    evidence = await service.security_guidance("sample", "repo", commit, [POLICY_PATH, "app/auth/scope.py"])
    assert evidence.source_url == f"https://github.com/owner/repo/blob/{commit}/{POLICY_PATH}"
    assert evidence.policy_changed and not evidence.files_complete
    assert [row.id for row in evidence.rules] == ["project-boundaries"]


def test_docker_oci_index_sbom_requires_matching_platform_and_layers(tmp_path):
    sbom = tmp_path / "index.json"
    layer = "sha256:" + "3" * 64
    registry = "sample@" + IMAGE
    metadata = {
        "imageID": "sha256:" + "4" * 64,
        "repoDigests": [registry], "os": "linux", "architecture": "arm64",
        "config": b64encode(json.dumps({"rootfs": {"diff_ids": [layer]}}).encode()).decode(),
    }
    sbom.write_text(json.dumps({"source": {"type": "image", "metadata": metadata}, "artifacts": []}))
    image = {"Id": IMAGE, "RepoDigests": [registry], "Os": "linux", "Architecture": "arm64",
             "RootFS": {"Layers": [layer]}}
    assert read_sbom(sbom, IMAGE, image)["image_id"] == IMAGE
    for change in ({"Architecture": "amd64"}, {"RepoDigests": []}, {"RootFS": {"Layers": []}}):
        with pytest.raises(ValueError, match="same image ID"):
            read_sbom(sbom, IMAGE, {**image, **change})
