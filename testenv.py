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


BLOCKED: list = []


def guard_loopback() -> list:
    """Keep every packet this process sends on 127.0.0.0/8.

    A broadcast scan with the demo network running also sends Who-Is to the
    machine's real subnets (255.255.255.255, directed broadcasts).  Tests
    that drive that path call this first: a datagram, or a TCP connection,
    to any other address is dropped and recorded in the returned list, which
    the test then checks is empty of anything but those blocked broadcasts.
    """
    import ipaddress
    import socket as _socket_mod

    if getattr(_socket_mod.socket, "_bacpro_guarded", False):
        return BLOCKED

    own = {}

    def local_address(ip) -> bool:
        """An address of this machine: a datagram to it never leaves."""
        if ip not in own:
            probe = _socket_mod._socket.socket(_socket_mod.AF_INET, _socket_mod.SOCK_DGRAM)
            try:
                probe.bind((ip, 0))
                own[ip] = True
            except OSError:
                own[ip] = False
            finally:
                probe.close()
        return own[ip]

    def loopback(addr) -> bool:
        try:
            ip = ipaddress.ip_address(addr[0])
        except (ValueError, TypeError, IndexError):
            return addr[0] == "localhost"
        if ip.is_loopback:
            return True
        return (ip.version == 4 and not str(ip).endswith(".255")
                and local_address(str(ip)))

    real_sendto = _socket_mod.socket.sendto
    real_connect = _socket_mod.socket.connect
    real_connect_ex = _socket_mod.socket.connect_ex

    def sendto(self, data, *args):
        addr = args[-1]
        if self.family == _socket_mod.AF_INET and not loopback(addr):
            BLOCKED.append(("udp", addr[0], addr[1]))
            return len(data)
        return real_sendto(self, data, *args)

    def _check_connect(self, addr):
        # A UDP connect() sends nothing (netinfo uses it to find a route);
        # a TCP one does.
        return not (self.type == _socket_mod.SOCK_STREAM
                    and self.family == _socket_mod.AF_INET and not loopback(addr))

    def connect(self, addr):
        if not _check_connect(self, addr):
            BLOCKED.append(("tcp", addr[0], addr[1]))
            raise ConnectionRefusedError(f"test guard: {addr[0]} is not loopback")
        return real_connect(self, addr)

    def connect_ex(self, addr):
        if not _check_connect(self, addr):
            BLOCKED.append(("tcp", addr[0], addr[1]))
            return 111
        return real_connect_ex(self, addr)

    _socket_mod.socket.sendto = sendto
    _socket_mod.socket.connect = connect
    _socket_mod.socket.connect_ex = connect_ex
    _socket_mod.socket._bacpro_guarded = True
    return BLOCKED


def _report_blocked():
    if BLOCKED:
        dests = sorted({f"{kind}:{host}:{port}" for kind, host, port in BLOCKED})
        print(f"[testenv] network guard dropped {len(BLOCKED)} packet(s) to "
              f"non-loopback addresses: {', '.join(dests[:8])}"
              + (" ..." if len(dests) > 8 else ""))


# Every test run is loopback-only unless explicitly allowed: the suite must
# never send a Who-Is, a write or a BBMD registration to a real network.
if os.environ.get("BACPRO_TEST_ALLOW_NETWORK") != "1":
    guard_loopback()
    atexit.register(_report_blocked)
