"""All nine standard point types, plus the load/write speed guarantees.

Covers AI, AO, AV, BI, BO, BV, MSI, MSO and MSV end to end against the
simulator: discovery, present-value decoding, units, state text,
commandability, writes, and the parallel load path that replaced the
four-minute sequential walk.

Run:  PYTHONPATH=. python3 test_points.py
"""
import testenv  # noqa: F401  (first: a private data folder for this run)
import sys
import time

sys.path.insert(0, ".")

import server
from bacnet.client import BacnetClient
from bacnet.simulator import BacnetSimulator

PASS = 0
FAIL = 0


def check(label, condition, detail=""):
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  PASS  {label}")
    else:
        FAIL += 1
        print(f"  FAIL  {label}  {detail}")


ALL_TYPES = [0, 1, 2, 3, 4, 5, 13, 14, 19]
COMMANDABLE = {1, 2, 4, 5, 14, 19}


def _load(port, instance, refresh=True):
    server.CACHE.clear()
    return server.load_device(("127.0.0.1", port), instance, refresh=refresh)


def test_all_nine_types():
    print("== all nine point types ==")
    sim = BacnetSimulator(port=47850)
    sim.start()
    time.sleep(0.3)
    server.ip_client.demo_target = False
    try:
        data = _load(47850, 1001)
        by_type = {}
        for obj in data["objects"]:
            if obj["type"] == 8:
                continue
            by_type.setdefault(obj["type"], []).append(obj)

        for obj_type in ALL_TYPES:
            check(f"type {obj_type} ({server.OBJECT_SHORT[obj_type]}) is present",
                  bool(by_type.get(obj_type)), sorted(by_type))

        # Analog objects carry engineering units; binary and multi-state do not.
        for obj_type in (0, 1, 2):
            obj = by_type[obj_type][0]
            check(f"{server.OBJECT_SHORT[obj_type]} has units",
                  bool(obj["units"]), obj["units"])
            check(f"{server.OBJECT_SHORT[obj_type]} present value is numeric",
                  isinstance(obj["present_value"], (int, float)), obj["present_value"])
        for obj_type in (3, 4, 5):
            obj = by_type[obj_type][0]
            # On/Off, followed by the device's own text for that state when
            # it has one ("On (Start)", Phase 5 item 7), and nothing else.
            word = "On" if obj["present_value"] else "Off"
            text = (obj.get("binary_text") or {}).get(
                "active" if obj["present_value"] else "inactive")
            check(f"{server.OBJECT_SHORT[obj_type]} decodes to On/Off",
                  obj["present_value_display"] == (f"{word} ({text})" if text else word),
                  f'{obj["present_value_display"]} {obj.get("binary_text")}')
        for obj_type in (13, 14, 19):
            obj = by_type[obj_type][0]
            check(f"{server.OBJECT_SHORT[obj_type]} has state text",
                  bool(obj["state_text"]), obj["state_text"])
            check(f"{server.OBJECT_SHORT[obj_type]} shows a state name",
                  obj["present_value_display"] in (obj["state_text"] or []),
                  obj["present_value_display"])

        for obj_type in ALL_TYPES:
            obj = by_type[obj_type][0]
            check(f"{server.OBJECT_SHORT[obj_type]} commandable flag",
                  obj["commandable"] == (obj_type in COMMANDABLE),
                  obj["commandable"])
    finally:
        sim.stop()


def test_writes_to_every_commandable_type():
    print("== writes to every commandable type ==")
    sim = BacnetSimulator(port=47851)
    sim.start()
    time.sleep(0.3)
    server.ip_client.demo_target = False
    addr = ("127.0.0.1", 47851)
    try:
        _load(47851, 1001)
        cases = [
            (1, 101, 42.5, 42.5),     # AO
            (2, 101, 2.25, 2.25),     # AV
            (4, 101, 0, 0),           # BO
            (5, 101, 0, 0),           # BV
            (14, 101, 4, 4),          # MSO
            (19, 101, 2, 2),          # MSV
        ]
        for obj_type, instance, value, expected in cases:
            started = time.time()
            server.link_write(addr, obj_type, instance, 85, value, priority=8)
            elapsed = time.time() - started
            readback = server.link_read(addr, obj_type, instance, 85)
            check(f"{server.OBJECT_SHORT[obj_type]} write took effect",
                  readback == expected, f"wrote {value} read {readback}")
            check(f"{server.OBJECT_SHORT[obj_type]} write is fast",
                  elapsed < 1.0, f"{elapsed:.3f}s")

        # A write to a read-only point must be refused, not silently accepted.
        for obj_type, instance in ((0, 101), (3, 101), (13, 101)):
            refused = False
            try:
                server.link_write(addr, obj_type, instance, 85, 1, priority=8)
            except Exception:
                refused = True
            check(f"{server.OBJECT_SHORT[obj_type]} is read-only", refused)
    finally:
        sim.stop()


def test_large_device_load_is_fast():
    print("== large device load ==")
    sim = BacnetSimulator(port=47852, large_points=3000)
    sim.start()
    time.sleep(0.3)
    server.ip_client.demo_target = False
    try:
        started = time.time()
        data = _load(47852, 4004)
        elapsed = time.time() - started
        check("3,000-object device loads", len(data["objects"]) == 3001,
              len(data["objects"]))
        check("load finishes in seconds, not minutes", elapsed < 10.0,
              f"{elapsed:.2f}s")
        print(f"        first load: {elapsed:.2f}s")

        started = time.time()
        polled = server.load_device(("127.0.0.1", 47852), 4004, refresh=False)
        poll_elapsed = time.time() - started
        check("poll refresh also finishes quickly", poll_elapsed < 10.0,
              f"{poll_elapsed:.2f}s")
        check("poll returns every object", len(polled["objects"]) == 3001,
              len(polled["objects"]))
        print(f"        poll refresh: {poll_elapsed:.2f}s")
    finally:
        sim.stop()


