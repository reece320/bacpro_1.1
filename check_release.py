"""bacpro release check (the audit brief, section 7).  Exits 0 only if every
gate holds; any gate that fails, or was not run, makes it exit 1.

    /home/user/bin/isolated python check_release.py      # every gate (about 80 minutes)
    python check_release.py --static                      # only the gates that run no tests

Gates:

1. suite: run_tests.py passes three times in a row, with
   BACPRO_REQUIRE_ORACLES=1 and BACPRO_REQUIRE_E2E=1, and nothing skips
   unless its reason says "Needs hardware".
2. interop: in every run, every tests/test_interop_*.py file had tests that
   ran and passed.
3. reconciliation: docs/audit/BRANCH_RECONCILIATION.md leaves no row Pending or
   Deferred.
4. conformance: docs/audit/CONFORMANCE.md has no Fail row, and every Pass names an
   independent test (tests/test_conformance_doc.py).
5. bench: docs/audit/bench_head.json meets every target, nothing in it is
   slower than docs/audit/bench_base.json (bench.py's rule: more than 10 %
   and 50 ms), and no product file changed since the commit it measured.
6. lint: flake8 --select F over the tracked Python files, and ESLint over
   static, tests/e2e and tools (set ESLINT to its path if it is not on
   PATH).
7. browser sizes: tests/test_ui_sizes.py (1280x720, 1366x768, 1920x1080,
   125 % and 150 %) ran and passed in every suite run.

The suite broadcasts Who-Is on every adapter, so check_release runs it only
in a network namespace of its own (on Linux it compares its namespace with
PID 1's).  On another OS, pass --isolated to say the machine has no route
to a live network.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.abspath(__file__))
RUNS = 3
SIZES_TEST = "tests/test_ui_sizes.py"
ALLOWED_SKIP = "needs hardware"
# Paths whose changes do not alter what bacpro does (so bench results stay
# valid across them).  tools/ is not here: bench.py is the measuring tool.
NOT_PRODUCT = ("docs/", "tests/", ".github/")
NOT_PRODUCT_FILES = ("eslint.config.mjs", "run_tests.py", "check_release.py", "testenv.py",
                     ".gitignore")


def _git(*args) -> str:
    return subprocess.run(["git", "-C", ROOT, *args], capture_output=True,
                          text=True).stdout


# ---------------------------------------------------------------------------
# Gate helpers (pure, so tests/test_check_release.py can check them)
# ---------------------------------------------------------------------------
def disallowed_skips(report: dict) -> list[str]:
    """Skips in one run_tests.py report whose reason is not Needs hardware."""
    bad = []
    for script in report.get("legacy", []):
        for reason in script.get("skips", []):
            if ALLOWED_SKIP not in reason.lower():
                bad.append(f"{script['name']}: {reason}")
    for skip in (report.get("pytest") or {}).get("skips", []):
        if ALLOWED_SKIP not in skip.get("reason", "").lower():
            bad.append(f"{skip['test']}: {skip.get('reason', '')}")
    return bad


def interop_problems(report: dict, files: list[str]) -> list[str]:
    """Every interop file must have passed tests in the report."""
    passed = (report.get("pytest") or {}).get("passed", [])
    bad = []
    if not files:
        bad.append("no tests/test_interop_*.py files")
    for path in files:
        module = "tests." + os.path.splitext(os.path.basename(path))[0]
        if not any(name.split("::")[0] == module for name in passed):
            bad.append(f"{path}: no passed test in this run")
    return bad


def sizes_problems(report: dict) -> list[str]:
    module = "tests." + os.path.splitext(os.path.basename(SIZES_TEST))[0]
    passed = (report.get("pytest") or {}).get("passed", [])
    if not os.path.isfile(os.path.join(ROOT, SIZES_TEST)):
        return [f"{SIZES_TEST} does not exist yet (Phase 5)"]
    if not any(name.split("::")[0] == module for name in passed):
        return [f"{SIZES_TEST}: no passed test in this run"]
    return []


RECON_ROW = re.compile(r"^\|(.+)\|\s*$")


def reconciliation_problems(text: str) -> list[str]:
    """Rows of BRANCH_RECONCILIATION.md left Pending or Deferred."""
    bad = []
    for number, line in enumerate(text.splitlines(), 1):
        m = RECON_ROW.match(line)
        if not m:
            continue
        cells = [c.strip() for c in m.group(1).split("|")]
        for status in ("Pending", "Deferred"):
            if status in cells:
                at = cells.index(status)
                item = cells[at - 1] if at else ""
                bad.append(f"line {number}: {status}: {item}")
                break
    return bad


def bench_problems(head: dict, base: dict, headline) -> list[str]:
    """Targets missed, or slower than base, in bench.py's result files."""
    index = {(r["scenario"], r["condition"]): r for r in base.get("runs", [])}
    bad = []
    for run in head.get("runs", []):
        _metric, limit = headline(run["scenario"])
        new = run.get("median")
        old = index.get((run["scenario"], run["condition"]), {}).get("median")
        where = f"{run['scenario']} {run['condition']}"
        if new is None:
            bad.append(f"{where}: no result")
            continue
        if limit is not None and not new < limit:
            bad.append(f"{where}: {new:.3f} s misses the {limit} s target")
        if old is not None and new > old * 1.10 and new - old > 0.05:
            bad.append(f"{where}: {new:.3f} s, slower than base {old:.3f} s")
    return bad


