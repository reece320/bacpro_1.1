"""The built-in Modbus slave simulator only ever listens on loopback.

The console asks for 127.0.0.1, but /api/modbus/sim/start took any host from
the request: 0.0.0.0, or the laptop's plant-network address, put a fake
Modbus device on the site network that a BMS head end or another engineer's
tool could poll and write.  README calls the simulator "no risk"; now the
API refuses any other address and starts nothing.
"""
import os
import socket
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from conftest import free_port  # noqa: E402


@pytest.fixture
def stop_sim(api):
    yield
    api.post("/api/modbus/sim/stop", json={})


@pytest.mark.parametrize("host", ["0.0.0.0", "10.99.0.1", "::", "example.invalid", "  "])
def test_a_non_loopback_bind_is_refused_and_nothing_starts(api, stop_sim, host):
    port = free_port(socket.SOCK_STREAM)
    res = api.post("/api/modbus/sim/start", json={"host": host, "port": port})
    if host.strip() == "":
        # Blank means the default, which is loopback.
        assert res.status_code == 200, res.get_json()
        assert res.get_json()["simulator"]["host"] == "127.0.0.1"
        return
    assert res.status_code == 400, res.get_json()
    assert "loopback" in res.get_json()["error"].lower()
    status = api.get("/api/modbus/sim/status").get_json()
    assert not (status.get("simulator") or {}).get("running"), status
    with socket.socket() as probe:
        probe.settimeout(0.3)
        assert probe.connect_ex(("127.0.0.1", port)) != 0


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "127.0.0.2"])
def test_a_loopback_bind_starts(api, stop_sim, host):
    port = free_port(socket.SOCK_STREAM)
    res = api.post("/api/modbus/sim/start", json={"host": host, "port": port})
    assert res.status_code == 200, res.get_json()
    sim = res.get_json()["simulator"]
    assert sim["host"].startswith("127."), sim