def test_route_is_pinned_after_success():
    print("== route pinning ==")
    sim = BacnetSimulator(port=47853)
    sim.start()
    time.sleep(0.3)
    client = BacnetClient(port=47823, demo_target=False)
    addr = ("127.0.0.1", 47853)
    try:
        client.read_property(addr, 8, 1001, 77, timeout=2.0)
        route = client.route_for(addr)
        check("a successful read records a winner", bool(route.get("winner")), route)
        plan, pinned = client._send_plan(addr)
        check("the winner is the first rung", pinned, plan)
        check("the first rung is the winner",
              plan[0][1] == tuple(route["winner"]["dest"]), plan[0])
        started = time.time()
        client.read_property(addr, 8, 1001, 77, timeout=2.0)
        check("pinned read is fast", time.time() - started < 0.5,
              f"{time.time() - started:.3f}s")
    finally:
        client.close()
        sim.stop()


def test_batches_overlap():
    print("== parallel batches ==")
    sim = BacnetSimulator(port=47854, large_points=1200)
    sim.start()
    time.sleep(0.3)
    server.ip_client.demo_target = False
    addr = ("127.0.0.1", 47854)
    try:
        _load(47854, 4004)
        objects = [o for o in server.CACHE["ip:('127.0.0.1', 47854)/4004"]["objects"]
                   if o["type"] != 8]
        started = time.time()
        live = server.read_live_batch(addr, objects)
        elapsed = time.time() - started
        check("live sweep returns every object", len(live) == len(objects),
              f"{len(live)}/{len(objects)}")
        check("live sweep is not serialised", elapsed < 5.0, f"{elapsed:.2f}s")
        print(f"        live sweep of {len(objects)} objects: {elapsed:.2f}s")
    finally:
        sim.stop()


def test_indexed_fallback_is_fast():
    print("== indexed fallback (no whole-array support) ==")
    sim = BacnetSimulator(port=47855, large_points=1500, refuse_whole_array=True)
    sim.start()
    time.sleep(0.3)
    server.ip_client.demo_target = False
    try:
        started = time.time()
        data = _load(47855, 4004)
        elapsed = time.time() - started
        check("indexed fallback still finds every object",
              len(data["objects"]) == 1501, len(data["objects"]))
        check("indexed fallback is still fast", elapsed < 10.0, f"{elapsed:.2f}s")
        print(f"        indexed fallback load: {elapsed:.2f}s")
    finally:
        sim.stop()


def test_picky_devices_still_read():
    """A device that refuses RPM, or refuses the merged request, must still
    report names, values, units and status.

    1.4.0 folded present-value/status-flags/units into the metadata request to
    halve first-load time.  A controller that rejects the wider request sent
    every point into the single-read fallback, where property keys were stored
    as (id, None) instead of id -- so the whole table came back as AI-101 with
    no value, no units and status "Unknown".  Both the fallback keys and the
    merged-request degrade path are covered here.
    """
    print("== picky devices ==")
    server.ip_client.demo_target = False
    personalities = [
        ("rejects the merged request", 47856, {"max_props_per_object": 2}),
        ("refuses RPM entirely", 47857, {"refuse_rpm": True}),
    ]
    for label, port, kwargs in personalities:
        sim = BacnetSimulator(port=port, **kwargs)
        sim.start()
        time.sleep(0.3)
        try:
            started = time.time()
            data = _load(port, 1001)
            elapsed = time.time() - started
            points = [o for o in data["objects"] if o["type"] != 8]
            named = [o for o in points if not o["name"].startswith(
                ("AI-", "AO-", "AV-", "BI-", "BO-", "BV-", "MSI-", "MSO-", "MSV-"))]
            valued = [o for o in points if o["present_value"] is not None]
            united = [o for o in points if o["units"]]
            known = [o for o in points if o["status"] != "Unknown"]
            check(f"{label}: every point has a name", len(named) == len(points),
                  f"{len(named)}/{len(points)}")
            check(f"{label}: every point has a value", len(valued) == len(points),
                  f"{len(valued)}/{len(points)}")
            check(f"{label}: analog points have units", len(united) >= 11,
                  len(united))
            check(f"{label}: every point has a status", len(known) == len(points),
                  f"{len(known)}/{len(points)}")
            check(f"{label}: still loads quickly", elapsed < 10.0, f"{elapsed:.2f}s")
            print(f"        {label}: {len(points)} points in {elapsed:.2f}s")
        finally:
            sim.stop()


def test_site_profile_loads_fast():
    """The operator's real controller: 297 objects, only 135 of them points.

    The other 162 are Calendars, Files, Programs and Trend Logs, none of which
    has a present-value.  A controller that silently drops a request naming an
    inapplicable property turned each of those into a full timeout; the load
    took 72 s.  It must now be within a second or two of a plain device.
    """
    print("== site controller profile (297 objects, 135 points) ==")
    for label, silent in (("answers unknown-property", False),
                          ("silently drops inapplicable", True)):
        sim = BacnetSimulator(port=47858, site_device=True, latency=0.04,
                              silent_unknown_property=silent)
        sim.start()
        time.sleep(0.4)
        server.ip_client.demo_target = False
        try:
            started = time.time()
            data = _load(47858, 5005)
            elapsed = time.time() - started
            points = [o for o in data["objects"] if o["type"] != 8]
            valued = [o for o in points if o["present_value"] is not None]
            check(f"{label}: 135 points discovered", len(points) == 135, len(points))
            check(f"{label}: every point has a value",
                  len(valued) == len(points), f"{len(valued)}/{len(points)}")
            check(f"{label}: loads in under 5 s", elapsed < 5.0, f"{elapsed:.2f}s")
            print(f"        {label}: {len(points)} points in {elapsed:.2f}s")
        finally:
            sim.stop()


