"""Foreign-device registration: renewal status, unregister, moving BBMD.

Spec: friendly-bohr bb27292 (test_bbmd.py test_foreign_lifecycle), adapted
to main's M1 rule (1b5b88c): BVLC traffic leaves from bacpro's own adapter
socket, so the FDT entry carries that socket's port, not the shared
receiver's.

The BBMD keeps an entry for the Time-to-Live plus a fixed 30 s grace period
(text quoted in bacnet-stack src/bacnet/datalink/bvlc.c:1567; clause not
verified).  Behaviour tests against bacpro's simulator BBMD.
"""
from __future__ import annotations

import threading
import time

import pytest

from bacnet.client import BacnetClient
from bacnet.simulator import BacnetSimulator

from conftest import free_port


@pytest.fixture
def client():
    c = BacnetClient(port=free_port(), demo_target=False)
    time.sleep(0.2)
    yield c
    c.close()


def _bbmd():
    sim = BacnetSimulator(port=free_port())
    sim.start()
    time.sleep(0.2)
    return sim, ("127.0.0.1", sim.port)


def _our_port(client, bbmd):
    return client._bbmd_sock(bbmd).getsockname()[1]


def _listed(sim, port):
    return any(e["port"] == port for e in sim.fdt_entries())


def test_renewal_is_reported_and_a_failing_renewal_says_so(client):
    sim, bbmd = _bbmd()
    try:
        result = client.start_foreign_registration(bbmd, ttl=20)
        assert result["ok"], result
        status = client.foreign_status()
        assert status["ok"] and status["last_error"] is None and status["renewals"] == 0, status
        assert 45 <= status["expires_in"] <= 50, status          # TTL + 30 s
        time.sleep(11.0)                                          # renewed every TTL/2
        status = client.foreign_status()
        assert status["renewals"] >= 1, status
        assert status["renewed_age"] < 2 and status["age"] >= 10, status
        sim.stop()                                                # the BBMD goes away
        time.sleep(10.0 + 3.5)
        status = client.foreign_status()
        assert status["ok"] is False and status["last_error"], status
        assert 0 < status["expires_in"] < 40, status
    finally:
        sim.stop()


def test_unregister_deletes_our_fdt_entry_and_stops_renewing(client):
    sim, bbmd = _bbmd()
    try:
        client.start_foreign_registration(bbmd, ttl=60)
        port = _our_port(client, bbmd)
        assert _listed(sim, port), sim.fdt_entries()
        thread = client._foreign_thread
        deleted = client.stop_foreign_registration()
        assert deleted and deleted["ok"], deleted
        assert deleted["address"].endswith(f":{port}"), deleted
        assert not _listed(sim, port), sim.fdt_entries()
        assert not thread.is_alive()
        assert client.foreign_status() is None
        assert client.stop_foreign_registration() is None         # not registered: no-op
    finally:
        sim.stop()


def test_moving_to_another_bbmd_leaves_the_old_table(client):
    old, old_addr = _bbmd()
    new, new_addr = _bbmd()
    try:
        client.start_foreign_registration(old_addr, ttl=60)
        assert _listed(old, _our_port(client, old_addr))
        client.start_foreign_registration(new_addr, ttl=60)
        assert not _listed(old, _our_port(client, old_addr)), old.fdt_entries()
        assert _listed(new, _our_port(client, new_addr)), new.fdt_entries()
        # Registering again with the same BBMD is a renewal, not a move.
        client.start_foreign_registration(new_addr, ttl=60)
        assert _listed(new, _our_port(client, new_addr)), new.fdt_entries()
    finally:
        old.stop()
        new.stop()


def test_close_stops_the_renewal_thread():
    sim, bbmd = _bbmd()
    c = BacnetClient(port=free_port(), demo_target=False)
    try:
        c.start_foreign_registration(bbmd, ttl=60)
        thread = c._foreign_thread
    finally:
        c.close()
        sim.stop()
    assert not thread.is_alive()
    assert not [t for t in threading.enumerate()
                if t.name == "bacpro-fd-renew" and t is thread]


def test_api_unregister_reports_the_delete_and_logs_it(server, api):
    sim, bbmd = _bbmd()
    target = f"127.0.0.1:{sim.port}"
    try:
        res = api.post("/api/bbmd/register", json={"bbmd": target, "ttl": 120})
        assert res.status_code == 200 and res.get_json()["ok"], res.get_json()
        status = api.get("/api/bbmd/status").get_json()["foreign"]
        assert status and status["bbmd"] == target and status["ok"], status
        res = api.post("/api/bbmd/unregister", json={}).get_json()
        assert res["deleted"] and res["deleted"]["ok"], res
        assert not sim.fdt_entries(), sim.fdt_entries()
        assert api.get("/api/bbmd/status").get_json()["foreign"] is None
        actions = [e.get("action") for e in server.AUDIT]
        assert "bbmd-register" in actions and "bbmd-unregister" in actions, actions[-5:]
    finally:
        api.post("/api/bbmd/unregister", json={})
        sim.stop()
