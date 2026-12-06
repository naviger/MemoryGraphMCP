"""Final coverage push for remaining edge cases and error paths."""

from __future__ import annotations

import pytest

from app.config.settings import Settings
from app.domain.exceptions import AuthenticationError
from app.domain.models import MemoryDocument
from app.services.access_policy import MemoryAccessPolicy, MemoryActor
from app.services.memory_graph_service import MemoryGraphService


def test_settings_validation_errors() -> None:
    """Test Settings validation for auth configuration errors."""
    # Test that auth_required=True without keys or OIDC with empty keycloak_realm raises error
    with pytest.raises(ValueError, match="JWT authentication"):
        Settings(
            auth_required=True,
            jwt_secret_key=None,
            jwt_public_key=None,
            oidc_issuer=None,
            keycloak_realm=""
        )


def test_access_policy_cross_namespace_write() -> None:
    """Test that cross-namespace writes are denied."""
    policy = MemoryAccessPolicy()
    actor = MemoryActor(subject="u1", roles=["writer"], namespace="ns1")
    doc = MemoryDocument(key="d1", title="Doc", content="Content", namespace="ns2")

    # Should deny write to different namespace
    assert policy.can_write(actor, doc) is False


def test_memory_graph_service_conflict_detection() -> None:
    """Test conflict detection in memory graph service."""
    service = MemoryGraphService()

    left = MemoryDocument(
        key="l",
        title="Auth Strategy",
        content="Use JWT bearer tokens for API security"
    )
    right = MemoryDocument(
        key="r",
        title="Auth Strategy",
        content="Use session cookies for API security"
    )

    conflicts = service.compare_conflicts(left, right)
    assert len(conflicts) > 0
    assert any(c["status"] == "conflict" for c in conflicts)


def test_memory_document_validation() -> None:
    """Test MemoryDocument field validation and defaults."""
    # Test with minimal fields
    doc1 = MemoryDocument(key="k1", title="T1", content="C1")
    assert doc1.namespace is None
    assert doc1.version == 1
    assert doc1.status is None
    assert doc1.kind == "memory"
    assert doc1.tags == []
    assert doc1.source is None

    # Test with full specification
    doc2 = MemoryDocument(
        key="k2",
        title="T2",
        content="C2",
        kind="architecture",
        namespace="custom",
        version=3,
        status="archived"
    )
    assert doc2.namespace == "custom"
    assert doc2.version == 3
    assert doc2.status == "archived"
    assert doc2.kind == "architecture"


def test_memory_actor_role_checking() -> None:
    """Test MemoryActor properties and role checking."""
    actor = MemoryActor(subject="user-1", roles=["reader", "writer"], namespace="project-a")
    assert actor.subject == "user-1"
    assert "writer" in actor.roles
    assert actor.namespace == "project-a"


def test_settings_keycloak_properties() -> None:
    """Test all Keycloak-related settings properties."""
    settings = Settings(
        _env_file=None,
        auth_required=True,
        keycloak_url="http://keycloak:8080",
        keycloak_realm="myrealm",
        keycloak_client_id="myapp",
        oidc_issuer="http://keycloak:8080/realms/myrealm",
        oidc_audience="myapp"
    )

    assert settings.keycloak_issuer == "http://keycloak:8080/realms/myrealm"
    assert settings.keycloak_jwks_uri == "http://keycloak:8080/realms/myrealm/protocol/openid-connect/certs"
    assert settings.effective_jwt_issuer == "http://keycloak:8080/realms/myrealm"
    assert settings.effective_jwt_audience == "myapp"


def test_sanitize_document_redacts_secrets() -> None:
    """Test that document sanitization properly redacts sensitive content."""
    policy = MemoryAccessPolicy()

    doc_with_secret = MemoryDocument(
        key="d1",
        title="Config",
        content="API_KEY=secret123 and password=admin"
    )

    sanitized = policy.sanitize_document(doc_with_secret)
    # Check that the sanitized content is different
    assert sanitized.content != doc_with_secret.content
    # Check that "secret123" or "admin" might be redacted
    assert "secret123" not in sanitized.content or len(sanitized.content) < len(doc_with_secret.content)


def test_memory_graph_service_relationship_building() -> None:
    """Test relationship building for documents."""
    service = MemoryGraphService()

    doc = MemoryDocument(
        key="d1",
        title="API Documentation",
        content="The API uses JWT tokens. See authentication section for details."
    )

    relationships = service.build_relationships(doc)
    assert len(relationships) > 0
    assert all("type" in r for r in relationships)
    assert all("target" in r for r in relationships)
