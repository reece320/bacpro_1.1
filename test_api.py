"""The console's HTTP API end to end, against the demo network only.

Covers the routes no other file drives (scan status, inventory, settings,
cache, diagnose, interfaces, audit, simulator control, BBMD-free reads), the
write path at every priority, and the request guard that keeps other web
pages from driving a scan or a write.

Everything here talks to the demo building on 127.0.0.1:47809 and simulators
on loopback.  testenv's network guard drops anything addressed elsewhere
(the broadcast scan still tries 255.255.255.255 and the local subnets); the
last check proves nothing but those Who-Is broadcasts was attempted.

Ported from friendly-bohr 248c89b / 6741c55.  Adapted to main's write rules,
which win over the branch's (DEFECTS.md, safety-review-v1.9): priority 6 is
refused, priorities 1-2 (and a relinquish that would release one) need
confirm_life_safety, and a relinquish clears only the slots bacpro wrote, so
the "every priority 1-16" checks became 1-5 and 7-16 with the refusals
checked.  BBMD registration leaves from the socket that reaches the BBMD
(1b5b88c), not the shared receiver the branch registered from.

Run:  PYTHONPATH=. python3 test_api.py
"""
import testenv  # noqa: F401  (first: a private data folder, loopback-only network)
import os
import time

import server as S

PASS = 0
FAIL = 0
DEMO = "127.0.0.1:47809"


def check(label, condition, detail=""):
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  PASS  {label}")
    else:
        FAIL += 1
        print(f"  FAIL  {label}  {detail}")


def wait_scan(client, scan_id, limit=15.0):
    deadline = time.time() + limit
    status = {}
    while time.time() < deadline:
        status = client.get(f"/api/scan/status?id={scan_id}").get_json()
        if status["phase"] in ("done", "failed", "cancelled"):
            break
        time.sleep(0.1)
    return status


def point(objects, short, commandable=None):
    for obj in objects:
        if obj["short"] == short and (commandable is None or obj["commandable"] == commandable):
            return obj
    return None


def test_demo_scan_and_inventory(client):
    print("== demo network: scan job, status, inventory ==")
    res = client.post("/api/simulator/start", json={})
    body = res.get_json()
    check("demo network starts", res.status_code == 200 and body["running"], body)
    check("demo has AHU-1, VAV-2-14 and CH-1",
          sorted(d["name"] for d in body["devices"]) == ["AHU-1", "CH-1", "VAV-2-14"],
          body["devices"])
    status = client.get("/api/status").get_json()
    check("/api/status shows the simulator running", status["simulator"]["running"])

    res = client.post("/api/scan/start", json={"transport": "ip", "timeout": 2})
    job = res.get_json()
    check("scan job starts", res.status_code == 200 and job.get("id"), job)
    status = wait_scan(client, job["id"])
    check("scan job finishes", status["phase"] == "done", status.get("phase"))
    rows = {row["instance"]: row for row in status["devices"]}
    check("all three demo controllers found", sorted(rows) == [1001, 2002, 3003], sorted(rows))
    check("every row is identified",
          all(row["status"] == "identified" for row in rows.values()),
          {k: v["status"] for k, v in rows.items()})
    check("counts agree with the rows",
          status["counts"]["identified"] == 3 and status["counts"]["discovered"] == 3,
          status["counts"])
    check("unknown scan id is a 404",
          client.get("/api/scan/status?id=nope").status_code == 404)

    res = client.get("/api/inventory")
    inv = res.get_json()
    check("inventory lists the demo controllers",
          {1001, 2002, 3003} <= {d["instance"] for d in inv["devices"]},
          [d.get("instance") for d in inv["devices"]])
    check("inventory lives in the private data folder",
          inv["path"].startswith(testenv.DATA_DIR), inv["path"])

    # A cancelled scan keeps what it has and reports cancelled.
    job = client.post("/api/scan/start", json={"transport": "ip", "timeout": 3}).get_json()
    res = client.post("/api/scan/cancel", json={"id": job["id"]})
    check("scan cancel accepted", res.status_code == 200, res.get_json())
    status = wait_scan(client, job["id"])
    check("cancelled scan ends as cancelled or done",
          status["phase"] in ("cancelled", "done"), status["phase"])
    check("cancel of an unknown scan is a 404",
          client.post("/api/scan/cancel", json={"id": "nope"}).status_code == 404)


