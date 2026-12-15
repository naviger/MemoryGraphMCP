from app.services.changed_lines import capture_index, changed_line_index, term_key


def test_only_ranges_of_actual_added_lines_in_complete_hunks():
    patch = "@@ -1,3 +1,4 @@\n context\n-old\n+new\n+another\n end\n@@ -8,0 +10,2 @@\n+truncated"
    assert changed_line_index(patch) == [(2, 3, sorted(map(term_key, ["another", "new"])))]
    assert changed_line_index("@@ -1,2 +1,0 @@\n-old\n-removed") == []


def test_body_text_cannot_supply_a_new_path():
    patch = "diff --git a/core.py b/core.py\n--- a/core.py\n+++ b/core.py\n@@ -0,0 +1,1 @@\n+++ b/other.py"
    assert capture_index(patch, ["core.py", "other.py"]) == {"core.py": [(1, 1, sorted(map(term_key, ["other", "py"])))]}
    assert capture_index(patch, ["other.py"]) == {}


def test_late_source_ranges_are_ranked_before_limiting_and_legacy_links_survive():
    from app.domain.project_changes import ChangeFile
    from app.services.changed_lines import ranked_ranges

    patch = "\n".join(f"@@ -0,0 +{n},1 @@\n+render_{word}()" for n, word in
                      enumerate(["header"] * 10 + ["timelineGap"], 1))
    file = ChangeFile(path="screen.tsx", line_index=changed_line_index(patch))
    assert ranked_ranges([file], "render the timeline gap", limit=1) == [(file, 11, 11)]
    assert len(file.line_index) == 11
    assert "line_index" not in file.model_dump()
    old = ChangeFile(path="settings.py", line_ranges=[(14, 16)])
    assert ranked_ranges([old], "settings") == [(old, 14, 16)]
