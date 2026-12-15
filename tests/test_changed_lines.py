from app.services.changed_lines import capture_ranges, changed_line_ranges


def test_only_ranges_of_actual_added_lines_in_complete_hunks():
    patch = "@@ -1,3 +1,4 @@\n context\n-old\n+new\n+another\n end\n@@ -8,0 +10,2 @@\n+truncated"
    assert changed_line_ranges(patch) == [[2, 3]]
    assert changed_line_ranges("@@ -1,2 +1,0 @@\n-old\n-removed") == []


def test_body_text_cannot_supply_a_new_path():
    patch = "diff --git a/core.py b/core.py\n--- a/core.py\n+++ b/core.py\n@@ -0,0 +1,1 @@\n+++ b/other.py"
    assert capture_ranges(patch, ["core.py", "other.py"]) == {"core.py": [[1, 1]]}
    assert capture_ranges(patch, ["other.py"]) == {}
