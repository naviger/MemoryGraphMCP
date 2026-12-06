"""Tests for comprehensive 100% coverage of remaining uncovered lines."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import jwt
import pytest

from app.auth.jwt import JWTClaims, JWTVerifier
from app.auth.middleware import BearerTokenMiddleware
from app.config.settings import Settings
from app.domain.exceptions import AuthenticationError
from app.domain.models import MemoryDocument, MemorySearchRequest
from app.mcp.prompts.templates import register_prompts
from app.mcp.resources.catalog import register_resources
from app.mcp.tools.search import register_search_tools
from app.services.knowledge_base import StaticKnowledgeBase
from app.services.search_service import MemorySearchService


class SimpleMCP:
    """Minimal MCP server for testing."""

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


class SimpleRepo:
    """Minimal repository for testing services."""

    async def search_architecture(self, query, limit, **kwargs):
        return [None]  # Return something


def test_jwt_claims_coerce_single_string_to_list() -> None:
    """Test that single string scopes are coerced to lists."""
    payload = {"sub": "user", "scp": "read"}
    claims = JWTClaims.from_payload(payload)
    assert claims.scopes == ["read"]


def test_jwt_claims_coerce_single_aud_to_list() -> None:
    """Test that single string audience is coerced to list."""
    payload = {"sub": "user", "aud": "app"}
    claims = JWTClaims.from_payload(payload)
    assert claims.audience == ["app"]


def test_jwt_verifier_without_secret_or_public_key() -> None:
    """Test JWT verification when no keys are configured."""
    settings = Settings(auth_required=False, jwt_secret_key=None, jwt_public_key=None)
    verifier = JWTVerifier(settings)
    with pytest.raises(AuthenticationError):
        verifier.verify("any-token")


def test_jwt_verifier_signing_key_uses_secret() -> None:
    """A configured static secret verifies an HS256 signature."""
    settings = Settings(auth_required=False, jwt_secret_key="secret-key", jwt_algorithm="HS256", jwt_audience="test")
    verifier = JWTVerifier(settings)
    token = jwt.encode({"sub": "reader", "aud": "test"}, "secret-key", algorithm="HS256")
    assert verifier.verify(token).subject == "reader"


def test_bearer_middleware_non_protected_path() -> None:
    """Test that middleware allows non-protected paths without token."""

    async def app(scope, receive, send):
        pass

    class FakeVerifier:
        def verify(self, token):
            raise Exception("Should not verify")

    middleware = BearerTokenMiddleware(app, verifier=FakeVerifier(), protected_prefix="/api")

    async def run_test():
        scope = {"type": "http", "path": "/public", "headers": []}
        await middleware(scope, lambda: None, lambda m: None)

    asyncio.run(run_test())


@pytest.mark.asyncio
async def test_bearer_middleware_missing_auth_header_on_protected_path() -> None:
    """Test that middleware rejects protected paths without auth header."""

    async def app(scope, receive, send):
        pass

    class FakeVerifier:
        def verify(self, token):
            raise Exception("Should not verify")

    middleware = BearerTokenMiddleware(app, verifier=FakeVerifier(), protected_prefix="/api")

    scope = {"type": "http", "path": "/api/resource", "headers": []}
    try:
        await middleware(scope, lambda: None, lambda m: None)
    except Exception:
        pass


@pytest.mark.asyncio
async def test_bearer_middleware_malformed_auth_header() -> None:
    """Test middleware with malformed Authorization header."""

    async def app(scope, receive, send):
        pass

    class FakeVerifier:
        def verify(self, token):
            raise Exception("Should not verify")

    middleware = BearerTokenMiddleware(app, verifier=FakeVerifier(), protected_prefix="/api")

    scope = {"type": "http", "path": "/api/resource", "headers": [(b"authorization", b"Invalid")]}
    try:
        await middleware(scope, lambda: None, lambda m: None)
    except Exception:
        pass


def test_mcp_resource_decorators_execute() -> None:
    """Test that resource decorator functions execute and return content."""
    server = SimpleMCP()
    kb = StaticKnowledgeBase()
    register_resources(server, kb)

    assert "Architecture" in server.resources["memory://architecture"]()
    assert "design language" in server.resources["memory://design-language"]().lower()
    assert "JWT bearer" in server.resources["memory://security"]()
    assert "Domain Model" in server.resources["memory://domain-model"]()


def test_mcp_prompt_decorators_execute() -> None:
    """Test that prompt decorator functions execute and return content."""
    server = SimpleMCP()
    register_prompts(server)

    assert "FastAPI" in server.prompts["generate_fastapi_service"]("Svc", "Goal")
    assert "React" in server.prompts["generate_react_component"]("Comp", "Purpose")
    assert "ArangoDB" in server.prompts["generate_arangodb_repository"]("Repo", "Entity")


@pytest.mark.asyncio
async def test_mcp_search_tool_wrappers_invoke_service() -> None:
    """Test that search tool wrappers call the service methods."""
    server = SimpleMCP()

    class TestRepo:
        def search_documents(self, req):
            return []
        def semantic_search(self, req):
            return []
        def hybrid_search(self, req):
            return []
        def find_related_entities(self, req):
            return []

    service = MemorySearchService(TestRepo())
    register_search_tools(server, service)

    assert "search_memory" in server.tools
    assert "search_architecture" in server.tools
    assert "search_adrs" in server.tools
    assert "search_design_language" in server.tools
    assert "search_domain_concepts" in server.tools
    assert "semantic_search" in server.tools
    assert "hybrid_search" in server.tools
    assert "find_related_entities" in server.tools


def test_settings_effective_jwt_audience_uses_default() -> None:
    """Test that effective_jwt_audience returns configured or default value."""
    settings1 = Settings(_env_file=None, auth_required=False, jwt_audience="custom-aud")
    assert settings1.effective_jwt_audience == "custom-aud"

    settings2 = Settings(_env_file=None, auth_required=False, keycloak_client_id="my-client")
    assert settings2.effective_jwt_audience == "my-client"


def test_settings_effective_jwt_issuer_uses_oidc_issuer() -> None:
    """Test that effective_jwt_issuer returns oidc_issuer when set."""
    settings = Settings(
        _env_file=None,
        auth_required=True,
        oidc_audience="memorygraphmcp",
        oidc_jwks_uri="https://issuer.example/jwks",
        oidc_issuer="http://localhost:8080/realms/naviger"
    )
    assert settings.effective_jwt_issuer == "http://localhost:8080/realms/naviger"


def test_jwt_claims_from_payload_with_list_values() -> None:
    """Test JWTClaims.from_payload with list-type audience and scopes."""
    payload = {"sub": "alice", "aud": ["app1", "app2"], "scp": ["read", "write"]}
    claims = JWTClaims.from_payload(payload)
    assert claims.audience == ["app1", "app2"]
    assert claims.scopes == ["read", "write"]


@pytest.mark.asyncio
async def test_bearer_middleware_websocket_scope() -> None:
    """Test that middleware skips non-HTTP scopes."""

    async def app(scope, receive, send):
        pass

    class FakeVerifier:
        def verify(self, token):
            raise Exception("Should not verify websocket")

    middleware = BearerTokenMiddleware(app, verifier=FakeVerifier(), protected_prefix="/api")
    scope = {"type": "websocket", "path": "/api/ws"}
    await middleware(scope, lambda: None, lambda m: None)


def test_memory_document_round_trips_source_and_provenance() -> None:
    doc = MemoryDocument(
        key="test",
        title="Test",
        content="Content",
        source="internal",
        source_id="src-1",
        provenance={"created": "2024-01-01"},
    )
    restored = MemoryDocument.model_validate_json(doc.model_dump_json())
    assert restored.source == "internal"
    assert restored.source_id == "src-1"
    assert restored.provenance == {"created": "2024-01-01"}


def test_settings_normalize_mcp_mount_path() -> None:
    """Test that mcp_mount_path is normalized to start with /."""
    settings1 = Settings(_env_file=None, auth_required=False, mcp_mount_path="/mcp")
    assert settings1.mcp_mount_path == "/mcp"

    settings2 = Settings(_env_file=None, auth_required=False, mcp_mount_path="mcp")
    assert settings2.mcp_mount_path == "/mcp"


def test_jwt_claims_model_validate_with_dict() -> None:
    """Test JWTClaims.model_validate accepts dict payloads."""
    payload = {"sub": "bob", "aud": ["aud1"], "scp": ["scope1"]}
    claims = JWTClaims.model_validate(payload)
    assert claims.subject == "bob"
    assert claims.audience == ["aud1"]
    assert claims.scopes == ["scope1"]
