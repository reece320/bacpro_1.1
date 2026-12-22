"""bacpro against an independent BACnet MS/TP stack, over real serial ports.

Runs the open-source bacnet-stack server (``bacserv``, built with
``make BACDL=mstp server``) as several third-party controllers on a virtual
RS-485 trunk (tools/rs485_hub.py), then drives bacpro through exactly the
HTTP API the console uses:

    connect (baud auto-detect) -> join the token ring -> scan -> load every
    device's points -> write / read back / relinquish -> link statistics

at each MS/TP baud rate, and reports timings and any error.  Linux / macOS.

    python tools/interop_mstp.py --bacserv /path/to/bacnet-stack/bin/bacserv
    python tools/interop_mstp.py --bacserv ... --baud 38400 76800 --devices 4
    python tools/interop_mstp.py --bacserv ... --latency 0.016   # FTDI default
"""
from __future__ import annotations

import collections
import argparse
import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import testenv  # noqa: E402,F401  (private data folder for the run)
from rs485_hub import Rs485Hub  # noqa: E402
import uart_shim  # noqa: E402

DEVICE_MACS = (2, 3, 7, 12, 25, 40, 64, 99)


def run(bacserv: str, baud: int, count: int, latency: float, echo: bool,
        bacpro_mac, workdir: str) -> dict:
    import server

    macs = DEVICE_MACS[:count]
    names = ["bacpro"] + [f"mac{m}" for m in macs]
    hub = Rs485Hub(names, baud=baud, latency={"bacpro": latency},
                   echo={"bacpro": echo}).start()
    procs = []
    result = {"baud": baud, "devices": count, "errors": [], "notes": []}
    # Every write on the trunk, so a collision can be shown with its context.
    wire_log = collections.deque(maxlen=4000)
    hub.taps.append(lambda name, data, rate, when: wire_log.append((when, name, bytes(data[:8]))))
    client = server.app.test_client()
    # The stations' drain waits for the line as a UART's does, so their
    # silence timers start when a frame has left, not when it was written
    # (see tools/uart_drain_shim.c).
    shim = uart_shim.build()
    try:
        for mac in macs:
            env = dict(os.environ, BACNET_IFACE=hub.path(f"mac{mac}"),
                       BACNET_MSTP_MAC=str(mac), BACNET_MSTP_BAUD=str(baud),
                       BACNET_MAX_MASTER="127", BACNET_MAX_INFO_FRAMES="1",
                       LD_PRELOAD=shim)
            log = open(os.path.join(workdir, f"bacserv-{baud}-{mac}.log"), "w")
            procs.append(subprocess.Popen([bacserv, str(100000 + mac)], env=env,
                                          stdout=log, stderr=subprocess.STDOUT,
                                          cwd=workdir))
        time.sleep(2.0)                 # let the controllers form their ring

        started = time.perf_counter()
        res = client.post("/api/mstp/connect", json={
            "port": hub.path("bacpro"), "baud": "auto", "mac": bacpro_mac,
            "join_wait": 30})
        body = res.get_json() or {}
        result["connect_s"] = round(time.perf_counter() - started, 2)
        result["detected_baud"] = body.get("baud")
        result["in_ring"] = body.get("in_ring")
        if res.status_code != 200 or not body.get("in_ring"):
            result["errors"].append(f"connect: {res.status_code} {body.get('error') or body.get('status', {}).get('join_hint')}")
            return result
        status = body.get("status") or {}
        result["joined_after_s"] = status.get("joined_after_s")
        result["mac"] = body.get("mac")
        choice = body.get("mac_choice") or {}
        if choice:
            result["mac_reason"] = choice.get("reason")

        started = time.perf_counter()
        found = (client.get("/api/discover?transport=mstp&timeout=2").get_json() or {})
        devices = found.get("devices") or []
        result["discover_s"] = round(time.perf_counter() - started, 2)
        result["found"] = sorted(d.get("mac") for d in devices)
        if result["found"] != sorted(macs):
            result["errors"].append(f"discover found {result['found']}, expected {sorted(macs)}")
        result["names"] = sorted({d.get("name") for d in devices})

        loads = []
        points = 0
        first_objects = []
        for mac in macs:
            started = time.perf_counter()
            res = client.get(f"/api/device?address=mstp:{mac}&instance={100000 + mac}&refresh=1")
            data = res.get_json() or {}
            elapsed = time.perf_counter() - started
            objects = data.get("objects") or []
            if res.status_code != 200 or not objects:
                result["errors"].append(f"load mstp:{mac}: {res.status_code} {data.get('error')}")
                continue
            unread = [o for o in objects if o.get("present_value") is None
                      and o.get("type") in (0, 1, 2, 3, 4, 5)]
            if unread:
                result["errors"].append(f"mstp:{mac}: {len(unread)} points without a value")
            blank = [o for o in objects if not o.get("name")]
            if blank:
                result["errors"].append(f"mstp:{mac}: {len(blank)} points without a name")
            loads.append(elapsed)
            points += len(objects)
            if mac == macs[0]:
                first_objects = objects
        result["points"] = points
        result["load_s_each"] = [round(x, 2) for x in loads]

        # Write, read back, relinquish -- on a commandable point the first
        # controller actually reported.  Outputs come first: they always carry a
        # priority array, values only when the vendor made them commandable.
        mac = macs[0]
        dev = 100000 + mac
        target = None
        for wanted in (1, 4, 2, 5):
            target = next((o for o in first_objects if o.get("type") == wanted), None)
            if target is not None:
                break
        if target is None:
            result["errors"].append(f"mstp:{mac}: no commandable AV/AO/BV/BO to write")
        else:
            otype, inst = target["type"], target["instance"]
            analog = otype in (1, 2)
            wrote = 42.5 if analog else 1
            result["write_target"] = f"{target.get('type_name') or otype}:{inst}"
            point = {"address": f"mstp:{mac}", "object_type": otype, "instance": inst,
                     "device_instance": dev}

            def same(value):
                if value is None:
                    return False
                if analog:
                    return abs(float(value) - wrote) < 0.01
                return value in (1, True, "active")

            started = time.perf_counter()
            res = client.post("/api/write", json=dict(point, value=wrote, priority=8))
            result["write_ms"] = round((time.perf_counter() - started) * 1000)
            if res.status_code != 200 or not (res.get_json() or {}).get("ok"):
                result["errors"].append(f"write {result['write_target']}: "
                                        f"{res.status_code} {res.get_json()}")
            value = (client.post("/api/read", json=point).get_json() or {}).get("value")
            if not same(value):
                result["errors"].append(f"read back after write: {value}")
            got = client.get(f"/api/priority?address=mstp:{mac}&object_type={otype}"
                             f"&instance={inst}&device={dev}").get_json() or {}
            pa = got.get("priority_array") or []
            if got.get("error"):
                result["errors"].append(f"priority array: {got['error']}")
            elif len(pa) != 16 or not same(pa[7]):
                result["errors"].append(
                    f"priority array slot 8: {pa[7] if len(pa) == 16 else pa}")
            res = client.post("/api/write", json=dict(point, relinquish=True, priority=8))
            if res.status_code != 200 or not (res.get_json() or {}).get("ok"):
                result["errors"].append(f"relinquish: {res.status_code} {res.get_json()}")

            # Read speed: 20 back-to-back present-value reads.
            started = time.perf_counter()
            for _ in range(20):
                client.post("/api/read", json=point)
            result["read_ms_avg"] = round((time.perf_counter() - started) * 1000 / 20, 1)

        status = (client.get("/api/mstp/status").get_json() or {}).get("status") or {}
        stats = status.get("stats") or {}
        result["rotation_ms"] = status.get("token_rotation_ms")
        result["masters"] = status.get("masters")
        for key in ("crc_errors", "frame_aborts", "reply_timeouts", "timeouts",
                    "postponed", "unexpected_frames", "late_polls", "internal_errors"):
            if stats.get(key):
                result.setdefault("link", {})[key] = stats[key]
        if stats.get("internal_errors"):
            result["errors"].append(f"internal error: {status.get('stats')}")
        # A collision bacpro takes part in is bacpro's fault; one between two
        # of the other controllers (their own token-retry timing) is noted --
        # bacpro only has to ride it out, at the cost of one bad frame.
        result["collisions"] = hub.collisions
        ours = [c for c in hub.collision_log if "bacpro" in (c[1], c[2])]
        for when, station, over in hub.collision_log[:5]:
            near = [f"{t - when:+.4f}s {n} {d.hex()}" for t, n, d in wire_log
                    if abs(t - when) < 0.03]
            (result["errors"] if (when, station, over) in ours else result["notes"]).append(
                f"collision: {station} talked over {over}\n          "
                + "\n          ".join(near[-16:]))
        if ours:
            result["errors"].append(f"{len(ours)} bus collisions involving bacpro")
        crc = stats.get("crc_errors") or 0
        if crc > hub.collisions - len(ours):
            result["errors"].append(f"{crc} CRC errors")
        elif crc:
            result["notes"].append(f"{crc} CRC errors, all from the collisions above")
        return result
    finally:
        client.post("/api/mstp/disconnect")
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
    parser.add_argument("--bacserv", required=True)
    parser.add_argument("--baud", type=int, nargs="*",
                        default=[9600, 19200, 38400, 57600, 76800, 115200])
    parser.add_argument("--devices", type=int, default=4)
    parser.add_argument("--latency", type=float, default=0.0,
                        help="receive latency of bacpro's converter, seconds")
    parser.add_argument("--echo", action="store_true",
                        help="bacpro's converter echoes its own transmission")
    parser.add_argument("--mac", default="auto",
                        help="bacpro's MAC: auto (the default, as in the app) or 0-127")
    args = parser.parse_args(argv)
    workdir = tempfile.mkdtemp(prefix="bacpro-interop-")
    failures = 0
    for baud in args.baud:
        result = run(args.bacserv, baud, args.devices, args.latency, args.echo,
                     args.mac if args.mac == "auto" else int(args.mac), workdir)
        ok = not result["errors"]
        failures += 0 if ok else 1
        print(("PASS " if ok else "FAIL ") + " ".join(
            f"{k}={v}" for k, v in result.items() if k not in ("errors", "notes")))
        for error in result["errors"]:
            print(f"      ! {error}")
        for note in result["notes"]:
            print(f"      - {note}")
    print(f"logs: {workdir}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
