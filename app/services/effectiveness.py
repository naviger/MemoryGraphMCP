"""Project and repository evidence rollups with explicit denominators."""
import re
from collections import Counter
from datetime import UTC, datetime, timedelta
from statistics import mean
from typing import Protocol

import anyio

from app.domain.architecture import Project
from app.domain.effectiveness import (
    DeliveryWeek,
    DevelopmentOutcome,
    EffectivenessQuery,
    EffectivenessReport,
    Estimate,
    EvaluationScores,
    MemoryQuality,
    OutcomeReceipt,
    Rate,
    TraceabilityItem,
)
from app.domain.exceptions import ArchitectureGraphError
from app.domain.models import ADRConflictListQuery
from app.repositories.architecture_protocol import ArchitectureRepository
from app.repositories.protocol import MemoryRepository


class EffectivenessGraph(ArchitectureRepository, Protocol):
    def save_development_outcome(self, outcome: DevelopmentOutcome, actor: str) -> OutcomeReceipt: ...
    def effectiveness_graph(self, project, allowed, repositories, repository, *, repository_key=None) -> dict: ...
    def effectiveness_events(self, project, repository, start, end) -> list[dict]: ...


class EffectivenessMemory(MemoryRepository, Protocol):
    def effectiveness_records(self, keys, start, end) -> list[dict]: ...
    def effectiveness_resolutions(self, keys, start, end) -> int: ...


def rate(numerator: int, denominator: int) -> Rate:
    return Rate(numerator=numerator, denominator=denominator,
                percent=round(100 * numerator / denominator, 1) if denominator else None)


def memory_quality(reports: list[DevelopmentOutcome]) -> MemoryQuality:
    groups = {}
    for report in reports:
        item = report.memory_evaluation
        if item:
            group = (report.project_key, report.repository_key, item.pair_id)
            groups.setdefault(group, []).append(item)

    matched = []
    unmatched = 0
    for trials in groups.values():
        conditions = {item.condition: item for item in trials}
        if len(trials) != 2 or len(conditions) != 2:
            unmatched += len(trials)
            continue
        baseline, assisted = conditions["repository"], conditions["memorygraph"]
        controls = ("model", "setup", "base_commit", "expected_decision", "expected_revision")
        if any(getattr(baseline, field) != getattr(assisted, field) for field in controls):
            unmatched += len(trials)
            continue
        matched.append((baseline, assisted))

    measured_corrections = [
        (left.corrections, right.corrections) for left, right in matched
        if left.completed and right.completed and left.corrections is not None and right.corrections is not None
    ]

    measured_citations = [pair for pair in matched if all(item.stated_claims is not None for item in pair)]
    measured_tokens = [pair for pair in matched if all(item.model_tokens is not None for item in pair)]

    def scores(index: int) -> EvaluationScores:
        items = [pair[index] for pair in matched]
        return EvaluationScores(
            decision_accuracy=rate(sum(i.found_decision == i.expected_decision for i in items), len(items)),
            revision_accuracy=rate(sum(i.cited_revision == i.expected_revision for i in items), len(items)),
            completed=rate(sum(i.completed for i in items), len(items)),
            average_corrections=round(mean(pair[index] for pair in measured_corrections), 2)
            if measured_corrections else None,
            verified_citations=rate(
                sum(pair[index].verified_claims for pair in measured_citations),
                sum(pair[index].stated_claims for pair in measured_citations),
            ) if measured_citations else None,
            total_model_tokens=sum(pair[index].model_tokens for pair in measured_tokens) if measured_tokens else None,
        )

    return MemoryQuality(
        matched_pairs=len(matched), unmatched_trials=unmatched, correction_pairs=len(measured_corrections),
        citation_pairs=len(measured_citations), token_pairs=len(measured_tokens),
        repository=scores(0), memorygraph=scores(1),
        corrections_per_task_saved=round(mean(left - right for left, right in measured_corrections), 2)
        if measured_corrections else None,
    )


