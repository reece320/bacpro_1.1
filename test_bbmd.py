"""BBMD / foreign-device and large-device tests.

Exercises the real BVLC layer against the built-in simulator acting as a
BBMD: registration, TTL, BDT/FDT reads, forwarded NPDUs and distributed
broadcasts.  Also proves the object-list loader no longer stops at 250.

Run:  PYTHONPATH=. python3 test_bbmd.py
"""
import testenv  # noqa: F401  (first: a private data folder for this run)
import time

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


def test_bbmd():
    print("== BBMD / foreign device ==")
    sim = BacnetSimulator(port=47830)
    sim.start()
    client = BacnetClient(port=47820, demo_target=False)
    time.sleep(0.3)
    bbmd = ("127.0.0.1", 47830)
    try:
        result = client.register_foreign_device(bbmd, ttl=60)
        check("register-foreign-device accepted", result["ok"], result)
        check("result message is success", result["message"] == "successful completion",
              result["message"])

        bdt = client.read_bdt(bbmd)
        check("read-BDT returns the BBMD itself",
              any(e["address"] == "127.0.0.1" and e["port"] == 47830 for e in bdt), bdt)

        fdt = client.read_fdt(bbmd)
        check("read-FDT lists this client",
              any(e["port"] == 47820 for e in fdt), fdt)
        check("FDT entry carries the requested TTL",
              any(e["ttl"] == 60 for e in fdt), fdt)

        # A foreign device cannot broadcast locally, so it asks the BBMD to
        # distribute the Who-Is.  Replies must come back as Forwarded-NPDUs.
        with client._iam_lock:
            client._iams.clear()
        apdu = bytes([0x10, 0x08])
        client.distribute_broadcast(bbmd, client._npdu(apdu))
        time.sleep(0.8)
        iams = client.iams()
        check("distributed Who-Is produced I-Ams", len(iams) >= 3, len(iams))
        check("I-Am origin is the simulator address",
              all(r["address"] == "127.0.0.1" and r["port"] == 47830 for r in iams),
              iams[:1])
        check("all three virtual devices answered",
              {r["device_instance"] for r in iams} >= {1001, 2002, 3003},
              sorted({r["device_instance"] for r in iams}))

        deleted = client.delete_fdt_entry(bbmd, "127.0.0.1", 47820)
        check("delete-FDT-entry accepted", deleted["ok"], deleted)
        fdt_after = client.read_fdt(bbmd)
        check("FDT no longer lists the client",
              not any(e["port"] == 47820 for e in fdt_after), fdt_after)
    finally:
        client.close()
        sim.stop()


def test_large_device():
    print("== large device (no 250-object cap) ==")
    sim = BacnetSimulator(port=47831, large_points=300)
    sim.start()
    time.sleep(0.3)
    try:
        import server
        server.CACHE.clear()
        data = server.load_device("127.0.0.1:47831", 4004, refresh=True)
        count = data["stats"]["objects"]
        check("all 300 bulk objects loaded", count >= 300, count)
        check("reported count matches", data["stats"]["reported_count"] >= 300,
              data["stats"]["reported_count"])
        check("not flagged as truncated", data["stats"]["truncated"] is False,
              data["stats"]["truncated"])
    finally:
        sim.stop()


def test_load_pipeline():
    """The object load must be batched, and concurrent polls must share a walk."""
    print("== batched load / concurrent polls ==")
    import threading

    sim = BacnetSimulator(port=47832, large_points=300)
    sim.start()
    time.sleep(0.3)
    import server
    server.CACHE.clear()

    calls = {"rpm": 0}
    original = server.ip_client.read_property_multiple

    def counting(address, specs, timeout=4.0, device=None):
        calls["rpm"] += 1
        return original(address, specs, timeout=timeout, device=device)

    server.ip_client.read_property_multiple = counting
    try:
        data = server.load_device("127.0.0.1:47832", 4004, refresh=True)
        objects = data["stats"]["objects"]
        single_walk = calls["rpm"]
        check("300+ objects loaded", objects >= 300, objects)
        # Object list, metadata and live values are each batched 32 objects per
        # request, so ~30 requests for 301 objects.  One request per object
        # would be ~900, and that is what made a real controller crawl.
        check("load is batched (fewer than 60 RPM requests)", single_walk < 60, single_walk)
        check("far fewer requests than objects", single_walk < objects, single_walk)

        server.CACHE.clear()
        calls["rpm"] = 0
        results = []

        def worker():
            results.append(server.load_device("127.0.0.1:47832", 4004))

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        check("four concurrent polls all returned", len(results) == 4, len(results))
        # Each poll still reads its own live values (that is the point of a
        # poll), so four polls cost one walk plus four live passes.  A repeated
        # object walk would add another object-list and metadata pass and push
        # this past 2.5x the single-walk cost.
        check("concurrent polls do not repeat the object walk",
              calls["rpm"] < single_walk * 2.5, f"{calls['rpm']} vs walk {single_walk}")
        check("every concurrent poll saw the whole device",
              all(r["stats"]["objects"] >= 300 for r in results),
              [r["stats"]["objects"] for r in results])
    finally:
        server.ip_client.read_property_multiple = original
        sim.stop()