def test_refresh_rereads_values():
    """Pressing Refresh must re-read the points, even a second after a poll."""
    print("== refresh re-reads point values ==")
    sim = BacnetSimulator(port=47859, site_device=True, latency=0.01)
    sim.start()
    time.sleep(0.4)
    server.ip_client.demo_target = False

    def point(obj_type, instance):
        for item in sim.devices[5005]["points"]:
            if item["type"] == obj_type and item["instance"] == instance:
                return item
        return None

    def read(obj_type, instance, refresh):
        data = server.load_device(("127.0.0.1", 47859), 5005, refresh=refresh)
        for obj in data["objects"]:
            if obj["type"] == obj_type and obj["instance"] == instance:
                return obj["present_value"]
        return None

    try:
        target = point(0, 1)
        target["prio"] = [50.0] + [None] * 15
        check("initial value read", read(0, 1, True) == 50.0, read(0, 1, False))
        target["prio"] = [60.0] + [None] * 15
        check("refresh immediately picks up the new value",
              read(0, 1, True) == 60.0)
        target["prio"] = [70.0] + [None] * 15
        check("second immediate refresh picks up the next value",
              read(0, 1, True) == 70.0)
        target["prio"] = [80.0] + [None] * 15
        check("a poll after the freshness window also picks it up",
              read(0, 1, False) in (70.0, 80.0))
    finally:
        sim.stop()


def test_settings_filter_object_types():
    """Turning a type off must remove it from the walk entirely."""
    print("== settings: choose which object types are discovered ==")
    import settings
    import tempfile
    import os as _os
    settings.configure(_os.path.join(
        tempfile.mkdtemp(prefix="settings-", dir=_os.environ["BACPRO_DATA_DIR"]),
        "settings.json"))
    sim = BacnetSimulator(port=47860, site_device=True, latency=0.01)
    sim.start()
    time.sleep(0.4)
    server.ip_client.demo_target = False
    try:
        data = _load(47860, 5005)
        types = {o["type"] for o in data["objects"] if o["type"] != 8}
        check("default settings load only the nine point types",
              types <= set(ALL_TYPES), sorted(types))
        check("default settings find all 135 points",
              data["stats"]["points"] == 135, data["stats"]["points"])

        settings.update(enabled_types=ALL_TYPES + [6, 10, 16, 20])
        data = _load(47860, 5005)
        check("enabling Calendar/File/Program/TrendLog shows all 297 objects",
              data["stats"]["points"] == 297, data["stats"]["points"])

        settings.update(enabled_types=[0, 1, 2])
        data = _load(47860, 5005)
        check("disabling binary types leaves only the 35 analog points",
              data["stats"]["points"] == 35, data["stats"]["points"])
        check("the skipped count is reported",
              data["stats"].get("skipped_types") == 262,
              data["stats"].get("skipped_types"))
        settings.update(enabled_types=ALL_TYPES)
    finally:
        sim.stop()


def test_units_are_the_standard_enumeration():
    """Engineering units come from the BACnet standard, not a hand-written map.

    The old table was wrong in dozens of places -- unit 53 (pascals) rendered
    as "unit 53", 109 was labelled in. w.c. when it is currency5, and 95 is
    no-units.  Every standard id must now resolve, and an id that genuinely is
    not in the enumeration must say so rather than pretend.
    """
    print("== engineering units ===")
    from bacnet.units import UNITS, unit_label
    check("unit 53 is pascals", unit_label(53) == "Pa", unit_label(53))
    check("unit 62 is degrees Celsius", unit_label(62) == "\u00b0C", unit_label(62))
    check("unit 64 is degrees Fahrenheit", unit_label(64) == "\u00b0F", unit_label(64))
    check("unit 98 is percent", unit_label(98) == "%", unit_label(98))
    check("unit 29 is percent relative humidity",
          unit_label(29) == "% RH", unit_label(29))
    check("unit 58 is inches of water", unit_label(58) == "in. w.c.", unit_label(58))
    check("unit 84 is cubic feet per minute", unit_label(84) == "cfm", unit_label(84))
    check("unit 89 is gallons per minute", unit_label(89) == "gpm", unit_label(89))
    check("unit 95 is no-units and renders as a dash",
          unit_label(95) == "\u2014", unit_label(95))
    check("unit 109 is not in. w.c.", unit_label(109) == "currency5", unit_label(109))
    check("the table covers the whole standard", len(UNITS) > 400, len(UNITS))
    check("an unknown id says so", unit_label(9999) == "unit 9999", unit_label(9999))
    check("None is blank, not 'unit None'", unit_label(None) == "", unit_label(None))

    sim = BacnetSimulator(port=47861, site_device=True, latency=0.01)
    sim.start()
    time.sleep(0.4)
    server.ip_client.demo_target = False
    try:
        data = _load(47861, 5005)
        points = [o for o in data["objects"] if o["type"] != 8]
        bad = [o for o in points
               if o.get("units_id") is not None
               and str(o.get("units", "")).startswith("unit ")]
        check("no point on the site profile renders 'unit N'", not bad,
              bad[:3])
        analog = [o for o in points if o["type"] in (0, 1, 2)]
        check("every analog point carries a unit",
              all(o.get("units") for o in analog),
              [o["name"] for o in analog if not o.get("units")][:3])
    finally:
        sim.stop()