def comparison_estimates(compared, total, baseline_description):
    baseline = sum(row["baseline_tokens"] for row in compared)
    saved = baseline - sum(row["delivered_tokens"] for row in compared)
    reductions = [100 * (1 - row["delivered_tokens"] / row["baseline_tokens"]) for row in compared]
    common = dict(confidence=None, samples=len(compared), baseline_coverage=rate(len(compared), total))
    return (
        Estimate(value=saved if compared else None, **common,
                 methodology=f"Estimated difference in retrieved context compared with {baseline_description}. Excludes search, verification, and model generation."),
        Estimate(value=round(100 * saved / baseline, 1) if baseline else None, **common,
                 observed_range=(round(min(reductions), 1), round(max(reductions), 1)) if reductions else None,
                 methodology=f"Aggregate reduction compared with {baseline_description}, with the observed per-request range."),
    )


def economics(events: list[dict], reports: list[DevelopmentOutcome], price: float | None) -> dict[str, Estimate]:
    retrievals = [row for row in events if row["event_type"] == "retrieval.usage"]
    comparisons = [row["comparison"] for row in retrievals if row.get("comparison")]
    tokens, reduction = comparison_estimates(
        [row for row in comparisons if row["kind"] == "document"], len(retrievals), "the same full documents",
    )
    graph_tokens, graph_reduction = comparison_estimates(
        [row for row in comparisons if row["kind"] == "graph"], len(retrievals), "the same graph paths with shared nodes and links stored once",
    )
    result = {
        "token_savings": tokens,
        "context_reduction_percent": reduction,
        "graph_token_savings": graph_tokens,
        "graph_context_reduction_percent": graph_reduction,
        "model_cost_avoided": Estimate(
            value=round(tokens.value * price / 1_000_000, 6) if tokens.value is not None and price is not None else None,
            confidence=None, samples=tokens.samples, baseline_coverage=tokens.baseline_coverage,
            methodology="Estimated document context tokens saved times the supplied USD price per million input tokens."),
    }
    hours = [item for report in reports for item in report.avoided_effort]
    for category in ("rework", "review", "onboarding", "engineering"):
        samples = [item for item in hours if item.category == category or category == "engineering"]
        total = sum(item.hours for item in samples)
        result[f"{category}_hours_avoided"] = Estimate(
            value=round(total, 2) if samples else None,
            confidence=round(sum(item.confidence * item.hours for item in samples) / total, 2) if total else None,
            samples=len(samples), methodology=(
                "Sum of cited, non-overlapping estimates supplied by writers. Confidence is weighted by estimated hours."
            ),
        )
    return result


def _agent_check_outcomes(reports: list[DevelopmentOutcome], events: list[dict]) -> tuple[list[bool], list[int]]:
    families = {}
    for row in events:
        if row["event_type"] != "test.run.finished":
            continue
        run = row["payload"]
        if run.get("revision_basis") == "pr_head":
            continue
        family, _, attempt = run["run_id"].partition(":")
        if attempt.isdigit():
            families.setdefault((run["repository_key"], run["commit"]), {}).setdefault(family, {})[int(attempt)] = run
    first_pass, retries = [], []
    for report in reports:
        if report.actor != "agent":
            continue
        options = [
            runs for runs in families.get((report.repository_key, report.change_id), {}).values()
            if 1 in runs and runs[1]["status"] in {"passed", "failed"}
        ]
        run = min(options, key=lambda attempts: attempts[1]["finished_at"]) if options else None
        if report.first_pass_success is not None:
            first_pass.append(report.first_pass_success)
        elif run:
            first_pass.append(run[1]["status"] == "passed" and run[1].get("build_status") != "failed")
        if report.retries is not None:
            retries.append(report.retries)
        elif run:
            retries.append(sum(attempt > 1 and row["status"] != "cancelled" for attempt, row in run.items()))
    return first_pass, retries