def test_device_load_read_write(client):
    print("== device load, read, write at every priority, relinquish ==")
    started = time.perf_counter()
    res = client.get(f"/api/device?address={DEMO}&instance=1001")
    data = res.get_json()
    check("AHU-1 loads", res.status_code == 200 and data["objects"], res.status_code)
    check("AHU-1 cold load under 10 s", time.perf_counter() - started < 10,
          time.perf_counter() - started)
    objects = data["objects"]
    types = {o["short"] for o in objects}
    check("AHU-1 carries analog, binary and multi-state points",
          {"AI", "AO", "AV", "BI", "BO", "BV"} <= types, sorted(types))
    check("every point has a name and a present value",
          all(o["name"] and "present_value" in o for o in objects),
          [o for o in objects if not o["name"]][:2])

    av = point(objects, "AV", commandable=True) or point(objects, "AO", commandable=True)
    check("a commandable analog point exists", av is not None)
    target = {"address": DEMO, "object_type": av["type"], "instance": av["instance"],
              "device_instance": 1001, "point_name": av["name"], "device_name": "AHU-1"}

    res = client.post("/api/read", json={"address": DEMO, "object_type": av["type"],
                                         "instance": av["instance"], "device_instance": 1001})
    check("POST /api/read returns the present value",
          res.status_code == 200 and "value" in res.get_json(), res.get_json())

    # main's write rules (DEFECTS.md, safety-review): priority 6 is refused
    # (Minimum On/Off), priorities 1-2 need confirm_life_safety, and a
    # relinquish clears only the slots bacpro wrote.  The branch wrote all
    # sixteen and expected the relinquish to clear every slot.
    slow = 0.0
    written = [p for p in range(1, 17) if p != 6]
    for priority in written:
        value = 40 + priority
        body = dict(target, value=value, priority=priority)
        if priority <= 2:
            body["confirm_life_safety"] = True
        started = time.perf_counter()
        res = client.post("/api/write", json=body)
        slow = max(slow, time.perf_counter() - started)
        if res.status_code != 200 or res.get_json().get("error"):
            check(f"write at priority {priority}", False, res.get_json())
            break
        pa = client.get(f"/api/priority?address={DEMO}&object_type={av['type']}"
                        f"&instance={av['instance']}&device=1001").get_json()
        if pa["priority_array"][priority - 1] != value:
            check(f"priority array slot {priority} holds the write", False, pa)
            break
    else:
        check("writes at priorities 1-5 and 7-16 each land in their slot", True)
    check("every write answered in under 1 s", slow < 1.0, round(slow, 3))
    res = client.post("/api/write", json=dict(target, value=46, priority=6))
    check("priority 6 is refused before anything is sent",
          res.status_code == 400 and "6" in str(res.get_json().get("error")), res.get_json())
    res = client.post("/api/write", json=dict(target, value=41, priority=1))
    check("priority 1 without confirm_life_safety is refused",
          res.status_code == 400 and "life safety" in str(res.get_json().get("error")),
          res.get_json())

    pa = client.get(f"/api/priority?address={DEMO}&object_type={av['type']}"
                    f"&instance={av['instance']}&device=1001").get_json()["priority_array"]
    check("15 slots occupied before relinquish (all but 6)",
          [i + 1 for i, v in enumerate(pa) if v is not None] == written, pa)
    res = client.post("/api/write", json=dict(target, relinquish=True))
    check("a relinquish that would release priority 1-2 needs confirm_life_safety",
          res.status_code == 400 and "life-safety" in str(res.get_json().get("error")),
          res.get_json())
    res = client.post("/api/write", json=dict(target, relinquish=True,
                                              confirm_life_safety=True))
    body = res.get_json()
    cleared = (body.get("audit") or {}).get("priorities_cleared", [])
    check("relinquish clears every slot bacpro wrote",
          res.status_code == 200 and sorted(cleared) == written, body)
    pa = client.get(f"/api/priority?address={DEMO}&object_type={av['type']}"
                    f"&instance={av['instance']}&device=1001").get_json()["priority_array"]
    check("priority array is empty after relinquish", all(v is None for v in pa), pa)

    res = client.post("/api/write", json=dict(target, value=55.5, priority=8))
    check("write at priority 8", res.status_code == 200 and not res.get_json().get("error"),
          res.get_json())
    fresh = client.get(f"/api/device?address={DEMO}&instance=1001&refresh=1").get_json()
    row = next(o for o in fresh["objects"]
               if o["type"] == av["type"] and o["instance"] == av["instance"])
    check("a refresh straight after the write shows the written value",
          abs(float(row["present_value"]) - 55.5) < 0.01, row["present_value"])
    check("the point carries the Written badge", bool(row.get("written")), row.get("written"))

    ai = point(objects, "AI")
    res = client.post("/api/write", json={"address": DEMO, "object_type": ai["type"],
                                          "instance": ai["instance"], "value": 1,
                                          "priority": 8, "device_instance": 1001})
    body = res.get_json()
    check("an AI write is refused with the device's own error",
          res.status_code != 200 or body.get("error"), body)
    check("the refusal names the BACnet error",
          "write-access-denied" in str(body.get("error", "")).lower()
          or "denied" in str(body.get("error", "")).lower(), body)

    check("priority 17 is a 400",
          client.post("/api/write", json=dict(target, value=1, priority=17)).status_code == 400)
    check("a write without a value is a 400",
          client.post("/api/write", json=dict(target, priority=8)).status_code == 400)
    check("a write without an object type is a 400",
          client.post("/api/write", json={"address": DEMO, "instance": 1,
                                          "value": 1}).status_code == 400)

    audit = client.get("/api/audit").get_json()["entries"]
    writes = [e for e in audit if e.get("action") in ("write", "relinquish")]
    check("writes and relinquishes are in the command log", len(writes) >= 18, len(writes))
    newest = writes[0]
    check("the newest log entry is the refused AI write, marked failed",
          newest["object"].startswith("AI") and newest["outcome"] != "ok", newest)
    client.post("/api/write", json=dict(target, relinquish=True))


