"""Change-of-value (COV) updates, against bacpypes3 and against scripted refusals.

With "Update by change of value" on, the console asks the controller to report
changes of the points on screen.  A subscription takes a place in the
controller's own table, which the site's BMS front end uses as well, so the
rules matter more than the speed:

* off unless the operator turns it on;
* only the points on screen, 32 at most, for one controller at a time;
* always with a lifetime, and cancelled when the points leave the screen, the
  console goes away or bacpro closes;
* if the controller has no room, every place bacpro took is given back.

bacpypes3 shares no code with bacpro: it decodes bacpro's requests, and
encodes the notifications bacpro reads.  Clause numbers not verified.
"""
import time

import pytest
import testenv

import cov
import settings
from bacnet.client import BacnetClient, BacnetError, BacnetTimeout, parse_cov_notification

testenv.pytest_importorskip("bacpypes3")

from b3stack import B3Stack  # noqa: E402

INST = 433200


def _objects():
    from bacpypes3.local.analog import AnalogValueObject
    from bacpypes3.local.binary import BinaryValueObject
    from bacpypes3.local.device import DeviceObject
    return ([DeviceObject(objectIdentifier=("device", INST), objectName="B3-COV",
                          vendorIdentifier=260, maxApduLengthAccepted=1476,
                          segmentationSupported="segmentedBoth")]
            + [AnalogValueObject(objectIdentifier=("analog-value", i), objectName=f"AV {i}",
                                 presentValue=i + 0.5, statusFlags=[0, 0, 0, 0], units="noUnits",
                                 covIncrement=1.0, outOfService=False) for i in range(1, 5)]
            + [BinaryValueObject(objectIdentifier=("binary-value", 1), objectName="BV 1",
                                 presentValue="inactive", statusFlags=[0, 0, 0, 0],
                                 outOfService=False)])


@pytest.fixture
def b3():
    stack = B3Stack(_objects, INST).start()
    yield stack
    stack.stop()


def _subscriptions(stack):
    async def count():
        return [(tuple(s.obj_id), s.proc_id, s.lifetime, s.confirmed)
                for d in stack.app._cov_detections.values() for s in d.cov_subscriptions]
    return stack.call(count)


def _until(what, seconds=5):
    end = time.time() + seconds
    while time.time() < end:
        got = what()
        if got:
            return got
        time.sleep(0.03)
    return what()


@pytest.fixture
def watching(server, api, b3):
    settings.update(poll_cov=True)
    server.CACHE.clear()
    server.load_device(b3.address, INST)
    body = {"address": f"127.0.0.1:{b3.port}", "instance": INST, "points": [[2, 1], [5, 1]]}

    def ask(since=0, **more):
        return api.post("/api/cov", json={**body, "since": since, **more}).get_json()
    yield ask
    server.COV.stop()
    settings.update(poll_cov=False)
    server.CACHE.clear()


# ------------------------------------------------------------------ the wire
def test_bacpypes3_reads_bacpros_subscribe_and_cancel():
    from bacpypes3.apdu import APDU, SubscribeCOVRequest
    from bacpypes3.pdu import PDU
    sent = []
    client = BacnetClient(port=0, demo_target=False)
    try:
        client._transact = lambda build, *a, **k: sent.append(build(7))
        client.subscribe_cov(("127.0.0.1", 9), 2, 101, process_id=70000, lifetime=120)
        client.subscribe_cov(("127.0.0.1", 9), 2, 101, process_id=70000, lifetime=None)
    finally:
        client.close()
    ask, cancel = (SubscribeCOVRequest.decode(APDU.decode(PDU(a))) for a in sent)
    assert ask.subscriberProcessIdentifier == cancel.subscriberProcessIdentifier == 70000
    assert tuple(ask.monitoredObjectIdentifier) == tuple(cancel.monitoredObjectIdentifier)
    assert int(ask.monitoredObjectIdentifier[0]) == 2 and ask.monitoredObjectIdentifier[1] == 101
    assert not ask.issueConfirmedNotifications and ask.lifetime == 120
    assert ask.issueConfirmedNotifications is not None
    # A cancellation has neither: bacpypes3 tests for exactly that.
    assert cancel.issueConfirmedNotifications is None and cancel.lifetime is None


