from types import SimpleNamespace

from fastapi.testclient import TestClient
import httpx
import pytest

from app.config.settings import Settings


@pytest.mark.parametrize("required", [True, False])
def test_ollama_outage_is_reported_after_startup(application_module, monkeypatch, required):
    settings = Settings(
        _env_file=None, auth_required=False, embedding_provider="ollama",
        embed_auto_pull=True, embed_require_ready=required,
        embedding_model="test-model",
    )
    monkeypatch.setattr(application_module, "build_repository", lambda _: SimpleNamespace(
        ensure_connected=lambda: None, ensure_storage_ready=lambda: None,
    ))
    now = 0.0
    online = True
    requests = []

    def ollama(request):
        requests.append(request.url.path)
        if request.url.path == "/api/pull":
            return httpx.Response(200, json={})
        assert request.url.path == "/api/tags"
        if not online:
            raise httpx.ConnectError("Ollama is offline", request=request)
        return httpx.Response(200, json={"models": [{"name": "test-model:latest"}]})

    original = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda *args, **kwargs: original(
        *args, **kwargs, transport=httpx.MockTransport(ollama),
    ))
    monkeypatch.setattr(application_module, "monotonic", lambda: now)
    with TestClient(application_module.create_application(settings)) as client:
        assert client.get("/readyz").json()["semantic_search_available"] is True
        assert requests == ["/api/pull", "/api/tags"]

        online = False
        now += 60
        response = client.get("/readyz")
        assert response.status_code == (503 if required else 200)
        expected_status = "unavailable" if required else "degraded"
        if not required:
            assert response.json()["semantic_search_available"] is False
        capabilities = client.get("/capabilities").json()
        assert capabilities["embedding"]["status"] == expected_status
        assert capabilities["semantic_search_available"] is False
        assert requests == ["/api/pull", "/api/tags", "/api/tags"]

        online = True
        now += 60
        response = client.get("/readyz")
        assert response.status_code == 200
        assert response.json()["semantic_search_available"] is True
        assert requests == ["/api/pull", "/api/tags", "/api/tags", "/api/tags"]
