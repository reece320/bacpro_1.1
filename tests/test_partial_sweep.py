"""A value the last poll did not read is marked as not read, not shown as
current.

A poll reads a controller's points in several ReadPropertyMultiple batches.
When the controller answers some batches and one is lost (a dropped
datagram, a reply that came back after the wait, a request the controller
discarded while busy), the device has answered, so it is not "not answering",
and the rows of the lost batch keep the value from the poll before.  Found by
Windows CI at 5e4094c (test_slow_controller): one poll came back with
``stats.stale`` false while 48 of 300 rows still held the values from before
the controller changed them, with nothing on the row to say so.  An
operator would read those as live values.

Each row now carries ``stale``: true when the row shows a value carried over
from an earlier poll because this one did not read it.
"""
import struct

from bacnet.simulator import BacnetSimulator

DEV = 4004


class Lossy(BacnetSimulator):
    """Drops every read that asks for one of ``lost`` (Analog Input
    instances), RPM or plain ReadProperty, while ``lost`` is set."""
    lost: set = frozenset()
    mute = False

    def _asks_lost(self, apdu):
        return self.mute or any(b"\x0c" + struct.pack(">I", inst) in apdu for inst in self.lost)

    def _handle_rpm(self, apdu, addr, route=None):
        if self._asks_lost(apdu):
            return None
        return super()._handle_rpm(apdu, addr, route)

    def _handle_read_property(self, apdu, addr, route=None):
        if self._asks_lost(apdu):
            return None
        return super()._handle_read_property(apdu, addr, route)


def _trained(server, bsim_factory):
    sim = bsim_factory(cls=Lossy, large_points=300)
    addr = ("127.0.0.1", sim.port)
    server.load_device(addr, DEV, refresh=True)
    server.load_device(addr, DEV, refresh=True)
    return sim, addr


def _change_every_value(sim):
    old, new = {}, {}
    for point in sim.devices[DEV]["points"]:
        old[point["instance"]] = point["pv"]
        point["pv"] = 55.0 + point["instance"] % 7
        new[point["instance"]] = point["pv"]
    return old, new


def _analog_inputs(data):
    return {o["instance"]: o for o in data["objects"] if o["type"] == 0}


def test_rows_a_poll_did_not_read_are_marked_and_the_rest_are_current(server, bsim_factory):
    """The case CI found: a batch other than the first is lost while the
    rest of the poll is answered, so the device is answering."""
    sim, addr = _trained(server, bsim_factory)
    old, new = _change_every_value(sim)
    first = max(old)
    sim.lost = {first}
    try:
        data = server.load_device(addr, DEV, refresh=True)
    finally:
        sim.lost = frozenset()
    assert data["stats"]["stale"] is False, "the device answered the other batches"
    rows = _analog_inputs(data)
    assert rows[first].get("stale") is True, \
        f"AI {first} was never read this poll but is not marked: {rows[first]}"
    assert abs(float(rows[first]["present_value"]) - old[first]) < 0.01, \
        "a row the poll did not read keeps its last value (marked), not a blank"
    unmarked_wrong = {i: o["present_value"] for i, o in rows.items()
                      if not o.get("stale") and abs(float(o["present_value"]) - new[i]) > 0.01}
    assert not unmarked_wrong, \
        f"{len(unmarked_wrong)} rows show an old value as current: {list(unmarked_wrong.items())[:3]}"
    marked = [i for i, o in rows.items() if o.get("stale")]
    assert all(abs(float(rows[i]["present_value"]) - old[i]) < 0.01 for i in marked)


def test_the_next_poll_that_reads_a_row_clears_its_mark(server, bsim_factory):
    sim, addr = _trained(server, bsim_factory)
    old, new = _change_every_value(sim)
    first = max(old)
    sim.lost = {first}
    try:
        server.load_device(addr, DEV, refresh=True)
    finally:
        sim.lost = frozenset()
    for _ in range(3):
        data = server.load_device(addr, DEV, refresh=True)
        rows = _analog_inputs(data)
        if not any(o.get("stale") for o in rows.values()):
            break
    assert not [i for i, o in rows.items() if o.get("stale")]
    assert abs(float(rows[first]["present_value"]) - new[first]) < 0.01


def test_a_device_that_stops_answering_marks_every_row_it_shows(server, bsim_factory):
    sim, addr = _trained(server, bsim_factory)
    _change_every_value(sim)
    sim.mute = True
    try:
        data = server.load_device(addr, DEV, refresh=True)
    finally:
        sim.mute = False
    assert data["stats"]["stale"] is True
    shown = [o for o in data["objects"] if o["type"] != 8 and o.get("present_value") is not None]
    assert shown
    unmarked = [(o["type"], o["instance"]) for o in shown if not o.get("stale")]
    assert not unmarked, f"{len(unmarked)} rows of a silent device look current: {unmarked[:3]}"


def test_a_cached_reply_carries_the_marks_of_the_poll_it_came_from(server, bsim_factory):
    sim, addr = _trained(server, bsim_factory)
    old, _new = _change_every_value(sim)
    first = max(old)
    sim.lost = {first}
    try:
        server.load_device(addr, DEV, refresh=True)
    finally:
        sim.lost = frozenset()
    cached = server.load_device(addr, DEV, refresh=False)
    assert _analog_inputs(cached)[first].get("stale") is True
