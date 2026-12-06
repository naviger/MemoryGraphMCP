from __future__ import annotations

from app.domain.models import MemoryDocument
from app.services.access_policy import MemoryActor, MemoryAccessPolicy


def test_actor_can_write_in_same_namespace() -> None:
    actor = MemoryActor(subject="agent-1", roles=["writer"], namespace="platform")
    document = MemoryDocument(
        key="memory-1",
        title="Service note",
        content="Keep tokens private.",
        namespace="platform",
    )

    decision = MemoryAccessPolicy().can_write(actor, document)

    assert decision is True


def test_actor_cannot_write_outside_namespace() -> None:
    actor = MemoryActor(subject="agent-2", roles=["writer"], namespace="security")
    document = MemoryDocument(
        key="memory-2",
        title="Different namespace",
        content="Should not be stored here.",
        namespace="platform",
    )

    decision = MemoryAccessPolicy().can_write(actor, document)

    assert decision is False


def test_sanitizes_secret_like_values() -> None:
    policy = MemoryAccessPolicy()
    document = MemoryDocument(
        key="memory-3",
        title="Token policy",
        content="The API key is sk_test_12345 and the bearer token is Bearer abcdef.",
        namespace="platform",
    )

    sanitized = policy.sanitize_document(document)

    assert "sk_test_12345" not in sanitized.content
    assert "abcdef" not in sanitized.content
    assert "[REDACTED]" in sanitized.content
