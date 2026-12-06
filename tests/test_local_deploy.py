import json
import subprocess

import pytest

from scripts import local_deploy


def test_deploy_rejects_a_checkout_behind_main(monkeypatch, tmp_path):
    monkeypatch.setattr(local_deploy, "git_revisions", lambda: ("local", "remote"))
    monkeypatch.setattr(local_deploy, "output", lambda *_: "main")
    with pytest.raises(SystemExit, match="fast-forwarding"):
        local_deploy.deploy(tmp_path / "compose.json")


def test_deploy_restores_previous_configuration_on_start_failure(monkeypatch, tmp_path):
    config = tmp_path / "compose.json"
    original = {"services": {
        "memorygraphmcp": {"image": "previous-api", "environment": {"MODE": "local"}},
        "review-ui": {"image": "previous-ui"},
    }}
    config.write_text(json.dumps(original))
    monkeypatch.setattr(local_deploy, "git_revisions", lambda: ("same", "same"))
    monkeypatch.setattr(
        local_deploy, "output", lambda *args: "main" if args[1] == "branch" else ""
    )
    monkeypatch.setattr(
        local_deploy, "build_images",
        lambda _: {"memorygraphmcp": "new-api", "review-ui": "new-ui"},
    )
    applied = []

    def compose(command, *, check):
        assert check and "--no-deps" in command and "--no-build" in command
        applied.append(json.loads(config.read_text()))
        if len(applied) == 1:
            raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(local_deploy.subprocess, "run", compose)
    with pytest.raises(subprocess.CalledProcessError):
        local_deploy.deploy(config)

    assert applied[0]["services"]["memorygraphmcp"] == {
        "image": "new-api", "environment": {"MODE": "local"},
    }
    assert applied[0]["services"]["review-ui"]["image"] == "new-ui"
    assert applied[1] == original
    assert json.loads(config.read_text()) == original