def test_settings_cache_diagnose(client):
    print("== settings, cache, diagnose, interfaces, ports ==")
    res = client.get("/api/settings")
    settings = res.get_json()
    check("settings read", res.status_code == 200 and "poll_ms" in settings, list(settings)[:5])
    res = client.post("/api/settings", json={"poll_ms": 1, "no_such_key": 5})
    after = res.get_json()
    check("out-of-range values are clamped", after["poll_ms"] > 1, after["poll_ms"])
    check("unknown keys are ignored", "no_such_key" not in after)

    client.get(f"/api/device?address={DEMO}&instance=2002")
    check("a loaded device is cached", bool(S.CACHE))
    types = list(settings["enabled_types"])
    res = client.post("/api/settings", json={"enabled_types": types[:3]})
    check("changing the object-type filter clears the cache", not S.CACHE, list(S.CACHE)[:3])
    res = client.post("/api/settings/reset", json={})
    check("reset restores defaults",
          res.status_code == 200 and res.get_json()["enabled_types"] == settings["enabled_types"]
          and res.get_json()["poll_ms"] == settings["poll_ms"], res.get_json().get("poll_ms"))

    client.get(f"/api/device?address={DEMO}&instance=2002")
    folder = os.path.join(testenv.DATA_DIR, "devices")
    check("the device cache is written to disk",
          os.path.isdir(folder) and any(n.endswith(".json") for n in os.listdir(folder)))
    res = client.post("/api/cache/clear", json={})
    check("cache clear answers", res.status_code == 200, res.get_json())
    check("cache clear empties memory", not S.CACHE)
    check("cache clear empties the disk cache",
          not [n for n in os.listdir(folder) if n.endswith(".json")], os.listdir(folder))

    res = client.get(f"/api/diagnose?address={DEMO}&instance=1001")
    report = res.get_json()
    check("diagnose a healthy controller", res.status_code == 200, report)
    check("diagnose reports what each route did",
          report.get("results") and all("outcome" in r for r in report["results"]), report)
    check("diagnose finds the route that answers",
          report.get("working") == "direct unicast"
          and any(r["outcome"] == "ok" for r in report["results"]), report)
    check("a healthy controller is not described as unreachable",
          report.get("detail") is None, report.get("detail"))
    res = client.get("/api/diagnose?address=127.0.0.1:47899&instance=4242")
    report = res.get_json()
    check("diagnose a silent address explains itself",
          res.status_code == 200 and report.get("detail") and not report.get("working")
          and not any(r["outcome"] == "ok" for r in report.get("results", [])), report)
    check("diagnose with a bad port is a 400",
          client.get("/api/diagnose?address=127.0.0.1:port").status_code == 400)
    check("diagnose with no address is a 400",
          client.get("/api/diagnose").status_code == 400)

    res = client.get("/api/interfaces")
    body = res.get_json()
    check("interfaces lists the adapters", res.status_code == 200 and isinstance(body, dict),
          body)
    res = client.get("/api/modbus/ports")
    check("Modbus serial port list answers", res.status_code == 200, res.status_code)
    res = client.get("/api/mstp/status")
    check("MS/TP status answers while disconnected",
          res.status_code == 200 and res.get_json().get("link") in (None, "down", "closed",
                                                                    "disconnected"),
          res.get_json())


