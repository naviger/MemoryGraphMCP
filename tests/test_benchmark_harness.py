from __future__ import annotations

from app.services.benchmark_harness import BenchmarkHarness


def test_benchmark_harness_scores_queries() -> None:
    harness = BenchmarkHarness()

    results = harness.evaluate(
        [
            ("auth token flow", ["jwt token validation", "session cookie login"]),
            ("namespace boundaries", ["namespace scoping", "team memory routing"]),
        ]
    )

    assert results["overall_score"] >= 0.0
    assert "auth token flow" in results["query_scores"]
    assert "namespace boundaries" in results["query_scores"]
