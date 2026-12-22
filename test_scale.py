"""Site-scale checks: the README's figures are the pass marks.

* 250 controllers that answer 50 ms after the Who-Is: all 250 found, three
  scans out of three, through the server's scan job (phase 1 and phase 2).
* 50 back-to-back scans leave no threads or sockets behind.
* A Modbus TCP sweep of all 247 unit ids, three of them present, takes
  about 16 s on the default (Balanced) 4 connections with a 0.25 s timeout.

Everything runs on loopback (simulators on 127.0.0.1); testenv's network
guard drops anything else.

Ported from friendly-bohr 248c89b / 6741c55.  Change: the branch used
fixed port blocks (28400+, 28700+, TCP 5072).  Here each simulator binds
port 0 and the OS picks a unique port.  Probing for "free" ports first is
not enough: the simulator sets SO_REUSEADDR, so two simulators handed the
same probed port both bind it and only one hears.  Among 250 probes about
one repeat is expected, and a run found 249 of 250.

Run:  PYTHONPATH=. python3 test_scale.py
"""
import testenv  # noqa: F401  (first: a private data folder, loopback-only network)
import math
import os
import socket
import threading
import time

import server as S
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


class OneDevice(BacnetSimulator):
    """One controller with its own instance number and port."""

    def __init__(self, port, instance, latency=0.0):
        super().__init__(port=port, latency=latency)
        dev = dict(self.devices[1001])
        dev["instance"] = instance
        dev["name"] = f"DEV-{instance}"
        self.devices = {instance: dev}


def free_port(kind=socket.SOCK_DGRAM):
    with socket.socket(socket.AF_INET, kind) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def scan_job(targets, timeout=3, limit=60):
    params = S._scan_params({"targets": ", ".join(targets), "timeout": timeout})
    params["report_missing"] = False
    params["reverify"] = False
    started = time.time()
    job = S.start_scan(params)
    while job["finished"] is None and time.time() - started < limit:
        time.sleep(0.05)
    return job, time.time() - started


def open_fds():
    try:
        return len(os.listdir(f"/proc/{os.getpid()}/fd"))
    except OSError:
        return None


def test_250_controllers():
    print("== 250 controllers at 50 ms latency, three runs ==")
    old_demo = S.ip_client.demo_target
    S.ip_client.demo_target = False
    sims = [OneDevice(0, 400000 + i, latency=0.05) for i in range(250)]
    for sim in sims:
        sim.start()
    time.sleep(0.5)
    targets = [f"127.0.0.1:{s.port}" for s in sims]
    try:
        for run in range(1, 4):
            job, took = scan_job(targets)
            rows = job["rows"].values()
            found = {row["instance"] for row in rows}
            identified = sum(1 for row in rows if row["status"] == "identified")
            check(f"run {run}: all 250 found", len(found) == 250, len(found))
            check(f"run {run}: all 250 identified (Device object read)", identified == 250,
                  f"{identified} identified in {took:.1f} s")
            check(f"run {run}: finished in under 30 s", took < 30, round(took, 1))
            print(f"        run {run}: {len(found)} found, {identified} identified, "
                  f"{took:.1f} s")
    finally:
        for sim in sims:
            sim.stop()
        S.ip_client.demo_target = old_demo


def test_back_to_back_scans_leak_nothing():
    print("== 50 back-to-back scans: threads and sockets ==")
    old_demo = S.ip_client.demo_target
    S.ip_client.demo_target = False
    sims = [OneDevice(0, 470000 + i) for i in range(5)]
    for sim in sims:
        sim.start()
    time.sleep(0.4)
    targets = [f"127.0.0.1:{s.port}" for s in sims]
    try:
        scan_job(targets, timeout=1)            # warm the pools first
        time.sleep(0.5)
        threads_before = threading.active_count()
        fds_before = open_fds()
        worst = 0.0
        ok = 0
        for _ in range(50):
            job, took = scan_job(targets, timeout=1)
            worst = max(worst, took)
            ok += sum(1 for row in job["rows"].values() if row["status"] == "identified") == 5
        time.sleep(1.0)
        threads_after = threading.active_count()
        fds_after = open_fds()
        check("every one of the 50 scans identified all 5 controllers", ok == 50, ok)
        check("no scan hung", worst < 10, round(worst, 2))
        check("no threads left behind", threads_after <= threads_before + 2,
              (threads_before, threads_after))
        if fds_before is not None:
            check("no sockets or files left open", fds_after <= fds_before + 2,
                  (fds_before, fds_after))
        check("scan jobs are not kept forever", len(S.SCANS) <= 60, len(S.SCANS))
    finally:
        for sim in sims:
            sim.stop()
        S.ip_client.demo_target = old_demo


def test_modbus_full_sweep():
    print("== Modbus TCP: sweep of all 247 unit ids ==")
    from modbus.master import ModbusMaster, TcpTransport
    from modbus.slave import ModbusTcpSlave
    port = free_port(socket.SOCK_STREAM)
    slave = ModbusTcpSlave("127.0.0.1", port, units=[1, 2, 3])
    slave.start()
    time.sleep(0.2)
    master = ModbusMaster(TcpTransport("127.0.0.1", port, timeout=1.0))
    try:
        started = time.perf_counter()
        results = master.scan(units=range(1, 248), timeout=0.25)
        took = time.perf_counter() - started
        online = [r["unit"] for r in results if r["online"]]
        check("all 247 ids answered for", len(results) == 247, len(results))
        check("units 1-3 found, every other id silent", online == [1, 2, 3], online)
        check("units 1-3 identified by FC 43/14",
              all(r["identification"] for r in results if r["online"]),
              [r["identification"] for r in results if r["online"]])
        # The owner's decision B (PHASE5_PROPOSAL.md item B): the sweep holds
        # 4 connections at Balanced, the default, where v1.9 opened 32 at once.
        # An absent unit costs the probe's timeout, so 247 ids take about 62
        # rounds of 0.25 s.  The mark allows a quarter more, and a second.
        mark = math.ceil(247 / 4) * 0.25 * 1.25 + 1.0
        check(f"the sweep takes about 16 s on 4 connections (under {mark:.0f} s)",
              took < mark, round(took, 2))
        print(f"        247 ids in {took:.2f} s")
        traffic = master.recent_traffic(500)
        check("the traffic log keeps the newest 200 entries", len(traffic) <= 200, len(traffic))
        check("sweep frames are in the traffic log", len(traffic) >= 100, len(traffic))
    finally:
        master.close()
        slave.stop()


if __name__ == "__main__":
    test_250_controllers()
    test_back_to_back_scans_leak_nothing()
    test_modbus_full_sweep()
    print(f"\n{PASS} passed, {FAIL} failed")
    raise SystemExit(1 if FAIL else 0)
