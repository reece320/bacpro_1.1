"""Give every test run its own throwaway data folder, and keep it off the LAN.

Import this first in each test file, before ``server`` or ``run``::

    import testenv  # noqa: F401  (first: private data folder)

``server`` loads the device inventory and settings from the per-user data
folder the moment it is imported.  The tests then scan dozens of simulated
controllers, write device caches and change settings; run against the real
folder, the suite filled an operator's device list with simulators and
deleted their cached point lists.  ``BACPRO_DATA_DIR`` sends ``server`` and
``run`` to a fresh temporary folder instead, which is removed at exit.

The second job is the network guard (ported from claude/friendly-bohr-lfjsoj,
commit 248c89b).  A broadcast scan sends Who-Is to the machine's real subnets,
so a test that drives a scan would reach the site LAN of whoever runs the
suite.  Every datagram or TCP connection to an address that is not loopback
(or one of this machine's own unicast addresses) is dropped and recorded.
Anything recorded other than a Who-Is broadcast to UDP 47808 fails the run.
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


def pytest_skip(reason: str) -> None:
    """Inside a pytest test: skip it, or fail it under BACPRO_REQUIRE_ORACLES=1.

    ``skip`` above only prints and returns, which suits the legacy scripts; a
    pytest test that called it went on and crashed on the missing tool."""
    import pytest
    if os.environ.get("BACPRO_REQUIRE_ORACLES") == "1":
        pytest.fail(f"required check could not run: {reason}", pytrace=False)
    pytest.skip(reason)


def pytest_importorskip(name: str):
    """``pytest.importorskip`` for the tests' reference tools (bacpypes3,
    pymodbus, PyYAML): the module, or a skip, or a failure under
    BACPRO_REQUIRE_ORACLES=1.  pytest's own skips even then, so a run could
    pass with the independent checks never run.  Works at module level."""
    import importlib
    import pytest
    try:
        return importlib.import_module(name)
    except ImportError as exc:
        reason = f"{name} is not installed ({exc})"
        if os.environ.get("BACPRO_REQUIRE_ORACLES") == "1":
            pytest.fail(f"required check could not run: {reason}", pytrace=False)
        pytest.skip(reason, allow_module_level=True)


BLOCKED: list = []
WHO_IS_PORT = 47808
# The ports a scan may broadcast its Who-Is to: 47808, plus any port a test
# set as the "BACnet/IP UDP port" (tests/test_bacnet_port.py adds its own).
WHO_IS_PORTS = {WHO_IS_PORT}


def forbidden(entries=None) -> list:
    """Blocked traffic that is *not* an expected Who-Is broadcast.

    A broadcast scan legitimately tries 255.255.255.255:47808 and each
    adapter's directed broadcast (x.x.x.255:47808 on a /24), or the same on
    a port a test configured (WHO_IS_PORTS); the guard drops those, which is
    the point.  Anything else -- a unicast, a TCP connection,
    a broadcast to another port -- means a test tried to talk to a real
    network and is a failure.
    """
    out = []
    for kind, host, port in (BLOCKED if entries is None else entries):
        broadcast = host == "255.255.255.255" or str(host).endswith(".255")
        if kind == "udp" and port in WHO_IS_PORTS and broadcast:
            continue
        out.append((kind, host, port))
    return out


def guard_loopback() -> list:
    """Keep every packet this process sends on 127.0.0.0/8.

    A broadcast scan with the demo network running also sends Who-Is to the
    machine's real subnets (255.255.255.255, directed broadcasts).  A
    datagram, or a TCP connection, to any other address is dropped and
    recorded in the returned list.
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

    log_path = os.environ.get("BACPRO_GUARD_LOG")

    def record(entry):
        BLOCKED.append(entry)
        # A separate process (the app the browser tests drive) reports what
        # it dropped through this file, written as it happens: the process is
        # usually killed, so an exit hook would never run.
        if log_path:
            try:
                with open(log_path, "a", encoding="utf-8") as fh:
                    fh.write(f"{entry[0]} {entry[1]} {entry[2]}\n")
            except OSError:
                pass

    if log_path:
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(f"# guard active pid {os.getpid()}\n")

    real_sendto = _socket_mod.socket.sendto
    real_connect = _socket_mod.socket.connect
    real_connect_ex = _socket_mod.socket.connect_ex

    def sendto(self, data, *args):
        addr = args[-1]
        if self.family == _socket_mod.AF_INET and not loopback(addr):
            record(("udp", addr[0], addr[1]))
            return len(data)
        return real_sendto(self, data, *args)

    def _check_connect(self, addr):
        # A UDP connect() sends nothing (netinfo uses it to find a route);
        # a TCP one does.
        return not (self.type == _socket_mod.SOCK_STREAM
                    and self.family == _socket_mod.AF_INET and not loopback(addr))

    def connect(self, addr):
        if not _check_connect(self, addr):
            record(("tcp", addr[0], addr[1]))
            raise ConnectionRefusedError(f"test guard: {addr[0]} is not loopback")
        return real_connect(self, addr)

    def connect_ex(self, addr):
        if not _check_connect(self, addr):
            record(("tcp", addr[0], addr[1]))
            return 111
        return real_connect_ex(self, addr)

    _socket_mod.socket.sendto = sendto
    _socket_mod.socket.connect = connect
    _socket_mod.socket.connect_ex = connect_ex
    _socket_mod.socket._bacpro_guarded = True
    return BLOCKED


def read_guard_log(path: str) -> list:
    """What a guarded child process dropped, as ``(kind, host, port)``."""
    out = []
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) == 3 and not line.startswith("#"):
                    out.append((parts[0], parts[1], int(parts[2])))
    except OSError:
        pass
    return out


def _report_blocked():
    if not BLOCKED:
        return
    dests = sorted({f"{kind}:{host}:{port}" for kind, host, port in BLOCKED})
    print(f"[testenv] network guard dropped {len(BLOCKED)} packet(s) to "
          f"non-loopback addresses: {', '.join(dests[:8])}"
          + (" ..." if len(dests) > 8 else ""))
    bad = forbidden()
    if bad and "pytest" not in sys.modules:
        # pytest reports this itself (conftest); a legacy script must fail.
        print(f"  FAIL  traffic other than Who-Is broadcasts tried to leave "
              f"loopback: {sorted(set(bad))[:5]}")
        sys.stdout.flush()
        shutil.rmtree(DATA_DIR, ignore_errors=True)
        os._exit(1)


# Every test run is loopback-only unless explicitly allowed: the suite must
# never send a Who-Is, a write or a BBMD registration to a real network.
if os.environ.get("BACPRO_TEST_ALLOW_NETWORK") != "1":
    guard_loopback()
    atexit.register(_report_blocked)
