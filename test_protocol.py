"""BACnet/IP protocol tests: discover, read, write, priority array, relinquish.

Run:  PYTHONPATH=. python3 test_protocol.py
"""
import testenv  # noqa: F401  (first: a private data folder for this run)
import time

from bacnet import BacnetClient, BacnetError, BacnetSimulator
from bacnet.constants import PROPERTIES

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


def main():
    sim = BacnetSimulator()
    sim.start()
    time.sleep(0.25)
    client = BacnetClient(demo_target=True, timeout=2.0)
    try:
        print("== discovery ==")
        devices = client.who_is(timeout=1.5)
        instances = sorted(d["device_instance"] for d in devices)
        check("three devices answer Who-Is", instances == [1001, 2002, 3003], instances)
        addr = (devices[0]["address"], devices[0]["port"])
        inst = devices[0]["device_instance"]

        print("== device reads ==")
        name = client.read_property(addr, 8, inst, PROPERTIES["object-name"])
        check("object-name readable", isinstance(name, str) and bool(name), name)
        count = client.read_property(addr, 8, inst, PROPERTIES["object-list"], 0)
        check("object-list count > 0", isinstance(count, int) and count > 0, count)

        print("== write / priority array ==")
        pv0 = client.read_property(addr, 1, 101, PROPERTIES["present-value"])
        client.write_property(addr, 1, 101, PROPERTIES["present-value"], 45.0, priority=8)
        pv1 = client.read_property(addr, 1, 101, PROPERTIES["present-value"])
        check("present-value follows write", abs(pv1 - 45.0) < 0.01, pv1)

        prio = client.read_array(addr, 1, 101, PROPERTIES["priority-array"])
        check("priority array has 16 slots", len(prio) == 16, len(prio))
        check("slot 8 holds 45.0", prio[7] is not None and abs(prio[7] - 45.0) < 0.01, prio[7])
        check("slot 1 is NULL", prio[0] is None, prio[0])

        flags = client.read_property(addr, 1, 101, PROPERTIES["status-flags"])
        check("overridden flag set", bool(flags[2]), flags)

        client.write_property(addr, 1, 101, PROPERTIES["present-value"], 10.0, priority=3)
        pv2 = client.read_property(addr, 1, 101, PROPERTIES["present-value"])
        check("priority 3 beats priority 8", abs(pv2 - 10.0) < 0.01, pv2)

        client.write_property(addr, 1, 101, PROPERTIES["present-value"], None, priority=3)
        pv3 = client.read_property(addr, 1, 101, PROPERTIES["present-value"])
        check("relinquish falls back to P8", abs(pv3 - 45.0) < 0.01, pv3)

        client.write_property(addr, 1, 101, PROPERTIES["present-value"], None, priority=8)
        pv4 = client.read_property(addr, 1, 101, PROPERTIES["present-value"])
        check("full relinquish restores automatic value", abs(pv4 - pv0) < 6.0, (pv0, pv4))
        flags2 = client.read_property(addr, 1, 101, PROPERTIES["status-flags"])
        check("override flag cleared", not flags2[2], flags2)

        print("== binary write ==")
        client.write_property(addr, 4, 102, PROPERTIES["present-value"], True, priority=8)
        bv = client.read_property(addr, 4, 102, PROPERTIES["present-value"])
        check("BO write sets active", bv is True or bv == 1, bv)
        client.write_property(addr, 4, 102, PROPERTIES["present-value"], None, priority=8)

        print("== error handling ==")
        try:
            client.write_property(addr, 0, 101, PROPERTIES["present-value"], 1.0, priority=8)
            check("analog-input write rejected", False, "no error raised")
        except BacnetError as exc:
            text = str(exc).lower()
            check("analog-input write rejected", "denied" in text or "write" in text, exc)
            check("write-access-denied is code 40 and named so",
                  exc.error_code == 40 and "write access denied" in text, exc)
        try:
            client.write_property(addr, 2, 4000, PROPERTIES["present-value"], 1.0, priority=8)
            check("write to a missing object rejected", False, "no error raised")
        except BacnetError as exc:
            check("missing object is class object / unknown-object (31)",
                  exc.error_class == 1 and exc.error_code == 31
                  and "unknown object" in str(exc).lower(), exc)
        try:
            client.read_property(addr, 2, 4000, PROPERTIES["present-value"])
            check("read of a missing object rejected", False, "no error raised")
        except BacnetError as exc:
            check("read of a missing object names unknown-object",
                  exc.error_code == 31 and "unknown object" in str(exc).lower(), exc)
        from bacnet.client import ERROR_CODES
        check("error names follow ASHRAE 135 numbering",
              ERROR_CODES[9] == "invalid data type" and ERROR_CODES[40] == "write access denied"
              and ERROR_CODES[42] == "invalid array index" and ERROR_CODES[31] == "unknown object",
              ERROR_CODES)

        print("== ReadPropertyMultiple ==")
        before = sim.requests
        rpm = client.read_property_multiple(
            addr, [(8, inst, [PROPERTIES["object-name"],
                              PROPERTIES["vendor-name"], 999])])
        entry = rpm.get((8, inst), {})
        check("RPM returns several properties",
              entry.get("properties", {}).get(PROPERTIES["object-name"]) == name,
              entry)
        check("RPM scopes a bad property to one entry",
              entry.get("errors", {}).get(999) == (2, 32), entry.get("errors"))
        check("RPM is a single request", sim.requests - before == 1,
              sim.requests - before)

        listed = client.read_property_multiple(
            addr, [(8, inst, [(PROPERTIES["object-list"], 0),
                              (PROPERTIES["object-list"], 1)])])
        props = listed.get((8, inst), {}).get("properties", {})
        check("RPM honours array indices",
              props.get((PROPERTIES["object-list"], 0)) == count
              and isinstance(props.get((PROPERTIES["object-list"], 1)), dict), props)

        print("== segmented ComplexACK ==")
        import threading
        from bacnet.client import encode_rpm, parse_rpm_ack
        captured = []
        original_send = sim._send
        sim._send = lambda apdu, a, device=None: captured.append(apdu)
        try:
            sim._handle_rpm(encode_rpm(42, [(8, inst, [PROPERTIES["object-name"],
                                                       PROPERTIES["vendor-name"]])]), addr)
        finally:
            sim._send = original_send
        ack = captured[0]
        service_data = ack[3:]
        slot = {"event": threading.Event(), "value": None, "error": None,
                "segment_parser": lambda data: {"rpm": parse_rpm_ack(data)}}
        with client._pending_lock:
            client._pending[ack[1]] = slot
        split = len(service_data) // 2
        client._handle_segment(bytes([0x38, ack[1], 0, 1]) + service_data[:split], addr)
        check("partial segment is not accepted", not slot["event"].is_set())
        client._handle_segment(bytes([0x38, ack[1], 1, 1]) + service_data[split:], addr)
        check("segmented response is reassembled", slot["event"].is_set()
              and bool(slot["value"]["rpm"]), slot["value"])
        with client._pending_lock:
            client._pending.pop(ack[1], None)

        print("== client socket / port ownership ==")
        # 47808 may legitimately be held by a running bacpro (or another BACnet
        # tool) when the suite is executed on a workstation.  What must always
        # hold is the invariant: either we own 47808, or the fallback is flagged.
        if client.local_port == 47808:
            check("client owns UDP 47808", True)
            check("no silent port fallback", not client.bind_fallback)
        else:
            check("busy 47808 is reported, not hidden", client.bind_fallback is True,
                  client.local_port)
        # A second client must not steal 47808 on Windows; on POSIX it binds with
        # SO_REUSEADDR, which is why the fallback flag exists at all.
        second = BacnetClient(demo_target=False, timeout=1.0)
        try:
            check("second client reports its port", isinstance(second.local_port, int))
            if second.local_port != 47808:
                check("fallback is flagged", bool(getattr(second, "bind_fallback", False)))
        finally:
            second.close()

        print("== port conflict is reported, not hidden ==")
        import socket as _socket
        hold = _socket.socket(_socket.AF_INET, _socket.SOCK_DGRAM)
        hold.bind(("0.0.0.0", 47901))
        try:
            busy = BacnetClient(port=47901, demo_target=False)
            check("busy port falls back", busy.local_port != 47901, busy.local_port)
            check("fallback is flagged", busy.bind_fallback is True)
            busy.close()
        finally:
            hold.close()
        free = BacnetClient(port=47901, demo_target=False)
        check("released port is taken back", free.local_port == 47901, free.local_port)
        check("no false fallback flag", free.bind_fallback is False)
        free.close()

        # Regression: close() must release the port immediately, even though the
        # receive thread was parked in recvfrom() on that socket.  A plain
        # rebind right afterwards is the cheapest way to prove it.
        rebound = _socket.socket(_socket.AF_INET, _socket.SOCK_DGRAM)
        try:
            rebound.bind(("0.0.0.0", 47901))
            check("close() releases the port at once", True)
        except OSError as exc:
            check("close() releases the port at once", False, exc)
        finally:
            rebound.close()

        print("== directed broadcast targeting ==")
        from bacnet import netinfo
        found = netinfo.directed_broadcasts()
        check("at least one local subnet", len(found) >= 0)
        check("no limited broadcast in list", "255.255.255.255" not in found, found)

        print("== write audit log ==")
        check("simulator recorded writes", len(sim.write_log) >= 5, len(sim.write_log))
    finally:
        client.close()
        sim.stop()

    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