def recorded_changes(nodes, reports, query):
    """Merge explicit outcomes with known implementation commits in the selected scope."""
    observed = {}
    attributions = {}
    report_times = {}

    for node in nodes:
        if not node.get("ended_at"):
            continue
        timestamp = datetime.fromisoformat(node["ended_at"])
        if timestamp.tzinfo is None:
            continue
        for commit in node.get("completion_commits", []):
            key = (commit["repository_key"], commit["sha"].lower())
            observed[key] = min(timestamp, observed.get(key, timestamp))
            if commit.get("change_actor"):
                attributions.setdefault(key, set()).add(commit["change_actor"])

    for report in reports:
        change_id = report.change_id
        if re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", change_id):
            change_id = change_id.lower()
        key = (report.repository_key, change_id)
        report_times[key] = min(report.occurred_at, report_times.get(key, report.occurred_at))
        attributions.setdefault(key, set()).add(report.actor)

    changes = []
    for key, timestamp in (observed | report_times).items():
        if in_period(timestamp, query):
            actors = attributions.get(key, set())
            changes.append((timestamp, next(iter(actors)) if len(actors) == 1 else "unattributed"))
    return changes


def in_period(timestamp, query):
    day = timestamp.astimezone(UTC).date()
    return (query.start is None or day >= query.start) and (query.end is None or day <= query.end)


def delivery_trend(changes, outcomes: dict) -> list[DeliveryWeek]:
    buckets = {}

    def bucket(timestamp: datetime) -> DeliveryWeek:
        day = timestamp.astimezone(UTC).date()
        monday = day - timedelta(days=day.weekday())
        return buckets.setdefault(monday, DeliveryWeek(week_start=monday))

    for timestamp, actor in changes:
        week = bucket(timestamp)
        if actor == "agent":
            week.agent_changes += 1
        elif actor == "human":
            week.human_changes += 1
        else:
            week.unattributed_changes += 1
    for timestamp, status in outcomes.values():
        if status == "completed":
            bucket(timestamp).tasks_completed += 1
    return [buckets[week] for week in sorted(buckets)[-12:]]


def task_finishes(nodes, reports, events, query):
    """Merge dated task states with reporting sources, once per task."""
    results = {}
    durations = {}

    def finish(key, timestamp, status, started=None):
        if not timestamp or timestamp.tzinfo is None or not in_period(timestamp, query):
            return
        if key in results and results[key][0] > timestamp:
            return
        if key in results and results[key][0] != timestamp:
            durations.pop(key, None)
        results[key] = (timestamp, status)
        if status == "completed" and started and started.tzinfo and started <= timestamp:
            durations[key] = (timestamp - started).total_seconds() / 3600

    for node in nodes:
        if node["type"] != "Task" or node["status"] not in {"done", "cancelled"} or not node.get("ended_at"):
            continue
        timestamp = datetime.fromisoformat(node["ended_at"])
        started = datetime.fromisoformat(node["started_at"]) if node.get("started_at") else None
        finish(node["key"], timestamp, "completed" if node["status"] == "done" else "abandoned", started)
    for row in events:
        if row["event_type"] in {"task.completed", "task.upserted"} and row["outcome"] == "applied":
            status = row["payload"].get("status")
            if row["event_type"] == "task.completed" or status in {"done", "cancelled"}:
                finish(row["task_key"], datetime.fromisoformat(row["occurred_at"]),
                       "abandoned" if status == "cancelled" else "completed")
    for report in reports:
        if report.task_key:
            finish(report.task_key, report.occurred_at, report.task_outcome, report.task_started_at)
    return results, durations


