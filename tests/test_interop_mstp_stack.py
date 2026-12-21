"""bacpro against bacnet-stack's ``bacserv`` on MS/TP, at every standard baud.

Independent evidence for the MS/TP data link: two bacnet-stack controllers
(``bacserv`` built with ``make BACDL=mstp server``) and bacpro share a
virtual RS-485 trunk made of ptys (tools/rs485_hub.py).  Through the HTTP
API the console uses, bacpro must detect the baud, join the token ring
without a collision it takes part in, find both controllers, load their
points with a value and a name for each, write priority 8, read the value
and slot 8 back, and relinquish (tools/interop_mstp.py ``run``).

bacserv is taken from ``$BACPRO_BACSERV_MSTP``; CI builds it from a pinned
bacnet-stack commit (.github/workflows/tests.yml).  POSIX only: bacserv's
MS/TP port and the hub need ptys, so tests/conftest.py leaves this file out
on Windows, where the other MS/TP tests still run.
"""
from __future__ import annotations

import os
import sys
import tempfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import testenv  # noqa: E402

BAUDS = [9600, 19200, 38400, 57600, 76800, 115200]


@pytest.fixture(scope="module")
def bacserv():
    path = os.environ.get("BACPRO_BACSERV_MSTP", "")
    if not path or not os.access(path, os.X_OK):
        testenv.pytest_skip("bacnet-stack bacserv (MS/TP build) not found: "
                            "set BACPRO_BACSERV_MSTP")
    return path


@pytest.mark.parametrize("baud", BAUDS)
def test_bacpro_on_a_trunk_with_bacnet_stack_controllers(bacserv, baud, server):
    from interop_mstp import run

    with tempfile.TemporaryDirectory(prefix="bacpro-mstp-interop-") as workdir:
        result = run(bacserv, baud, count=2, latency=0.0, echo=False,
                     bacpro_mac="auto", workdir=workdir)
        logs = {}
        if result["errors"]:
            # Only the log files: bacserv leaves a "files" folder here, and
            # opening it raised IsADirectoryError, which hid the real error.
            for name in sorted(os.listdir(workdir)):
                path = os.path.join(workdir, name)
                if os.path.isfile(path):
                    with open(path, errors="replace") as fh:
                        logs[name] = fh.read()[-2000:]
    detail = {k: v for k, v in result.items() if k not in ("errors",)}
    assert result["errors"] == [], f"{result['errors']}\n{detail}\n{logs}"
    assert result["detected_baud"] == baud
    assert result["found"] == [2, 3]
    assert result["write_target"]
