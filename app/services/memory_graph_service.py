from __future__ import annotations

from app.domain.models import MemoryDocument


class MemoryGraphService:
    def build_relationships(self, document: MemoryDocument) -> list[dict[str, str]]:
        content = document.content.lower()
        relationships: list[dict[str, str]] = []

        if "jwt" in content:
            relationships.append({"type": "depends_on", "target": "jwt-authentication", "details": "JWT validation is relevant to this memory"})
        if "namespace" in content or "scopes" in content:
            relationships.append({"type": "references", "target": "namespace-boundary", "details": "The memory references boundary or namespace rules"})

        return relationships or [{"type": "references", "target": "general-context", "details": "No explicit graph links detected"}]

    def compare_conflicts(self, left: MemoryDocument, right: MemoryDocument) -> list[dict[str, str]]:
        left_tokens = left.content.lower()
        right_tokens = right.content.lower()

        if any(token in left_tokens for token in ("jwt", "bearer")) and any(token in right_tokens for token in ("session", "cookie")):
            return [
                {
                    "status": "conflict",
                    "details": "JWT bearer tokens conflict with session cookie-based auth flows",
                }
            ]

        return [{"status": "consistent", "details": "No direct conflict detected"}]