def test_directed_scan_via_bbmd():
    """A unicast-only Who-Is goes through the BBMD only when asked to.

    Behind NAT or a VPN the BBMD can be the only way to a subnet, so the server
    retries a directed scan that found nothing with distribute=True.
    """
    print("== Directed scan through a BBMD ==")
    from bacnet.client import BVLC_BROADCAST, BVLC_DISTRIBUTE_BROADCAST
    sim = BacnetSimulator(port=47833)
    sim.start()
    client = BacnetClient(port=47821, demo_target=False)
    time.sleep(0.3)
    bbmd = ("127.0.0.1", 47833)
    nowhere = [("127.0.0.1", 47998)]          # nothing listens here
    functions = []
    real_bvlc = client._bvlc
    client._bvlc = lambda function, payload: (functions.append(function),
                                              real_bvlc(function, payload))[1]
    try:
        result = client.start_foreign_registration(bbmd, ttl=60)
        check("registered as a foreign device", result["ok"], result)
        quiet = client.who_is(targets=nowhere, timeout=0.8, auto_broadcast=False,
                              unicast_only=True)
        check("unicast-only leaves the BBMD alone by default", quiet == [], quiet)
        functions.clear()
        found = client.who_is(targets=nowhere, timeout=1.5, auto_broadcast=False,
                              unicast_only=True, distribute=True)
        check("distribute=True reaches the devices behind the BBMD",
              {r["device_instance"] for r in found} >= {1001, 2002, 3003},
              sorted({r["device_instance"] for r in found}))
        check("it asked the BBMD and broadcast nothing locally",
              BVLC_DISTRIBUTE_BROADCAST in functions and BVLC_BROADCAST not in functions,
              sorted(set(functions)))
    finally:
        client.stop_foreign_registration()
        client.close()
        sim.stop()


