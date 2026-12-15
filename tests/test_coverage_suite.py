from __future__ import annotations

import asyncio
from dataclasses import dataclass
from types import SimpleNamespace

import jwt as pyjwt
import pytest

from app.auth.jwt import JWTClaims, JWTVerifier
from app.auth.middleware import BearerTokenMiddleware
from app.config.logging import configure_logging
from app.config.settings import Settings
from app.config.telemetry import configure_telemetry, instrument_fastapi
from app.domain.models import GraphTraversalRequest, MemoryDocument, MemorySearchHit, MemorySearchRequest, RelatedEntity
from app.mcp.prompts.templates import (
    build_arangodb_repository_prompt,
    build_fastapi_service_prompt,
    build_react_component_prompt,
    register_prompts,
)
from app.mcp.resources.catalog import register_resources
from app.mcp.server import build_mcp_server
from app.mcp.tools.search import register_search_tools
from app.repositories.arango_repository import ArangoMemoryRepository
from app.repositories.factory import build_repository
from app.services.access_policy import MemoryAccessPolicy, MemoryActor
from app.services.embeddings import EmbeddingService
from app.services.ingestion_service import MemoryIngestionService
from app.services.knowledge_base import StaticKnowledgeBase
from app.services.memory_graph_service import MemoryGraphService
from app.services.observability import MemoryObservability
from app.services.prompt_builder import (
    build_arangodb_repository_prompt as prompt_repo,
    build_fastapi_service_prompt as prompt_fastapi,
    build_react_component_prompt as prompt_react,
)
from app.services.retrieval_ranker import MemoryRetrievalRanker
from app.services.search_service import MemorySearchService


class DummyRepo:
    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []

    def ensure_storage_ready(self) -> None:
        return None

    def ensure_connected(self) -> None:
        return None

    def write_document(self, document: MemoryDocument) -> MemoryDocument:
        return document

    def read_document(self, key: str) -> MemoryDocument | None:
        return MemoryDocument(key=key, title="Doc", content="Body")

    def search_documents(self, request: MemorySearchRequest) -> list[MemorySearchHit]:
        self.calls.append(("search_documents", request))
        return [MemorySearchHit(document=MemoryDocument(key="m1", title="Result", content="Body"), score=1.0)]

    def semantic_search(self, request: MemorySearchRequest) -> list[MemorySearchHit]:
        self.calls.append(("semantic_search", request))
        return [MemorySearchHit(document=MemoryDocument(key="m2", title="Semantic", content="Body"), score=0.8)]

    def hybrid_search(self, request: MemorySearchRequest) -> list[MemorySearchHit]:
        self.calls.append(("hybrid_search", request))
        return [MemorySearchHit(document=MemoryDocument(key="m3", title="Hybrid", content="Body"), score=0.9)]

    def find_related_entities(self, request: GraphTraversalRequest) -> list[RelatedEntity]:
        self.calls.append(("find_related_entities", request))
        return [RelatedEntity(entity_id="m1", label="Relation", relation="links", depth=request.depth, score=0.7)]


class DummyMCP:
    def __init__(self) -> None:
        self.resources = {}
        self.prompts = {}
        self.tools = {}

    def resource(self, name):
        def decorator(fn):
            self.resources[name] = fn
            return fn
        return decorator

    def prompt(self, fn):
        self.prompts[fn.__name__] = fn
        return fn

    def tool(self, fn):
        self.tools[fn.__name__] = fn
        return fn


@dataclass
class FakeVerifier:
    def verify(self, token: str):
        return SimpleNamespace(model_dump=lambda mode="json": {"sub": token})


def test_settings_aliases_and_validation() -> None:
    settings = Settings(
        auth_required=True,
        keycloak_url="http://localhost:8080",
        keycloak_realm="naviger",
        keycloak_client_id="memorygraphmcp",
        oidc_issuer="http://localhost:8080/realms/naviger",
        oidc_audience="memorygraphmcp",
    )
    assert settings.keycloak_jwks_uri.endswith("certs")
    assert settings.effective_jwt_audience == "memorygraphmcp"
    assert settings.mcp_mount_path == "/mcp"
    normalized = Settings(_env_file=None, auth_required=False, mcp_mount_path="mcp")
    assert normalized.mcp_mount_path == "/mcp"
    assert Settings(auth_required=False).auth_required is False


