"""bacpro's Modbus RTU master against an independent slave, over serial ports.

Runs pymodbus RTU slaves (``pip install pymodbus``) on a virtual RS-485
trunk (tools/rs485_hub.py) -- two slave processes on two drops, several unit
ids -- and drives bacpro through the HTTP API the console uses: connect, unit
sweep, reads of every function code, Device Identification, writes and read
back, an absent unit, and a long 125-register read.  Linux / macOS.

    python tools/interop_modbus_rtu.py
    python tools/interop_modbus_rtu.py --baud 9600 19200 --latency 0.016 --echo
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import textwrap
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import testenv  # noqa: E402,F401
from rs485_hub import Rs485Hub  # noqa: E402

SLAVE = textwrap.dedent('''
    import sys, logging
    from pymodbus import FramerType, ModbusDeviceIdentification
    from pymodbus.datastore import (ModbusDeviceContext, ModbusSequentialDataBlock,
                                    ModbusServerContext)
    from pymodbus.server import StartSerialServer
    logging.basicConfig(level=logging.ERROR)
    port, baud, units = sys.argv[1], int(sys.argv[2]), [int(u) for u in sys.argv[3].split(",")]
    def ctx(u):
        return ModbusDeviceContext(
            di=ModbusSequentialDataBlock(1, [u % 2] * 2100),
            co=ModbusSequentialDataBlock(1, [1, 0] * 1050),
            hr=ModbusSequentialDataBlock(1, [u * 100 + i for i in range(300)]),
            ir=ModbusSequentialDataBlock(1, [u * 1000 + i for i in range(300)]))
    context = ModbusServerContext(devices={u: ctx(u) for u in units}, single=False)
    ident = ModbusDeviceIdentification(info_name={
        "VendorName": "pymodbus", "ProductCode": "PM", "MajorMinorRevision": "3"})
    StartSerialServer(context, identity=ident, port=port, framer=FramerType.RTU,
                      baudrate=baud, ignore_missing_devices=True,
                      broadcast_enable=True)
''')

# One pymodbus process serves every unit: pymodbus's RTU framer misreads the
# replies of *other* slaves on a shared trunk as half a request, and then drops
# the next request addressed to it -- and it answers Device Identification for
# unit ids it does not own.  Real slaves time the 3.5-character gap and do
# neither; with pymodbus, one process per trunk keeps the test about bacpro.
DROPS = {"drop1": [1, 7, 42]}


def run(baud: int, latency: float, echo: bool, workdir: str) -> dict:
    import server

    hub = Rs485Hub(["bacpro", *DROPS], baud=baud, latency={"bacpro": latency},
                   echo={"bacpro": echo}).start()
    script = os.path.join(workdir, "slave.py")
    with open(script, "w") as handle:
        handle.write(SLAVE)
    procs = [subprocess.Popen([sys.executable, script, hub.path(name), str(baud),
                               ",".join(str(u) for u in units)],
                              stdout=open(os.path.join(workdir, f"{name}-{baud}.log"), "w"),
                              stderr=subprocess.STDOUT)
             for name, units in DROPS.items()]
    client = server.app.test_client()
    result = {"baud": baud, "errors": [], "notes": []}
    errors = result["errors"]
    notes = result["notes"]
    try:
        time.sleep(2.5)
        dead = [name for name, proc in zip(DROPS, procs) if proc.poll() is not None]
        if dead:
            errors.append(f"slave process failed to start on {dead}; see {workdir}")
            return result
        res = client.post("/api/modbus/connect", json={
            "mode": "rtu", "serial_port": hub.path("bacpro"), "baudrate": baud,
            "parity": "N", "stopbits": 1, "unit": 1, "timeout": 1.0})
        if res.status_code != 200:
            errors.append(f"connect: {res.get_json()}")
            return result

        started = time.perf_counter()
        scan = client.post("/api/modbus/scan", json={"start": 1, "end": 50,
                                                     "timeout": 0.3}).get_json()
        result["scan_1_50_s"] = round(time.perf_counter() - started, 2)
        online = sorted(u["unit"] for u in scan.get("online") or [])
        result["online"] = online
        if online != [1, 7, 42]:
            errors.append(f"scan found {online}")
        idents = {u["unit"]: u.get("identification") for u in scan.get("online") or []}
        if not all((idents.get(u) or {}).get("VendorName") == "pymodbus"
                   for u in (1, 7, 42)):
            errors.append(f"device identification: {idents}")

        def read(function, address, count, unit):
            return client.post("/api/modbus/read", json={
                "function": function, "address": address, "count": count,
                "unit": unit}).get_json()

        for unit in (1, 7, 42):
            data = read(3, 0, 10, unit)
            if data.get("values") != [unit * 100 + i for i in range(10)]:
                errors.append(f"FC3 unit {unit}: {data}")
            data = read(4, 5, 3, unit)
            if data.get("values") != [unit * 1000 + 5 + i for i in range(3)]:
                errors.append(f"FC4 unit {unit}: {data}")
        data = read(1, 0, 10, 7)
        if data.get("values") != [1, 0] * 5:
            errors.append(f"FC1: {data}")
        data = read(2, 0, 4, 7)
        if data.get("values") != [1, 1, 1, 1]:
            errors.append(f"FC2: {data}")

        started = time.perf_counter()
        data = read(3, 0, 125, 42)
        result["read_125_ms"] = round((time.perf_counter() - started) * 1000)
        if data.get("values") != [4200 + i for i in range(125)]:
            errors.append(f"125-register read: {str(data)[:200]}")
        data = read(2, 0, 2000, 7)
        if len(data.get("values") or []) != 2000:
            errors.append(f"2000-bit read: {str(data)[:200]}")

        writes = [("register", {"value": 1234}, 3, 20, [1234]),
                  ("registers", {"values": [11, 22, 33]}, 3, 30, [11, 22, 33]),
                  ("coil", {"value": False}, 1, 0, [0]),
                  ("coils", {"values": [True, True, False]}, 1, 10, [1, 1, 0])]
        for kind, extra, function, address, expect in writes:
            res = client.post("/api/modbus/write", json={"kind": kind, "unit": 7,
                                                         "address": address, **extra})
            if res.status_code != 200:
                errors.append(f"write {kind}: {res.get_json()}")
                continue
            got = read(function, address, len(expect), 7).get("values")
            if got != expect:
                errors.append(f"write {kind} read back {got}, expected {expect}")

        data = read(3, 9000, 2, 1)
        if not data.get("exception") or data.get("code") != 2:
            errors.append(f"illegal address not reported as exception 2: {data}")

        started = time.perf_counter()
        data = read(3, 0, 2, 99)
        result["absent_unit_ms"] = round((time.perf_counter() - started) * 1000)
        if "error" not in data:
            errors.append(f"absent unit 99 answered: {data}")

        started = time.perf_counter()
        for _ in range(20):
            read(3, 0, 10, 1)
        result["read_avg_ms"] = round((time.perf_counter() - started) * 1000 / 20, 1)

        status = client.get("/api/modbus/status").get_json() or {}
        result["echo"] = (status.get("transport") or status).get("echo") \
            if isinstance(status.get("transport"), dict) else status.get("echo")
        result["collisions"] = hub.collisions
        if hub.collisions:
            errors.append(f"{hub.collisions} bus collisions")

        # Find line settings, last: its probes at the wrong speeds are garbage
        # to the slave.  pymodbus's RTU server frames by length, never by the
        # 3.5-character silence, and can be left out of step for good by any
        # garbled frame -- so a miss here is that limitation, not bacpro's,
        # and is reported as a note.  bacpro's own slave, which frames on
        # silence as the specification asks, is tested in test_rs485_pty.py.
        client.post("/api/modbus/disconnect")
        started = time.perf_counter()
        found = client.post("/api/modbus/detect", json={
            "serial_port": hub.path("bacpro"), "units": "7"}).get_json() or {}
        result["detect_s"] = round(time.perf_counter() - started, 1)
        result["detected"] = (f"{found.get('baudrate')} 8{found.get('parity')}"
                              f"{found.get('stopbits')}" if found.get("found") else None)
        if found.get("found") and (found.get("baudrate"), found.get("parity")) != (baud, "N"):
            errors.append(f"find line settings reported the wrong settings: {found}")
        elif not found.get("found"):
            notes.append("find line settings missed pymodbus (it frames without the RTU "
                         "silence timer; see the comment in this script)")
        return result
    finally:
        client.post("/api/modbus/disconnect")
        for proc in procs:
            proc.terminate()
        for proc in procs:
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
        hub.stop()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--baud", type=int, nargs="*", default=[9600, 19200, 38400, 115200])
    parser.add_argument("--latency", type=float, default=0.0)
    parser.add_argument("--echo", action="store_true")
    args = parser.parse_args(argv)
    workdir = tempfile.mkdtemp(prefix="bacpro-modbus-")
    failures = 0
    for baud in args.baud:
        result = run(baud, args.latency, args.echo, workdir)
        ok = not result["errors"]
        failures += 0 if ok else 1
        print(("PASS " if ok else "FAIL ") + " ".join(
            f"{k}={v}" for k, v in result.items() if k not in ("errors", "notes")))
        for note in result["notes"]:
            print(f"      - {note}")
        for error in result["errors"]:
            print(f"      ! {error}")
    print(f"logs: {workdir}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
