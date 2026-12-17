import argparse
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


@pytest.mark.parametrize("value", [
    "ftp://host.docker.internal:11437",
    "http://host.docker.internal",
    "http://user:secret@host.docker.internal:11437",
    "http://host.docker.internal:11437/api",
])
def test_embedding_endpoint_requires_an_origin_without_credentials(value):
    with pytest.raises(argparse.ArgumentTypeError):
        local_deploy.embedding_endpoint(value)


def test_preloaded_embedding_override_preserves_profile_and_other_settings(monkeypatch, tmp_path):
    config = tmp_path / "compose.json"
    base = {
        "MGMCP_EMBEDDING_MODEL": "nomic-embed-text",
        "MGMCP_EMBEDDING_VERSION": "1",
        "MGMCP_RETENTION_OPERATION_MODE": "report_only",
        "MGMCP_EMBEDDING_BASE_URL": "http://mgmcp-ollama-embed:11434",
    }
    config.write_text(json.dumps({"services": {
        "memorygraphmcp": {"environment": base},
        "review-ui": {},
    }}))
    monkeypatch.setattr(local_deploy, "git_revisions", lambda: ("same", "same"))
    monkeypatch.setattr(local_deploy, "output", lambda *args: "main" if args[1] == "branch" else "")
    monkeypatch.setattr(local_deploy, "build_images", lambda _: {"memorygraphmcp": "api", "review-ui": "ui"})
    verified_calls = []
    monkeypatch.setattr(local_deploy, "verified", lambda *args: verified_calls.append(args) or True)
    monkeypatch.setattr(local_deploy, "report", lambda *_: True)
    monkeypatch.setattr(local_deploy.subprocess, "run", lambda *_, **kwargs: None)
    endpoint = "http://host.docker.internal:11437"
    local_deploy.deploy(config, preloaded_embedding_url=endpoint + "/")
    assert verified_calls == [("same", endpoint)]
    environment = json.loads(config.read_text())["services"]["memorygraphmcp"]["environment"]
    assert environment == {
        **base, "MGMCP_EMBEDDING_BASE_URL": endpoint, "MGMCP_EMBED_OLLAMA_BASE_URL": endpoint,
        "MGMCP_EMBED_AUTO_PULL": "false",
    }


def test_preloaded_embedding_must_be_ready_at_the_requested_endpoint(monkeypatch):
    from io import BytesIO

    endpoint = "http://host.docker.internal:11437"
    state = {"embedding.status": "degraded", "embedding.provider_url": endpoint}

    def urlopen(url, **_):
        if url.endswith("/healthz"):
            return BytesIO(json.dumps(state).encode())
        if url.endswith("/readyz"):
            return BytesIO(b'{"status":"ready"}')
        page = BytesIO()
        page.status = 200
        return page

    monkeypatch.setattr(local_deploy, "urlopen", urlopen)
    monkeypatch.setattr(local_deploy, "running_revisions", lambda: {"api": "revision", "ui": "revision"})
    assert not local_deploy.verified("revision", endpoint)
    state["embedding.status"] = "ready"
    assert not local_deploy.verified("revision", "http://host.docker.internal:11438")
    assert local_deploy.verified("revision", endpoint)