def test_jwt_verifier_hs256_and_oidc(monkeypatch) -> None:
    token = pyjwt.encode({"sub": "agent-1", "aud": "MemoryGraphMCP"}, "super-secret", algorithm="HS256")
    claims = JWTVerifier(Settings(auth_required=False, jwt_secret_key="super-secret", jwt_algorithm="HS256", jwt_audience="MemoryGraphMCP")).verify(token)
    assert claims.subject == "agent-1"
    assert claims.audience == ["MemoryGraphMCP"]

    class FakeSigningKey:
        key = "public-key"
        algorithm = "RS256"

    class FakeJWKClient:
        def __init__(self, url: str) -> None:
            assert url.endswith("certs")

        def get_signing_key_from_jwt(self, token_str: str) -> FakeSigningKey:
            assert token_str == "oidc-token"
            return FakeSigningKey()

    def fake_decode(token_str: str, key: str, algorithms: list[str], audience: str | None, issuer: str | None, options: dict[str, object]):
        assert token_str == "oidc-token"
        assert key == "public-key"
        assert algorithms == ["RS256"]
        assert audience == "memorygraphmcp"
        assert issuer == "http://localhost:8080/realms/naviger"
        return {"sub": "alice", "aud": audience, "iss": issuer}

    monkeypatch.setattr("app.auth.jwt.jwt.PyJWKClient", FakeJWKClient)
    monkeypatch.setattr("app.auth.jwt.jwt.decode", fake_decode)
    oidc_settings = Settings(
        auth_required=True,
        keycloak_url="http://localhost:8080",
        keycloak_realm="naviger",
        keycloak_client_id="memorygraphmcp",
        oidc_issuer="http://localhost:8080/realms/naviger",
        oidc_audience="memorygraphmcp",
    )
    oidc_claims = JWTVerifier(oidc_settings).verify("oidc-token")
    assert oidc_claims.subject == "alice"
    assert oidc_claims.audience == ["memorygraphmcp"]

    with pytest.raises(Exception):
        JWTVerifier(Settings(auth_required=False)).verify("bad-token")


@pytest.mark.asyncio
async def test_bearer_middleware_paths() -> None:
    async def app(scope, receive, send):
        return None

    valid_verifier = FakeVerifier()
    middleware = BearerTokenMiddleware(app, verifier=valid_verifier, protected_prefix="/mcp")

    valid_scope = {"type": "http", "path": "/mcp/tools", "headers": [(b"authorization", b"Bearer signed-token")], "state": {}}
    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    sent = []
    async def send(message):
        sent.append(message)

    await middleware(valid_scope, receive, send)
    assert valid_scope["state"]["auth_claims"]["sub"] == "signed-token"

    await middleware({"type": "http", "path": "/healthz", "headers": []}, receive, send)
    await middleware({"type": "websocket", "path": "/mcp"}, receive, send)

    class FailingVerifier:
        def verify(self, token: str):
            raise Exception("bad")

    failed = BearerTokenMiddleware(app, verifier=FailingVerifier(), protected_prefix="/mcp")
    failed_scope = {"type": "http", "path": "/mcp/tools", "headers": [(b"authorization", b"Bearer bad-token")]}
    try:
        await failed(failed_scope, receive, send)
    except Exception:
        pass


def test_logging_and_telemetry() -> None:
    settings = Settings(auth_required=False, log_level="DEBUG", otel_exporter_otlp_endpoint="http://localhost:4318/v1/traces")
    configure_logging(settings)
    import app.config.telemetry as telemetry

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(telemetry.trace, "set_tracer_provider", lambda provider: None)
    monkeypatch.setattr(telemetry, "TracerProvider", lambda resource: SimpleNamespace(resource=resource, add_span_processor=lambda sp: None))
    monkeypatch.setattr(telemetry, "OTLPSpanExporter", lambda endpoint: SimpleNamespace(endpoint=endpoint))
    monkeypatch.setattr(telemetry, "BatchSpanProcessor", lambda exporter: SimpleNamespace(exporter=exporter))
    monkeypatch.setattr(telemetry.FastAPIInstrumentor, "instrument_app", lambda self, app: None)
    try:
        configure_telemetry(settings)
        instrument_fastapi(object())
    finally:
        monkeypatch.undo()

    settings2 = Settings(auth_required=False)
    configure_telemetry(settings2)


def test_main_app_factory_and_health_routes(monkeypatch, application_module) -> None:
    class Repo:
        def ensure_storage_ready(self):
            return None
        def ensure_connected(self):
            return None

    repo = Repo()
    monkeypatch.setattr("app.main.build_repository", lambda settings: repo)
    monkeypatch.setattr("app.main.configure_logging", lambda settings: None)
    monkeypatch.setattr("app.main.configure_telemetry", lambda settings: None)
    monkeypatch.setattr("app.main.instrument_fastapi", lambda app: None)

    settings = Settings(auth_required=False, http_host="127.0.0.1", http_port=8765)
    app = application_module.create_application(settings)
    assert any(getattr(route, "path", None) == "/healthz" for route in app.router.routes)
    assert any(getattr(route, "path", None) == "/readyz" for route in app.router.routes)

    async def run_lifespan():
        async with app.router.lifespan_context(app):
            pass

    asyncio.run(run_lifespan())

    monkeypatch.setattr("app.main.get_settings", lambda: settings)
    monkeypatch.setattr("app.main.uvicorn.run", lambda *args, **kwargs: None)
    application_module.main()


