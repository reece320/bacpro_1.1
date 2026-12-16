"""Phase 5: fuzzing, scale and security.  Loopback only."""
import os
import random
import re
import socket
import struct
import subprocess
import sys
import tempfile
import time
import tracemalloc
import urllib.request

import pytest

from bacnet import encoding as enc
from bacnet.client import parse_complex_ack, parse_iam, parse_rpm_ack
from modbus import codec as mc
import testenv  # noqa: E402  (already imported first by conftest)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SEED = 1357


def _mutate(rng, frame: bytes) -> bytes:
    data = bytearray(frame)
    for _ in range(rng.randint(1, 4)):
        op = rng.random()
        if op < 0.4 and data:
            data[rng.randrange(len(data))] = rng.randrange(256)
        elif op < 0.6 and data:
            del data[rng.randrange(len(data)):]
        elif op < 0.8:
            data[rng.randrange(len(data) + 1):rng.randrange(len(data) + 1)] = bytes(
                rng.randrange(256) for _ in range(rng.randint(1, 8)))
        else:
            data += bytes(rng.randrange(256) for _ in range(rng.randint(1, 40)))
    return bytes(data)


SEEDS_BACNET = [
    bytes.fromhex("810b00190120ffff00ff1000c4020003e92205c4910021"
                  "0f"),                                     # I-Am (broadcast)
    bytes.fromhex("810a001b010030010c0c0080000119554e4415a3d70a"),  # RP-ACK
    bytes.fromhex("810a000d0100500f0f9102910a"),               # Error PDU
    bytes.fromhex("810a0009010060010a"),                       # Reject
    bytes.fromhex("810a000901007101040a"),                     # Abort
    bytes.fromhex("810a0010010038010002"),                     # segment
    bytes.fromhex("8104001003e80001bac00120ffff00ff1008"),     # Forwarded NPDU
    bytes.fromhex("81000006 0000".replace(" ", "")),           # BVLC result
    bytes.fromhex("810300100a00000ebac0"),                    # Read-BDT-ACK
]


def test_fuzz_bacnet_frames(server, bsim):
    """RS-01 -- 20k mutated frames: the decoder never hangs, memory stays flat,
    and after 5k malformed datagrams on the wire the live receive thread still
    serves a real ReadProperty (a malformed frame must never deafen the tool)."""
    rng = random.Random(SEED)
    client = server.ip_client
    raised = 0
    tracemalloc.start()
    started = time.time()
    snap0 = None
    for i in range(20000):
        frame = _mutate(rng, rng.choice(SEEDS_BACNET)) if rng.random() < 0.85 else \
            bytes(rng.randrange(256) for _ in range(rng.randint(0, 64)))
        try:
            client._handle_frame(frame, ("127.0.0.9", 47808), 47808)
        except Exception:  # noqa: BLE001 - _recv_loop contains these
            raised += 1
        if i == 2000:
            snap0 = tracemalloc.get_traced_memory()[0]
    grown = tracemalloc.get_traced_memory()[0] - (snap0 or 0)
    tracemalloc.stop()
    assert time.time() - started < 60, "receive path too slow / hang suspected"
    assert grown < 5_000_000, f"memory grew {grown} bytes"

    tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    for _ in range(5000):
        frame = _mutate(rng, rng.choice(SEEDS_BACNET))
        tx.sendto(frame, ("127.0.0.1", client.port))
    tx.close()
    time.sleep(0.5)
    with client._iam_lock:
        client._iams.clear()
    name = server.link_read(("127.0.0.1", bsim.port), 8, 1001, 77, device=1001)
    assert name == "AHU-1"
    print(f"decoder exceptions contained by _recv_loop: {raised}")


