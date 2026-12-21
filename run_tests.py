"""Run the whole bacpro test suite with one command.

    python run_tests.py                     # legacy protocol scripts + pytest audit suite
    python run_tests.py --quick             # pytest audit suite only (tests/)
    python run_tests.py --report out.json   # also write what ran, passed and skipped

Everything runs against loopback simulators (bacpro's own, bacpypes3 and
pymodbus); nothing is sent to a real network.  Needs: flask, pyserial, psutil,
pytest, bacpypes3, pymodbus; the UI e2e also needs node + playwright and is
skipped without them.

Every skip is listed with its reason, from the legacy scripts' "SKIP" lines
and from pytest, so a run that skipped something says so (check_release.py
allows only skips that say "Needs hardware").
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.abspath(__file__))
LEGACY = ["test_protocol", "test_mstp", "test_adapters", "test_rs485_pty", "test_bbmd",
          "test_modbus", "test_modbus_api", "test_api",
          "test_discovery", "test_inventory", "test_routing", "test_routing_field",
          "test_points", "test_ui", "test_scale", "test_browser"]


def _legacy_skips(stdout: str) -> list:
    out = []
    for line in stdout.splitlines():
        text = line.strip()
        if text.startswith("SKIP"):
            out.append(text[4:].strip())
    return out


def _junit(path: str) -> dict:
    """Counts, skips and failures from pytest's JUnit XML."""
    tree = ET.parse(path)
    cases = list(tree.iter("testcase"))
    result = {"tests": len(cases), "failures": [], "errors": [], "skips": [], "passed": []}
    for case in cases:
        name = f"{case.get('classname', '')}::{case.get('name', '')}"
        kind = None
        for child in case:
            if child.tag in ("failure", "error", "skipped"):
                kind = child
                break
        if kind is None:
            result["passed"].append(name)
        elif kind.tag == "skipped":
            result["skips"].append({"test": name, "reason": kind.get("message", "")})
        elif kind.tag == "failure":
            result["failures"].append(name)
        else:
            result["errors"].append(name)
    return result


def main(argv) -> int:
    report_path = None
    if "--report" in argv:
        report_path = os.path.abspath(argv[argv.index("--report") + 1])
    report = {"legacy": [], "pytest": None}
    failed = []
    if "--quick" not in argv:
        for name in LEGACY:
            started = time.time()
            proc = subprocess.run([sys.executable, f"{name}.py"], cwd=ROOT,
                                  capture_output=True, text=True)
            tail = [line for line in proc.stdout.splitlines() if "passed" in line][-1:]
            skips = _legacy_skips(proc.stdout)
            note = f"  ({len(skips)} skipped: {'; '.join(skips)})" if skips else ""
            print(f"{name:18s} {'ok  ' if proc.returncode == 0 else 'FAIL'} "
                  f"{time.time() - started:5.1f}s  {tail[0] if tail else ''}{note}")
            report["legacy"].append({"name": name, "rc": proc.returncode,
                                     "summary": tail[0] if tail else "", "skips": skips})
            if proc.returncode:
                failed.append(name)
                print(proc.stdout[-3000:], proc.stderr[-2000:])
    fd, junit = tempfile.mkstemp(prefix="bacpro-junit-", suffix=".xml")
    os.close(fd)
    try:
        rc = subprocess.call([sys.executable, "-m", "pytest", "tests", "-q", "-rs",
                              "-p", "no:cacheprovider", f"--junitxml={junit}"], cwd=ROOT)
        try:
            report["pytest"] = dict(_junit(junit), rc=rc)
        except (OSError, ET.ParseError) as exc:
            # A run that left no report cannot be counted: say so, and fail.
            report["pytest"] = {"rc": rc, "error": f"no JUnit report: {exc}"}
            rc = rc or 1
    finally:
        try:
            os.remove(junit)
        except OSError:
            pass
    if rc:
        failed.append("pytest tests/")
    report["ok"] = not failed
    if report_path:
        with open(report_path, "w", encoding="utf-8") as fh:
            json.dump(report, fh, indent=1)
    print("\nALL PASSED" if not failed else f"\nFAILED: {', '.join(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
