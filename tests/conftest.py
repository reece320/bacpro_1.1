"""Shared fixtures for the end-to-end audit suite.

Safety: every fixture talks to loopback only.  BACnet traffic goes to bacpro's
own simulator (or bacpypes3 in the legacy suite), Modbus traffic to bacpro's
slave, a pymodbus server or a scripted TCP stub on 127.0.0.1.
"""
import os
import socket
import struct
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import testenv  # noqa: E402,F401  (first: throwaway BACPRO_DATA_DIR)

import pytest  # noqa: E402

# bacnet-stack's MS/TP bacserv and the virtual RS-485 hub need POSIX ptys,
# and the MS/TP frame oracle is built from the same bacnet-stack tree.  Its
# BACnet/IP programs run in Linux network namespaces.  Left
# out on Windows (not skipped: there is nothing to run them against); Linux
# CI runs them with bacnet-stack built from a pinned commit.
collect_ignore = [] if os.name == "posix" else ["test_interop_mstp_stack.py",
                                                "test_interop_bacnet_stack.py",
                                                "test_conformance_independent_mstp_frames.py"]


def start_guarded_app(data_dir: str, log_path: str):
    """Start bacpro in its own process with the network guard inside it.

    Returns ``(proc, base_url)``.  Pair with :func:`stop_guarded_app`, which
    fails the test if the app tried to reach anything but a Who-Is broadcast.
    """
    import subprocess
    import urllib.request

    port = free_port(socket.SOCK_STREAM)
    env = dict(os.environ, BACPRO_DATA_DIR=data_dir, BACPRO_GUARD_LOG=log_path)
    proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "tests", "guarded_run.py"),
                             "--headless", "--keep-alive", "--port", str(port)],
                            cwd=ROOT, env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            urllib.request.urlopen(base + "/api/status", timeout=0.5)
            break
        except Exception:
            if proc.poll() is not None:
                raise RuntimeError("bacpro exited at start (guard missing?)")
            time.sleep(0.2)
    return proc, base


def stop_guarded_app(proc, log_path: str) -> None:
    import subprocess

    proc.terminate()
    try:
        proc.wait(5)
    except subprocess.TimeoutExpired:
        proc.kill()
    assert os.path.exists(log_path), "bacpro ran without the network guard"
    bad = testenv.forbidden(testenv.read_guard_log(log_path))
    assert not bad, f"bacpro tried to reach a real network: {sorted(set(bad))[:5]}"


def free_port(kind=socket.SOCK_DGRAM) -> int:
    sock = socket.socket(socket.AF_INET, kind)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


@pytest.fixture(scope="session")
def server():
    import server as srv
    return srv


@pytest.fixture
def api(server):
    return server.app.test_client()


@pytest.fixture
def bsim_factory(server):
    """Start BACnet simulators on free loopback ports; stop them afterwards."""
    from bacnet.simulator import BacnetSimulator
    started = []

    def make(cls=BacnetSimulator, **kwargs):
        sim = cls(port=free_port(), **kwargs)
        sim.start()
        started.append(sim)
        time.sleep(0.15)
        server.ip_client.demo_target = False
        server.CACHE.clear()
        return sim

    yield make
    for sim in started:
        sim.stop()
    server.CACHE.clear()


@pytest.fixture
def bsim(bsim_factory):
    return bsim_factory()


@pytest.fixture
def msim():
    from modbus.slave import ModbusTcpSlave
    sim = ModbusTcpSlave(host="127.0.0.1", port=free_port(socket.SOCK_STREAM),
                         units=[1, 2, 44])
    sim.start()
    yield sim
    sim.stop()


@pytest.fixture
def mconnected(api, msim):
    """The HTTP API connected to the bacpro Modbus slave, unit 1."""
    res = api.post("/api/modbus/connect", json={
        "mode": "tcp", "host": "127.0.0.1", "port": msim.port, "unit": 1,
        "timeout": 1.0})
    assert res.status_code == 200, res.get_json()
    yield msim
    api.post("/api/modbus/disconnect", json={})


class ScriptedTcpSlave:
    """A Modbus TCP stub whose replies are scripted per request.

    ``behaviour(n, txn, unit, pdu)`` returns a list of actions:
    ``("send", bytes)`` (a raw MBAP frame), ``("sleep", seconds)`` or
    ``("close",)``.  ``reply(...)`` builds a normal frame.
    """

    def __init__(self, behaviour):
        self.behaviour = behaviour
        self.requests = []          # (txn, unit, pdu)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self.running = True
        threading.Thread(target=self._accept, daemon=True).start()

    @staticmethod
    def reply(txn, unit, pdu):
        return struct.pack(">HHHB", txn, 0, len(pdu) + 1, unit) + pdu

    def _accept(self):
        while self.running:
            try:
                conn, _ = self.sock.accept()
            except (socket.timeout, OSError):
                continue
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        conn.settimeout(0.2)
        buf = b""
        try:
            while self.running:
                try:
                    chunk = conn.recv(4096)
                except socket.timeout:
                    continue
                if not chunk:
                    return
                buf += chunk
                while len(buf) >= 7:
                    txn, _p, length, unit = struct.unpack(">HHHB", buf[:7])
                    if len(buf) < 6 + length:
                        break
                    pdu = buf[7:6 + length]
                    buf = buf[6 + length:]
                    self.requests.append((txn, unit, pdu))
                    n = len(self.requests)
                    for action in self.behaviour(n, txn, unit, pdu):
                        if action[0] == "sleep":
                            time.sleep(action[1])
                        elif action[0] == "send":
                            conn.sendall(action[1])
                        elif action[0] == "close":
                            conn.close()
                            return
        except OSError:
            pass

    def close(self):
        self.running = False
        try:
            self.sock.close()
        except OSError:
            pass


@pytest.fixture
def scripted():
    made = []

    def make(behaviour):
        stub = ScriptedTcpSlave(behaviour)
        made.append(stub)
        return stub

    yield make
    for stub in made:
        stub.close()


def pytest_sessionfinish(session, exitstatus):
    """Fail the run if any test tried to reach a real network.

    testenv's guard drops every non-loopback packet.  Who-Is broadcasts to
    47808 are an expected side effect of a scan; anything else is a test
    that would have talked to the site LAN.
    """
    bad = testenv.forbidden()
    if bad:
        print(f"\n[testenv] FAIL: traffic other than Who-Is broadcasts tried "
              f"to leave loopback: {sorted(set(bad))[:5]}")
        session.exitstatus = 1
