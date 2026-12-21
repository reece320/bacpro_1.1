"""test_discovery's bacpypes3 checks fail, not skip, when the oracles are required.

Three checks in test_discovery.py compare bacpro with bacpypes3, the
independent stack. When bacpypes3 could not be imported they printed
"SKIP" and returned, so a run with BACPRO_REQUIRE_ORACLES=1 (CI and
check_release) still passed without that evidence. testenv.skip() is the
rule the other scripts follow: a missing oracle fails the run when the
oracles are required, and is a reported skip otherwise.
"""
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CHILD = r"""
import sys
sys.modules["bacpypes3"] = None          # any bacpypes3 import now fails
sys.path.insert(0, ROOT)
import test_discovery
getattr(test_discovery, NAME)()
print("RETURNED")
"""

ORACLE_CHECKS = ["test_encoding", "test_real_stack_interop", "test_rpm_encoding"]


def _run(name, required):
    env = dict(os.environ)
    env.pop("BACPRO_REQUIRE_ORACLES", None)
    if required:
        env["BACPRO_REQUIRE_ORACLES"] = "1"
    code = CHILD.replace("ROOT", repr(ROOT), 1).replace("NAME", repr(name), 1)
    return subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=120)


@pytest.mark.parametrize("name", ORACLE_CHECKS)
def test_missing_bacpypes3_fails_when_oracles_are_required(name):
    proc = _run(name, required=True)
    assert proc.returncode != 0, proc.stdout[-1500:]
    assert "required check could not run" in proc.stdout, proc.stdout[-1500:]
    assert "RETURNED" not in proc.stdout


@pytest.mark.parametrize("name", ORACLE_CHECKS)
def test_missing_bacpypes3_is_a_reported_skip_otherwise(name):
    proc = _run(name, required=False)
    assert proc.returncode == 0, proc.stdout[-1500:] + proc.stderr[-1500:]
    assert "  SKIP  " in proc.stdout and "bacpypes3" in proc.stdout, proc.stdout[-1500:]
