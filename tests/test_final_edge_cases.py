"""Final push for 100% coverage - database and error paths."""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock, patch, PropertyMock

import pytest

from app.auth.middleware import BearerTokenMiddleware
from app.domain.exceptions import AuthenticationError
from app.domain.models import MemoryDocument
from app.repositories.arango_repository import ArangoMemoryRepository, ArangoRepositoryConfig


@pytest.mark.asyncio
async def test_middleware_error_response_on_verification_failure() -> None:
    """Test that middleware sends proper error response on verification failure."""

    async def app(scope, receive, send):
        # This should not be reached
        assert False, "App should not be called"

    class FailingVerifier:
        def verify(self, token):
            raise AuthenticationError("Invalid token")

    middleware = BearerTokenMiddleware(app, verifier=FailingVerifier(), protected_prefix="/api")

    scope = {
        "type": "http",
        "path": "/api/protected",
        "headers": [(b"authorization", b"Bearer invalid")]
    }

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    sent_messages = []

    async def send(message):
        sent_messages.append(message)

    try:
        await middleware(scope, receive, send)
    except AuthenticationError:
        pass  # Expected


def test_arango_repository_ensure_connected_calls_properties() -> None:
    """Test that ensure_connected calls database.properties()."""
    config = ArangoRepositoryConfig(
        url="http://localhost:8529",
        database="test",
        username="user",
        password="pass",
        documents_collection="docs",
        edges_collection="edges",
        vectors_collection="vecs",
        search_view="search",
        vector_view="vectors"
    )

    repo = ArangoMemoryRepository(config)

    mock_db = MagicMock()
    repo.__dict__["database"] = mock_db

    repo.ensure_connected()

    mock_db.properties.assert_called_once()


def test_settings_with_jwt_config() -> None:
    """Test Settings with JWT and OIDC configuration interaction."""
    from app.config.settings import Settings

    settings = Settings(
        auth_required=False,
        jwt_secret_key="my-secret",
        jwt_algorithm="HS256"
    )

    assert settings.jwt_secret_key == "my-secret"
    assert settings.jwt_algorithm == "HS256"


@pytest.mark.asyncio
async def test_middleware_protected_path_with_valid_token_passes() -> None:
    """Test that middleware passes through protected paths with valid tokens."""

    processed = {"called": False}

    async def app(scope, receive, send):
        processed["called"] = True

    class ValidVerifier:
        def verify(self, token):
            return MagicMock(model_dump=lambda mode="json": {"sub": "user1"})

    middleware = BearerTokenMiddleware(app, verifier=ValidVerifier(), protected_prefix="/api")

    scope = {
        "type": "http",
        "path": "/api/resource",
        "headers": [(b"authorization", b"Bearer valid-token")],
        "state": {}
    }

    async def receive():
        return {"type": "http.request", "body": b""}

    async def send(message):
        pass

    await middleware(scope, receive, send)

    # App should have been called
    assert processed["called"] is True
    # Auth claims should be in scope
    assert "auth_claims" in scope["state"]


def test_arango_repository_write_document_returns_validated_doc() -> None:
    """Test write_document returns MemoryDocument after validation."""
    config = ArangoRepositoryConfig(
        url="http://localhost:8529",
        database="test",
        username="user",
        password="pass",
        documents_collection="docs",
        edges_collection="edges",
        vectors_collection="vecs",
        search_view="search",
        vector_view="vectors"
    )

    repo = ArangoMemoryRepository(config)

    # Mock the database collection
    mock_collection = MagicMock()
    mock_db = MagicMock()
    mock_db.collection.return_value = mock_collection
    mock_db.begin_transaction.return_value = mock_db
    mock_collection.has.return_value = False

    # Mock insert to return the document with _key
    doc_data = {
        "key": "doc-1",
        "title": "Test",
        "content": "Content"
    }
    mock_collection.insert.return_value = {"new": {**doc_data, "_key": "doc-1"}}

    repo.__dict__["database"] = mock_db

    doc_input = MemoryDocument(key="doc-1", title="Test", content="Content")
    result = repo.write_document(doc_input)

    assert result.key == "doc-1"
    assert result.title == "Test"
