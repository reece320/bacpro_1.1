"""The UART shim makes a pseudo-terminal's drain wait as a real UART's does.

bacnet-stack's Linux driver writes a frame, waits for it to leave the line
(tcdrain, as ioctl(TCSBRK, 1)) and only then starts its silence timer
(ports/linux/rs485.c, RS485_Send_Frame). On the virtual RS-485 trunk
(tools/rs485_hub.py) every station is a pseudo-terminal, whose drain
returns at once. A bacnet-stack station that sent a long frame and then
passed the token therefore started its Tusage_timeout about one frame
early: at 9600 baud a 31-octet frame takes 32 ms, so the next station had
3.6 ms of its 35 ms left, less than the 4.17 ms Tturnaround it must wait.
The station retried the token into the reply, and the interop test failed
at 9600 baud about one run in six.

tools/uart_drain_shim.c, preloaded into a station, keeps the time at which
the octets written to each terminal would have left the wire at
BACNET_MSTP_BAUD, and makes the drain wait for it.
"""
import os
import subprocess
import sys

import pytest

import testenv

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

CHILD = r"""
import fcntl, os, sys, termios, time
fd = os.open(sys.argv[1], os.O_RDWR | os.O_NOCTTY)
how = sys.argv[2]
if how != "none":
    os.write(fd, b"\x55" * 96)
started = time.perf_counter()
if how == "ioctl":
    fcntl.ioctl(fd, termios.TCSBRK, 1)        # what bacnet-stack calls
else:
    termios.tcdrain(fd)
print(f"{time.perf_counter() - started:.4f}")
"""

# termios and pty are POSIX modules, imported only by the child above: at the
# top of this file they stopped the Windows suite at collection.  The shim is
# an LD_PRELOAD library for bacnet-stack's Linux port, so it is Linux only.
pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"),
                                reason="platform: the UART shim is an LD_PRELOAD "
                                       "library for bacnet-stack's Linux port")


def _drain_time(how, preload):
    master, slave = os.openpty()
    try:
        env = dict(os.environ, BACNET_MSTP_BAUD="9600")
        if preload:
            env["LD_PRELOAD"] = preload
        proc = subprocess.run([sys.executable, "-c", CHILD, os.ttyname(slave), how],
                              env=env, capture_output=True, text=True, timeout=30)
        assert proc.returncode == 0, proc.stderr
        return float(proc.stdout.strip())
    finally:
        os.close(master)
        os.close(slave)


@pytest.fixture(scope="module")
def shim():
    import shutil
    if not (shutil.which("cc") or shutil.which("gcc")):
        testenv.pytest_skip("a C compiler is needed to build tools/uart_drain_shim.c")
    import uart_shim
    return uart_shim.build()


def test_a_pty_drain_returns_at_once_without_the_shim():
    # The fault the shim exists for: 96 octets at 9600 baud are 100 ms of
    # line time, and the drain does not wait for any of it.
    assert _drain_time("tcdrain", None) < 0.02


@pytest.mark.parametrize("how", ["tcdrain", "ioctl"])
def test_the_drain_waits_for_the_octets_to_leave_the_line(shim, how):
    took = _drain_time(how, shim)
    assert 0.095 <= took <= 0.16, f"{took * 1000:.1f} ms; 96 octets at 9600 baud are 100 ms"


def test_nothing_written_means_no_wait(shim):
    assert _drain_time("none", shim) < 0.02