def test_request_guard(client):
    print("== request guard (loopback host, cross-site refused) ==")
    scan = {"transport": "ip", "targets": DEMO, "timeout": 1}
    write = {"address": DEMO, "object_type": 2, "instance": 1, "value": 1, "priority": 16}
    for path, body in (("/api/scan/start", scan), ("/api/write", write)):
        res = client.post(path, json=body, headers={"Sec-Fetch-Site": "cross-site"})
        check(f"{path}: Sec-Fetch-Site cross-site is refused", res.status_code == 403,
              res.status_code)
        res = client.post(path, json=body, headers={"Origin": "http://evil.example"})
        check(f"{path}: a foreign Origin is refused", res.status_code == 403, res.status_code)
        res = client.post(path, json=body, headers={"Origin": "null"})
        check(f"{path}: Origin null (sandboxed frame) is refused", res.status_code == 403,
              res.status_code)
        res = client.post(path, json=body, base_url="http://bacpro.evil.example:5001")
        check(f"{path}: a non-loopback Host (DNS rebinding) is refused",
              res.status_code == 403, res.status_code)
    res = client.get("/", base_url="http://attacker.example:5001")
    check("the page itself is refused on a foreign Host", res.status_code == 403)
    for host in ("127.0.0.1:5001", "localhost:5001", "[::1]:5001"):
        res = client.get("/api/ping", base_url=f"http://{host}")
        check(f"loopback Host {host} is served", res.status_code == 200, res.status_code)
    res = client.get("/api/ping", headers={"Origin": "http://localhost:3000",
                                           "Sec-Fetch-Site": "same-site"})
    check("same-site from another localhost port is refused by Origin",
          res.status_code == 403, res.status_code)
    res = client.get("/api/ping", headers={"Origin": "http://localhost",
                                           "Sec-Fetch-Site": "same-origin"})
    check("the console's own origin is served", res.status_code == 200, res.status_code)
    res = client.post("/api/scan/start", json={"transport": "mstp", "targets": "10.0.0.5"})
    check("Device IP on MS/TP is a 400", res.status_code == 400, res.status_code)
    res = client.get("/api/discover?transport=mstp&targets=10.0.0.5")
    check("Device IP on MS/TP is a 400 on /api/discover too", res.status_code == 400,
          res.status_code)


def test_device_id_filter_is_validated(client):
    """A Device ID filter is refused with 400 when any part of it cannot be
    used.  "1001,abc" used to scan 1001 alone, "99999999" scanned device
    4194302 and "-5" scanned device 0, each without a word."""
    print("== Device ID filter validation ==")
    for raw in ("abc", "1001,abc", "99999999", "-5", "5-", "4194303"):
        res = client.post("/api/scan/start", json={"transport": "ip", "instances": raw})
        body = res.get_json() or {}
        check(f"scan/start refuses {raw!r} and names it",
              res.status_code == 400 and raw.split(",")[-1] in body.get("error", ""), body)
        res = client.get(f"/api/discover?transport=ip&instances={raw}")
        check(f"discover refuses {raw!r}", res.status_code == 400, res.get_json())
    for raw in ("1001", "1001-1050", "1001, 2000..2010", "0", "4194302",
                "1001-99999999"):
        res = client.post("/api/scan/start", json={"transport": "ip", "timeout": 1,
                                                   "instances": raw})
        ok = res.status_code == 200
        if ok:
            wait_scan(client, res.get_json()["id"])
        check(f"scan/start accepts {raw!r}", ok, res.get_json())


