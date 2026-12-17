from __future__ import annotations

from app.services.observability import MemoryObservability


def test_observability_tracks_health_and_metrics() -> None:
    service = MemoryObservability()

    service.record_success("search", 0.14)
    service.record_failure("ingest", "timeout")

    metrics = service.snapshot()

    assert metrics["search"]["success_count"] == 1
    assert metrics["search"]["avg_latency_ms"] == 140.0
    assert metrics["ingest"]["failure_count"] == 1
    assert metrics["ingest"]["failure_types"]["timeout"] == 1


def test_observability_reports_ready_state() -> None:
    service = MemoryObservability()

    assert service.readiness_status() == "not_ready"

    service.set_ready(True)
    assert service.readiness_status() == "ready"


def test_observability_keeps_constant_storage_for_success_latencies() -> None:
    service = MemoryObservability()
    service.record_request("failed")
    service.record_failure("failed", "timeout")
    for _ in range(10_000):
        service.record_success("search", 0.050)
        service.record_success("search", 0.150)

    assert service.snapshot()["failed"]["avg_latency_ms"] == 0
    assert service.snapshot()["search"]["success_count"] == 20_000
    assert service.snapshot()["search"]["avg_latency_ms"] == 100
    assert service._metrics["search"]["total_latency_ms"] == 2_000_000
    assert "latencies" not in service._metrics["search"]
