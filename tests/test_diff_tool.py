"""Applying diffs"""

import difflib
import random

import pytest

from laxcode.tools import get_registry
from laxcode.tools.diff_tool import apply_hunks, parse_hunks

FILE = "def a():\n    return 1\n\n\ndef b():\n    return 2\n"


def patch(text, diff):
    return apply_hunks(text, parse_hunks(diff))


def test_an_ordinary_diff_with_unchanged_lines_works():
    diff = """--- a/x.py
+++ b/x.py
@@ -1,2 +1,3 @@
 def a():
-    return 1
+    x = 1
+    return x
"""
    assert patch(FILE, diff) == FILE.replace("return 1", "x = 1\n    return x")


@pytest.mark.parametrize("seed", range(150))
def test_diffs_made_by_python_give_the_same_file(seed):
    r = random.Random(seed)
    words = ["", "x", "-- y", "++ z", "return 1", "  if a:", "@ b"]
    old = [r.choice(words) for _ in range(r.randint(0, 30))]
    new = list(old)
    for _ in range(r.randint(1, 5)):
        at = r.randint(0, len(new))
        new[at : at + r.randint(0, 2)] = [r.choice(words) for _ in range(r.randint(0, 3))]
    ending = r.choice(["\n", "\r\n"]) if old else "\n"  # an empty file has no style to keep
    before, after = ("".join(line + ending for line in lines) for lines in (old, new))
    diff = "\n".join(difflib.unified_diff(old, new, "a/f", "b/f", lineterm="", n=r.randint(1, 3)))
    if diff:
        assert patch(before, diff) == after


@pytest.mark.parametrize("header", ["@@ -90,2 +90,2 @@", "@@ -1 +1 @@", "@@ @@"])
def test_a_wrong_line_number_is_forgiven_if_only_one_place_fits(header):
    assert "return 3" in patch(FILE, f"{header}\n def b():\n-    return 2\n+    return 3")


def test_later_parts_still_fit_after_earlier_ones_moved_the_lines():
    diff = """@@ -1,2 +1,4 @@
 def a():
+    x
+    y
     return 1
@@ -5,2 +7,1 @@
 def b():
-    return 2
"""
    assert patch(FILE, diff) == "def a():\n    x\n    y\n    return 1\n\n\ndef b():\n"


def test_new_lines_match_the_file_even_if_its_last_line_has_no_end():
    assert patch("a\r\nb", "@@ -2 +2,2 @@\n b\n+c") == "a\r\nb\r\nc"
    assert patch("a\r\nb\nc\n", "@@ -2 +2 @@\n-b\n+B") == "a\r\nB\r\nc\n"  # a mixed file


TWO_FILES = "--- a\n+++ a\n@@ -1 +1 @@\n-x\n+y\n--- b\n+++ b\n@@ -1 +1 @@\n-x\n+y"


@pytest.mark.parametrize(
    "text, diff, why",
    [
        (FILE, "@@ -1,2 +1,1 @@\n def a():\n-    return 9", "does not match"),
        ("x\nx\n", "@@ -40 +40 @@\n-x\n+y", "several places"),
        (FILE, "@@ @@\n+new", "needs a line number"),
        (FILE, "just words", "no @@ line"),
        (FILE, "@@ -1 +1 @@\nhello", "must start with"),
        ("x\n", TWO_FILES, "several files"),
    ],
)
def test_a_diff_that_does_not_fit_is_refused(text, diff, why):
    with pytest.raises(ValueError, match=why):
        patch(text, diff)


async def test_nothing_is_saved_unless_every_part_fits(work):
    (work / "a.py").write_text(FILE)
    diff = """@@ -2 +2 @@
-    return 1
+    return 5
@@ -6 +6 @@
-    return 7
+    return 8
"""
    result = await get_registry().get("apply_diff").execute(file_path="a.py", diff=diff)
    assert not result.success and (work / "a.py").read_text() == FILE
