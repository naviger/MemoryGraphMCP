from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.domain.models import MemoryDocument


@dataclass(frozen=True)
class MemoryActor:
    subject: str
    roles: list[str] = field(default_factory=list)
    namespace: str = "default"


class MemoryAccessPolicy:
    def can_write(self, actor: MemoryActor, document: MemoryDocument) -> bool:
        if "writer" not in actor.roles and "admin" not in actor.roles:
            return False
        if document.namespace and actor.namespace and document.namespace != actor.namespace:
            return False
        return True

    def sanitize_document(self, document: MemoryDocument) -> MemoryDocument:
        content = document.content
        redacted = re.sub(r"(?i)(api[_-]?key|secret|token|bearer)\s*[:=]?\s*[A-Za-z0-9_\-\.]{4,}", r"\1=[REDACTED]", content)
        redacted = re.sub(r"(?i)sk_[A-Za-z0-9_\-]{4,}", "[REDACTED]", redacted)
        redacted = re.sub(r"(?i)bearer\s+[A-Za-z0-9._\-]+", "Bearer [REDACTED]", redacted)
        return document.model_copy(update={"content": redacted})
