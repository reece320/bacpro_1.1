"""bacpro soak: hours of console traffic against loopback controllers.

    /home/user/bin/isolated python tools/soak.py --hours 4 --out docs/audit/soak_head.json

Run it in a network namespace with no route out (the scans broadcast).

The real app (run.py --no-browser) runs in its own process with a private
BACPRO_DATA_DIR.  The controllers come from tools/bench.py's rig, so they
answer after a round-trip latency and lose datagrams: by default 40 ms and
2 %, a busy site network.  The driver does what an operator's console does:

* opens the 3,000-point controller, then polls it every 3 s (the Live view);
* polls the small controller every 3 s;
* reads ten Modbus holding registers every 2 s;
* writes AV 101 at priority 8 every 5 minutes and relinquishes it 30 s later;
* runs a scan every 15 minutes.

Every minute it samples the app's resident memory, threads and open file
descriptors, and keeps every request's status and time.  The verdict at the
end compares the last hour with the first:

* no request answered 5xx, and no request failed to connect;
* every poll of the large controller returned every point;
* resident memory grew by less than 10 % (or 20 MB) from the end of the first
  hour to the end;
* threads and file descriptors stayed within a fixed band (+8);
* the 95th-percentile poll time in the last hour is within 50 % of the first.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(HERE, "tools"))

import bench  # noqa: E402  (the rig)

try:
    import psutil
except ImportError:                      # pragma: no cover - test-only tool
    psutil = None


def _free_port():
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


class App:
    def __init__(self, repo):
        self.port = _free_port()
        self.data = tempfile.mkdtemp(prefix="bacpro-soak-")
        env = dict(os.environ, BACPRO_DATA_DIR=self.data)
        self.proc = subprocess.Popen(
            [sys.executable, "run.py", "--no-browser", "--port", str(self.port)],
            cwd=repo, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.base = f"http://127.0.0.1:{self.port}"
        deadline = time.time() + 30
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(self.base + "/", timeout=1):
                    return
            except OSError:
                time.sleep(0.1)
        raise RuntimeError("the app did not start")

    def stop(self):
        self.proc.terminate()
        try:
            self.proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        shutil.rmtree(self.data, ignore_errors=True)


class Driver:
    def __init__(self, app):
        self.app = app
        self.lock = threading.Lock()
        self.requests = []          # (time, name, status, seconds, note)
        self.stop = threading.Event()

    def call(self, name, path, body=None, timeout=60):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.app.base + path, data=data,
                                     headers={"content-type": "application/json"},
                                     method="GET" if body is None else "POST")
        started = time.time()
        status, payload, note = None, None, ""
        try:
            with urllib.request.urlopen(req, timeout=timeout) as res:
                status = res.status
                payload = json.loads(res.read() or b"null")
        except urllib.error.HTTPError as exc:
            status = exc.code
            try:
                payload = json.loads(exc.read() or b"null")
            except ValueError:
                payload = None
        except OSError as exc:
            note = f"connect: {exc}"
        took = time.time() - started
        with self.lock:
            self.requests.append((started, name, status, took, note))
        return status, payload

    def every(self, seconds, fn):
        def loop():
            while not self.stop.is_set():
                started = time.time()
                try:
                    fn()
                except Exception as exc:  # noqa: BLE001 - record, keep going
                    with self.lock:
                        self.requests.append((started, fn.__name__, None, 0.0,
                                              f"driver: {exc}"))
                self.stop.wait(max(0.0, seconds - (time.time() - started)))
        thread = threading.Thread(target=loop, daemon=True)
        thread.start()
        return thread


def run(repo, hours, latency, loss, out):
    bac = bench.Rig({"latency_ms": latency, "loss_pct": loss, "kind": "bacnet",
                     "count": 1, "large_points": 3000})
    mb = bench.Rig({"latency_ms": latency, "loss_pct": 0, "kind": "modbus",
                    "units": [1, 2, 3]})
    app = App(repo)
    drv = Driver(app)
    proc = psutil.Process(app.proc.pid) if psutil else None
    address = f"127.0.0.1:{bac.ports[0]}"
    samples = []
    large_short = []

    def sample():
        if proc is None:
            return
        try:
            with proc.oneshot():
                samples.append({"t": time.time(), "rss": proc.memory_info().rss,
                                "threads": proc.num_threads(),
                                "fds": proc.num_fds() if hasattr(proc, "num_fds")
                                else len(proc.open_files())})
        except psutil.Error:
            pass

    try:
        drv.call("scan", "/api/scan/start", {"targets": address, "timeout": 3})
        time.sleep(5)
        status, body = drv.call("open_large", f"/api/device?address={address}&instance=4004",
                                timeout=120)
        drv.call("modbus_connect", "/api/modbus/connect",
                 {"mode": "tcp", "host": "127.0.0.1", "port": mb.ports[0], "unit": 1})
        sample()
        started = time.time()

        def poll_large():
            status, body = drv.call("poll_large",
                                    f"/api/device?address={address}&instance=4004")
            if status == 200:
                points = [o for o in (body or {}).get("objects", []) if o.get("type") != 8]
                if len(points) != 3000:
                    large_short.append((time.time(), len(points)))

        def poll_small():
            drv.call("poll_small", f"/api/device?address={address}&instance=1001")

        def modbus_read():
            drv.call("modbus_read", "/api/modbus/read",
                     {"function": 3, "address": 0, "count": 10, "format": "u16"})

        def write_cycle():
            value = round(18 + (time.time() % 600) / 100, 1)
            body = {"address": address, "object_type": 2, "instance": 101, "value": value,
                    "priority": 8, "device_instance": 1001, "point_name": "soak",
                    "device_name": "soak"}
            drv.call("write", "/api/write", body)
            if drv.stop.wait(30):
                return
            drv.call("relinquish", "/api/write", dict(body, value=None, relinquish=True, relinquish_all=False))

        def scan():
            drv.call("scan", "/api/scan/start", {"targets": address, "timeout": 3})

        threads = [drv.every(3, poll_large), drv.every(3, poll_small),
                   drv.every(2, modbus_read), drv.every(300, write_cycle),
                   drv.every(900, scan), drv.every(60, sample)]
        end = started + hours * 3600
        # A container restart kills the run without a word: keep an interim
        # result on disk (<out>.partial, marked partial) every 10 minutes so
        # a lost run still shows how far it got and what it saw.
        checkpoint = started + CHECKPOINT_S
        while time.time() < end:
            time.sleep(min(30, max(0.1, end - time.time())))
            if out and time.time() >= checkpoint and time.time() < end:
                checkpoint += CHECKPOINT_S
                verdict(list(drv.requests), list(samples), list(large_short), started,
                        (time.time() - started) / 3600, latency, loss, out + ".partial",
                        partial=True)
        drv.stop.set()
        for thread in threads:
            thread.join(timeout=90)
        sample()
    finally:
        app.stop()
        bac.stop()
        mb.stop()

    return verdict(drv.requests, samples, large_short, started, hours, latency, loss, out)


def _p95(values):
    values = sorted(values)
    if not values:
        return None
    return values[min(len(values) - 1, int(0.95 * len(values)))]


CHECKPOINT_S = 600


def verdict(requests, samples, large_short, started, hours, latency, loss, out,
            partial=False):
    hour = 3600.0
    first = [r for r in requests if r[1] == "poll_large" and r[0] < started + hour]
    last = [r for r in requests if r[1] == "poll_large" and r[0] >= started + (hours - 1) * hour]
    errors = [r for r in requests if (r[2] is not None and r[2] >= 500) or r[4]]
    by_name = {}
    for r in requests:
        entry = by_name.setdefault(r[1], {"count": 0, "status": {}, "times": []})
        entry["count"] += 1
        entry["status"][str(r[2])] = entry["status"].get(str(r[2]), 0) + 1
        entry["times"].append(r[3])
    summary = {name: {"count": e["count"], "status": e["status"],
                      "median_s": round(statistics.median(e["times"]), 3) if e["times"] else None,
                      "p95_s": round(_p95(e["times"]), 3) if e["times"] else None}
               for name, e in by_name.items()}
    checks = {}
    checks["no 5xx or failed request"] = (not errors, f"{len(errors)} errors" + (
        f"; first: {errors[0][1]} {errors[0][2]} {errors[0][4]}" if errors else ""))
    checks["every large poll returned 3000 points"] = (
        not large_short, f"{len(large_short)} short polls" + (
            f"; first {large_short[0][1]} points" if large_short else ""))
    if samples:
        hour_mark = [s for s in samples if s["t"] <= started + hour] or samples[:1]
        base_rss = hour_mark[-1]["rss"]
        end_rss = samples[-1]["rss"]
        growth = end_rss - base_rss
        checks["memory growth after the first hour < 10 % or 20 MB"] = (
            growth < max(0.10 * base_rss, 20 * 2**20),
            f"{base_rss / 2**20:.1f} MB at 1 h -> {end_rss / 2**20:.1f} MB at end "
            f"(peak {max(s['rss'] for s in samples) / 2**20:.1f} MB)")
        for key in ("threads", "fds"):
            after = [s[key] for s in samples if s["t"] >= started + 600] or [samples[-1][key]]
            checks[f"{key} stay within a band of 8"] = (
                max(after) - min(after) <= 8, f"{min(after)}..{max(after)}")
    p_first, p_last = _p95([r[3] for r in first]), _p95([r[3] for r in last])
    if p_first and p_last:
        checks["large-poll p95 in the last hour within 50 % of the first"] = (
            p_last <= 1.5 * p_first, f"{p_first:.3f} s -> {p_last:.3f} s")
    result = {"hours": round(hours, 3), "partial": partial,
              "latency_ms": latency, "loss_pct": loss,
              "started": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(started)),
              "checks": {k: {"ok": bool(v[0]), "detail": v[1]} for k, v in checks.items()},
              "requests": summary, "samples": samples,
              "ok": all(v[0] for v in checks.values())}
    if out:
        tmp = out + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(result, fh, indent=1)
        os.replace(tmp, out)
    if partial:
        return 0 if result["ok"] else 1
    for name, check in result["checks"].items():
        print(f"{'PASS' if check['ok'] else 'FAIL'}  {name}: {check['detail']}")
    for name, e in sorted(summary.items()):
        print(f"      {name:16} {e['count']:6} requests  median {e['median_s']} s  "
              f"p95 {e['p95_s']} s  {e['status']}")
    print("SOAK", "PASS" if result["ok"] else "FAIL")
    return 0 if result["ok"] else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", default=HERE)
    parser.add_argument("--hours", type=float, default=4.0)
    parser.add_argument("--latency", type=int, default=40)
    parser.add_argument("--loss", type=float, default=2.0)
    parser.add_argument("--out", default=None)
    args = parser.parse_args()
    return run(os.path.abspath(args.repo), args.hours, args.latency, args.loss, args.out)


if __name__ == "__main__":
    sys.exit(main())
