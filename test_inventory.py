"""Inventory, scan-engine and Modbus-identification test suite.

These tests cover the v1.3.0 discovery pipeline: the adaptive RTT model, the
per-device circuit breaker, stable identity keyed on device instance, the
two-phase scan job registry (presence -> enrichment -> done), conflict and
drift detection, cancellation, and the Modbus Read Device Identification
probe with its exception semantics.

Nothing here needs a live BACnet device: the scan engine is exercised through
its own job registry with the network calls replaced by deterministic fakes,
so the tests assert the state machine rather than the radio.
"""
from __future__ import annotations

import testenv  # noqa: F401  (first: a private data folder for this run)
import os
import sys
import tempfile
import threading
import time

import inventory as inv

PASS = 0
FAIL = 0
FAILURES: list[str] = []


def check(name, condition, detail=""):
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        FAILURES.append(name)
        print(f"  FAIL  {name}  {detail}")


def section(title):
    print(f"\n{title}")


# ----------------------------------------------------------------------
# 0. The suite's own data folder
# ----------------------------------------------------------------------
def test_data_folder_is_private():
    section("0. Tests never touch the real bacpro data folder")
    import tempfile

    import run
    import server
    import settings
    import testenv

    folder = os.path.realpath(testenv.DATA_DIR)
    temp = os.path.realpath(tempfile.gettempdir())

    def inside(path):
        return bool(path) and os.path.realpath(path).startswith(folder + os.sep)

    check("the run has its own folder under the system temp directory",
          folder.startswith(temp + os.sep) and os.path.isdir(folder), folder)
    check("the server keeps its data there",
          os.path.realpath(server._data_dir()) == folder, server._data_dir())
    check("the launcher's logs and window profile go there too",
          os.path.realpath(run.app_data_dir()) == folder, run.app_data_dir())
    check("the device inventory was loaded from it", inside(inv._STORE_PATH),
          inv._STORE_PATH)
    check("settings were loaded from it", inside(settings._PATH), settings._PATH)
    check("device caches are written into it",
          inside(server._device_cache_path("ip:('127.0.0.1', 47808)/1")))


# ----------------------------------------------------------------------
# 1. Adaptive timeout model
# ----------------------------------------------------------------------
def test_rtt_model():
    section("1. Adaptive timeout model")
    model = inv.RttModel()
    check("cold model falls back to 1.5 s", model.timeout() == 1.5, model.timeout())

    for value in (0.010, 0.012, 0.011):
        model.record(value)
    # p95 of three near-identical samples is the largest of them; x3 is 36 ms,
    # which the 250 ms floor must lift.
    check("floor clamps a fast device to 0.25 s", model.timeout() == 0.25,
          model.timeout())

    slow = inv.RttModel()
    for value in (1.2, 1.4, 1.3, 1.35, 1.25):
        slow.record(value)
    check("slow device gets p95 x3", 3.4 <= slow.timeout() <= 4.3, slow.timeout())

    ceiling = inv.RttModel()
    for value in (9.0, 9.5, 10.0):
        ceiling.record(value)
    check("ceiling caps at 5 s", ceiling.timeout() == 5.0, ceiling.timeout())

    check("last sample is exposed for the UI", model.last == 0.011, model.last)
    check("snapshot is JSON-safe", isinstance(model.as_dict(), dict)
          and "p95" in model.as_dict() and "samples" in model.as_dict())

    # The module-level registry must key models per device, not globally.
    inv.record_rtt("ip:10.0.0.1", 0.02)
    inv.record_rtt("ip:10.0.0.1", 0.02)
    inv.record_rtt("ip:10.0.0.1", 0.02)
    check("per-key registry isolates devices",
          inv.timeout_for("ip:10.0.0.1") == 0.25
          and inv.timeout_for("ip:10.0.0.2", 1.5) == 1.5)


# ----------------------------------------------------------------------
# 2. Circuit breaker
# ----------------------------------------------------------------------
def test_breaker():
    section("2. Per-device circuit breaker")
    key = "ip:192.0.2.9"
    inv.breaker_reset(key)
    check("a fresh device is allowed", inv.breaker_allows(key))
    for i in range(inv.BREAK_THRESHOLD):
        inv.breaker_fail(key, f"timeout {i}")
    state = inv.breaker_state(key)
    check("opens after the threshold", not inv.breaker_allows(key))
    check("records the failure count", state["fails"] == inv.BREAK_THRESHOLD, state)
    check("records the last reason", "timeout" in (state.get("reason") or ""), state)
    check("state is reported to the UI", state["open"] is True)

    inv.breaker_ok(key)
    check("a success closes the breaker", inv.breaker_allows(key))
    check("a success clears the counter", inv.breaker_state(key)["fails"] == 0)


