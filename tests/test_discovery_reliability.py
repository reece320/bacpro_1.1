"""Point lists that load completely, quickly and up to date, over IP and MS/TP."""
import threading
import time

import pytest

from bacnet.mstp import (
    FRAME_DATA_NOT_EXPECTING_REPLY, FRAME_TOKEN, MstpClient, MstpTransport,
    build_frame,
)
from bacnet.mstp_sim import MstpSlaveSim, make_bus, make_trunk
from bacnet.pacing import Pacer
from bacnet.simulator import BacnetSimulator


# ---------------------------------------------------------------------------
# pacing
# ---------------------------------------------------------------------------
def _drive(pacer, service, rounds=60):
    """Feed the pacer round trips from ``service(in_flight)``."""
    for _ in range(rounds):
        ahead = [pacer.acquire() for _ in range(int(pacer.limit))]
        for n in ahead:
            pacer.release(n, service(n), "ok", "rpm")


def test_pacer_opens_up_for_a_device_that_overlaps_requests():
    pacer = Pacer()
    _drive(pacer, lambda n: 0.02)
    assert pacer.limit == pacer.ceiling


def test_pacer_stays_low_for_a_device_that_works_one_at_a_time():
    pacer = Pacer()
    _drive(pacer, lambda n: 0.05 * n)
    assert pacer.limit <= 4


def test_one_lost_datagram_does_not_slow_a_quick_device():
    pacer = Pacer()
    _drive(pacer, lambda n: 0.02)
    before = pacer.limit
    pacer.release(pacer.acquire(), 2.0, "lost", "rpm")
    assert pacer.limit == before
    pacer.release(pacer.acquire(), 2.0, "lost", "rpm")
    assert pacer.limit == before / 2


def test_pacer_never_leaks_a_slot():
    pacer = Pacer()
    for outcome in ("ok", "refused", "lost") * 20:
        pacer.release(pacer.acquire(), 0.02, outcome, "rpm")
    assert pacer.in_flight == 0 and pacer.limit >= 1


# ---------------------------------------------------------------------------
# complete lists
# ---------------------------------------------------------------------------
# object-list[501..]: the first index of one 32-wide batch of the walk
_BATCH = b"\x09\x4c\x1a\x01\xf4"


class _Lossy(BacnetSimulator):
    """Drops requests that contain ``pattern``: the first ``drops`` of them."""

    pattern = None
    drops = 0
    lost = 0
    min_len = 0

    def _handle(self, data, addr):
        if (self.pattern and self.pattern in data and len(data) > self.min_len
                and self.lost < self.drops):
            self.lost += 1
            return
        super()._handle(data, addr)


def _big(sim):
    inst = max(sim.devices, key=lambda i: len(sim.devices[i].get("points", [])))
    return ("127.0.0.1", sim.port), inst, sim.devices[inst]


def test_a_batch_lost_on_every_retry_leaves_no_hole(server, bsim_factory):
    sim = bsim_factory(_Lossy, large_points=1000, refuse_whole_array=True)
    addr, inst, device = _big(sim)
    sim.pattern, sim.drops, sim.min_len = _BATCH, 5, 60
    data = server.load_device(addr, inst)
    assert sim.lost == 5
    assert len(data["objects"]) == len(device["points"]) + 1
    assert data["stats"]["missing"] == 0


def test_an_unreadable_entry_costs_one_point_and_is_reported(server, bsim_factory):
    import os
    sim = bsim_factory(_Lossy, large_points=1000, refuse_whole_array=True)
    addr, inst, device = _big(sim)
    sim.pattern, sim.drops = _BATCH, 10 ** 6
    data = server.load_device(addr, inst)
    assert len(data["objects"]) == len(device["points"])
    assert data["stats"]["missing"] == 1
    key = server._dev_key(addr, inst)
    assert not os.path.exists(server._device_cache_path(key)), \
        "a list with a hole must not be kept for next time"
    # The fault clears: Refresh completes the list.
    sim.pattern = None
    data = server.load_device(addr, inst, refresh=True)
    assert len(data["objects"]) == len(device["points"]) + 1
    assert data["stats"]["missing"] == 0


# ---------------------------------------------------------------------------
# up-to-date lists
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("restart", [False, True])
def test_a_rename_in_the_controller_shows_up(server, bsim_factory, restart):
    sim = bsim_factory(large_points=100)
    addr, inst, device = _big(sim)
    device["database_revision"] = 7
    server.load_device(addr, inst)
    device["points"][40]["name"] = "RENAMED"        # same number of objects
    device["database_revision"] = 8
    if restart:
        server.CACHE.clear()
    data = server.load_device(addr, inst, refresh=True)
    assert "RENAMED" in {o["name"] for o in data["objects"]}


def test_an_unchanged_revision_does_not_walk_again(server, bsim_factory, monkeypatch):
    sim = bsim_factory(large_points=100)
    addr, inst, device = _big(sim)
    device["database_revision"] = 7
    server.load_device(addr, inst)
    monkeypatch.setattr(server, "_walk_device",
                        lambda *a, **k: pytest.fail("walked an unchanged device"))
    server.load_device(addr, inst, refresh=True)
    server.CACHE.clear()
    server.load_device(addr, inst, refresh=True)


