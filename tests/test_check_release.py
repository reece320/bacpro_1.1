"""check_release.py's gates say no when they should (brief, section 7).

Only the decisions are tested here; the gates that run the suite three
times are exercised by running check_release.py itself.
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import bench  # noqa: E402
import check_release as cr  # noqa: E402


def _report(legacy_skips=(), pytest_skips=(), passed=()):
    return {"legacy": [{"name": "test_adapters", "skips": list(legacy_skips)}],
            "pytest": {"skips": list(pytest_skips), "passed": list(passed)}}


def test_only_needs_hardware_skips_are_allowed():
    report = _report(["Needs hardware: a real converter", "sysfs symlinks need a POSIX filesystem"],
                     [{"test": "tests.test_x::test_y", "reason": "bacpypes3 not installed"},
                      {"test": "tests.test_x::test_z", "reason": "needs hardware (USB)"}])
    assert cr.disallowed_skips(report) == [
        "test_adapters: sysfs symlinks need a POSIX filesystem",
        "tests.test_x::test_y: bacpypes3 not installed"]


def test_every_interop_file_must_have_passed_tests():
    files = ["tests/test_interop_modbus.py", "tests/test_interop_bacnet.py"]
    report = _report(passed=["tests.test_interop_modbus::test_a"])
    assert cr.interop_problems(report, files) == [
        "tests/test_interop_bacnet.py: no passed test in this run"]
    assert cr.interop_problems(report, []) == ["no tests/test_interop_*.py files"]


def test_pending_and_deferred_reconciliation_rows_fail():
    text = ("| Commit | Item | Status | Where |\n|---|---|---|---|\n"
            "| abc | Kept | Ported | `123` |\n"
            "| def | Later | Deferred | Phase 5 |\n"
            "| Open question | Pending | sweep |\n")
    assert cr.reconciliation_problems(text) == [
        "line 4: Deferred: Later", "line 5: Pending: Open question"]


def test_bench_misses_and_slowdowns_fail():
    base = {"runs": [{"scenario": "load_3000", "condition": "40/0", "median": 1.2},
                     {"scenario": "write", "condition": "0/0", "median": 0.003}]}
    head = {"runs": [{"scenario": "load_3000", "condition": "40/0", "median": 2.2},
                     {"scenario": "write", "condition": "0/0", "median": 0.004},
                     {"scenario": "scan_1", "condition": "0/0", "median": None}]}
    assert cr.bench_problems(head, base, bench.headline) == [
        "load_3000 40/0: 2.200 s misses the 2.0 s target",
        "load_3000 40/0: 2.200 s, slower than base 1.200 s",
        "scan_1 0/0: no result"]


def test_docs_and_tests_are_not_product_changes():
    assert cr.product_changes(["README.md", "docs/audit/BENCH.md", "tests/test_a.py",
                               "test_points.py", "eslint.config.mjs", "server.py",
                               "tools/bench.py", ""]) == ["server.py", "tools/bench.py"]


def test_the_suite_is_refused_outside_a_namespace_of_its_own(monkeypatch):
    monkeypatch.setattr(cr.sys, "platform", "linux")
    # Every ancestor shares this namespace: not isolated.
    monkeypatch.setattr(cr, "_netns", lambda pid: 7)
    monkeypatch.setattr(cr.os, "getppid", lambda: 40)
    monkeypatch.setattr(cr, "_parent", lambda pid: {40: 30, 30: 1}[pid])
    ok, why = cr.isolated(False)
    assert not ok and "namespace" in why
    # The process that started it is outside: isolated.
    monkeypatch.setattr(cr, "_netns", lambda pid: 7 if pid == "self" else 9)
    assert cr.isolated(False)[0]
    # Unreadable: refused, not assumed.
    def unreadable(pid):
        raise PermissionError("denied")
    monkeypatch.setattr(cr, "_netns", unreadable)
    ok, why = cr.isolated(False)
    assert not ok and "cannot read" in why
    monkeypatch.setattr(cr.sys, "platform", "win32")
    ok, why = cr.isolated(False)
    assert not ok and "--isolated" in why
    assert cr.isolated(True)[0]


def test_main_refuses_to_run_the_suite_when_not_isolated(monkeypatch, capsys):
    monkeypatch.setattr(cr, "isolated", lambda flag: (False, "not isolated"))
    ran = []
    monkeypatch.setattr(cr, "gate_suite", lambda runs: ran.append(runs) or ([], []))
    assert cr.main([]) == 2
    assert ran == []
    assert "REFUSED" in capsys.readouterr().out
