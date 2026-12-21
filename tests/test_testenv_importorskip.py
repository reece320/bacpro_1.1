"""A reference tool the tests import must be there when the run says it must.

pytest.importorskip skips the whole module when bacpypes3, pymodbus or
PyYAML is missing, even under BACPRO_REQUIRE_ORACLES=1 (CI, and the release
check), so a run could pass with the independent checks never run.
testenv.pytest_importorskip fails instead under that flag, and skips
otherwise, at module level as well as inside a test.
"""
import os
import subprocess
import sys
import textwrap

import pytest

import testenv

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MISSING = "bacpro_no_such_module_for_this_test"


def test_it_returns_the_module():
    assert testenv.pytest_importorskip("json").dumps([1]) == "[1]"


def test_a_missing_tool_fails_when_it_is_required(monkeypatch):
    monkeypatch.setenv("BACPRO_REQUIRE_ORACLES", "1")
    with pytest.raises(pytest.fail.Exception, match="required check could not run"):
        testenv.pytest_importorskip(MISSING)


def test_a_missing_tool_skips_when_it_is_not_required(monkeypatch):
    monkeypatch.delenv("BACPRO_REQUIRE_ORACLES", raising=False)
    with pytest.raises(pytest.skip.Exception):
        testenv.pytest_importorskip(MISSING)


def _run_module(tmp_path, required):
    """A test module that imports a missing tool at its top, run by pytest."""
    (tmp_path / "test_needs_tool.py").write_text(textwrap.dedent(f"""
        import sys
        sys.path.insert(0, {ROOT!r})
        import testenv
        tool = testenv.pytest_importorskip({MISSING!r})

        def test_uses_it():
            assert tool
        """), encoding="utf-8")
    env = dict(os.environ)
    env.pop("BACPRO_REQUIRE_ORACLES", None)
    if required:
        env["BACPRO_REQUIRE_ORACLES"] = "1"
    return subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                           str(tmp_path)], capture_output=True, text=True, env=env,
                          cwd=str(tmp_path), timeout=120)


def test_at_module_level_it_fails_the_run_when_required(tmp_path):
    out = _run_module(tmp_path, required=True)
    assert out.returncode != 0, out.stdout
    assert "required check could not run" in out.stdout, out.stdout


def test_at_module_level_it_skips_the_module_when_not_required(tmp_path):
    out = _run_module(tmp_path, required=False)
    # pytest exits 5 ("no tests ran") when its only module was skipped.
    assert out.returncode == 5, out.stdout
    assert "1 skipped" in out.stdout, out.stdout