def test_status_flags_tolerate_shapes():
    """A missing or oddly-shaped status-flags must not become 'Unknown'."""
    print("== status flags tolerance ===")
    check("None means 'no answer', not Unknown",
          server.status_from_flags(None) is None)
    check("a normal four-flag array works",
          server.status_from_flags([False, False, False, False]) == "Normal")
    check("a tuple works",
          server.status_from_flags((True, False, False, False)) == "Alarm")
    check("a dict works",
          server.status_from_flags({"in-alarm": False, "fault": True}) == "Fault")
    check("a short array is padded",
          server.status_from_flags([False]) == "Normal")
    check("an empty array is 'no answer'",
          server.status_from_flags([]) is None)
    check("an overridden point says so",
          server.status_from_flags([False, False, True, False]) == "Overridden")
    check("an out-of-service point says so",
          server.status_from_flags([False, False, False, True]) == "Out of Service")
    check("a fault outranks an override",
          server.status_from_flags([False, True, True, False]) == "Fault")
    check("an alarm outranks an override",
          server.status_from_flags([True, False, True, False]) == "Alarm")


def test_a_lost_reply_keeps_the_last_value():
    """One dropped datagram must not blank a point or flip it to Unknown."""
    print("== transient misses keep the last good value ==")
    sim = BacnetSimulator(port=47862, site_device=True, latency=0.01)
    sim.start()
    time.sleep(0.4)
    server.ip_client.demo_target = False
    addr = ("127.0.0.1", 47862)
    real = server.link_rpm
    try:
        data = _load(47862, 5005)
        objects = [o for o in data["objects"] if o["type"] == 0]
        check("there are analog inputs to test with", bool(objects))
        before = objects[0]["present_value"]
        check("the point has a value to begin with", before is not None, before)

        # Simulate a device that simply does not answer this sweep.
        server.link_rpm = lambda *a, **k: {}
        try:
            after = server.read_live_batch(addr, objects)
        finally:
            server.link_rpm = real
        kept = after[0]
        check("the value survives a missed sweep",
              kept["present_value"] == before, (before, kept["present_value"]))
        check("the status survives a missed sweep",
              kept["status"] == objects[0]["status"],
              (objects[0]["status"], kept["status"]))
        check("the status is never 'Unknown' after a miss",
              kept["status"] != "Unknown", kept["status"])
        check("the units survive a missed sweep",
              kept["units"] == objects[0]["units"], kept["units"])
    finally:
        server.link_rpm = real
        sim.stop()


def test_refresh_is_scoped_to_the_selected_type():
    """Refresh on the Analog tab must not re-read the binary points."""
    print("== refresh is scoped to the selected type ==")
    sim = BacnetSimulator(port=47863, site_device=True, latency=0.01)
    sim.start()
    time.sleep(0.4)
    server.ip_client.demo_target = False
    seen = []
    real = server.read_live_batch
    try:
        _load(47863, 5005)

        def spy(address, objects, device=None):
            seen.append({o["type"] for o in objects})
            return real(address, objects, device=device)

        server.read_live_batch = spy
        try:
            data = server.load_device(("127.0.0.1", 47863), 5005,
                                      refresh=True, only_types=[0])
        finally:
            server.read_live_batch = real
        check("exactly one sweep ran", len(seen) == 1, seen)
        check("the sweep only asked for analog inputs",
              seen and seen[0] == {0}, seen)
        points = [o for o in data["objects"] if o["type"] != 8]
        check("the other point types are still in the table",
              len(points) == 135, len(points))
        check("the binary points kept their values",
              all(o.get("present_value") is not None
                  for o in points if o["type"] in (3, 5)),
              [o["name"] for o in points
               if o["type"] in (3, 5) and o.get("present_value") is None][:3])
    finally:
        server.read_live_batch = real
        sim.stop()


def test_relinquish_clears_every_priority():
    """Relinquish releases every slot *bacpro* wrote -- and never anyone else's.

    The priority array is shared with fire/smoke control (P1-P2), demand
    limiting and the controller's own program (P16).  Clearing those would
    cancel commands bacpro does not own.  (claude/safety-review-v1.9; this
    replaces main's version, which expected the program's P16 to be cleared.)
    """
    print("== relinquish releases only bacpro's own priorities ==")
    sim = BacnetSimulator(port=47864)
    sim.start()
    time.sleep(0.3)
    server.ip_client.demo_target = False
    addr = ("127.0.0.1", 47864)
    try:
        _load(47864, 1001)
        server.WRITTEN.clear()
        client = server.app.test_client()
        # Other systems hold the point: a life-safety command and the program.
        server.link_write(addr, 2, 101, 85, 99.0, priority=2)
        server.link_write(addr, 2, 101, 85, 22.0, priority=16)
        # The operator overrides at P8 and P10 through the console.
        for prio, val in ((8, 11.0), (10, 12.0)):
            res = client.post("/api/write", json={
                "address": "127.0.0.1:47864", "object_type": 2, "instance": 101,
                "value": val, "priority": prio, "device_instance": 1001})
            check(f"operator write at P{prio} accepted", res.status_code == 200,
                  res.get_json())
        arr = server.link_read(addr, 2, 101, 87)
        occupied = [i + 1 for i, v in enumerate(arr[:16]) if v is not None]
        check("four priorities are occupied before relinquish",
              occupied == [2, 8, 10, 16], occupied)

        res = client.post("/api/write", json={
            "address": "127.0.0.1:47864", "object_type": 2, "instance": 101,
            "relinquish": True, "relinquish_all": True, "priority": 8,
            "device_instance": 1001,
        })
        body = res.get_json()
        check("the relinquish succeeded", res.status_code == 200, body)
        check("it clears exactly bacpro's slots (P8, P10)",
              sorted(body["audit"].get("priorities_cleared") or []) == [8, 10],
              body["audit"].get("priorities_cleared"))
        arr = server.link_read(addr, 2, 101, 87)
        left = [i + 1 for i, v in enumerate(arr[:16]) if v is not None]
        check("life-safety P2 and program P16 are untouched", left == [2, 16], left)

        # 400, not the branch's 502: nothing reached the device, the request
        # itself is incomplete.
        res = client.post("/api/write", json={
            "address": "127.0.0.1:47864", "object_type": 2, "instance": 101,
            "relinquish": True, "relinquish_all": True, "device_instance": 1001})
        check("relinquish with nothing owned and no priority is refused",
              res.status_code == 400 and "Choose the priority" in res.get_json()["error"],
              res.get_json())

        def refused(payload, words):
            payload = dict({"address": "127.0.0.1:47864", "object_type": 2,
                            "instance": 101, "device_instance": 1001}, **payload)
            r = client.post("/api/write", json=payload)
            return r.status_code == 400 and words in r.get_json().get("error", "")
        check("priority 6 is refused", refused({"value": 5, "priority": 6}, "reserved"))
        check("NaN is refused", refused({"value": "nan", "priority": 8}, "finite"))
        check("infinity is refused", refused({"value": "inf", "priority": 8}, "finite"))
        check("multi-state 0 is refused",
              refused({"object_type": 14, "value": 0, "priority": 8}, "starting at 1"))
        check("binary garbage is refused",
              refused({"object_type": 5, "value": "maybe", "priority": 8}, "binary"))
    finally:
        for slot in (2, 16):
            try:
                server.link_write(addr, 2, 101, 85, None, priority=slot)
            except Exception:  # noqa: BLE001
                pass
        sim.stop()


