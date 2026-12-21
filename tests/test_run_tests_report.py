"""run_tests.py lists every skip with its reason.

It kept a legacy script's output only when the script failed, so a passing
script's "SKIP" lines were never seen, and pytest's skips showed only as a
count.  The release check needs the reasons: only "Needs hardware" may skip.
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import run_tests  # noqa: E402

JUNIT = """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest" tests="4">
<testcase classname="tests.test_a" name="test_ok" time="0.1"/>
<testcase classname="tests.test_a" name="test_skip" time="0">
  <skipped type="pytest.skip" message="Needs hardware: a real RS-485 converter">x</skipped>
</testcase>
<testcase classname="tests.test_b" name="test_bad" time="0.1"><failure message="boom">t</failure></testcase>
<testcase classname="tests.test_b" name="test_err" time="0.1"><error message="setup">t</error></testcase>
</testsuite></testsuites>
"""


def test_legacy_skip_lines_are_collected_with_their_reason():
    out = "== part ==\n  PASS  one\n  SKIP  sysfs symlinks need a POSIX filesystem\n  PASS  two\n"
    assert run_tests._legacy_skips(out) == ["sysfs symlinks need a POSIX filesystem"]


def test_a_script_without_skips_reports_none():
    assert run_tests._legacy_skips("  PASS  one\n12 passed, 0 failed\n") == []


def test_junit_counts_passes_skips_failures_and_errors(tmp_path):
    path = tmp_path / "junit.xml"
    path.write_text(JUNIT, encoding="utf-8")
    got = run_tests._junit(str(path))
    assert got["tests"] == 4
    assert got["passed"] == ["tests.test_a::test_ok"]
    assert got["skips"] == [{"test": "tests.test_a::test_skip",
                             "reason": "Needs hardware: a real RS-485 converter"}]
    assert got["failures"] == ["tests.test_b::test_bad"]
    assert got["errors"] == ["tests.test_b::test_err"]