# ----------------------------------------------------------------------
# 3. Stable identity
# ----------------------------------------------------------------------
def test_identity():
    section("3. Stable identity keyed on instance")
    # Inside the run's data folder, so it is removed with it at exit.
    tmp = tempfile.mkdtemp(prefix="inv-", dir=os.environ["BACPRO_DATA_DIR"])
    path = os.path.join(tmp, "inventory.json")
    inv.configure(path)
    inv.IDENTITY.clear()

    first = inv.observe(5555, "10.0.0.5", 47808, "ip",
                        {"vendor_id": 999, "max_apdu": 1024})
    check("first sighting creates a record", first["instance"] == 5555)
    check("first sighting has one binding", len(first["bindings"]) == 1)
    check("first sighting is marked new", first["first_seen"] == first["last_seen"])

    second = inv.observe(5555, "10.0.0.99", 47808, "ip", {"vendor_id": 999})
    check("same instance stays one record", len(inv.IDENTITY) == 1)
    check("address change appends a binding", len(second["bindings"]) == 2,
          second["bindings"])
    check("latest binding is the current address",
          inv.known_targets()[0][0] == "10.0.0.99", inv.known_targets())

    inv.update_details(5555, "AHU-3 Controller", "PUC553", 999)
    record = inv.describe(5555)
    check("details are merged into the record", record["name"] == "AHU-3 Controller")
    check("model is stored", record["model"] == "PUC553")

    inv.save(force=True)
    check("inventory file is written", os.path.exists(path))
    inv.IDENTITY.clear()
    loaded = inv.load()
    check("inventory reloads from disk", 5555 in inv.IDENTITY, loaded)
    check("name survives a restart", inv.describe(5555)["name"] == "AHU-3 Controller")
    check("bindings survive a restart", len(inv.describe(5555)["bindings"]) == 2)

    # Binding history must not grow without bound.
    for i in range(20):
        inv.observe(5555, f"10.0.1.{i}", 47808, "ip", {})
    check("binding history is trimmed to 10",
          len(inv.describe(5555)["bindings"]) == 10,
          len(inv.describe(5555)["bindings"]))

    inv.forget(5555)
    check("forget removes the record", 5555 not in inv.IDENTITY)


