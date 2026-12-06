from __future__ import annotations


class BenchmarkHarness:
    def evaluate(self, queries: list[tuple[str, list[str]]]) -> dict[str, object]:
        query_scores: dict[str, float] = {}

        for query, candidates in queries:
            score = 0.0
            for candidate in candidates:
                overlap = len(set(query.lower().split()) & set(candidate.lower().split()))
                score += 0.5 + (overlap / max(len(set(candidate.lower().split())), 1))
            query_scores[query] = round(min(score / max(len(candidates), 1), 1.0), 3)

        overall_score = round(sum(query_scores.values()) / max(len(query_scores), 1), 3)
        return {"overall_score": overall_score, "query_scores": query_scores}