def test_mcp_component_registration_and_server_build(monkeypatch) -> None:
    class DummyService:
        async def search_memory(self, **kwargs):
            return [MemorySearchHit(document=MemoryDocument(key="k1", title="Title", content="Body"), score=1.0)]

    kb = StaticKnowledgeBase()
    server = DummyMCP()
    register_resources(server, kb)
    register_prompts(server)
    register_search_tools(server, DummyService())
    assert server.resources["memory://architecture"]() == kb.architecture_markdown()
    assert "FastAPI" in server.prompts["generate_fastapi_service"]("Svc", "Expose API")
    assert "search_memory" in server.tools

    built = build_mcp_server(Settings(auth_required=False), DummyService(), kb)
    assert built is not None


def test_repository_factory_and_arango_repository_paths() -> None:
    settings = Settings(auth_required=False, arango_url="http://localhost:8530", arango_database="architecture", arango_username="architect", arango_password="pw")
    repo = build_repository(settings)
    assert isinstance(repo, ArangoMemoryRepository)
    assert repo._config.password == "pw"

    class FakeCollection:
        def __init__(self):
            self.docs = {}
        def insert(self, document, return_new=False, **kwargs):
            payload = {**document, "_key": document.get("_key", "generated")}
            self.docs[payload["_key"]] = payload
            return {"new": payload} if return_new else payload
        def get(self, key):
            return self.docs.get(key)
        def has(self, key):
            return key in self.docs

    class FakeAQL:
        def __init__(self, rows):
            self.rows = rows
        def execute(self, query, bind_vars=None):
            return [dict(row) for row in self.rows]

    class FakeDB:
        def __init__(self):
            self.collections = {"memory_documents": FakeCollection(), "memory_edges": FakeCollection(), "memory_vectors": FakeCollection()}
            self.views = {"memory_search": True, "memory_vectors_view": True}
            self.created_collections = []
            self.created_views = []
            self.aql = FakeAQL([
                {"score": 0.9, "key": "m1", "kind": "architecture", "title": "Auth", "content": "JWT flow", "tags": ["security"], "source": "internal"},
            ])
        def properties(self):
            return None
        def begin_transaction(self, **_):
            return self
        def commit_transaction(self):
            pass
        def has_collection(self, name):
            return name in self.collections
        def has_view(self, name):
            return name in self.views
        def collection(self, name):
            return self.collections[name]
        def create_collection(self, name, edge=False):
            self.created_collections.append((name, edge))
            self.collections[name] = FakeCollection()
            return self.collections[name]
        def create_arangosearch_view(self, name, properties):
            self.created_views.append((name, properties))
            self.views[name] = True
            return {"name": name, "properties": properties}

    fake_db = FakeDB()
    repo.__dict__["database"] = fake_db
    repo.ensure_connected(); repo.ensure_storage_ready()

    doc = MemoryDocument(key="m1", title="Auth", content="JWT token validation", source="internal", tags=["security"])
    written = repo.write_document(doc)
    loaded = repo.read_document("m1")
    assert written.key == "m1"
    assert loaded is not None and loaded.title == "Auth"
    hits = repo.search_documents(MemorySearchRequest(query="jwt", limit=5, kinds=["architecture"]))
    assert hits[0].score == 0.9

    embedding_search = repo.semantic_search(MemorySearchRequest(query="jwt", limit=5, embedding=[0.1, 0.2], kinds=["architecture"]))
    assert embedding_search[0].score == 0.9
    fake_db.aql.execute = lambda query, bind_vars=None: [{"entity_id": "m1", "label": "JWT", "relation": "links", "depth": 2, "score": 0.8, "metadata": {"kind": "architecture"}}]
    related = repo.find_related_entities(GraphTraversalRequest(seed_entity_id="m1", depth=2, limit=10))
    assert related[0].entity_id == "m1"

    repo.search_documents = lambda request: [MemorySearchHit(document=MemoryDocument(key="x", title="A", content="JWT"), score=0.7, retrieval_mode="lexical")]
    repo.semantic_search = lambda request: [MemorySearchHit(document=MemoryDocument(key="y", title="B", content="JWT"), score=0.5, retrieval_mode="semantic")]
    hybrid = repo.hybrid_search(MemorySearchRequest(query="jwt", limit=5, embedding=[0.1]))
    assert hybrid[0].score == pytest.approx(0.315)
    assert repo._row_to_hit({"score": 0.42, "key": "m3", "kind": "memory", "title": "Note", "content": "text"}).score == 0.42