def test_bacpro_reads_a_notification_bacpypes3_built():
    from bacpypes3.apdu import UnconfirmedCOVNotificationRequest
    from bacpypes3.basetypes import PropertyValue, StatusFlags
    from bacpypes3.constructeddata import Any
    from bacpypes3.primitivedata import Real
    apdu = UnconfirmedCOVNotificationRequest(
        subscriberProcessIdentifier=70000, initiatingDeviceIdentifier=("device", INST),
        monitoredObjectIdentifier=("analog-value", 101), timeRemaining=90,
        listOfValues=[PropertyValue(propertyIdentifier="presentValue", propertyValue=Any(Real(21.5))),
                      PropertyValue(propertyIdentifier="statusFlags",
                                    propertyValue=Any(StatusFlags([1, 0, 0, 0])))])
    data = bytes(apdu.encode().encode().pduData)
    got = parse_cov_notification(data[2:])
    assert got["process_id"] == 70000 and got["device"] == INST
    assert (got["object_type"], got["object_instance"]) == (2, 101)
    assert got["values"][85] == 21.5
    assert [int(bool(b)) for b in got["values"][111]] == [1, 0, 0, 0]


@pytest.mark.parametrize("cut", range(0, 30, 3))
def test_a_cut_notification_is_refused_not_half_read(cut):
    whole = bytes.fromhex("0b0111701c02069b802c00800065395a4e09552e4441ac00002f096f2e8204802f4f")
    assert parse_cov_notification(whole)["values"][85] == 21.5
    with pytest.raises(ValueError):
        parse_cov_notification(whole[:cut])


# --------------------------------------------------------------- end to end
def test_a_change_reaches_the_console_without_a_poll(watching, b3, server):
    assert _until(lambda: watching()["state"] == "on")
    first = _until(lambda: [r for r in watching()["rows"] if (r["type"], r["instance"]) == (2, 1)])
    assert first and first[0]["present_value"] == 1.5
    since = watching()["seq"]
    b3.set_attr("analog-value,1", "presentValue", 40.0)
    rows = _until(lambda: watching(since)["rows"])
    assert [(r["type"], r["instance"], r["present_value"]) for r in rows] == [(2, 1, 40.0)]
    assert rows[0]["present_value_display"].startswith("40")
    # The server's own rows agree, for an export or the next poll.
    row = server._cached_point(f"ip:{b3.address}/{INST}", 2, 1)
    assert row["present_value"] == 40.0


def test_subscriptions_have_a_lifetime_and_only_cover_the_screen(watching, b3):
    _until(lambda: watching()["state"] == "on")
    subs = _until(lambda: len(_subscriptions(b3)) == 2 and _subscriptions(b3))
    assert {o for o, *_ in subs} and all(0 < life <= 300 for _o, _p, life, _c in subs), subs
    assert not any(confirmed for *_x, confirmed in subs)
    # Scrolled away: the old ones are cancelled.
    assert _until(lambda: watching(points=[[2, 3]]) and len(_subscriptions(b3)) == 1)


def test_nothing_is_left_behind_when_bacpro_closes(watching, b3, server):
    _until(lambda: watching()["state"] == "on")
    assert _until(lambda: len(_subscriptions(b3)) == 2)
    server.COV.stop()
    assert _subscriptions(b3) == []


def test_nothing_is_left_behind_when_the_console_goes_away(watching, b3, monkeypatch):
    monkeypatch.setattr(cov, "IDLE_SECONDS", 0.5)
    _until(lambda: watching()["state"] == "on")
    assert _until(lambda: len(_subscriptions(b3)) == 2)
    assert _until(lambda: not _subscriptions(b3), 5), "the places are still taken"


