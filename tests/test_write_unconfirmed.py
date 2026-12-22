"""A write whose reply was lost is "unconfirmed", not "failed".

The write is sent once and may have reached the plant.  It was logged as
failed, the point got no WRITTEN badge, and "relinquish all" then left the
slot out: an override on site that bacpro did not own up to.
"""
import pytest

import server as srv
from bacnet.client import BacnetTimeout, BacnetWriteUnconfirmed
from bacnet.simulator import BacnetSimulator

AO, INSTANCE, DEVICE = 1, 101, 1001


class LosesWrites(BacnetSimulator):
    """Loses the answer to a write, before or after carrying it out."""
    lose = None                     # None | "reply" | "request"
    mute_reads = False

    def _handle_write_property(self, apdu, addr, route=None):
        if self.lose == "request":
            return
        if self.lose != "reply":
            return super()._handle_write_property(apdu, addr, route)
        self._send = lambda *a, **k: None
        try:
            super()._handle_write_property(apdu, addr, route)
        finally:
            del self._send
        if self.mute_after_write:
            self.mute_reads = True

    mute_after_write = False

    def _handle_read_property(self, apdu, addr, route=None):
        if not self.mute_reads:
            super()._handle_read_property(apdu, addr, route)

    def _handle_rpm(self, apdu, addr, route=None):
        if not self.mute_reads:
            super()._handle_rpm(apdu, addr, route)


@pytest.fixture
def rig(server, bsim_factory):
    sim = bsim_factory(cls=LosesWrites)
    address = f"127.0.0.1:{sim.port}"
    server.load_device(address, DEVICE)
    http = server.app.test_client()

    def write(**extra):
        body = {"address": address, "object_type": AO, "instance": INSTANCE,
                "device_instance": DEVICE, "value": 33.0, "priority": 8, **extra}
        return http.post("/api/write", json=body)

    def row():
        return srv._cached_point(f"ip:{srv.parse_address(address)}/{DEVICE}", AO, INSTANCE)
    yield sim, write, row
    srv.WRITTEN.clear()


def test_a_write_that_landed_is_unconfirmed_and_its_slot_is_tracked(rig):
    sim, write, row = rig
    sim.lose = "reply"
    reply = write()
    body = reply.get_json()
    assert reply.status_code == 502
    assert body["audit"]["outcome"] == "unconfirmed", body
    assert body["audit"]["may_have_applied"] is True
    assert "33" in body["error"] and "priority 8" in body["error"].lower(), body["error"]
    assert body["written"]["priorities"] == [8] and body["written"]["unconfirmed"] is True
    assert row()["written"]["priorities"] == [8]
    # "Relinquish all" now releases it.
    sim.lose = None
    done = write(relinquish=True, relinquish_all=True, priority=None).get_json()
    assert done["audit"]["priorities_cleared"] == [8], done


def test_a_write_that_never_arrived_leaves_no_slot(rig):
    sim, write, row = rig
    sim.lose = "request"
    body = write().get_json()
    assert body["audit"]["outcome"] == "unconfirmed"
    assert body["written"] is None, "priority 8 was read back empty"
    assert "empty" in body["error"], body["error"]


def test_a_slot_that_cannot_be_read_back_counts_as_possibly_held(rig):
    sim, write, _row = rig
    sim.lose, sim.mute_after_write = "reply", True
    body = write().get_json()
    assert body["audit"]["outcome"] == "unconfirmed"
    assert body["written"]["priorities"] == [8]
    assert "could not be read back" in body["error"]


def test_a_slot_another_system_holds_is_not_claimed(rig, monkeypatch):
    sim, write, _row = rig
    write(value=50.0)                       # someone else's 50.0 in slot 8
    srv.WRITTEN.clear()
    sim.lose = "request"
    body = write().get_json()
    assert body["written"] is None, body


def test_a_lost_relinquish_is_unconfirmed(rig):
    sim, write, _row = rig
    write()
    sim.lose = "reply"
    body = write(relinquish=True, relinquish_all=False).get_json()
    assert body["audit"]["outcome"] == "unconfirmed"
    assert body["written"] is None, "slot 8 was read back empty: nothing is held"
    sim.lose = None
    write()
    sim.lose = "request"
    body = write(relinquish=True, relinquish_all=False).get_json()
    assert body["audit"]["outcome"] == "unconfirmed"
    assert body["written"]["priorities"] == [8], "the slot is still held"


def test_a_refused_write_is_still_failed(rig, monkeypatch):
    _sim, write, _row = rig

    def refuse(*_a, **_k):
        raise BacnetTimeout("No reply. The device did not answer, so nothing was written.")
    monkeypatch.setattr(srv, "link_write", refuse)
    body = write().get_json()
    assert body["audit"]["outcome"] == "failed" and body["written"] is None
    assert "may_have_applied" not in body["audit"]


def test_it_is_still_a_timeout_to_every_other_caller():
    assert issubclass(BacnetWriteUnconfirmed, BacnetTimeout)