@pytest.mark.parametrize("fn,seed", [
    (parse_iam, bytes.fromhex("1000c4020003e92205c4910021" "0f")),
    (parse_complex_ack, bytes.fromhex("30010c0c0080000119554e4415a3d70a")),
    (parse_rpm_ack, bytes.fromhex("0c0080000119551e4441a8000029")),
])
def test_fuzz_bacnet_decoders(fn, seed):
    """RS-02 -- decoders fail with an exception or None; they never hang."""
    rng = random.Random(SEED)
    started = time.time()
    for _ in range(5000):
        data = _mutate(rng, seed)
        t = time.time()
        try:
            fn(data)
        except Exception:  # noqa: BLE001 - any clean exception is acceptable here
            pass
        assert time.time() - t < 0.5, data.hex()
    assert time.time() - started < 30


def test_fuzz_tag_reader_terminates():
    """read_tag on garbage must make progress or raise -- no infinite loops."""
    rng = random.Random(SEED)
    for _ in range(5000):
        data = bytes(rng.randrange(256) for _ in range(rng.randint(1, 16)))
        pos = 0
        steps = 0
        while pos < len(data) and steps < 64:
            try:
                _tag, _ctx, length, nxt = enc.read_tag(data, pos)
            except Exception:  # noqa: BLE001
                break
            assert nxt + length > pos, data.hex()
            pos = nxt + length
            steps += 1


def test_fuzz_modbus():
    """RS-03 -- response parsers raise ModbusError only."""
    rng = random.Random(SEED)
    bad = []
    for _ in range(20000):
        pdu = bytes(rng.randrange(256) for _ in range(rng.randint(0, 20)))
        for fn in (mc.parse_response, mc.parse_mbap, mc.parse_rtu,
                   mc.parse_device_id_response):
            try:
                fn(pdu)
            except mc.ModbusError:
                pass
            except Exception as exc:  # noqa: BLE001
                bad.append((fn.__name__, pdu.hex(), repr(exc)))
    assert not bad, bad[:5]


def test_fuzz_modbus_slave(msim):
    """RS-04 -- garbage on the wire does not kill the slave."""
    rng = random.Random(SEED)
    for _ in range(40):
        s = socket.create_connection(("127.0.0.1", msim.port), timeout=1)
        try:
            s.sendall(bytes(rng.randrange(256) for _ in range(rng.randint(1, 300))))
        except OSError:
            pass
        s.close()
    from modbus.master import ModbusMaster, TcpTransport
    m = ModbusMaster(TcpTransport("127.0.0.1", msim.port, timeout=1.0), unit=1)
    try:
        assert m.read_holding_registers(0, 2) == [100, 107]
    finally:
        m.close()


# ------------------------------------------------------------------ scale
def test_large_site_500_devices(server):
    """RS-05 -- 500 controllers through the identity registry and row builder."""
    import inventory as inv
    started = time.time()
    rows = []
    for i in range(500):
        iam = {"device_instance": 100000 + i, "address": (f"10.1.{i // 250}.{i % 250 + 1}", 47808),
               "max_apdu": 1476, "segmentation": 3, "vendor_id": 5,
               "network": None, "mac": None}
        rows.append(server._row_from_iam(iam, "ip"))
        inv.observe(100000 + i, iam["address"][0], 47808, "ip")
    inv.save(force=True)
    assert len(rows) == 500 and len({r["instance"] for r in rows}) == 500
    assert all(100000 + i in inv.known_instances() for i in (0, 250, 499))
    assert time.time() - started < 5
    for i in range(500):
        inv.forget(100000 + i)


def test_ten_thousand_points(server, bsim_factory):
    """RS-06 -- a 10,000-object controller loads, every object named."""
    sim = bsim_factory(large_points=10000)
    started = time.time()
    data = server.load_device(("127.0.0.1", sim.port), 4004, refresh=True)
    elapsed = time.time() - started
    objs = [o for o in data["objects"] if o["type"] != 8]
    assert len(objs) >= 10000, len(objs)
    assert all(o.get("name") for o in objs)
    assert elapsed < 60, elapsed


