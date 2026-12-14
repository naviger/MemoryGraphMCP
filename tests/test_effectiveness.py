from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.effectiveness import build_effectiveness_router
from app.domain.effectiveness import DevelopmentOutcome, HoursEvidence
from app.services.effectiveness import _agent_check_outcomes, economics


def change(**updates):
    return DevelopmentOutcome(**{
        "project_key": "example", "repository_key": "repo", "change_id": "abc123",
        "actor": "agent", "occurred_at": datetime.now(UTC) - timedelta(hours=1),
        "evidence": "Test log", **updates,
    })


def ci(attempt, status, *, repository="repo", commit="abc123"):
    return {"event_type": "test.run.finished", "payload": {
        "run_id": f"44:{attempt}", "finished_at": f"2026-07-01T10:{attempt:02d}:00Z",
        "repository_key": repository, "commit": commit, "status": status,
    }}


def test_exact_commit_attempts_fill_missing_agent_results():
    rows = [ci(1, "passed", repository="other"), ci(1, "failed"),
            ci(2, "cancelled"), ci(3, "passed"), ci(5, "failed", commit="different")]
    assert _agent_check_outcomes([change(), change(actor="human")], rows) == ([False], [1])
    assert _agent_check_outcomes([change()], rows[2:]) == ([], [])
    reported = change(first_pass_success=True, retries=0)
    assert _agent_check_outcomes([reported], rows) == ([True], [0])


def test_estimates_use_only_comparable_rows_and_cited_effort():
    telemetry = [
        {"event_type": "retrieval.usage", "comparison": {"kind": "document", "baseline_tokens": 300, "delivered_tokens": 100}},
        {"event_type": "retrieval.usage", "comparison": {"kind": "document", "baseline_tokens": 100, "delivered_tokens": 150}},
        {"event_type": "retrieval.usage", "comparison": {"kind": "graph", "baseline_tokens": 20, "delivered_tokens": 30}},
        {"event_type": "retrieval.usage", "context_tokens": 676, "savings_tokens": -382},
    ]
    estimates = economics(telemetry, [
        change(avoided_effort=[
            HoursEvidence(category="review", hours=2, confidence=.8, evidence="Before and after logs"),
            HoursEvidence(category="rework", hours=1, confidence=.2, evidence="Recorded avoided edit"),
        ]),
    ], 5)
    assert estimates["token_savings"].value == 150
    assert estimates["token_savings"].confidence is None
    assert estimates["token_savings"].baseline_coverage.model_dump() == {
        "numerator": 2, "denominator": 4, "percent": 50.0,
    }
    assert estimates["context_reduction_percent"].value == 37.5
    assert estimates["context_reduction_percent"].observed_range == (-50.0, 66.7)
    assert estimates["graph_context_reduction_percent"].value == -50.0
    assert estimates["graph_context_reduction_percent"].baseline_coverage.numerator == 1
    assert estimates["model_cost_avoided"].value == .00075
    assert estimates["engineering_hours_avoided"].value == 3
    assert estimates["engineering_hours_avoided"].confidence == .6
    assert estimates["onboarding_hours_avoided"].value is None
    assert economics([], [], 5)["model_cost_avoided"].confidence is None


def test_role_checks_and_validation_for_outcome_reports():
    saved = []

    async def report(outcome, writer):
        saved.append((outcome, writer))
        return {"key": "receipt", "outcome": outcome, "recorded_at": datetime.now(UTC), "recorded_by": writer}

    app = FastAPI()
    app.include_router(build_effectiveness_router(SimpleNamespace(report=report), "/api/review"))

    @app.middleware("http")
    async def claims(request, call_next):
        role = request.headers.get("x-test-role", "reader")
        request.state.auth_claims = {"subject": role, "raw": {"roles": [role]}}
        return await call_next(request)

    client = TestClient(app)
    path = "/api/review/effectiveness/outcomes"
    payload = change().model_dump(mode="json")
    assert client.post(path, json=payload).status_code == 403
    assert not saved
    writer_response = client.post(path, json=payload, headers={"x-test-role": "writer"})
    assert writer_response.status_code == 200
    assert writer_response.json()["recorded_by"] == "writer"
    with pytest.raises(ValidationError, match="linked task"):
        change(task_outcome="completed")
    with pytest.raises(ValidationError, match="successful first pass"):
        change(first_pass_success=True, retries=1)


def test_delivery_trend_uses_utc_mondays_and_deduplicated_task_finishes():
    from app.services.effectiveness import delivery_trend

    monday = datetime(2026, 11, 16, 1, tzinfo=UTC)
    sunday = monday - timedelta(days=1)
    trend = delivery_trend(
        [(monday, "agent"), (sunday, "human"), (monday, "unattributed")],
        {"finished": (monday, "completed"), "abandoned": (monday, "abandoned")},
    )
    assert [week.week_start.isoformat() for week in trend] == ["2026-11-09", "2026-11-16"]
    assert trend[0].human_changes == 1
    assert trend[1].agent_changes == 1 and trend[1].tasks_completed == 1
    assert trend[1].unattributed_changes == 1


