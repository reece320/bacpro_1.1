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
        # bacpro registers from its own adapter socket (so that replies and
        # forwarded broadcasts reach it even when a BMS server on the same PC
        # holds 47808), so that is the port the BBMD must list.
        own_port = client._bbmd_sock(bbmd).getsockname()[1]
        receiver = next(e["sock"] for e in client.socks if e["role"] == "recv")
        check("BBMD traffic leaves from bacpro's own socket, not the shared receiver",
              client._bbmd_sock(bbmd) is not receiver)
        check("read-FDT lists this client",
              any(e["port"] == own_port for e in fdt), (own_port, fdt))
        check("read-FDT does not list the shared receiver",
              not any(e["port"] == 47820 for e in fdt), fdt)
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

        deleted = client.delete_fdt_entry(bbmd, "127.0.0.1", own_port)
        check("delete-FDT-entry accepted", deleted["ok"], deleted)
        fdt_after = client.read_fdt(bbmd)
        check("FDT no longer lists the client",
              not any(e["port"] == own_port for e in fdt_after), fdt_after)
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


if __name__ == "__main__":
    test_bbmd()
    test_large_device()
    test_load_pipeline()
    test_directed_scan_via_bbmd()
    print(f"\n{PASS} passed, {FAIL} failed")
    raise SystemExit(1 if FAIL else 0)
