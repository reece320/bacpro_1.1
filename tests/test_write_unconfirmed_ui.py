"""The console after a write whose reply was lost, in Chromium; and the page
heartbeat, which stopped while the page was hidden, so that bacpro closed
itself under a minimised window it could not track."""
import json
import os
import shutil
import subprocess
import tempfile

import pytest

import testenv

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CHECKS = [
    "a hidden page keeps its heartbeat",
    "the toast says what was read back",
    "the point is badged as possibly written",
    "the priority array is read again",
    "the Command log calls it unconfirmed, not failed",
    "no page errors",
]


@pytest.fixture(scope="module")
def results():
    from conftest import free_port, start_guarded_app, stop_guarded_app
    from test_write_unconfirmed import LosesWrites
    if not shutil.which("node"):
        testenv.pytest_skip("node not installed")
    sim = LosesWrites(port=free_port())
    sim.lose = "reply"
    sim.start()
    log = os.path.join(tempfile.mkdtemp(prefix="bacpro-guard-"), "guard.log")
    proc, base = start_guarded_app(tempfile.mkdtemp(prefix="bacpro-unconfirmed-"), log)
    try:
        out = subprocess.run(["node", os.path.join(ROOT, "tests/e2e/write_unconfirmed.js"),
                              base, f"127.0.0.1:{sim.port}", "1001"],
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=180, cwd=ROOT)
        rows = [json.loads(line) for line in out.stdout.splitlines() if line.startswith("{")]
        if not rows:
            pytest.fail("write_unconfirmed.js produced no results:\n" + out.stdout[-2000:]
                        + out.stderr[-2000:])
        yield {r["id"]: r for r in rows}
    finally:
        stop_guarded_app(proc, log)
        sim.stop()


@pytest.mark.parametrize("check", CHECKS)
def test_write_unconfirmed_ui(results, check):
    row = results.get(check)
    assert row is not None, f"not run: {check} ({results.get('script completed')})"
    assert row["ok"], row["detail"]