# ---------------------------------------------------------------------------
# controllers without ReadPropertyMultiple
# ---------------------------------------------------------------------------
def test_single_reads_do_not_flood_one_device(server, bsim_factory, monkeypatch):
    sim = bsim_factory(large_points=60)
    addr, inst, device = _big(sim)
    seen = {"now": 0, "max": 0}
    guard = threading.Lock()
    real = server.ip_client.read_property

    def counted(*args, **kwargs):
        with guard:
            seen["now"] += 1
            seen["max"] = max(seen["max"], seen["now"])
        try:
            time.sleep(0.002 * seen["now"])         # one request at a time
            return real(*args, **kwargs)
        finally:
            with guard:
                seen["now"] -= 1

    monkeypatch.setattr(server.ip_client, "read_property", counted)
    specs = [(p["type"], p["instance"], [77]) for p in device["points"]]
    values = server._single_reads(addr, specs, server._dev_key(addr, inst), inst, None)
    assert len(values) == len(specs)
    assert seen["max"] <= 8


# ---------------------------------------------------------------------------
# MS/TP
# ---------------------------------------------------------------------------
class _MissesFirstWhoIs(MstpSlaveSim):
    """The first Who-Is is corrupted on the wire."""

    heard_who_is = 0

    def _handle_who_is(self, apdu, addr, route=None):
        self.heard_who_is += 1
        if self.heard_who_is > 1:
            super()._handle_who_is(apdu, addr)


class _NoIAm(MstpSlaveSim):
    def _handle_who_is(self, apdu, addr, route=None):
        pass


def _bus(cls):
    ours, theirs = make_bus()
    slave = cls(theirs, mac=2, master_mac=1)
    slave.start()
    transport = MstpTransport(ours, mac=1)
    transport.start()
    return transport, slave


def test_mstp_who_is_survives_a_lost_broadcast():
    transport, slave = _bus(_MissesFirstWhoIs)
    try:
        assert {r["mac"] for r in transport.who_is(timeout=1.5)} == {2}
    finally:
        transport.stop()
        slave.stop()


def test_mstp_two_devices_with_one_instance_are_both_listed():
    _trunk, ports = make_trunk(1)
    transport = MstpTransport(ports[0], mac=1)
    i_am = bytes([0x10, 0x00, 0xC4, 0x02, 0x00, 0x03, 0xE9,
                  0x22, 0x01, 0xE0, 0x91, 0x03, 0x21, 0x08])

    def answers(*_args, **_kwargs):
        transport._handle_apdu(i_am, 5, 255)
        transport._handle_apdu(i_am, 9, 255)

    transport.request = answers
    found = transport.who_is(timeout=0.1)
    assert [r["mac"] for r in found] == [5, 9]
    assert len({r["device_instance"] for r in found}) == 1


def test_mstp_master_without_i_am_is_still_found(server, monkeypatch):
    transport, slave = _bus(_NoIAm)
    client = MstpClient(transport)
    monkeypatch.setitem(server.MSTP, "transport", transport)
    monkeypatch.setitem(server.MSTP, "client", client)
    # The simulator does not implement the 4194303 wildcard: stand in for it.
    asked = []

    def read_property(mac, obj_type, inst, prop, **kwargs):
        asked.append((mac, obj_type, inst, prop))
        return {"type": 8, "instance": 1234}

    monkeypatch.setattr(client, "read_property", read_property)
    try:
        found = server.mstp_who_is(1.0)
        assert asked == [(2, 8, 4194303, 75)]
        assert [(r["mac"], r["device_instance"]) for r in found] == [(2, 1234)]
        assert {"mac": 2, "master": True} in transport.status()["heard"]
    finally:
        transport.stop()
        slave.stop()


def test_mstp_routed_i_am_is_not_listed_under_the_router():
    _trunk, ports = make_trunk(1)
    transport = MstpTransport(ports[0], mac=1)
    i_am = bytes([0x10, 0x00, 0xC4, 0x02, 0x00, 0x03, 0xE9,
                  0x22, 0x01, 0xE0, 0x91, 0x03, 0x21, 0x08])
    routed = bytes([0x01, 0x08, 0x00, 0x64, 0x01, 0x05]) + i_am   # net 100, MAC 5
    transport._deliver(FRAME_DATA_NOT_EXPECTING_REPLY, 255, 3, routed)
    assert transport._iams == [] and transport.stats["routed_ignored"] == 1
    transport._deliver(FRAME_DATA_NOT_EXPECTING_REPLY, 255, 3, b"\x01\x00" + i_am)
    assert [r["mac"] for r in transport._iams] == [3]


def test_mstp_hears_nodes_that_never_address_us():
    _trunk, ports = make_trunk(1)
    transport = MstpTransport(ports[0], mac=1)
    transport._buffer = build_frame(FRAME_TOKEN, 7, 4)
    assert transport._next_frame()[:3] == (FRAME_TOKEN, 7, 4)
    assert transport.heard() == [{"mac": 4, "master": True}]