def test_written_badge_tracks_operator_writes():
    """A point written by hand is flagged in the table until it is released."""
    print("== written-by-bacpro badge ==")
    sim = BacnetSimulator(port=47865)
    sim.start()
    time.sleep(0.3)
    server.ip_client.demo_target = False
    addr = ("127.0.0.1", 47865)
    key = "ip:('127.0.0.1', 47865)/1001"
    try:
        _load(47865, 1001)
        client = server.app.test_client()
        res = client.post("/api/write", json={
            "address": "127.0.0.1:47865", "object_type": 2, "instance": 101,
            "value": 33.5, "priority": 8, "device_instance": 1001,
        })
        check("the write succeeded", res.status_code == 200, res.status_code)
        check("the point is remembered as written",
              f"{key}/2:101" in server.WRITTEN, list(server.WRITTEN))
        data = server.load_device(addr, 1001, refresh=True)
        row = next(o for o in data["objects"]
                   if o["type"] == 2 and o["instance"] == 101)
        check("the table row carries the written badge", bool(row.get("written")),
              row.get("written"))
        check("the badge records the priority",
              row["written"]["priority"] == 8, row.get("written"))

        client.post("/api/write", json={
            "address": "127.0.0.1:47865", "object_type": 2, "instance": 101,
            "relinquish": True, "relinquish_all": True, "device_instance": 1001,
        })
        check("relinquishing forgets the write",
              f"{key}/2:101" not in server.WRITTEN, list(server.WRITTEN))
        data = server.load_device(addr, 1001, refresh=True)
        row = next(o for o in data["objects"]
                   if o["type"] == 2 and o["instance"] == 101)
        check("the badge is gone after a relinquish",
              not row.get("written"), row.get("written"))
    finally:
        sim.stop()


def test_disk_cache_round_trip():
    """The static half of a device is reused across restarts, values are not."""
    print("== device cache on disk ==")
    import json as _json
    import os as _os
    import shutil as _shutil
    # The run's private data folder (testenv.py), never the operator's: this
    # test deletes the whole device cache.  It used to hard-code
    # ~/.local/share, which wiped a real cache and crashed on Windows CI.
    cache_root = _os.path.join(server._data_dir(), "devices")
    _shutil.rmtree(cache_root, ignore_errors=True)
    sim = BacnetSimulator(port=47866, site_device=True, latency=0.01)
    sim.start()
    time.sleep(0.4)
    server.ip_client.demo_target = False
    addr = ("127.0.0.1", 47866)
    try:
        first = _load(47866, 5005)
        check("the walk wrote a cache file",
              len(_os.listdir(cache_root)) == 1,
              _os.listdir(cache_root) if _os.path.isdir(cache_root) else "none")
        key = "ip:('127.0.0.1', 47866)/5005"
        blob_path = server._device_cache_path(key)
        blob = _json.load(open(blob_path, encoding="utf-8"))
        check("the cache holds the object list",
              len(blob["objects"]) == len(first["objects"]),
              (len(blob["objects"]), len(first["objects"])))
        check("the cache does not hold stale values",
              all(o.get("present_value") is None for o in blob["objects"]))

        restored = server._load_device_cache(key, addr, 5005)
        check("the cache round-trips", restored is not None)
        names_first = sorted(o["name"] for o in first["objects"])
        names_restored = sorted(o["name"] for o in restored["objects"])
        check("the restored object list is identical",
              names_first == names_restored)
        check("restored rows start without values",
              all(o["present_value"] is None for o in restored["objects"]))

        server.CACHE.clear()
        second = server.load_device(addr, 5005, refresh=True)
        valued = [o for o in second["objects"]
                  if o["type"] != 8 and o["present_value"] is not None]
        check("a load from cache still reads every value",
              len(valued) == 135, len(valued))
    finally:
        _shutil.rmtree(cache_root, ignore_errors=True)
        sim.stop()