def test_foreign_lifecycle():
    """Renewal, a failing renewal, unregister and close (clause J.5.2)."""
    print("== foreign-device renewal and unregister ==")
    import threading
    sim = BacnetSimulator(port=47833)
    sim.start()
    client = BacnetClient(port=47823, demo_target=False)
    time.sleep(0.3)
    bbmd = ("127.0.0.1", 47833)
    try:
        result = client.start_foreign_registration(bbmd, ttl=20)
        check("registered", result["ok"], result)
        status = client.foreign_status()
        check("status reports a healthy registration",
              status["ok"] and status["last_error"] is None and status["renewals"] == 0, status)
        check("expiry is TTL + 30 s after the last success",
              45 <= status["expires_in"] <= 50, status)
        # Renewed every half TTL (10 s for TTL 20): the BBMD's countdown restarts.
        time.sleep(11.0)
        status = client.foreign_status()
        entry = [e for e in sim.fdt_entries() if e["port"] == 47823]
        check("renewed after half the TTL", status["renewals"] >= 1, status)
        check("renewal restarted the BBMD's countdown",
              entry and entry[0]["remaining"] >= 18, entry)
        check("renewed_age restarts while age keeps counting",
              status["renewed_age"] < 2 and status["age"] >= 10, status)

        # The BBMD goes away: the next renewal fails, and the status says so
        # instead of reading "registered" until long after the BBMD forgot us.
        sim.stop()
        time.sleep(10.0 + 3.5)
        status = client.foreign_status()
        check("a failed renewal is reported", status["ok"] is False and status["last_error"],
              status)
        check("time left before the BBMD drops this PC is shown",
              0 < status["expires_in"] < 40, status)
        sim.start()
        time.sleep(0.3)
        client.register_foreign_device(bbmd, 20)   # back in the simulator's table

        # Unregister deletes our own FDT entry (BVLC 0x08), as the README says.
        check("FDT lists this client before unregister",
              any(e["port"] == 47823 for e in sim.fdt_entries()), sim.fdt_entries())
        client.start_foreign_registration(bbmd, ttl=60)
        renew_thread = client._foreign_thread
        deleted = client.stop_foreign_registration()
        check("unregister sent Delete-Foreign-Device-Table-Entry and it was accepted",
              deleted and deleted["ok"], deleted)
        check("the BBMD no longer lists this client",
              not any(e["port"] == 47823 for e in sim.fdt_entries()), sim.fdt_entries())
        check("the renewal thread stopped", not renew_thread.is_alive())
        check("status is clear after unregister", client.foreign_status() is None)
        check("unregister when not registered is a no-op",
              client.stop_foreign_registration() is None)

        # close() must stop the renewal thread too.
        client.start_foreign_registration(bbmd, ttl=60)
        renew_thread = client._foreign_thread
    finally:
        client.close()
        sim.stop()
    check("close() stops the renewal thread", not renew_thread.is_alive())
    check("no renewal thread left running",
          not [t for t in threading.enumerate() if t.name == "bacpro-fd-renew"],
          [t.name for t in threading.enumerate()])

    # The same through the console's API, with the server's own client.
    import server
    sim = BacnetSimulator(port=47834)
    sim.start()
    time.sleep(0.3)
    api = server.app.test_client()
    try:
        res = api.post("/api/bbmd/register", json={"bbmd": "127.0.0.1:47834", "ttl": 120})
        check("API register ok", res.status_code == 200 and res.get_json()["ok"],
              res.get_json())
        status = api.get("/api/bbmd/status").get_json()["foreign"]
        check("API status shows the registration",
              status and status["bbmd"] == "127.0.0.1:47834" and status["ok"], status)
        fdt = api.get("/api/bbmd/fdt?bbmd=127.0.0.1:47834").get_json()
        check("API read FDT lists the console with TTL 120",
              any(e["ttl"] == 120 for e in fdt.get("entries", [])), fdt)
        bdt = api.get("/api/bbmd/bdt?bbmd=127.0.0.1:47834").get_json()
        check("API read BDT", any(e["port"] == 47834 for e in bdt.get("entries", [])), bdt)
        res = api.post("/api/bbmd/unregister", json={}).get_json()
        check("API unregister removes the FDT entry",
              res["deleted"] and res["deleted"]["ok"] and not sim.fdt_entries(), res)
        check("API status cleared", api.get("/api/bbmd/status").get_json()["foreign"] is None)
        audit = [e.get("action") for e in server.AUDIT] if hasattr(server, "AUDIT") else None
        if audit is not None:
            check("register and unregister are in the command log",
                  "bbmd-register" in audit and "bbmd-unregister" in audit, audit[-5:])
        check("register without an address is a 400",
              api.post("/api/bbmd/register", json={}).status_code == 400)
        check("FDT read of a silent BBMD is a 502",
              api.get("/api/bbmd/fdt?bbmd=127.0.0.1:47899").status_code == 502)
        api.post("/api/bbmd/register", json={"bbmd": "127.0.0.1:47834", "ttl": 2})
        api.post("/api/bbmd/unregister", json={})
        server.ip_client.register_foreign_device(("127.0.0.1", 47834), 2)
        time.sleep(2.5)
        check("an entry that is not renewed expires from the BBMD", not sim.fdt_entries(),
              sim.fdt_entries())
    finally:
        server.ip_client.stop_foreign_registration(unregister=False)
        sim.stop()


if __name__ == "__main__":
    test_bbmd()
    test_foreign_lifecycle()
    test_large_device()
    test_load_pipeline()
    test_directed_scan_via_bbmd()
    print(f"\n{PASS} passed, {FAIL} failed")
    raise SystemExit(1 if FAIL else 0)