class EffectivenessService:
    def __init__(self, graph: EffectivenessGraph, memory: EffectivenessMemory):
        self.graph = graph
        self.memory = memory

    async def report(self, outcome: DevelopmentOutcome, actor: str) -> OutcomeReceipt:
        return await anyio.to_thread.run_sync(self.graph.save_development_outcome, outcome, actor)

    async def repositories(self, project_key: str) -> dict[str, str]:
        return await anyio.to_thread.run_sync(self._repositories, project_key)

    def _repositories(self, project_key: str) -> dict[str, str]:
        if not isinstance(self.graph.read_entity(project_key), Project):
            raise ArchitectureGraphError("Project not found")
        return {repo.key: repo.name for repo in self.graph.project_source_repositories(project_key)}

    async def summary(self, query: EffectivenessQuery) -> EffectivenessReport:
        return await anyio.to_thread.run_sync(self._summary, query)

    def _summary(self, query: EffectivenessQuery) -> EffectivenessReport:
        project = self.graph.read_entity(query.project_key)
        if not isinstance(project, Project):
            raise ArchitectureGraphError("Project not found")
        repositories = self._repositories(project.key)
        repository = repositories.get(query.repository_key)
        if query.repository_key and not repository:
            raise ArchitectureGraphError("Repository is not linked to this project")
        scope = self.graph.project_scope(project.key, include_details=False)
        state = self.graph.effectiveness_graph(
            project.key, [node.key for node in scope.entities],
            [repository] if repository else list(repositories.values()), repository, repository_key=query.repository_key,
        )
        nodes, links = state["nodes"], state["links"]
        types = Counter(node["type"] for node in nodes)
        by_type = {
            kind: {node["key"] for node in nodes if node["type"] == kind}
            for kind in ("ADR", "Constraint", "Service", "TestSuite")
        }
        active = {node["key"] for node in nodes if node["type"] == "Constraint"
                  and node["enforcement"] in {"unenforced", "partially_enforced", "enforced"}}
        document_keys = {node["memory_key"] for node in nodes if node["memory_key"]}
        for doc in self.memory.project_documents(
            project.key, [repository] if repository else list(repositories.values()), sorted(document_keys), "", None,
        ):
            # Project-only attachments lack repository attribution. A repo gets linked records
            # and records explicitly matched by repository metadata.
            if not repository or doc.key in document_keys or doc.reason.startswith("Source repository: "):
                document_keys.add(doc.key)
        records = self.memory.effectiveness_records(sorted(document_keys), query.start, query.end)
        adr_keys = sorted(row["key"] for row in records if row["kind"] == "adr")
        memory_keys = {node["memory_key"] for node in nodes if node["type"] == "ADR" and node["memory_key"]}
        adr_count = len(set(adr_keys) | memory_keys) + sum(
            node["type"] == "ADR" and not node["memory_key"] for node in nodes
        )

        code = {node["key"] for node in nodes if node["type"] in {
            "Service", "SourceFile", "Module", "Class", "Function", "ApiEndpoint",
        }}
        adr_code_links, adr_test_links = set(), set()
        constraints_with_tests, tests_with_constraints = set(), set()
        for link in links:
            source, target = link["source"], link["target"]
            if link["type"] == "implements" and source in code and target in by_type["ADR"]:
                adr_code_links.add((target, source))
            if link["type"] == "implemented_by" and source in by_type["ADR"] and target in code:
                adr_code_links.add((source, target))
            if link["type"] == "validated_by" and source in by_type["ADR"] and target in by_type["TestSuite"]:
                adr_test_links.add((source, target))
            if link["type"] == "validates" and source in by_type["TestSuite"] and target in by_type["ADR"]:
                adr_test_links.add((target, source))
            if link["type"] == "validated_by" and source in by_type["Constraint"] and target in by_type["TestSuite"]:
                if source in active:
                    constraints_with_tests.add(source)
                tests_with_constraints.add(target)
            if link["type"] == "validates" and source in by_type["TestSuite"] and target in by_type["Constraint"]:
                if target in active:
                    constraints_with_tests.add(target)
                tests_with_constraints.add(source)

        services_with_adrs = {code_key for _, code_key in adr_code_links if code_key in by_type["Service"]}
        implementation_adrs = [row for row in records if row.get("implementation_required")]
        graph_adrs = {}
        for node in nodes:
            if node["type"] == "ADR" and node["memory_key"]:
                graph_adrs.setdefault(node["memory_key"], set()).add(node["key"])
        linked_adrs = {adr for adr, _ in adr_code_links}
        decision_items = [
            TraceabilityItem(key=row["key"], name=row.get("title") or row["key"], kind="ADR",
                             covered=bool(graph_adrs.get(row["key"], set()) & linked_adrs), destination="records")
            for row in implementation_adrs
        ]
        traceability = sorted([*decision_items, *(
            TraceabilityItem(
                key=node["key"], name=node.get("name") or node["key"], kind="Constraint",
                covered=node["key"] in constraints_with_tests,
            )
            for node in nodes if node["key"] in active
        )], key=lambda item: (item.covered, item.kind, item.name.casefold(), item.key))
        adr_implementation = rate(sum(item.covered for item in decision_items), len(decision_items))
        constraint_tests = rate(len(constraints_with_tests), len(active))

        events = self.graph.effectiveness_events(
            project.key, query.repository_key, query.start.isoformat() if query.start else None,
            query.end.isoformat() if query.end else None,
        )
        historical = [DevelopmentOutcome.model_validate(row["outcome"]) for row in events
                      if row["event_type"] == "development.outcome"]
        evaluations = [report for report in historical if in_period(report.occurred_at, query)]
        all_reports = [report for report in historical if not report.memory_evaluation]
        reports = [report for report in all_reports if in_period(report.occurred_at, query)]
        changes = recorded_changes(nodes, all_reports, query)
        change_counts = Counter(actor for _, actor in changes)
        checked, retry_data = _agent_check_outcomes(reports, events)
        task_results, task_duration = task_finishes(nodes, reports, events, query)
        finished = Counter(status for _, status in task_results.values())
        elapsed = [hours for key, hours in task_duration.items() if task_results[key][1] == "completed"]

        unresolved, offset = 0, 0
        while adr_keys:
            batch = self.memory.list_adr_conflicts(
                ADRConflictListQuery(limit=100, offset=offset), document_keys=adr_keys,
            )
            unresolved += sum(
                (query.end is None or pair.overlap_start is None or pair.overlap_start <= query.end)
                and (query.start is None or pair.overlap_end is None or pair.overlap_end > query.start)
                for pair in batch
            )
            if len(batch) < 100:
                break
            offset += 100
        resolved = self.memory.effectiveness_resolutions(adr_keys, query.start, query.end) if adr_keys else 0
        scheduled = [row for row in records if row["due"]]
        today = datetime.now(UTC).date().isoformat()
        current = sum(row["due"] >= today for row in scheduled)
        documented = sum(row["documented"] for row in records) + sum(node["documented"] for node in nodes)
        automatic_obs = sum(node["type"] == "Observation" and node["automatic"] for node in nodes)
        inferred_stored = sum(edge["inferred"] for edge in links)
        suggestions = sum(node["suggestions"] for node in nodes if node["type"] == "Observation")

        return EffectivenessReport(
            project_key=project.key, project_name=project.name, repository_key=query.repository_key,
            repository_name=repository, repositories=repositories, start=query.start, end=query.end,
            inventory={"adrs": adr_count, "constraints": types["Constraint"], "goals": types["Goal"],
                       "observations": types["Observation"], "entities": len(nodes), "links": len(links)},
            delivery={
                "tasks_completed": finished["completed"], "tasks_abandoned": finished["abandoned"],
                "current_completed_tasks": sum(node["type"] == "Task" and node["status"] == "done" for node in nodes),
                "current_abandoned_tasks": sum(node["type"] == "Task" and node["status"] == "cancelled" for node in nodes),
                "agent_changes": change_counts["agent"], "human_changes": change_counts["human"],
                "unattributed_changes": change_counts["unattributed"],
                "first_pass_eligible_changes": sum(report.actor == "agent" for report in reports),
                "first_pass_percent": rate(sum(checked), len(checked)).percent,
                "first_pass_samples": len(checked),
                "retries": sum(retry_data) if retry_data else None,
                "retry_percent": rate(sum(value > 0 for value in retry_data), len(retry_data)).percent,
                "retry_samples": len(retry_data), "average_task_completion_hours": round(mean(elapsed), 2) if elapsed else None,
                "timed_tasks": len(elapsed),
            },
            architecture={
                "adr_conflicts_detected": unresolved + resolved, "unresolved_adr_conflicts": unresolved,
                "adr_conflicts_resolved": resolved, "constraint_violations": sum(len(r.violated_constraints) for r in reports),
                "constraint_coverage": constraint_tests,
                "services_linked_to_adrs": len(services_with_adrs), "tests_linked_to_constraints": len(tests_with_constraints),
                "adr_code_links": len(adr_code_links), "adr_test_links": len(adr_test_links),
                "adrs_with_code": rate(len({adr for adr, _ in adr_code_links}), adr_count),
                "adrs_with_tests": rate(len({adr for adr, _ in adr_test_links}), adr_count),
            },
            capture={
                "automatic_observations": automatic_obs, "manual_observations": types["Observation"] - automatic_obs,
                "inferred_links": inferred_stored + suggestions, "pending_link_suggestions": suggestions,
                "explicit_links": len(links) - inferred_stored, "stale_entities": state["stale"],
                "revalidated_entities": sum(row["validated"] for row in records),
            },
            health={
                "memory_score": rate(documented, adr_count + types["Constraint"] + types["Goal"]),
                "traceability_score": adr_implementation,
                "constraint_test_coverage": constraint_tests,
                "validation_score": rate(current, len(scheduled)),
            },
            traceability_items=traceability,
            economics=economics(events, reports, query.input_price_per_million),
            memory_quality=memory_quality(evaluations),
            delivery_trend=delivery_trend(changes, task_results),
            methodology={
                "inventory": "Current graph snapshot. Repository scope includes indexed entities and directly linked evidence. Historical selectors apply to dated activity.",
                "delivery": "Reported changes and dated task implementation commits are counted once per repository and change ID. Reported timestamps take precedence over task completion dates. Missing or conflicting authorship is unattributed. Agent first-pass and retry rates use explicit agent outcome records and, where available, exact-commit CI. CI retries count imported non-cancelled reruns. Task finishes count dated task states, applied tracker events, and reported outcomes once per task in the UTC period. Duration requires an explicit start.",
                "architecture": "Detected conflicts include unresolved pairs overlapping the selected period plus pairs resolved during it. Historical detection time is unavailable. Coverage is active constraints with a validating test. ADR evidence counts unique ADR-to-code or ADR-to-test pairs; summary rates use all scoped ADRs.",
                "capture": "Automatic observation counts use capture provenance. Inferred links include pending suggestions and lower-confidence static links. Explicit links are stored edges without an inference marker. Revalidation counts distinct records with dated evidence.",
                "health": "ADR implementation coverage applies to current accepted decisions tagged implementation-evidence-required. Constraint test coverage separately measures active constraints linked to validating test suites. Validation measures scheduled records whose review deadline has not passed.",
                "memory_quality": "Reviewer-scored pairs require the same repository, case ID, model, setup, base revision, and expected evidence. Decision and revision rates count a missing citation as incorrect. Corrections are compared only when both runs completed and both counts are recorded. Evaluation trials are excluded from delivery totals.",
                "economics": "Baseline coverage is the share of recorded retrievals with a comparable baseline. Document estimates compare delivered excerpts with the same originals. Graph estimates compare the delivered paths with the same graph facts stored once. Older receipts without a comparable baseline are excluded from savings.",
            },
        )