def product_changes(changed: list[str]) -> list[str]:
    return [f for f in changed
            if f and not f.startswith(NOT_PRODUCT) and not f.endswith(".md")
            and f not in NOT_PRODUCT_FILES
            and not os.path.basename(f).startswith("test_")]


# ---------------------------------------------------------------------------
# Gates
# ---------------------------------------------------------------------------
def _netns(pid) -> int:
    return os.stat(f"/proc/{pid}/ns/net").st_ino


def _parent(pid: int) -> int:
    with open(f"/proc/{pid}/stat", encoding="ascii") as fh:
        return int(fh.read().rsplit(")", 1)[1].split()[1])


def isolated(flag: bool) -> tuple[bool, str]:
    """In a network namespace that the process which started it is not in.

    PID 1's namespace cannot always be read (a sandbox may refuse it), so
    the processes that started this one are compared instead: under
    ``unshare --net`` they are outside the new namespace."""
    if flag:
        return True, "--isolated given"
    if not sys.platform.startswith("linux"):
        return False, "cannot check the network namespace here; pass --isolated"
    try:
        mine = _netns("self")
        pid = os.getppid()
        while pid > 1:
            if _netns(pid) != mine:
                return True, f"own network namespace (process {pid} is outside it)"
            pid = _parent(pid)
    except (OSError, ValueError, IndexError) as exc:
        return False, f"cannot read the network namespaces ({exc})"
    return False, "not in a network namespace of its own (run it under isolation)"


def gate_suite(runs: int):
    env = dict(os.environ, BACPRO_REQUIRE_ORACLES="1", BACPRO_REQUIRE_E2E="1")
    reports = []
    problems = []
    for i in range(1, runs + 1):
        fd, path = tempfile.mkstemp(prefix=f"bacpro-run{i}-", suffix=".json")
        os.close(fd)
        print(f"-- suite run {i} of {runs}", flush=True)
        rc = subprocess.call([sys.executable, "run_tests.py", "--report", path],
                             cwd=ROOT, env=env)
        try:
            with open(path, encoding="utf-8") as fh:
                report = json.load(fh)
        except (OSError, ValueError) as exc:
            report = {"ok": False, "error": str(exc)}
        finally:
            if os.path.exists(path):
                os.remove(path)
        reports.append(report)
        if rc or not report.get("ok"):
            problems.append(f"run {i} failed")
        problems += [f"run {i}: skipped {s}" for s in disallowed_skips(report)]
    if runs < RUNS:
        problems.append(f"only {runs} run(s); the gate needs {RUNS}")
    return reports, problems