def test_off_by_default_and_then_nothing_is_sent(server, api, b3):
    assert settings.DEFAULTS["poll_cov"] is False
    server.load_device(b3.address, INST)
    body = api.post("/api/cov", json={"address": f"127.0.0.1:{b3.port}", "instance": INST,
                                      "points": [[2, 1]], "since": 0}).get_json()
    assert body["state"] == "off"
    time.sleep(0.5)
    assert _subscriptions(b3) == []


# -------------------------------------------------------------- the manager
class Link:
    """Stands in for the BACnet client: records, and refuses as told."""

    def __init__(self, refuse=None):
        self.live, self.log, self.refuse = set(), [], refuse or (lambda point, n: None)

    def __call__(self, address, obj_type, instance, process_id, lifetime, device=None):
        point = (obj_type, instance)
        if lifetime is None:
            self.log.append(("cancel", point))
            self.live.discard(point)
            return
        problem = self.refuse(point, len(self.live))
        if problem:
            raise problem
        self.log.append(("ask", point))
        self.live.add(point)
        self.process_id = process_id


@pytest.fixture
def manager():
    made = []

    def make(link):
        made.append(cov.CovManager(link))
        return made[-1]
    yield make
    for m in made:
        m.stop()


ADDR = ("10.0.0.5", 47808)


def _points(n):
    return [(2, i) for i in range(1, n + 1)]


def test_no_more_than_32_places_are_taken(manager):
    link = Link()
    m = manager(link)
    m.watch("k", ADDR, 1001, _points(200))
    _until(lambda: m.state("k")[0] == "on")
    time.sleep(0.3)
    assert len(link.live) == 32


@pytest.mark.parametrize("problem", [
    BacnetError("no space", error_class=3, error_code=18),
    BacnetError("no space to add list element", error_class=3, error_code=19),
    BacnetError("cov subscription failed", error_class=5, error_code=43),
    BacnetError("Request aborted by device (reason 9: out-of-resources)"),
])
def test_a_full_table_gets_every_place_back(manager, problem):
    link = Link(refuse=lambda point, held: problem if held >= 5 else None)
    m = manager(link)
    m.watch("k", ADDR, 1001, _points(20))
    assert _until(lambda: m.state("k")[0] == "refused")
    # "refused" shows at once; the worker then cancels them one at a time.
    assert _until(lambda: not link.live), "bacpro kept places the site may need"
    asked = len(link.log)
    m.watch("k", ADDR, 1001, _points(20))
    time.sleep(0.4)
    assert len(link.log) == asked, "it went on asking"


def test_an_object_that_cannot_report_does_not_stop_the_others(manager):
    link = Link(refuse=lambda point, _n: BacnetError("x", error_class=5, error_code=43)
                if point == (2, 1) else None)
    m = manager(link)
    m.watch("k", ADDR, 1001, _points(4))
    _until(lambda: len(link.live) == 3)
    assert link.live == {(2, 2), (2, 3), (2, 4)} and m.state("k")[0] == "on"


def test_a_controller_that_does_not_answer_is_left_alone(manager):
    calls = []

    def refuse(point, _n):
        calls.append(point)
        return BacnetTimeout("no reply")
    m = manager(Link(refuse=refuse))
    m.watch("k", ADDR, 1001, _points(20))
    assert _until(lambda: m.state("k")[0] == "refused")
    assert len(calls) <= 2, calls