# --------------------------------------------------------------- security
SECRET_RE = re.compile(r"(password|passwd|secret|api[_-]?key|token)\s*[:=]\s*['\"][^'\"]{4,}",
                       re.I)


# Matches of SECRET_RE that are not credentials: the names of MS/TP frame
# types and master-node states in bacnet/mstp.py ("Token", "use-token", ...).
# Listed one by one, so any other match -- a real token anywhere -- still fails.
NOT_SECRETS = {
    ("mstp.py", 'TOKEN: "Token'),
    ("mstp.py", 'TOKEN = "use-token'),
    ("mstp.py", 'TOKEN = "done-with-token'),
    ("mstp.py", 'TOKEN = "pass-token'),
    ("mstp.py", 'TOKEN = "no-token'),
}


def test_no_hardcoded_credentials():
    """RS-07."""
    hits = []
    for base, _dirs, files in os.walk(ROOT):
        if any(p in base for p in (".git", "node_modules", "tests", "__pycache__")):
            continue
        for name in files:
            if name.endswith((".py", ".js", ".html", ".json", ".spec", ".iss", ".yml")):
                text = open(os.path.join(base, name), encoding="utf-8", errors="ignore").read()
                hits += [(name, m.group(0)) for m in SECRET_RE.finditer(text)
                         if (name, m.group(0)) not in NOT_SECRETS]
    assert not hits, hits


def test_server_main_binds_loopback():
    """RS-10 -- running server.py directly must not expose writes to the LAN."""
    src = open(os.path.join(ROOT, "server.py"), encoding="utf-8").read()
    main = src[src.rindex('if __name__ == "__main__"'):]
    assert "0.0.0.0" not in main, main


def test_no_write_on_startup(server):
    """RS-11 -- importing/starting bacpro and running a scan writes nothing."""
    from bacnet.simulator import BacnetSimulator
    sim = BacnetSimulator(port=0)
    sim.start()
    try:
        server.ip_client.who_is(targets=[("127.0.0.1", sim.port)], unicast_only=True,
                                timeout=1.0)
        server.load_device(("127.0.0.1", sim.port), 1001, refresh=True)
        assert sim.write_log == []
    finally:
        sim.stop()


def test_log_has_no_secrets():
    """RS-08 -- a verbose run logs no cookies, auth headers or origins."""
    port_sock = socket.socket()
    port_sock.bind(("127.0.0.1", 0))
    port = port_sock.getsockname()[1]
    port_sock.close()
    data = tempfile.mkdtemp(prefix="bacpro-log-")
    guard_log = os.path.join(tempfile.mkdtemp(prefix="bacpro-guard-"), "guard.log")
    env = dict(os.environ, BACPRO_DATA_DIR=data, XDG_DATA_HOME=data,
               BACPRO_GUARD_LOG=guard_log)
    proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "tests", "guarded_run.py"),
                             "--headless", "--keep-alive", "--verbose", "--port", str(port)],
                            cwd=ROOT, env=env, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    try:
        base = f"http://127.0.0.1:{port}"
        for _ in range(100):
            try:
                urllib.request.urlopen(base + "/api/status", timeout=0.5)
                break
            except Exception:
                time.sleep(0.2)
        req = urllib.request.Request(base + "/api/status", headers={
            "Cookie": "session=SUPERSECRETCOOKIE", "Authorization": "Bearer SUPERSECRETTOKEN"})
        urllib.request.urlopen(req, timeout=2)
        time.sleep(0.5)
    finally:
        proc.terminate()
        proc.wait(5)
    assert os.path.exists(guard_log), "bacpro ran without the network guard"
    assert not testenv.forbidden(testenv.read_guard_log(guard_log))
    logs = []
    for base_dir, _d, files in os.walk(data):
        for f in files:
            if f.endswith(".log") or ".log." in f:
                logs.append(open(os.path.join(base_dir, f), encoding="utf-8",
                                 errors="ignore").read())
    assert logs, "no log written"
    joined = "\n".join(logs)
    assert "SUPERSECRET" not in joined
