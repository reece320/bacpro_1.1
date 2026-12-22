"""test_ui.py fails, not skips, when Node is missing and the tools are required.

test_ui.py checks that the console's target validator (static/app.js, run
in Node) and the server agree. Without Node it printed "SKIP" and exited
0, so a run with BACPRO_REQUIRE_ORACLES=1 passed without that check. It
now goes through testenv.skip(), like the other scripts.
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _run(required):
    env = dict(os.environ, PATH="")           # no node on PATH
    env.pop("BACPRO_REQUIRE_ORACLES", None)
    if required:
        env["BACPRO_REQUIRE_ORACLES"] = "1"
    return subprocess.run([sys.executable, os.path.join(ROOT, "test_ui.py")],
                          cwd=ROOT, env=env, capture_output=True, text=True,
                          timeout=120)


def test_missing_node_fails_when_tools_are_required():
    proc = _run(required=True)
    assert proc.returncode != 0, proc.stdout[-1500:]
    assert "required check could not run" in proc.stdout, proc.stdout[-1500:]


def test_missing_node_is_a_reported_skip_otherwise():
    proc = _run(required=False)
    assert proc.returncode == 0, proc.stdout[-1500:] + proc.stderr[-1500:]
    assert "SKIP" in proc.stdout and "node" in proc.stdout, proc.stdout[-1500:]