def gate_reconciliation():
    path = os.path.join(ROOT, "docs/audit/BRANCH_RECONCILIATION.md")
    with open(path, encoding="utf-8") as fh:
        return reconciliation_problems(fh.read())


def gate_conformance():
    sys.path.insert(0, os.path.join(ROOT, "tests"))
    import test_conformance_doc  # noqa: PLC0415
    return test_conformance_doc.problems()


def gate_bench():
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    import bench  # noqa: PLC0415
    with open(os.path.join(ROOT, "docs/audit/bench_head.json"), encoding="utf-8") as fh:
        head = json.load(fh)
    with open(os.path.join(ROOT, "docs/audit/bench_base.json"), encoding="utf-8") as fh:
        base = json.load(fh)
    problems = bench_problems(head, base, bench.headline)
    commit = head.get("commit", "")
    if not _git("rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}").strip():
        problems.append(f"bench_head.json measured {commit!r}, which is not a commit here")
    else:
        changed = product_changes(_git("diff", "--name-only", commit, "HEAD").splitlines())
        if changed:
            shown = ", ".join(changed[:8]) + (" ..." if len(changed) > 8 else "")
            problems.append(f"bench_head.json measured {commit}; {len(changed)} product "
                            f"file(s) changed since: {shown}")
    return problems


def gate_lint():
    problems = []
    files = [f for f in _git("ls-files", "*.py").splitlines() if f]
    proc = subprocess.run([sys.executable, "-m", "flake8", "--select", "F", *files],
                          cwd=ROOT, capture_output=True, text=True)
    if proc.returncode:
        out = (proc.stdout + proc.stderr).strip().splitlines()
        problems.append("flake8: " + ("; ".join(out[:5]) or f"exit {proc.returncode}"))
    eslint = os.environ.get("ESLINT") or shutil.which("eslint")
    if not eslint:
        problems.append("ESLint not found (set ESLINT to its path)")
    else:
        proc = subprocess.run([eslint, "static", "tests/e2e", "tools"], cwd=ROOT,
                              capture_output=True, text=True)
        if proc.returncode:
            out = (proc.stdout + proc.stderr).strip().splitlines()
            problems.append("eslint: " + ("; ".join(out[:5]) or f"exit {proc.returncode}"))
    return problems


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--static", action="store_true",
                        help="only the gates that run no tests (the others count as not run)")
    parser.add_argument("--runs", type=int, default=RUNS)
    parser.add_argument("--isolated", action="store_true",
                        help="on a non-Linux machine: it has no route to a live network")
    args = parser.parse_args(argv)

    results = {}
    if args.static:
        for name in ("suite", "interop", "browser sizes"):
            results[name] = ["not run (--static)"]
    else:
        ok, why = isolated(args.isolated)
        if not ok:
            print(f"REFUSED: {why}.")
            return 2
        reports, results["suite"] = gate_suite(args.runs)
        files = sorted(os.path.relpath(p, ROOT)
                       for p in glob.glob(os.path.join(ROOT, "tests", "test_interop_*.py")))
        results["interop"] = [f"run {i}: {p}" for i, r in enumerate(reports, 1)
                              for p in interop_problems(r, files)]
        results["browser sizes"] = [f"run {i}: {p}" for i, r in enumerate(reports, 1)
                                    for p in sizes_problems(r)]
    results["reconciliation"] = gate_reconciliation()
    results["conformance"] = gate_conformance()
    results["bench"] = gate_bench()
    results["lint"] = gate_lint()

    print()
    for name in ("suite", "interop", "reconciliation", "conformance", "bench", "lint",
                 "browser sizes"):
        problems = results[name]
        print(f"{'PASS' if not problems else 'FAIL'}  {name}")
        for problem in problems[:25]:
            print(f"      {problem}")
        if len(problems) > 25:
            print(f"      ... {len(problems) - 25} more")
    failed = [name for name, problems in results.items() if problems]
    print("\nRELEASE CHECK PASSED" if not failed else
          f"\nRELEASE CHECK FAILED: {', '.join(failed)}")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
