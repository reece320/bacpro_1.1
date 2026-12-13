"""MS/TP and Modbus RTU over real operating-system serial ports.

Every other MS/TP test runs on the in-memory SimBus.  This one puts each
station on a pseudo-terminal of its own, joined into one RS-485 trunk by
tools/rs485_hub.py, so bacpro opens its "converter" exactly as it opens a
USB-i485 or a USB Link: rs485.open_port, pyserial, termios baud settings, the
kernel's tty buffering and real thread scheduling.  The hub garbles octets
between stations set to different baud rates, as a real line does, so baud
auto-detection and wrong-baud behaviour are tested against real port settings.

POSIX only (Linux, macOS); skipped on Windows.

Run:  PYTHONPATH=. python3 test_rs485_pty.py
"""
import testenv  # noqa: F401  (first: a private data folder for this run)
import copy
import os
import sys
import time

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


def wait_until(predicate, timeout):
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


def _trunk(baud, macs, device_baud=None, latency=None):
    """Hub + simulated controllers on ptys; returns (hub, transports)."""
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools"))
    from rs485_hub import Rs485Hub

    from bacnet import rs485
    from bacnet.mstp import MstpTransport
    from bacnet.mstp_sim import MstpDeviceApp, sim_devices

    names = ["bacpro"] + [f"dev{m}" for m in macs]
    hub = Rs485Hub(names, baud=baud, latency=latency or {}).start()
    templates = sim_devices()
    devices = []
    for index, mac in enumerate(macs):
        device = copy.deepcopy(templates[index % len(templates)])
        ser, info = rs485.open_port(hub.path(f"dev{mac}"), device_baud or baud)
        transport = MstpTransport(ser, mac=mac, baud=device_baud or baud,
                                  application=MstpDeviceApp(device), listen_time=0.0,
                                  name=f"device {mac}", polite=False, latency=0.0)
        devices.append(transport.start() or transport)
    return hub, devices


def test_mstp_over_ptys():
    print("== MS/TP through real serial ports ==")
    import server

    from bacnet import rs485

    for baud in (38400, 76800, 115200):
        hub, devices = _trunk(baud, (3, 5, 9))
        client = server.app.test_client()
        try:
            wait_until(lambda: all(d.in_ring() for d in devices), 10)
            started = time.perf_counter()
            res = client.post("/api/mstp/connect", json={
                "port": hub.path("bacpro"), "baud": "auto", "mac": 1, "join_wait": 20})
            body = res.get_json() or {}
            check(f"{baud}: auto-detected through real port settings",
                  res.status_code == 200 and body.get("baud") == baud,
                  (body.get("baud"), body.get("error")))
            check(f"{baud}: joined the token ring", body.get("in_ring"),
                  (body.get("status") or {}).get("join_hint"))
            joined = time.perf_counter() - started
            check(f"{baud}: connected and joined in under 10 s", joined < 10, f"{joined:.1f}s")

            found = client.get("/api/discover?transport=mstp&timeout=2").get_json() or {}
            check(f"{baud}: all three controllers discovered",
                  sorted(d.get("mac") for d in found.get("devices") or []) == [3, 5, 9],
                  found.get("error"))
            instance = devices[1].application.device["instance"]
            started = time.perf_counter()
            res = client.get(f"/api/device?address=mstp:5&instance={instance}&refresh=1")
            objects = (res.get_json() or {}).get("objects") or []
            elapsed = time.perf_counter() - started
            check(f"{baud}: points load ({len(objects)} in {elapsed:.1f} s)",
                  res.status_code == 200 and len(objects) > 3 and elapsed < 15,
                  res.get_json().get("error") if res.status_code != 200 else elapsed)
            missing = [o for o in objects if o.get("present_value") is None
                       and o.get("type") in (0, 1, 2, 3, 4, 5)]
            check(f"{baud}: every point has a value", not missing, missing[:2])

            point = next((o for o in objects if o.get("type") == 2), None)
            if point:
                res = client.post("/api/write", json={
                    "address": "mstp:5", "object_type": 2, "instance": point["instance"],
                    "value": 23.25, "priority": 8, "device_instance": instance})
                value = client.post("/api/read", json={
                    "address": "mstp:5", "object_type": 2, "instance": point["instance"],
                    "device_instance": instance}).get_json().get("value")
                check(f"{baud}: write and read back", res.status_code == 200
                      and value is not None and abs(float(value) - 23.25) < 0.01, value)
            status = (client.get("/api/mstp/status").get_json() or {}).get("status") or {}
            stats = status.get("stats") or {}
            check(f"{baud}: no CRC errors, aborts or reply timeouts",
                  not (stats.get("crc_errors") or stats.get("frame_aborts")
                       or stats.get("reply_timeouts")), stats)
            check(f"{baud}: no bus collisions", hub.collisions == 0, hub.collision_log)
        finally:
            client.post("/api/mstp/disconnect")
            for device in devices:
                device.stop()
            hub.stop()
        check(f"{baud}: port released", rs485.holder(hub.path("bacpro")) is None)

    # A converter at the factory 16 ms FTDI latency timer still joins and reads.
    hub, devices = _trunk(38400, (3,), latency={"bacpro": 0.016})
    client = server.app.test_client()
    try:
        wait_until(lambda: devices[0].in_ring(), 10)
        res = client.post("/api/mstp/connect", json={
            "port": hub.path("bacpro"), "baud": 38400, "mac": 4, "join_wait": 20})
        check("16 ms converter latency: joins the ring",
              (res.get_json() or {}).get("in_ring"),
              ((res.get_json() or {}).get("status") or {}).get("join_hint"))
        value = client.post("/api/read", json={
            "address": "mstp:3", "object_type": 8,
            "instance": devices[0].application.device["instance"], "property": 77,
            "device_instance": devices[0].application.device["instance"]}).get_json()
        check("16 ms converter latency: reads", value.get("value") ==
              devices[0].application.device["name"], value)
        check("16 ms converter latency: no collisions", hub.collisions == 0, hub.collisions)
    finally:
        client.post("/api/mstp/disconnect")
        devices[0].stop()
        hub.stop()

    # Trunk at 76800, bacpro forced to 38400: it must hear garbage, stay
    # silent and say why -- never transmit into a trunk it cannot decode.
    hub, devices = _trunk(76800, (3, 5))
    client = server.app.test_client()
    try:
        wait_until(lambda: all(d.in_ring() for d in devices), 10)
        before = hub.stations["bacpro"].octets_sent
        res = client.post("/api/mstp/connect", json={
            "port": hub.path("bacpro"), "baud": 38400, "mac": 1, "join_wait": 4})
        body = res.get_json() or {}
        hint = (body.get("status") or {}).get("join_hint") or ""
        check("wrong baud: not joined, and the reason given",
              not body.get("in_ring") and "baud" in hint, hint)
        time.sleep(1.0)
        check("wrong baud: bacpro transmitted nothing",
              hub.stations["bacpro"].octets_sent == before,
              hub.stations["bacpro"].octets_sent - before)
        check("wrong baud: the controllers' ring undisturbed", hub.collisions == 0
              and all(d.in_ring() for d in devices), hub.collisions)
    finally:
        client.post("/api/mstp/disconnect")
        for device in devices:
            device.stop()
        hub.stop()


