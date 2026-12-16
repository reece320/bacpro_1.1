"""Start bacpro (run.py) with the test network guard installed in it.

The browser tests run the console in its own process and press Scan, which
broadcasts Who-Is on every adapter.  testenv's guard only covers the process
that imports it, so this launcher imports it first, then runs run.py exactly
as the command line would.  Set BACPRO_GUARD_LOG to a file and the guard
writes each packet it drops there (testenv.read_guard_log reads it back).

The caller's BACPRO_DATA_DIR is kept: testenv would otherwise swap in a
folder of its own that the test cannot inspect.
"""
import os
import runpy
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

_data = os.environ.get("BACPRO_DATA_DIR")
import testenv  # noqa: E402  (installs the loopback guard)

assert testenv.BLOCKED is not None

if _data:
    os.environ["BACPRO_DATA_DIR"] = _data

if not getattr(__import__("socket").socket, "_bacpro_guarded", False):
    raise SystemExit("network guard not installed; refusing to start bacpro")

sys.argv = [os.path.join(ROOT, "run.py")] + sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