def test_only_the_subscribed_controller_can_change_a_value(manager):
    link = Link()
    m = manager(link)
    m.watch("k", ADDR, 1001, _points(2))
    _until(lambda: m.state("k")[0] == "on" and len(link.live) == 2)
    good = {"process_id": link.process_id, "device": 1001, "object_type": 2,
            "object_instance": 1, "time_remaining": 60, "values": {85: 9.0}}
    m.note(ADDR, {**good, "device": 1002})
    m.note(ADDR, {**good, "process_id": link.process_id + 1})
    m.note(ADDR, {**good, "object_instance": 7})
    m.note(("10.0.0.6", 47808), good)
    assert m.changes("k", 0)[1] == []
    m.note(ADDR, good)
    assert [(p, v[85]) for p, v, _at in m.changes("k", 0)[1]] == [((2, 1), 9.0)]


def test_another_controller_replaces_the_first(manager):
    link = Link()
    m = manager(link)
    m.watch("k", ADDR, 1001, _points(3))
    _until(lambda: len(link.live) == 3)
    m.watch("other", ("10.0.0.9", 47808), 1002, [(0, 1)])
    assert _until(lambda: link.live == {(0, 1)}), link.live


def test_subscriptions_are_renewed_before_they_lapse(manager, monkeypatch):
    monkeypatch.setattr(cov, "RENEW_SECONDS", 0.3)
    link = Link()
    m = manager(link)
    end = time.time() + 1.5
    while time.time() < end:
        m.watch("k", ADDR, 1001, _points(1))
        time.sleep(0.05)
    assert 3 <= link.log.count(("ask", (2, 1))) <= 7, link.log


# ------------------------------------------------------ order of the values
def test_a_poll_that_began_earlier_does_not_undo_a_change(server, watching, b3, monkeypatch):
    _until(lambda: watching()["state"] == "on")
    _until(lambda: watching()["rows"])
    real = server.read_live_batch

    def slow(*args, **kwargs):
        rows = real(*args, **kwargs)            # read before the change...
        b3.set_attr("analog-value,1", "presentValue", 77.0)
        assert _until(lambda: any(v.get(85) == 77.0 for _p, v, _a in
                                  server.COV.changes(f"ip:{b3.address}/{INST}", 0)[1]))
        return rows                             # ...and delivered after it
    monkeypatch.setattr(server, "read_live_batch", slow)
    data = server.load_device(b3.address, INST, refresh=True)
    row = next(o for o in data["objects"] if (o["type"], o["instance"]) == (2, 1))
    assert row["present_value"] == 77.0


def test_a_change_from_before_a_write_is_dropped(server, watching, b3, api):
    _until(lambda: watching()["state"] == "on")
    _until(lambda: watching()["rows"])
    # Less than the COV increment: the controller will not report it.
    res = api.post("/api/write", json={
        "address": f"127.0.0.1:{b3.port}", "device_instance": INST, "object_type": 2,
        "instance": 1, "value": 1.9, "confirm_no_priority_array": True, "priority": 8})
    assert res.status_code == 200, res.get_json()
    assert not [r for r in watching(0)["rows"] if (r["type"], r["instance"]) == (2, 1)]


def test_order_does_not_depend_on_the_clock_moving(server, manager, monkeypatch):
    """On Windows, before Python 3.13, time.monotonic() ticks every 15.6 ms.
    A change reported in the tick a poll began in had the poll's own time, and
    the poll put the old value back.  Here the clock does not move at all."""
    link = Link()
    m = manager(link)
    m.watch("k", ADDR, 1001, _points(3))
    assert _until(lambda: len(link.live) == 3)
    monkeypatch.setattr(server, "COV", m)
    now = time.monotonic()
    monkeypatch.setattr(time, "monotonic", lambda: now)
    rows = [{"type": 2, "instance": 1, "present_value": 1.5}]
    report = {"process_id": m.process_id, "device": 1001, "object_type": 2,
              "object_instance": 1, "values": {85: 77.0}}
    m.note(ADDR, report)
    began = m.mark()
    assert server._with_reports("k", rows, began)[0]["present_value"] == 1.5
    m.note(ADDR, dict(report, values={85: 78.0}))
    assert server._with_reports("k", rows, began)[0]["present_value"] == 78.0
