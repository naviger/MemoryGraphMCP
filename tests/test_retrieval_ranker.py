from __future__ import annotations

from app.domain.models import MemoryDocument, MemorySearchHit
from app.services.retrieval_ranker import MemoryRetrievalRanker


def test_ranker_prefers_exact_title_match_and_trusted_sources() -> None:
    ranker = MemoryRetrievalRanker()

    hits = [
        MemorySearchHit(
            document=MemoryDocument(
                key="memory-1",
                title="General architecture notes",
                content="This is a broad overview.",
                source="external",
                metadata={"freshness_score": 0.2},
            ),
            score=0.9,
        ),
        MemorySearchHit(
            document=MemoryDocument(
                key="memory-2",
                title="Authentication architecture",
                content="JWT bearer validation and namespace boundaries.",
                source="internal",
                metadata={"freshness_score": 0.9, "trust_score": 0.95},
            ),
            score=0.7,
        ),
    ]

    ranked = ranker.rank("authentication architecture", hits)

    assert ranked[0].document.key == "memory-2"
    assert ranked[0].score > ranked[1].score


def test_ranker_downrank_low_confidence_or_stale_memory() -> None:
    ranker = MemoryRetrievalRanker()

    hits = [
        MemorySearchHit(
            document=MemoryDocument(
                key="memory-3",
                title="Legacy auth note",
                content="Old token flow.",
                source="external",
                metadata={"freshness_score": 0.1, "trust_score": 0.2},
            ),
            score=0.85,
        ),
        MemorySearchHit(
            document=MemoryDocument(
                key="memory-4",
                title="Current auth note",
                content="Modern token validation flow.",
                source="internal",
                metadata={"freshness_score": 0.8, "trust_score": 0.9},
            ),
            score=0.8,
        ),
    ]

    ranked = ranker.rank("auth", hits)

    assert ranked[0].document.key == "memory-4"
    assert ranked[0].score > ranked[1].score