def test_auto_foreign_registration(client):
    """Settings, Routing & BBMD, "Register as a foreign device automatically"
    was stored but nothing read it.  A BACnet/IP scan now registers with the
    saved BBMD first (the demo network is also a BBMD, on UDP 47809)."""
    print("== automatic foreign-device registration ==")
    # main registers from the socket that reaches the BBMD (1b5b88c, vigilant
    # d702117 M1), not the shared receiver the branch registered from.
    own_port = S.ip_client._bbmd_sock(("127.0.0.1", 47809)).getsockname()[1]

    def listed():
        return any(e["port"] == own_port for e in S.simulator.fdt_entries())

    S.ip_client.stop_foreign_registration()
    client.post("/api/settings", json={"route_foreign": False,
                                       "route_bbmd": "127.0.0.1:47809"})
    body = client.get("/api/discover?transport=ip&timeout=1").get_json()
    check("toggle off: a scan does not register", S.ip_client.foreign_status() is None
          and not body.get("bbmd_note"), body.get("bbmd_note"))

    client.post("/api/settings", json={"route_foreign": True, "route_ttl": 120})
    body = client.get("/api/discover?transport=ip&timeout=1").get_json()
    status = S.ip_client.foreign_status() or {}
    check("toggle on: discover registers with the saved BBMD",
          status.get("bbmd") == "127.0.0.1:47809" and status.get("ttl") == 120, status)
    check("the BBMD lists this PC in its FDT", listed(), S.simulator.fdt_entries())
    check("discover says it registered", "Registered with BBMD" in (body.get("bbmd_note") or ""),
          body.get("bbmd_note"))
    entries = client.get("/api/audit").get_json()["entries"]
    check("the registration is in the audit log",
          any(e.get("action") == "bbmd-register" and e.get("automatic") for e in entries),
          entries[:3])
    body = client.get("/api/discover?transport=ip&timeout=1").get_json()
    check("already registered: no second registration", not body.get("bbmd_note"),
          body.get("bbmd_note"))
    job = client.post("/api/scan/start", json={"transport": "ip", "timeout": 2}).get_json()
    status = wait_scan(client, job["id"])
    check("a scan job while registered still finds the demo devices",
          status["phase"] == "done" and len(status["devices"]) >= 3,
          (status.get("phase"), len(status.get("devices", []))))

    # An unreachable BBMD: reported in the scan log, never fatal, and not
    # retried on every scan.
    S.ip_client.stop_foreign_registration()
    client.post("/api/settings", json={"route_bbmd": "127.0.0.1:47997"})
    job = client.post("/api/scan/start", json={"transport": "ip", "timeout": 2}).get_json()
    status = wait_scan(client, job["id"], limit=25)
    notes = [e["message"] for e in status.get("log", []) if "BBMD" in e["message"]]
    check("a BBMD that does not answer is reported in the scan log",
          any("failed" in n for n in notes), notes)
    check("and the scan still finishes with the demo devices",
          status["phase"] == "done" and len(status["devices"]) >= 3,
          (status.get("phase"), len(status.get("devices", []))))
    started = time.time()
    job = client.post("/api/scan/start", json={"transport": "ip", "timeout": 2}).get_json()
    status = wait_scan(client, job["id"], limit=25)
    notes = [e["message"] for e in status.get("log", []) if "BBMD" in e["message"]]
    check("the next scan within a minute does not wait for it again",
          not notes and status["phase"] == "done", notes)
    check("so it costs no registration timeout", time.time() - started < 5.0,
          round(time.time() - started, 2))
    client.post("/api/settings", json={"route_foreign": False, "route_bbmd": ""})
    S._AUTO_FOREIGN.update(target=None, failed_at=0.0, error=None)


def test_shutdown_lets_go(client):
    """Exiting bacpro leaves the BBMD's table (it would otherwise forward its
    broadcasts here for a whole TTL) and stops the renewal thread."""
    print("== clean shutdown ==")
    # main registers from the socket that reaches the BBMD (1b5b88c, vigilant
    # d702117 M1), not the shared receiver the branch registered from.
    own_port = S.ip_client._bbmd_sock(("127.0.0.1", 47809)).getsockname()[1]
    res = client.post("/api/bbmd/register", json={"bbmd": "127.0.0.1:47809", "ttl": 300})
    check("registered for the shutdown test", res.status_code == 200 and res.get_json()["ok"],
          res.get_json())
    thread = S.ip_client._foreign_thread
    S.shutdown()
    check("shutdown unregistered from the BBMD",
          not any(e["port"] == own_port for e in S.simulator.fdt_entries()),
          S.simulator.fdt_entries())
    check("the renewal thread stopped", thread is not None and not thread.is_alive())
    check("foreign status is clear", S.ip_client.foreign_status() is None)
    check("shutdown twice is harmless", S.shutdown() is None)


def test_simulator_stop(client):
    print("== demo network stop ==")
    res = client.post("/api/simulator/stop", json={})
    check("demo network stops", res.status_code == 200 and not res.get_json()["running"])
    check("a scan no longer targets the demo", S.ip_client.demo_target is False)


def test_nothing_left_loopback():
    print("== network guard ==")
    others = [b for b in testenv.BLOCKED
              if not (b[0] == "udp" and b[2] == 47808
                      and (b[1] == "255.255.255.255" or b[1].endswith(".255")))]
    check("nothing but Who-Is broadcasts tried to leave loopback", not others, others[:5])


def main():
    client = S.app.test_client()
    try:
        test_demo_scan_and_inventory(client)
        test_device_load_read_write(client)
        test_settings_cache_diagnose(client)
        test_request_guard(client)
        test_device_id_filter_is_validated(client)
        test_auto_foreign_registration(client)
        test_shutdown_lets_go(client)
    finally:
        test_simulator_stop(client)
    test_nothing_left_loopback()
    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