def test_modbus_over_ptys():
    print("== Modbus RTU through real serial ports ==")
    import threading

    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools"))
    from rs485_hub import Rs485Hub

    import server
    from bacnet import rs485
    from modbus.slave import ModbusRtuSlave

    hub = Rs485Hub(["bacpro", "slave"], baud=19200).start()
    ser, _info = rs485.open_port(hub.path("slave"), 19200, timeout=0.5)
    slave = ModbusRtuSlave(ser, units=[1, 9])
    slave.start()
    client = server.app.test_client()
    try:
        res = client.post("/api/modbus/connect", json={
            "mode": "rtu", "serial_port": hub.path("bacpro"), "baudrate": 19200,
            "unit": 1, "timeout": 1.0})
        check("RTU connect on a real port", res.status_code == 200, res.get_json())
        data = client.post("/api/modbus/read", json={"function": 3, "address": 0,
                                                     "count": 4, "unit": 9}).get_json()
        check("RTU read", data.get("values") == [100, 107, 114, 121], data)
        res = client.post("/api/modbus/write", json={"kind": "register", "unit": 9,
                                                     "address": 70, "value": 4321})
        data = client.post("/api/modbus/read", json={"function": 3, "address": 70,
                                                     "count": 1, "unit": 9}).get_json()
        check("RTU write and read back", data.get("values") == [4321], data)
        started = time.perf_counter()
        scan = client.post("/api/modbus/scan", json={"start": 1, "end": 12,
                                                     "timeout": 0.2}).get_json()
        elapsed = time.perf_counter() - started
        check("RTU sweep finds units 1 and 9",
              sorted(u["unit"] for u in scan.get("online") or []) == [1, 9], scan)
        check(f"RTU sweep of 12 units in {elapsed:.1f} s (absent units cost the sweep "
              "timeout only)", elapsed < 10 * 0.2 + 3.0, elapsed)
        check("no bus collisions", hub.collisions == 0, hub.collisions)
    finally:
        client.post("/api/modbus/disconnect")
        slave.stop()
        threading.Event().wait(0.6)
        hub.stop()


def main():
    if os.name == "nt":
        print("SKIP  pseudo-terminals need Linux or macOS")
        print("\n0 passed, 0 failed")
        return 0
    started = time.perf_counter()
    test_mstp_over_ptys()
    test_modbus_over_ptys()
    print(f"\n{PASS} passed, {FAIL} failed  ({time.perf_counter() - started:.1f}s)")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