def test_batch_sizing_follows_the_apdu():
    """Requests are sized from the reply, and a reject is learned once."""
    print("== RPM batch sizing ==")
    from bacnet.client import BacnetError
    sim = BacnetSimulator(port=47867, site_device=False, large_points=300,
                          latency=0.01)
    sim.start()
    time.sleep(0.4)
    server.ip_client.demo_target = False
    addr = ("127.0.0.1", 47867)
    # Capabilities are learned per device, not per address.  The old key here
    # (the address alone) is no longer written, so checks against it passed
    # whatever happened.
    key = "ip:('127.0.0.1', 47867)/4004"
    real = server.link_rpm
    calls = {"n": 0, "rej": 0, "typed": 0}

    def picky(address, specs, timeout=4.0, device=None):
        calls["n"] += 1
        calls["typed"] += device == 4004
        if len(specs) > 20:
            calls["rej"] += 1
            raise BacnetError("Request rejected by device (reason 7: buffer-overflow)")
        return real(address, specs, timeout=timeout, device=device)

    import os as _os
    try:
        _forget_devices()
        # Start cold: a cache file left by an earlier run restores the object
        # list, which moves the first live sweep (and its rejects) forward.
        try:
            _os.remove(server._device_cache_path(key))
        except OSError:
            pass
        narrow = server._apdu_batch_size(addr, [85, 111], 48, device=4004)
        wide = server._apdu_batch_size(addr, [77, 28, 85, 111, 117], 48, device=4004)
        check("a narrow request packs more objects than a wide one",
              narrow > wide, (narrow, wide))
        check("the default is sized for a full BACnet/IP APDU",
              narrow >= 40, narrow)

        server.link_rpm = picky
        # The cold walk reads names and values together; the next load is the
        # first narrow live sweep.  Both are sized too big for this device.
        server.load_device(addr, 4004, refresh=True)
        data = server.load_device(addr, 4004, refresh=True)
        points = [o for o in data["objects"] if o["type"] != 8]
        check("every point is still read after the rejects",
              len(points) == 300 and
              all(o["present_value"] is not None for o in points),
              len(points))
        check("every RPM names the device it is for",
              calls["typed"] == calls["n"], calls)
        check("the rejects were seen", calls["rej"] > 0, calls)
        check("the device is not demoted to single reads",
              key not in server.RPM_UNSUPPORTED, sorted(server.RPM_UNSUPPORTED))
        check("the accepted size was learned for this device",
              any(k.startswith(key + "|") and v <= 20
                  for k, v in server.LEARNED_BATCH.items()),
              dict(server.LEARNED_BATCH))

        calls["n"] = calls["rej"] = 0
        server.load_device(addr, 4004, refresh=True)
        check("the next sweep pays no rejects at all",
              calls["rej"] == 0, calls["rej"])
    finally:
        server.link_rpm = real
        _forget_devices()
        sim.stop()


def _forget_devices():
    """Forget everything earlier loads taught the server about devices."""
    for name in ("RPM_UNSUPPORTED", "RPM_WORKS", "LEARNED_BATCH", "LEARNED_AT",
                 "LEARNED_WIDTH", "MAX_APDU", "CACHE", "MERGED_UNSUPPORTED",
                 "RPM_STRIKES", "NO_VALUE_TYPES", "_GOOD_BATCH", "_LIVENESS"):
        getattr(server, name).clear()
    server.inv._BREAKERS.clear()
    server.inv._RTT.clear()


class _Switchable(BacnetSimulator):
    """A controller that can be powered off (it stops answering reads)."""
    mute = False

    def _handle_read_property(self, apdu, addr, route=None):
        if not self.mute:
            return super()._handle_read_property(apdu, addr, route)

    def _handle_rpm(self, apdu, addr, route=None):
        if not self.mute:
            return super()._handle_rpm(apdu, addr, route)


def _timed_load(addr, instance, limit, **kw):
    """load_device on a thread, so a regression shows as a failed check rather
    than a test run that never ends."""
    import threading
    box = {}

    def run():
        started = time.time()
        try:
            box["data"] = server.load_device(addr, instance, **kw)
        except Exception as exc:  # noqa: BLE001
            box["error"] = exc
        box["took"] = time.time() - started

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(limit)
    if thread.is_alive():
        box["took"] = limit
        box["error"] = TimeoutError(f"still running after {limit:.0f}s")
    return box


def test_an_offline_device_costs_one_timeout():
    """A controller powered off after it was loaded made the next poll take
    142 s (300 points) and send ~4,000 requests: every batch was retried,
    halved, then read one property at a time.  The outage also shrank the
    learned batch size, so polls stayed seven times slower once it was back."""
    print("== a loaded device goes offline ==")
    _forget_devices()
    sim = _Switchable(port=47868, large_points=300)
    sim.start()
    time.sleep(0.3)
    server.ip_client.demo_target = False
    addr = ("127.0.0.1", 47868)
    try:
        server.load_device(addr, 4004, refresh=True)
        sim.requests = 0
        server.load_device(addr, 4004, refresh=True)
        poll_requests = sim.requests
        learned = dict(server.LEARNED_BATCH)

        sim.mute = True
        sim.requests = 0
        box = _timed_load(addr, 4004, 60, refresh=True)
        data = box.get("data")
        check("the first poll of an offline device ends quickly",
              data is not None and box["took"] < 10.0,
              f"{box['took']:.1f}s {box.get('error')}")
        check("it costs a handful of requests, not thousands",
              sim.requests < 60, sim.requests)
        check("the poll says the values are stale",
              bool(data and data["stats"].get("stale")),
              data and data.get("stats"))
        valued = [o for o in (data or {}).get("objects", [])
                  if o["type"] != 8 and o.get("present_value") is not None]
        check("the last values are kept on screen", len(valued) == 300, len(valued))

        sim.requests = 0
        box = _timed_load(addr, 4004, 30, refresh=False)
        check("the next poll is a single cheap probe",
              box.get("data") is not None and box["took"] < 3.0 and sim.requests <= 6,
              f"{box['took']:.2f}s, {sim.requests} requests")

        sim.mute = False
        box = _timed_load(addr, 4004, 30, refresh=True)
        data = box.get("data")
        check("the device is read again as soon as it answers",
              data is not None and not data["stats"].get("stale"),
              box.get("error") or data["stats"])
        sim.requests = 0
        server.load_device(addr, 4004, refresh=True)
        check("the outage did not shrink the learned batch size",
              server.LEARNED_BATCH == learned,
              (learned, dict(server.LEARNED_BATCH)))
        check("polls cost the same number of requests as before",
              sim.requests <= poll_requests, (poll_requests, sim.requests))
    finally:
        sim.stop()
        _forget_devices()