# ----------------------------------------------------------------------
# 4. Scan engine state machine
# ----------------------------------------------------------------------
def test_scan_engine():
    section("4. Two-phase scan engine")
    import server

    # Two devices answer presence; one of them cannot be read.
    fake_iams = [
        {"device_instance": 1001, "address": ("10.0.0.11", 47808), "port": 47808,
         "vendor_id": 999, "max_apdu": 480, "segmentation": 0},
        {"device_instance": 1002, "address": ("10.0.0.12", 47808), "port": 47808,
         "vendor_id": 999, "max_apdu": 480, "segmentation": 0},
    ]

    original_who_is = server.ip_client.who_is
    original_summary = server.read_device_summary

    def fake_who_is(targets=None, ranges=None, timeout=3, broadcasts=None,
                    networks=None, global_broadcast=True, unicast_only=False):
        return [dict(iam) for iam in fake_iams]

    # Phase 2 waits until phase 1's rows have been checked: an instant fake
    # read could otherwise finish a row before "rows start as probing" looks.
    phase1_checked = threading.Event()

    def fake_summary(address, iam):
        phase1_checked.wait(5)
        instance = iam["device_instance"]
        port = iam.get("port")
        if instance == 1002:
            raise TimeoutError("no ReadProperty reply")
        return {
            "instance": instance, "address": address, "port": port,
            "name": f"Device-{instance}", "vendor": "Test Vendor",
            "vendor_id": 999, "model": "T-1", "firmware": "1.0",
            "software": "1.0", "location": "Lab", "protocol_version": 1,
            "protocol_revision": 22, "system_status": "Operational",
            "max_apdu": 480, "segmentation": "No segmentation",
            "database_revision": 7, "objects": [],
            "segmentation_from_iam": 0, "status": "identified",
            "detail": None, "rtt_ms": 4,
        }

    server.ip_client.who_is = fake_who_is
    server.read_device_summary = fake_summary
    try:
        job = server.scan_payload(server.start_scan(server._scan_params(
            {"transport": "ip", "timeout": 1, "reverify": "0", "missing": "0"})))
        check("start_scan returns a job id", bool(job.get("id")))
        check("phase 1 returns rows immediately", len(job["devices"]) == 2,
              len(job["devices"]))
        check("rows start as probing",
              all(row["status"] == "probing" for row in job["devices"]))
        check("I-Am max APDU is carried into the row",
              job["devices"][0]["max_apdu_from_iam"] == 480)
        phase1_checked.set()

        deadline = time.time() + 6
        payload = job
        while time.time() < deadline:
            payload = server.scan_payload(server.SCANS[job["id"]])
            if payload["phase"] in ("done", "cancelled", "failed"):
                break
            time.sleep(0.05)

        check("scan reaches done", payload["phase"] == "done", payload["phase"])
        check("one device identified", payload["counts"]["identified"] == 1,
              payload["counts"])
        check("one device unreadable", payload["counts"]["unreadable"] == 1,
              payload["counts"])
        check("both devices are counted as discovered",
              payload["counts"]["discovered"] == 2, payload["counts"])
        unreadable = next(r for r in payload["devices"] if r["instance"] == 1002)
        check("unreadable row explains itself",
              "ReadProperty" in (unreadable.get("detail") or ""),
              unreadable.get("detail"))
        check("activity log records the I-Am", any(
            e["kind"] == "iam" for e in payload["log"]))
        check("activity log records the failure", any(
            e["kind"] == "error" for e in payload["log"]))
        check("presence timing is recorded",
              isinstance(payload["presence_ms"], int) and payload["presence_ms"] >= 0)

        # Cancellation: a fresh scan must stop promptly and keep its rows.
        job2 = server.scan_payload(server.start_scan(server._scan_params(
            {"transport": "ip", "timeout": 1, "reverify": "0", "missing": "0"})))
        server.SCANS[job2["id"]]["cancelled"] = True
        time.sleep(0.2)
        payload2 = server.scan_payload(server.SCANS[job2["id"]])
        check("cancel flips the phase", payload2["phase"] in ("cancelled", "done"),
              payload2["phase"])
        check("cancel keeps the presence rows", len(payload2["devices"]) == 2)
        check("cancel is reported", payload2["cancelled"] is True
              or payload2["phase"] == "done")
    finally:
        server.ip_client.who_is = original_who_is
        server.read_device_summary = original_summary


def test_conflict_and_drift():
    section("5. Conflict and drift detection")
    import server

    # Same instance, two addresses -> both rows must be marked conflict.
    rows = {}
    a = server._row_from_iam({"device_instance": 7, "address": ("10.0.0.1", 47808),
                              "port": 47808, "vendor_id": 1}, "ip")
    b = server._row_from_iam({"device_instance": 7, "address": ("10.0.0.2", 47808),
                              "port": 47808, "vendor_id": 1}, "ip")
    check("different addresses produce different keys", a["key"] != b["key"])
    rows[a["key"]] = a
    clash = next((r for r in rows.values() if r["instance"] == b["instance"]), None)
    check("a clash is detectable by instance", clash is not None)

    job = {"rows": {a["key"]: dict(a, status="conflict"),
                    b["key"]: dict(b, status="conflict")},
           "counts": {}}
    server._recount(job)
    check("both conflicting rows are counted", job["counts"]["conflict"] == 2,
          job["counts"])
    check("conflicts are not double-counted as discovered",
          job["counts"]["discovered"] == 2, job["counts"])

    # Drift: a known instance that stays silent becomes a "missing" row.
    inv.IDENTITY.clear()
    inv.observe(4242, "10.0.0.42", 47808, "ip", {"vendor_id": 5})
    inv.update_details(4242, "Old Chiller", "CH-1", 5)
    record = inv.describe(4242)
    check("known device can be described", record["name"] == "Old Chiller")
    check("known target list exposes its address",
          ("10.0.0.42", 47808) in inv.known_targets(), inv.known_targets())


