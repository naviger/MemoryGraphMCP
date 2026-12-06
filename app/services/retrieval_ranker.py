from __future__ import annotations

from app.domain.models import MemorySearchHit


class MemoryRetrievalRanker:
    def rank(self, query: str, hits: list[MemorySearchHit]) -> list[MemorySearchHit]:
        query_lower = query.lower()
        ranked: list[MemorySearchHit] = []

        for hit in hits:
            document = hit.document
            title = document.title.lower()
            content = document.content.lower()
            metadata = document.metadata or {}
            freshness = float(metadata.get("freshness_score", 0.5))
            trust = float(metadata.get("trust_score", 0.5))

            title_bonus = 0.25 if title == query_lower else 0.10 if query_lower in title else 0.0
            content_bonus = 0.15 if query_lower in content else 0.0
            source_bonus = 0.10 if str(document.source).lower() == "internal" else 0.0
            freshness_bonus = 0.20 * freshness
            trust_bonus = 0.20 * trust
            adjusted_score = hit.score + title_bonus + content_bonus + source_bonus + freshness_bonus + trust_bonus
            ranked.append(hit.model_copy(update={"score": adjusted_score}))

        return sorted(ranked, key=lambda hit: hit.score, reverse=True)
