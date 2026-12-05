from datetime import date
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.domain.architecture import Project
from app.domain.project_timeline import ProjectTimelineQuery
from app.domain.review_details import ProjectDocument
from app.services.knowledge_capture import diff_file_changes
from app.services.review_details import ReviewDetailService


def test_project_timeline_preserves_decision_recorded_and_effective_dates():
    decision = ProjectDocument(
        key="adr", title="Decision", kind="adr", reason="Linked",
        recorded_date=date(2026, 1, 2), effective_date=date(2026, 1, 7),
    )

    class Graph:
        def read_entity(self, key):
            return Project(key="sextant", name="Sextant") if key == "sextant" else None

        def project_scope(self, key, *, include_details):
            assert key == "sextant" and not include_details
            return SimpleNamespace(entities=[SimpleNamespace(key="node", memory_key="adr")],
                                   repository_names=["Sextant"])

        def project_timeline(self, project, allowed, query, entries):
            assert (project, allowed) == ("sextant", ["node"])
            return [entry for entry in entries if not query.selected_kinds or entry["kind"] in query.selected_kinds]

    def documents(key, repositories, linked, query, as_of):
        assert (key, repositories, linked) == ("sextant", ["Sextant"], ["adr"])
        return [decision]

    service = ReviewDetailService(SimpleNamespace(project_documents=documents), Graph())
    rows = service._get_project_timeline("sextant", ProjectTimelineQuery(kind="adr"))
    assert [(row["basis"], row["timestamp"]) for row in rows] == [
        ("recorded", "2026-01-02"), ("effective", "2026-01-07"),
    ]
    assert service._get_project_timeline("sextant", ProjectTimelineQuery(kind="commit")) == []
    assert service._get_project_timeline("foreign", ProjectTimelineQuery()) is None
    with pytest.raises(ValidationError, match="Start date"):
        ProjectTimelineQuery(start=date(2026, 1, 8), end=date(2026, 1, 7))


def test_multi_type_query_preserves_single_type_compatibility():
    assert ProjectTimelineQuery(kind="task").selected_kinds == ["task"]
    assert ProjectTimelineQuery(kind="task", kinds=["adr", "task"]).selected_kinds == ["adr", "task"]
    assert ProjectTimelineQuery().selected_kinds == []


def test_related_timeline_query_accepts_project_objects_and_exact_revisions():
    query = ProjectTimelineQuery(
        kinds=["source_file", "repository", "test_suite"],
        related_keys=["test-suite"],
        related_revisions=["sextant:" + "a" * 40],
        related_runs=["123:2"],
    )
    assert query.related_only
    assert query.selected_kinds == ["source_file", "repository", "test_suite"]
    assert ProjectTimelineQuery(health_only=True).related_only is False
    with pytest.raises(ValidationError):
        ProjectTimelineQuery(related_revisions=["a" * 40])


def test_legacy_commit_diff_classifies_only_explicit_file_lifecycle_changes():
    diff = """diff --git a/new file.py b/new file.py
--- /dev/null
+++ b/new file.py
@@ -0,0 +1 @@
+test
diff --git a/remove.py b/remove.py
--- a/remove.py
+++ /dev/null
diff --git a/changed.py b/changed.py
--- a/changed.py
+++ b/changed.py
"""
    assert diff_file_changes(diff) == {"new file.py": "created", "remove.py": "deleted"}