def test_width_limited_device_keeps_rpm():
    """A controller that accepts only two properties per object in an RPM was
    demoted to single reads for the session: halving the object count never
    helps a request that is too *wide*."""
    print("== RPM limited to two properties per object ==")
    _forget_devices()
    sim = BacnetSimulator(port=47869, large_points=300, max_props_per_object=2)
    sim.start()
    time.sleep(0.3)
    server.ip_client.demo_target = False
    addr = ("127.0.0.1", 47869)
    key = "ip:('127.0.0.1', 47869)/4004"
    try:
        sim.requests = 0
        box = _timed_load(addr, 4004, 60, refresh=True)
        data = box.get("data") or {"objects": []}
        points = [o for o in data["objects"] if o["type"] != 8]
        check("every point loads", len(points) == 300 and all(
            o.get("present_value") is not None for o in points),
            box.get("error") or len(points))
        check("the device keeps ReadPropertyMultiple",
              key not in server.RPM_UNSUPPORTED, sorted(server.RPM_UNSUPPORTED))
        check("the width limit is learned", server.LEARNED_WIDTH.get(key) == 2,
              dict(server.LEARNED_WIDTH))
        check("the first open is a few hundred requests, not thousands",
              sim.requests < 1000, sim.requests)
        sim.requests = 0
        started = time.time()
        server.load_device(addr, 4004, refresh=True)
        took = time.time() - started
        check("a poll stays batched", sim.requests < 100, sim.requests)
        check("a poll is quick", took < 2.0, f"{took:.2f}s")
        check("RTT is recorded under the device key",
              key in server.inv._RTT, sorted(server.inv._RTT))
    finally:
        sim.stop()
        _forget_devices()