def test_service_layer_and_policy_paths() -> None:
    kb = StaticKnowledgeBase()
    assert "Architecture" in kb.architecture_markdown()
    assert "design language" in kb.design_language_markdown().lower()
    assert "JWT bearer" in kb.security_markdown()
    assert "Domain Model" in kb.domain_model_markdown()

    repo = DummyRepo()
    service = MemorySearchService(repo, embedding_service=EmbeddingService.default(dimension=1))
    result = asyncio.run(service.search_architecture("jwt", limit=3))
    assert result[0].document.title == "Result"
    assert asyncio.run(service.search_memory("jwt", limit=2, tags=["x"]))[0].document.title == "Result"
    assert asyncio.run(service.semantic_search("jwt", limit=2, embedding=[0.1]))[0].document.title == "Semantic"
    assert asyncio.run(service.hybrid_search("jwt", limit=2, embedding=[0.1]))[0].document.title == "Hybrid"
    assert asyncio.run(service.find_related_entities("m1", depth=2, limit=5))[0].entity_id == "m1"

    doc = MemoryDocument(key="m", title="Auth", content="Use JWT bearer tokens and secrets should be redacted.", namespace="platform")
    policy = MemoryAccessPolicy()
    actor = MemoryActor(subject="u1", roles=["writer"], namespace="platform")
    assert policy.can_write(actor, doc) is True
    assert policy.sanitize_document(doc).content != doc.content
    assert policy.sanitize_document(MemoryDocument(key="m2", title="Plain", content="No secrets here", namespace="platform")).content == "No secrets here"

    ingestion = MemoryIngestionService(repo)
    ingested = asyncio.run(ingestion.ingest_memory(doc))
    assert ingested.namespace == "platform"
    assert ingested.status == "active"

    ranker = MemoryRetrievalRanker()
    hits = [
        MemorySearchHit(document=MemoryDocument(key="a", title="Token auth", content="token", source="internal", metadata={"freshness_score": 0.9, "trust_score": 0.8}), score=0.6),
        MemorySearchHit(document=MemoryDocument(key="b", title="General", content="other", source="external", metadata={"freshness_score": 0.1, "trust_score": 0.2}), score=0.5),
    ]
    ranked = ranker.rank("token auth", hits)
    assert ranked[0].document.key == "a"

    graph = MemoryGraphService()
    assert graph.build_relationships(MemoryDocument(key="g", title="JWT note", content="No special links."))[0]["type"] == "references"
    assert graph.compare_conflicts(
        MemoryDocument(key="l", title="Auth", content="Use JWT bearer tokens."),
        MemoryDocument(key="r", title="Auth", content="Use session cookies."),
    )[0]["status"] == "conflict"

    observability = MemoryObservability()
    observability.record_success("search", 0.1)
    observability.record_failure("search", "timeout")
    observability.set_ready(True)
    snapshot = observability.snapshot()
    assert snapshot["search"]["success_count"] == 1
    assert observability.readiness_status() == "ready"


def test_prompt_helpers_and_builders() -> None:
    assert "FastAPI" in prompt_fastapi("Svc", "Expose API")
    assert "React" in prompt_react("Card", "Display card")
    assert "ArangoDB" in prompt_repo("Repo", "MemoryDocument")
    assert "ArangoDB" in build_arangodb_repository_prompt("Repo", "MemoryDocument")
    assert "FastAPI" in build_fastapi_service_prompt("Svc", "Expose API")
    assert "React" in build_react_component_prompt("Card", "Display card")


def test_keycloak_default_values_and_startup_script() -> None:
    settings = Settings(_env_file=None, auth_required=True, keycloak_url="http://localhost:8080", keycloak_realm="naviger", keycloak_client_id="memorygraphmcp")
    assert settings.keycloak_issuer == "http://localhost:8080/realms/naviger"
    assert settings.effective_jwt_audience == "memorygraphmcp"

    script = __import__("pathlib").Path(__file__).resolve().parents[1] / "scripts" / "start_mcp.sh"
    text = script.read_text()
    assert "KEYCLOAK_REALM" in text and "ARANGO_HOST" in text
    assert "MGMCP_OIDC_ISSUER" in text and "MGMCP_ARANGO_DATABASE" in text
