"""Settings, Routing & BBMD, "Register as a foreign device automatically"
(friendly-bohr 248c89b test_api.py test_auto_foreign_registration, adapted).

The toggle was saved (settings.py route_foreign) and shown in Settings, but
nothing on the server read it: switching it on did nothing.  Now a
broadcast BACnet/IP scan (the scan job and /api/discover) first registers
with the saved BBMD, so the BBMD distributes the scan's Who-Is on its own
subnet:

* nothing happens with the toggle off, or with no address saved;
* nothing is sent when this PC is already registered with that BBMD;
* a failure goes in the scan log and never stops the scan, and the same
  BBMD is not tried again for 60 s, so an unreachable one does not add its
  timeout to every scan;
* each attempt is in the command log, marked automatic.

Change from the branch: a scan by Device IP (no broadcast) does not
register.  The registration only helps broadcasts reach the BBMD's
subnet, and a targeted scan sends none.

The BBMD is bacpro's simulator on loopback.  This tests behaviour, not BVLC
conformance.
"""
from __future__ import annotations

import time
import urllib.parse

import pytest

from bacnet.simulator import BacnetSimulator
from conftest import free_port


@pytest.fixture
def bbmd(server):
    sim = BacnetSimulator(port=free_port())
    sim.start()
    time.sleep(0.2)
    server.ip_client.stop_foreign_registration()
    getattr(server, "_AUTO_FOREIGN", {}).update(target=None, failed_at=0.0, error=None)
    yield sim
    server.ip_client.stop_foreign_registration()
    getattr(server, "_AUTO_FOREIGN", {}).update(target=None, failed_at=0.0, error=None)
    sim.stop()


@pytest.fixture
def restore_settings(api):
    before = api.get("/api/settings").get_json()
    saved = before.get("settings", before)
    yield
    api.post("/api/settings", json={k: saved.get(k) for k in
                                    ("route_foreign", "route_bbmd", "route_ttl")})


def _discover(api, **extra):
    query = urllib.parse.urlencode({"transport": "ip", "timeout": 1, **extra})
    res = api.get(f"/api/discover?{query}")
    assert res.status_code == 200, res.get_json()
    return res.get_json()


def _scan(api, limit=25):
    job = api.post("/api/scan/start", json={"transport": "ip", "timeout": 1}).get_json()["id"]
    deadline = time.time() + limit
    while time.time() < deadline:
        state = api.get(f"/api/scan/status?id={job}").get_json() or {}
        if state.get("phase") in ("done", "error", "cancelled") or state.get("done"):
            return state
        time.sleep(0.2)
    pytest.fail("scan did not finish")


def _bbmd_notes(state):
    return [e.get("message", "") for e in state.get("log", []) if "BBMD" in e.get("message", "")]


def test_toggle_off_registers_nothing(api, server, bbmd, restore_settings):
    api.post("/api/settings", json={"route_foreign": False,
                                    "route_bbmd": f"127.0.0.1:{bbmd.port}"})
    body = _discover(api)
    assert server.ip_client.foreign_status() is None
    assert not body.get("bbmd_note"), body.get("bbmd_note")
    assert bbmd.fdt_entries() == []


def test_toggle_on_registers_once_and_logs_it(api, server, bbmd, restore_settings):
    api.post("/api/settings", json={"route_foreign": True, "route_ttl": 120,
                                    "route_bbmd": f"127.0.0.1:{bbmd.port}"})
    body = _discover(api)
    status = server.ip_client.foreign_status() or {}
    assert status.get("bbmd") == f"127.0.0.1:{bbmd.port}" and status.get("ttl") == 120, status
    assert len(bbmd.fdt_entries()) == 1, bbmd.fdt_entries()
    assert "Registered with BBMD" in (body.get("bbmd_note") or ""), body.get("bbmd_note")
    entries = api.get("/api/audit").get_json()["entries"]
    assert any(e.get("action") == "bbmd-register" and e.get("automatic") for e in entries), \
        entries[:3]
    again = _discover(api)
    assert not again.get("bbmd_note"), "registered a second time"
    assert len(bbmd.fdt_entries()) == 1, bbmd.fdt_entries()


def test_a_scan_by_device_ip_does_not_register(api, server, bbmd, restore_settings):
    api.post("/api/settings", json={"route_foreign": True,
                                    "route_bbmd": f"127.0.0.1:{bbmd.port}"})
    _discover(api, targets=f"127.0.0.1:{free_port()}")
    assert server.ip_client.foreign_status() is None
    assert bbmd.fdt_entries() == []


def test_an_unreachable_bbmd_is_reported_and_not_retried_at_once(api, server, bbmd,
                                                                 restore_settings):
    api.post("/api/settings", json={"route_foreign": True,
                                    "route_bbmd": f"127.0.0.1:{free_port()}"})
    state = _scan(api)
    assert state.get("phase") == "done", state.get("phase")
    notes = _bbmd_notes(state)
    assert any("failed" in n for n in notes), notes
    started = time.time()
    state = _scan(api)
    assert state.get("phase") == "done"
    assert not _bbmd_notes(state), _bbmd_notes(state)
    assert time.time() - started < 5.0, "the next scan waited for the BBMD again"
