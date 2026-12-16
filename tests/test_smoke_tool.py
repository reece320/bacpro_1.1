"""tools/smoke_exe.py, the functional smoke test CI runs on the built exe,
passes against the source tree (run through tests/guarded_run.py, so the
network guard is inside bacpro).  Keeps the tool from rotting between
Windows builds: a renamed route or field fails here first."""
import os
import subprocess
import sys

import testenv

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_the_smoke_tool_passes_against_the_source(tmp_path):
    guard = tmp_path / "guard.log"
    env = dict(os.environ, BACPRO_DATA_DIR=str(tmp_path / "data"), BACPRO_GUARD_LOG=str(guard))
    os.makedirs(env["BACPRO_DATA_DIR"])
    run = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "smoke_exe.py"),
                          sys.executable, os.path.join(ROOT, "tests", "guarded_run.py")],
                         cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stdout[-2000:] + run.stderr[-2000:]
    assert "smoke test passed" in run.stdout, run.stdout[-2000:]
    assert "FAIL" not in run.stdout, run.stdout[-2000:]
    # A Device IP scan of the demo is unicast to loopback: nothing was dropped.
    assert "guard active" in guard.read_text(), "the guard was not installed in bacpro"
    assert testenv.read_guard_log(str(guard)) == [], testenv.read_guard_log(str(guard))