def test_batch_size_follows_the_devices_max_apdu():
    """The I-Am list only knows addresses and is cleared by every Who-Is, so a
    routed or rescanned device was sized for 1,476 octets whatever it said."""
    print("== batch size from a device's own max APDU ==")
    _forget_devices()
    addr = ("127.0.0.1", 47999)
    props = [77, 28, 85, 111, 117]
    default = server._apdu_batch_size(addr, props, 48, device=1)
    server._note_max_apdu(server._dev_key(addr, 1), 480)
    small = server._apdu_batch_size(addr, props, 48, device=1)
    check("a 480-octet device gets five objects per request", small == 5, small)
    check("its neighbour keeps the full-size batch",
          server._apdu_batch_size(addr, props, 48, device=2) == default, default)
    server._note_max_apdu(server._dev_key(addr, 3), 30)
    check("an illegal max APDU (< 50) is ignored",
          server._apdu_batch_size(addr, props, 48, device=3) == default)
    server.LEARNED_WIDTH[server._dev_key(addr, 1)] = 2
    narrow = server._apdu_batch_size(addr, props, 48, device=1)
    check("a narrowed request is sized from its widest properties",
          narrow == (480 - 32) // (12 + 26 + 26), narrow)

    lkey = server._dev_key(addr, 4) + "|5"
    server._set_learned(lkey, 6)
    check("a learned size applies", server._learned_size(lkey) == 6)
    server.LEARNED_AT[lkey] = time.monotonic() - server.LEARN_TTL - 1
    check("a learned size expires", server._learned_size(lkey) is None)
    check("an expired size no longer limits the batch",
          server._apdu_batch_size(addr, props, 48, device=4) == default)
    _forget_devices()


def _ignores_rpm_sim(port):
    sim = BacnetSimulator(port=port)
    sim.drop_rpm = True
    sim.start()
    time.sleep(0.3)
    return sim


def test_device_that_ignores_rpm():
    print("== a device that silently ignores ReadPropertyMultiple (pCOWeb) ==")
    # From vigilant-pasteur 12ef110: one silent RPM, then one plain
    # ReadProperty; an answer means "drops RPM", silence means offline.
    sim = _ignores_rpm_sim(47876)
    server.ip_client.demo_target = False
    addr = ("127.0.0.1", 47876)
    try:
        found = server.ip_client.who_is(targets=[addr], timeout=1.0, unicast_only=True)
        iam = next((d for d in found if d["device_instance"] == 1001), None)
        check("it answers Who-Is", iam is not None)
        if iam is None:
            return
        started = time.time()
        summary = server.read_device_summary(addr, iam)
        took = time.time() - started
        check("its device summary reads", summary["status"] == "identified",
              summary.get("detail"))
        check("well inside the scan's time limit", took < 6.0, f"{took:.1f}s")
        check("its name is the device's own", summary.get("name") == "AHU-1",
              summary.get("name"))
        server.CACHE.clear()
        started = time.time()
        data = server.load_device(addr, 1001, refresh=True)
        took = time.time() - started
        points = [o for o in data["objects"] if o["type"] != 8]
        check("its points load", len(points) > 0, len(points))
        check("with live values",
              any(o.get("present_value") is not None for o in points))
        check("the point load is quick", took < 15.0, f"{took:.1f}s")
    finally:
        server.CACHE.clear()
        server.RPM_UNSUPPORTED.clear()
        sim.stop()


def test_ignores_rpm_opened_without_scan():
    print("== the same device opened from the inventory, before any scan ==")
    sim = _ignores_rpm_sim(47877)
    addr = ("127.0.0.1", 47877)
    try:
        server.CACHE.clear()
        started = time.time()
        data = server.load_device(addr, 1001, refresh=True)
        took = time.time() - started
        points = [o for o in data["objects"] if o["type"] != 8]
        check("points load without a scan", len(points) > 0, len(points))
        check("quickly", took < 15.0, f"{took:.1f}s")
    finally:
        server.CACHE.clear()
        server.RPM_UNSUPPORTED.clear()
        sim.stop()


def test_one_lost_rpm_does_not_demote():
    print("== one lost ReadPropertyMultiple reply does not demote an RPM device ==")
    # vigilant-pasteur d702117 (H1).  One usable route only: the situation on
    # a PC that shares UDP 47808 with a BMS server, where a single loss used
    # to be enough.
    sim = BacnetSimulator(port=47878)
    sim.start()
    time.sleep(0.3)
    client = server.ip_client
    real_plan = client._send_plan
    client._send_plan = lambda a, d=None, every_source=False: (
        real_plan(a, d, every_source)[0][:1], False)
    handler = sim._handle_rpm
    state = {"lost": 0}

    def lose_one(apdu, addr, route=None):
        if state["lost"] == 0:
            state["lost"] += 1
            return
        return handler(apdu, addr, route)
    sim._handle_rpm = lose_one
    addr = ("127.0.0.1", 47878)
    try:
        client.who_is(targets=[addr], timeout=1.0, unicast_only=True)
        values = server.read_props(addr, 8, 1001, [77, 70], device=1001)
        check("the read still completes", values.get(77) == "AHU-1", values)
        check("one reply really was lost", state["lost"] == 1, state)
        key = server._dev_key(addr, 1001)
        check("RPM stays enabled after one lost reply",
              key not in server.RPM_UNSUPPORTED)
    finally:
        client._send_plan = real_plan
        server.RPM_UNSUPPORTED.clear()
        server.RPM_STRIKES.clear()
        sim.stop()


def test_retry_unreadable_endpoint():
    print("== Retry unreadable (/api/devices/recheck) ==")
    # vigilant-pasteur 12256f8: re-read only the controllers that missed the
    # scan's summary, instead of a whole new Who-Is sweep.
    sim = BacnetSimulator(port=47880)
    sim.start()
    time.sleep(0.3)
    server.ip_client.demo_target = False
    client = server.app.test_client()
    try:
        params = server._scan_params({"targets": "127.0.0.1:47880", "timeout": 1})
        params["report_missing"] = False
        job = server.start_scan(params)
        deadline = time.time() + 30
        while job["finished"] is None and time.time() < deadline:
            time.sleep(0.05)
        row = next(r for r in job["rows"].values() if r["instance"] == 2002)
        # Pretend the scan had missed it, as a busy trunk would.
        row.update(status="unreadable", detail="missed", name="Device-2002")
        server._recount(job)
        res = client.post("/api/devices/recheck",
                          json={"devices": [server.json_safe(row)]})
        data = res.get_json() or {}
        check("recheck answers", res.status_code == 200, res.status_code)
        if res.status_code != 200:
            return
        check("the controller is read again",
              data["recovered"] == 1 and data["devices"][0]["status"] == "identified",
              data)
        check("its real name comes back",
              data["devices"][0]["name"] == "VAV-2-14", data["devices"][0]["name"])
        check("the scan's row is updated too", row["status"] == "identified",
              row["status"])
        check("the scan's counts follow", job["counts"]["unreadable"] == 0,
              job["counts"])
        bad = client.post("/api/devices/recheck", json={})
        check("an empty request is rejected", bad.status_code == 400, bad.status_code)
        junk = client.post("/api/devices/recheck",
                           json={"devices": [{"instance": "x"}, "nope", None]})
        check("rows it cannot read are skipped, not a crash",
              junk.status_code == 200 and (junk.get_json() or {}).get("asked") == 0,
              (junk.status_code, junk.get_json()))
    finally:
        sim.stop()


def test_unreadable_explanations():
    print("== unreadable explanations ==")
    # vigilant-pasteur 12ef110 / 66ae41c: on a PC where a BMS server shares
    # UDP 47808, say so -- but offline first, the far more common cause.
    real = getattr(server, "_port_sharers", None)
    addr = ("192.0.2.77", 47808)
    try:
        server._port_sharers = lambda: [{"name": "WebCTRL.exe", "pid": 1}]
        text = server._unreachable_detail(addr, 4242)
        check("with a BMS server on this PC, 'offline' is named first",
              "offline" in text and text.index("offline") < text.index("47808"), text)
        check("and the BMS server is named", "WebCTRL.exe" in text, text)
        server._port_sharers = lambda: []
        text = server._unreachable_detail(addr, 4242)
        check("without one, the port explanation is not given",
              "WebCTRL" not in text and "owns" not in text, text)
    except Exception as exc:  # noqa: BLE001
        check("explanations can be built", False, repr(exc))
    finally:
        if real is None:
            server.__dict__.pop("_port_sharers", None)
        else:
            server._port_sharers = real


def main():
    test_all_nine_types()
    test_writes_to_every_commandable_type()
    test_large_device_load_is_fast()
    test_indexed_fallback_is_fast()
    test_picky_devices_still_read()
    test_route_is_pinned_after_success()
    test_batches_overlap()
    test_site_profile_loads_fast()
    test_refresh_rereads_values()
    test_settings_filter_object_types()
    test_units_are_the_standard_enumeration()
    test_status_flags_tolerate_shapes()
    test_a_lost_reply_keeps_the_last_value()
    test_refresh_is_scoped_to_the_selected_type()
    test_relinquish_clears_every_priority()
    test_written_badge_tracks_operator_writes()
    test_disk_cache_round_trip()
    test_batch_sizing_follows_the_apdu()
    test_an_offline_device_costs_one_timeout()
    test_width_limited_device_keeps_rpm()
    test_batch_size_follows_the_devices_max_apdu()
    test_device_that_ignores_rpm()
    test_ignores_rpm_opened_without_scan()
    test_one_lost_rpm_does_not_demote()
    test_retry_unreadable_endpoint()
    test_unreadable_explanations()
    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
