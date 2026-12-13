"""Give every test run its own throwaway data folder.

Import this first in each test file, before ``server`` or ``run``::

    import testenv  # noqa: F401  (first: private data folder)

``server`` loads the device inventory and settings from the per-user data
folder the moment it is imported.  The tests then scan dozens of simulated
controllers, write device caches and change settings; run against the real
folder, the suite filled an operator's device list with simulators and
deleted their cached point lists.  ``BACPRO_DATA_DIR`` sends ``server`` and
``run`` to a fresh temporary folder instead, which is removed at exit.
"""
import atexit
import os
import shutil
import sys
import tempfile

if "server" in sys.modules or "run" in sys.modules:
    # Too late: the server has already loaded the real inventory and settings
    # and would write them back.  Fail loudly rather than run unprotected.
    raise RuntimeError("import testenv before server or run, so the tests "
                       "cannot touch the real bacpro data folder")

DATA_DIR = tempfile.mkdtemp(prefix="bacpro-test-")
os.environ["BACPRO_DATA_DIR"] = DATA_DIR
atexit.register(shutil.rmtree, DATA_DIR, ignore_errors=True)


def skip(reason: str, required: bool = True) -> None:
    """Report a check that could not run.

    ``required`` marks a skip caused by a missing test dependency (bacpypes3,
    pymodbus, Node) rather than by the platform.  With
    ``BACPRO_REQUIRE_ORACLES=1``, as CI sets it, such a skip ends the run with
    a failure: an interop check that silently skips proves nothing.
    """
    if required and os.environ.get("BACPRO_REQUIRE_ORACLES") == "1":
        print(f"  FAIL  required check could not run: {reason}")
        raise SystemExit(1)
    print(f"  SKIP  {reason}")
