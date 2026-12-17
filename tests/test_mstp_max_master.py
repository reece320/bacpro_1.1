"""Max_Master is used as given, or refused; never quietly changed.

Max_Master decides which addresses bacpro polls for masters and so which
stations it passes the token to.  The API refuses a Max_Master below
bacpro's MAC, but the transport itself raised it to the MAC (and cut
anything above 127 to 127) without a word, so any other caller -- a script,
a future feature, a simulated device -- would poll addresses the operator
never configured.  It now refuses, as it already did for a bad MAC.
"""
import os
import sys
import types

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from bacnet.mstp import MstpTransport  # noqa: E402


def _port():
    return types.SimpleNamespace(baudrate=38400)


@pytest.mark.parametrize("mac,max_master", [(50, 30), (1, 0), (5, 128), (5, -1), (5, 255)])
def test_a_max_master_that_does_not_fit_is_refused(mac, max_master):
    with pytest.raises(ValueError, match="Max_Master"):
        MstpTransport(_port(), mac=mac, max_master=max_master)


@pytest.mark.parametrize("mac,max_master", [(50, 50), (0, 0), (1, 127), (3, 4)])
def test_a_max_master_that_fits_is_used_as_given(mac, max_master):
    transport = MstpTransport(_port(), mac=mac, max_master=max_master)
    assert transport.max_master == max_master