def test_reported_and_task_changes_count_once_and_keep_unknown_attribution():
    from app.services.effectiveness import recorded_changes

    sha, unknown, conflict = "a" * 40, "b" * 40, "c" * 40
    reported = datetime(2026, 10, 4, tzinfo=UTC)
    completed = reported + timedelta(days=2)
    commits = [{"repository_key": "repo", "sha": key} for key in (sha, unknown, conflict)]
    commits.append({"repository_key": "other", "sha": sha, "change_actor": "human"})
    nodes = [
        {"ended_at": completed.isoformat(), "completion_commits": commits},
        {"ended_at": completed.isoformat(), "completion_commits": [
            {"repository_key": "repo", "sha": conflict, "change_actor": "human"},
        ]},
    ]
    reports = [change(change_id=sha.upper(), occurred_at=reported),
               change(change_id=conflict, occurred_at=completed)]
    assert recorded_changes(nodes, reports, SimpleNamespace(start=completed.date(), end=None)) == [
        (completed, "unattributed"), (completed, "unattributed"), (completed, "human"),
    ]
    assert recorded_changes(nodes, reports, SimpleNamespace(start=None, end=reported.date())) == [
        (reported, "agent"),
    ]


def test_memory_quality_requires_matched_controls_and_completed_correction_pairs():
    from app.domain.effectiveness import DevelopmentOutcome, MemoryEvaluation
    from app.services.effectiveness import memory_quality

    expected_sha, wrong_sha = "a" * 40, "b" * 40

    def trial(pair, condition, *, good=True, completed=True, corrections=None, setup="same", tokens=None):
        return DevelopmentOutcome(
            project_key="project", repository_key="repo", change_id=f"{pair}:{condition}",
            actor="agent", occurred_at=datetime.fromisoformat("2026-01-01T00:00:00+00:00"),
            evidence="Reviewed pinned run",
            memory_evaluation=MemoryEvaluation(
                pair_id=pair, condition=condition, model="codex-model", setup=setup,
                base_commit=expected_sha, expected_decision="adr-1", expected_revision=expected_sha,
                found_decision="adr-1" if good else None, cited_revision=expected_sha if good else wrong_sha,
                completed=completed, corrections=corrections, model_tokens=tokens,
                stated_claims=2 if tokens is not None else None, verified_claims=int(good) if tokens is not None else None,
            ),
        )

    results = memory_quality([
        trial("one", "repository", good=False, corrections=2, tokens=20),
        trial("one", "memorygraph", corrections=1, tokens=40),
        trial("two", "repository", completed=False, corrections=0),
        trial("two", "memorygraph", corrections=0, tokens=100),
        trial("three", "repository"),
        trial("three", "memorygraph", setup="different"),
        trial("four", "memorygraph"),
    ])
    assert results.matched_pairs == 2 and results.unmatched_trials == 3
    assert results.repository.decision_accuracy.percent == 50
    assert results.repository.revision_accuracy.percent == 50
    assert results.memorygraph.completed.percent == 100
    assert results.repository.completed.percent == 50
    assert results.correction_pairs == 1
    assert results.corrections_per_task_saved == 1
    assert results.token_pairs == results.citation_pairs == 1
    assert results.repository.total_model_tokens == 20
    assert results.memorygraph.total_model_tokens == 40
    assert results.memorygraph.verified_citations.percent == 50
    assert memory_quality([]).repository.decision_accuracy.percent is None


def test_dated_workspace_tasks_merge_once_with_tracker_and_honor_utc_period():
    from datetime import date
    from app.domain.effectiveness import EffectivenessQuery
    from app.services.effectiveness import task_finishes

    nodes = [
        {"key": "workspace", "type": "Task", "status": "done",
         "started_at": "2026-12-13T10:00:00Z", "ended_at": "2026-12-13T11:00:00Z"},
        {"key": "previous", "type": "Task", "status": "done", "ended_at": "2026-12-13T00:15:00+02:00"},
        {"key": "unknown", "type": "Task", "status": "done", "ended_at": None},
    ]
    event = {"event_type": "task.completed", "outcome": "applied", "payload": {},
             "task_key": "workspace", "occurred_at": "2026-12-13T11:00:00Z"}
    query = EffectivenessQuery(project_key="example", start=date(2026, 12, 13), end=date(2026, 12, 13))
    results, durations = task_finishes(nodes, [], [event], query)
    assert list(results) == ["workspace"]
    assert durations == {"workspace": 1}


def test_pr_head_summary_is_not_exact_commit_first_pass_evidence():
    event = ci(1, "passed")
    event["payload"]["revision_basis"] = "pr_head"
    assert _agent_check_outcomes([change()], [event]) == ([], [])
