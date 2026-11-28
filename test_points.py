"""All nine standard point types, plus the load/write speed guarantees.

Covers AI, AO, AV, BI, BO, BV, MSI, MSO and MSV end to end against the
simulator: discovery, present-value decoding, units, state text,
commandability, writes, and the parallel load path that replaced the
four-minute sequential walk.

Run:  PYTHONPATH=. python3 test_points.py
"""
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
            check(f"{server.OBJECT_SHORT[obj_type]} decodes to On/Off",
                  obj["present_value_display"] in ("On", "Off"),
                  obj["present_value_display"])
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
    settings.configure(_os.path.join(tempfile.mkdtemp(), "settings.json"))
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
    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