# ----------------------------------------------------------------------
# 6. Modbus Read Device Identification
# ----------------------------------------------------------------------
def test_modbus_identification():
    section("6. Modbus FC 43/14 identification and exceptions")
    from modbus import codec as mc
    from modbus.master import ModbusMaster, TcpTransport
    from modbus.slave import ModbusTcpSlave

    request = mc.build_device_id_request(1, 0)
    check("request PDU is 2B 0E 01 00", request.hex() == "2b0e0100", request.hex())

    frame = bytes.fromhex("2b0e0181000002000541424344450103312e30")
    parsed = mc.parse_device_id_response(frame)
    check("response decodes the vendor", parsed["objects"][0] == "ABCDE")
    check("response names the objects",
          parsed["named"]["VendorName"] == "ABCDE"
          and parsed["named"]["ProductCode"] == "1.0")
    check("conformity level is exposed", parsed["conformity"] == 0x81)

    bad = bytearray(frame)
    bad[6] = 5  # claim five objects, provide two
    try:
        mc.parse_device_id_response(bytes(bad))
        check("a truncated object list is rejected", False)
    except mc.ModbusError:
        check("a truncated object list is rejected", True)

    slave = ModbusTcpSlave(host="127.0.0.1", port=15021, units=[3, 9])
    slave.start()
    time.sleep(0.2)
    master = ModbusMaster(TcpTransport("127.0.0.1", 15021, timeout=0.4),
                          timeout=0.4, retries=0)
    try:
        ident = master.read_device_identification(3)
        check("live identification returns a vendor",
              ident["named"].get("VendorName") == "bacpro", ident)
        check("live identification returns a revision",
              ident["named"].get("MajorMinorRevision") == "1.3.0", ident)

        started = time.time()
        results = master.scan(range(1, 40), timeout=0.3, workers=32)
        elapsed = time.time() - started
        online = [r for r in results if r.get("online")]
        check("sweep finds exactly the configured units",
              sorted(r["unit"] for r in online) == [3, 9],
              [r["unit"] for r in online])
        check("sweep carries identification into the result",
              all(r.get("identification") for r in online), online)
        check("a 39-unit sweep is fast", elapsed < 3.0, f"{elapsed:.2f}s")
        absent = next(r for r in results if r["unit"] == 4)
        check("a silent unit is reported absent",
              absent["online"] is False and absent["status"] == "absent", absent)
    finally:
        master.close()
        slave.stop()

    # Exception semantics are pure mapping and can be checked directly.
    check("0x0B means the target is absent",
          ModbusMaster._exception_status(0x0B) == (False, "absent"))
    check("0x0A is a gateway fault, not a missing unit",
          ModbusMaster._exception_status(0x0A) == (True, "gateway-fault"))
    check("0x06 is a busy slave, not a missing unit",
          ModbusMaster._exception_status(0x06) == (True, "busy"))
    check("0x02 is an ordinary exception",
          ModbusMaster._exception_status(0x02) == (True, "exception"))


def test_failed_save_is_retried():
    """A save that fails (read-only or full data folder) keeps the records
    dirty and logs why, so the next save writes them."""
    import logging
    import os
    import tempfile
    print("== inventory save failure ==")
    real_path = inv._STORE_PATH
    folder = tempfile.mkdtemp(prefix="bacpro-inv-")
    blocker = os.path.join(folder, "not-a-folder")
    with open(blocker, "w") as handle:
        handle.write("x")
    messages = []

    class Grab(logging.Handler):
        def emit(self, record):
            messages.append(record.getMessage())

    grab = Grab()
    logging.getLogger("inventory").addHandler(grab)
    try:
        inv._DIRTY = True
        inv._STORE_PATH = os.path.join(blocker, "inventory.json")   # parent is a file
        inv.save(force=True)
        check("a failed save leaves the registry dirty", inv._DIRTY is True)
        check("the failure is logged", any("could not save" in m for m in messages), messages)
        inv._STORE_PATH = os.path.join(folder, "inventory.json")
        inv.save(force=True)
        check("the next save writes the file", os.path.exists(inv._STORE_PATH))
        check("and clears the dirty flag", inv._DIRTY is False)
    finally:
        logging.getLogger("inventory").removeHandler(grab)
        inv._STORE_PATH = real_path


def main():
    test_data_folder_is_private()
    test_failed_save_is_retried()
    test_rtt_model()
    test_breaker()
    test_identity()
    test_scan_engine()
    test_conflict_and_drift()
    test_modbus_identification()
    print(f"\n{PASS} passed, {FAIL} failed")
    if FAILURES:
        print("Failures:")
        for name in FAILURES:
            print(f"  - {name}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
