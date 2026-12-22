"""bacpro benchmark: the Phase 4 figures, on loopback, for any checkout.

    python tools/bench.py                      # this checkout, every scenario
    python tools/bench.py --repo /path/to/main --label base
    python tools/bench.py --compare docs/audit/bench_base.json
    python tools/bench.py --scenarios load_3000,write --conditions 0/0,200/2

Run it inside a network namespace with no route out (the scans broadcast a
Who-Is on every adapter): ``/home/user/bin/isolated python tools/bench.py``.

What is measured, each as the median of ``--repeat`` runs:

=============  =============================================================
scan_1/50/250  a scan with that many controllers as targets: time to the
               first row, to every controller found, and to the end of the
               scan.  Target: first row under 1.5 s.
load_N         opening a 200, 3,000 or 10,000-point controller through
               /api/device (object list, names, units, values: what the
               console asks for), then one poll.  Target: 3,000 points
               opened in under 2 s.
write          a write at priority 8 through /api/write, including the
               read-back the answer carries.  Target: under 1 s.
sweep_247      a Modbus TCP sweep of unit ids 1-247 through /api/modbus/scan
               (three units present).  Target: under 3 s.
start          launcher start (run.py --no-browser) to the first HTTP 200
               from the console.  Target: under 3 s.
scroll_10k     the real console in Chromium (tools/bench_scroll.js) opens a
               10,000-point controller and scrolls the table end to end, six
               rows a frame: the 95th-percentile frame interval.  Target:
               under 20 ms (smooth at 60 Hz allows 16.7 ms; headless frames
               carry a little jitter).
=============  =============================================================

Conditions are ``latency/loss``: the added round-trip time in milliseconds
for each request and its answer, and the percentage of datagrams lost in
each direction.  The kernel's netem is not available everywhere, so both
are added in user space by the test rig: the controllers answer after the
latency, and each datagram to or from a controller is dropped with the
given probability (seeded, so runs are repeatable).  Modbus TCP gets the
latency through a delaying TCP proxy; loss is not applied to TCP (the
kernel would retransmit; a user-space drop would only break the stream).

The controllers are bacpro's own simulators from *this* checkout, run in a
separate process, whichever checkout is being measured: the rig stays the
same when the subject changes.  The subject runs in its own process with a
private BACPRO_DATA_DIR, so every run starts cold.

The rig also reports the most requests a single controller had waiting for
an answer at once ("in flight"), for the in-flight limits.
"""
from __future__ import annotations

import argparse
import heapq
import json
import os
import random
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SCENARIOS = ["scan_1", "scan_50", "scan_250", "load_200", "load_3000", "load_10000",
             "write", "sweep_247", "start", "scroll_10k"]
CONDITIONS = ["0/0", "40/0", "200/0", "0/2", "40/2", "200/2"]
# (metric, limit in seconds): the figure each scenario is judged on.
TARGETS = {
    "scan_1": ("first_row_s", 1.5), "scan_50": ("first_row_s", 1.5),
    "scan_250": ("first_row_s", 1.5),
    "load_3000": ("open_s", 2.0),
    "write": ("write_s", 1.0),
    "sweep_247": ("sweep_s", 3.0),
    "start": ("start_s", 3.0),
    "scroll_10k": ("p95_frame_s", 0.020),
}
# The figure compared with the baseline for scenarios without a target.
HEADLINE = {"load_200": "open_s", "load_10000": "open_s"}
CAP_S = 180.0              # a run that takes longer is recorded as a timeout


# ---------------------------------------------------------------------------
# Rig: the controllers, in their own process, from this checkout
# ---------------------------------------------------------------------------
class LossySock:
    """A socket whose datagrams are dropped with probability ``loss`` each
    way, and which counts the requests waiting for an answer.

    The simulator answers each datagram exactly ``latency`` after it
    arrives, so the number waiting at any moment is the number that arrived
    in the last ``latency`` seconds.  With no latency nothing waits."""

    def __init__(self, sock, loss: float, seed: int, latency: float):
        self._sock = sock
        self._loss = loss
        self._rng = random.Random(seed)
        self._lock = threading.Lock()
        self._latency = latency
        self._arrivals: list = []
        self.received = 0
        self.sent = 0
        self.max_waiting = 0

    def recvfrom(self, size):
        data, addr = self._sock.recvfrom(size)
        if self._loss and self._rng.random() < self._loss:
            raise socket.timeout()
        now = time.monotonic()
        with self._lock:
            self.received += 1
            if self._latency:
                self._arrivals = [t for t in self._arrivals if t > now - self._latency]
                self._arrivals.append(now)
                self.max_waiting = max(self.max_waiting, len(self._arrivals))
        return data, addr

    def sendto(self, data, addr):
        with self._lock:
            self.sent += 1
        if self._loss and self._rng.random() < self._loss:
            return len(data)
        return self._sock.sendto(data, addr)

    def __getattr__(self, name):
        return getattr(self._sock, name)


class DelayProxy:
    """TCP proxy that holds every chunk for half the round-trip time in each
    direction, in order."""

    def __init__(self, upstream_port: int, rtt: float):
        self.upstream = ("127.0.0.1", upstream_port)
        self.half = rtt / 2.0
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(16)
        self.port = self.listener.getsockname()[1]
        self.running = True
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while self.running:
            try:
                client, _ = self.listener.accept()
            except OSError:
                return
            server = socket.create_connection(self.upstream)
            for src, dst in ((client, server), (server, client)):
                threading.Thread(target=self._pump, args=(src, dst), daemon=True).start()

    def _pump(self, src, dst):
        queue: list = []
        cond = threading.Condition()

        def sender():
            while True:
                with cond:
                    while not queue:
                        cond.wait()
                    due, seq, data = queue[0]
                    wait = due - time.monotonic()
                    if wait > 0:
                        cond.wait(wait)
                        continue
                    heapq.heappop(queue)
                if data is None:
                    try:
                        dst.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass
                    return
                try:
                    dst.sendall(data)
                except OSError:
                    return

        threading.Thread(target=sender, daemon=True).start()
        seq = 0
        while True:
            try:
                data = src.recv(65536)
            except OSError:
                data = b""
            seq += 1
            with cond:
                heapq.heappush(queue, (time.monotonic() + self.half, seq, data or None))
                cond.notify()
            if not data:
                return

    def stop(self):
        self.running = False
        self.listener.close()


def rig_main(spec: dict) -> None:
    sys.path.insert(0, HERE)
    from bacnet.simulator import BacnetSimulator

    class ImpairedSimulator(BacnetSimulator):
        """Puts the socket behind its LossySock inside the simulator's own
        thread, before the loop takes it.  Swapping ``sock`` after start()
        ends the loop: it keeps its own socket and stops when ``sock`` is
        replaced (7e5de89), so the rig measured a simulator that had stopped
        reading (tests/test_bench_rig.py)."""

        wrap = None

        def _loop(self):
            if self.wrap is not None:
                self.sock = self.wrap(self.sock)
            super()._loop()

    latency = spec.get("latency_ms", 0) / 1000.0
    loss = spec.get("loss_pct", 0) / 100.0
    kind = spec["kind"]
    sims, socks, extra = [], [], []
    out = {}
    if kind == "bacnet":
        count = spec.get("count", 1)
        large = spec.get("large_points", 0)
        for i in range(count):
            sim = ImpairedSimulator(port=0, large_points=large, latency=latency)

            def wrap(raw, i=i):
                lossy = LossySock(raw, loss, seed=1000 + i, latency=latency)
                socks.append(lossy)
                return lossy

            sim.wrap = wrap
            if spec.get("single"):
                # One controller per simulator, its own instance (scan runs).
                dev = dict(sim.devices[1001])
                dev["instance"] = 400000 + i
                dev["name"] = f"DEV-{400000 + i}"
                sim.devices = {dev["instance"]: dev}
            sim.start()
            sims.append(sim)
        time.sleep(0.3)
        out["ports"] = [sim.port for sim in sims]
    elif kind == "modbus":
        from modbus.slave import ModbusTcpSlave
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        slave = ModbusTcpSlave("127.0.0.1", port, units=spec.get("units", [1, 2, 3]))
        slave.start()
        extra.append(slave)
        if latency:
            proxy = DelayProxy(port, latency)
            extra.append(proxy)
            port = proxy.port
        out["ports"] = [port]
        time.sleep(0.2)
    print(json.dumps(out), flush=True)
    sys.stdin.read()                       # until the worker closes our stdin
    stats = {"max_in_flight": (max((s.max_waiting for s in socks), default=None)
                               if latency else None),
             "datagrams_in": sum(s.received for s in socks),
             "datagrams_out": sum(s.sent for s in socks)}
    for sim in sims:
        try:
            sim.stop()
        except Exception:  # noqa: BLE001
            pass
    for thing in extra:
        try:
            thing.stop()
        except Exception:  # noqa: BLE001
            pass
    print(json.dumps(stats), flush=True)


class Rig:
    def __init__(self, spec: dict):
        env = dict(os.environ, PYTHONPATH=HERE)
        self.proc = subprocess.Popen(
            [sys.executable, os.path.abspath(__file__), "--rig", json.dumps(spec)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, cwd=HERE, env=env)
        line = self.proc.stdout.readline()
        if not line:
            raise RuntimeError("the rig did not start")
        self.ports = json.loads(line)["ports"]

    def stop(self) -> dict:
        self.proc.stdin.close()
        line = self.proc.stdout.readline()
        self.proc.wait(timeout=30)
        return json.loads(line) if line else {}


# ---------------------------------------------------------------------------
# Worker: one scenario against one checkout, in its own process
# ---------------------------------------------------------------------------
def _scan(S, rig, count):
    targets = [f"127.0.0.1:{p}" for p in rig.ports]
    params = S._scan_params({"targets": ", ".join(targets), "timeout": 3})
    params["report_missing"] = False
    params["reverify"] = False
    started = time.perf_counter()
    job = S.start_scan(params)
    first = every = None
    while job.get("finished") is None and time.perf_counter() - started < CAP_S:
        rows = len(job["rows"])
        now = time.perf_counter() - started
        if rows and first is None:
            first = now
        if rows >= count and every is None:
            every = now
        time.sleep(0.005)
    took = time.perf_counter() - started
    rows = list(job["rows"].values())
    if first is None and rows:
        first = took
    if every is None and len(rows) >= count:
        every = took
    return {"first_row_s": first, "all_found_s": every, "finished_s": took,
            "found": len(rows),
            "identified": sum(1 for r in rows if r.get("status") == "identified"),
            "timeout": took >= CAP_S}


def _load(S, rig, points):
    client = S.app.test_client()
    url = f"/api/device?address=127.0.0.1:{rig.ports[0]}&instance=4004&refresh=1"
    # The operator opens a controller the scan found, so the scan runs first
    # (untimed).  Opening by bare address without a scan costs head one more
    # round trip: it confirms which controller answers there before reading.
    _scan(S, rig, 1)
    started = time.perf_counter()
    res = client.get(url)
    opened = time.perf_counter() - started
    body = res.get_json(silent=True) or {}
    started = time.perf_counter()
    res2 = client.get(url)
    polled = time.perf_counter() - started
    body2 = res2.get_json(silent=True) or {}
    objs = [o for o in body.get("objects", []) if o.get("type") != 8]
    with_value = sum(1 for o in objs if o.get("present_value") is not None)
    objs2 = [o for o in body2.get("objects", []) if o.get("type") != 8]
    return {"open_s": opened, "poll_s": polled, "status": res.status_code,
            "points": len(objs), "with_value": with_value,
            "poll_with_value": sum(1 for o in objs2 if o.get("present_value") is not None),
            "stale": bool((body2.get("stats") or {}).get("stale")),
            "expected": points}


def _write(S, rig):
    client = S.app.test_client()
    address = f"127.0.0.1:{rig.ports[0]}"
    opened = client.get(f"/api/device?address={address}&instance=1001&refresh=1")

    def write(value):
        started = time.perf_counter()
        res = client.post("/api/write", json={
            "address": address, "object_type": 2, "instance": 101, "value": value,
            "priority": 8, "device_instance": 1001, "point_name": "bench",
            "device_name": "bench"})
        return time.perf_counter() - started, res

    # Cold: straight to /api/write.  Head first reads Priority_Array (does
    # this value object take a priority?), one round trip more.
    cold, _ = write(round(random.uniform(18.0, 24.0), 1))
    # As the operator does it: the point's drawer is open, and it has read
    # the priority array (GET /api/priority), then Write is pressed.
    client.get(f"/api/priority?address={address}&object_type=2&instance=101&device=1001")
    value = round(random.uniform(18.0, 24.0), 1)
    took, res = write(value)
    body = res.get_json(silent=True) or {}
    return {"write_s": took, "write_cold_s": cold, "status": res.status_code,
            "open_status": opened.status_code,
            "read_back": body.get("present_value"), "value": value}


def _sweep(S, rig):
    client = S.app.test_client()
    res = client.post("/api/modbus/connect", json={"mode": "tcp", "host": "127.0.0.1",
                                                   "port": rig.ports[0], "unit": 1})
    if res.status_code != 200:
        return {"error": f"connect {res.status_code}: {res.get_data(as_text=True)[:200]}"}
    started = time.perf_counter()
    res = client.post("/api/modbus/scan", json={"start": 1, "end": 247})
    took = time.perf_counter() - started
    body = res.get_json(silent=True) or {}
    online = sorted(u.get("unit") for u in body.get("online", []))
    client.post("/api/modbus/disconnect", json={})
    return {"sweep_s": took, "status": res.status_code, "online": online,
            "scanned": body.get("scanned")}


def _free_tcp_port():
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


def _scroll(repo, rig):
    """The subject's console in its own process, Chromium driving it."""
    port = _free_tcp_port()
    data = tempfile.mkdtemp(prefix="bacpro-bench-scroll-")
    env = dict(os.environ, BACPRO_DATA_DIR=data)
    proc = subprocess.Popen([sys.executable, "run.py", "--no-browser", "--port", str(port)],
                            cwd=repo, env=env, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    try:
        for _ in range(300):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=1):
                    break
            except OSError:
                time.sleep(0.05)
        out = subprocess.run(["node", os.path.join(HERE, "tools", "bench_scroll.js"),
                              f"http://127.0.0.1:{port}", f"127.0.0.1:{rig.ports[0]}", "4004"],
                             capture_output=True, text=True, timeout=CAP_S, cwd=HERE)
        lines = [ln for ln in out.stdout.splitlines() if ln.startswith("{")]
        result = json.loads(lines[-1]) if lines else {"errors": [out.stderr[-600:]]}
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        shutil.rmtree(data, ignore_errors=True)
    if isinstance(result.get("p95_ms"), (int, float)):
        result["p95_frame_s"] = result["p95_ms"] / 1000.0
    return result


def _start(repo):
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    data = tempfile.mkdtemp(prefix="bacpro-bench-start-")
    env = dict(os.environ, BACPRO_DATA_DIR=data)
    started = time.perf_counter()
    proc = subprocess.Popen([sys.executable, "run.py", "--no-browser", "--port", str(port)],
                            cwd=repo, env=env, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    took = None
    try:
        while time.perf_counter() - started < 30:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=1) as res:
                    if res.status == 200:
                        took = time.perf_counter() - started
                        break
            except OSError:
                time.sleep(0.02)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        shutil.rmtree(data, ignore_errors=True)
    return {"start_s": took}


def worker_main(repo: str, scenario: str, latency_ms: int, loss_pct: float) -> None:
    repo = os.path.abspath(repo)
    if scenario == "start":
        print(json.dumps(_start(repo)), flush=True)
        return
    os.environ["BACPRO_DATA_DIR"] = tempfile.mkdtemp(prefix="bacpro-bench-")
    base = {"latency_ms": latency_ms, "loss_pct": loss_pct}
    if scenario.startswith("scan_"):
        count = int(scenario.split("_")[1])
        spec = dict(base, kind="bacnet", count=count, single=True)
    elif scenario.startswith("load_"):
        spec = dict(base, kind="bacnet", count=1, large_points=int(scenario.split("_")[1]))
    elif scenario == "write":
        spec = dict(base, kind="bacnet", count=1)
    elif scenario == "sweep_247":
        spec = dict(base, kind="modbus", units=[1, 2, 3])
    elif scenario == "scroll_10k":
        spec = dict(base, kind="bacnet", count=1, large_points=10000)
    else:
        raise SystemExit(f"unknown scenario {scenario}")
    rig = Rig(spec)
    if scenario == "scroll_10k":
        try:
            result = _scroll(repo, rig)
        finally:
            result_stats = rig.stop()
        result.update(result_stats)
        print(json.dumps(result), flush=True)
        return
    sys.path.insert(0, repo)
    os.chdir(repo)
    try:
        import server as S  # noqa: N812 - the subject checkout's server
        S.ip_client.demo_target = False
        if scenario.startswith("scan_"):
            result = _scan(S, rig, spec["count"])
        elif scenario.startswith("load_"):
            result = _load(S, rig, spec["large_points"])
        elif scenario == "write":
            result = _write(S, rig)
        else:
            result = _sweep(S, rig)
    finally:
        stats = rig.stop()
    result.update(stats)
    print(json.dumps(result), flush=True)
    os._exit(0)                            # leave the subject's threads behind


# ---------------------------------------------------------------------------
# Driver
# ---------------------------------------------------------------------------
def run_one(repo, scenario, condition):
    latency, loss = condition.split("/")
    try:
        out = subprocess.run(
            [sys.executable, os.path.abspath(__file__), "--worker", "--repo", repo,
             "--scenario", scenario, "--latency", latency, "--loss", loss],
            capture_output=True, text=True, timeout=CAP_S + 60, cwd=HERE)
    except subprocess.TimeoutExpired:
        return {"timeout": True}
    lines = [ln for ln in out.stdout.splitlines() if ln.startswith("{")]
    if not lines:
        return {"error": (out.stderr or out.stdout)[-600:]}
    return json.loads(lines[-1])


def headline(scenario):
    return TARGETS.get(scenario, (HEADLINE.get(scenario), None))


def summarise(scenario, runs):
    metric, _limit = headline(scenario)
    values = [r.get(metric) for r in runs if isinstance(r.get(metric), (int, float))]
    return statistics.median(values) if len(values) == len(runs) and values else None


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--repo", default=HERE)
    parser.add_argument("--commit", default=None,
                        help="label for a --repo that is not a git checkout")
    parser.add_argument("--label", default="head")
    parser.add_argument("--scenarios", default=",".join(SCENARIOS))
    parser.add_argument("--conditions", default=",".join(CONDITIONS))
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--out", default=None)
    parser.add_argument("--compare", default=None,
                        help="a results file to compare with (e.g. the baseline)")
    parser.add_argument("--rig", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--scenario", help=argparse.SUPPRESS)
    parser.add_argument("--latency", type=int, default=0, help=argparse.SUPPRESS)
    parser.add_argument("--loss", type=float, default=0.0, help=argparse.SUPPRESS)
    args = parser.parse_args()

    if args.rig:
        rig_main(json.loads(args.rig))
        return 0
    if args.worker:
        worker_main(args.repo, args.scenario, args.latency, args.loss)
        return 0

    repo = os.path.abspath(args.repo)
    commit = args.commit or subprocess.run(
        ["git", "-C", repo, "rev-parse", "--short", "HEAD"],
        capture_output=True, text=True).stdout.strip() or "unknown"
    results = {"label": args.label, "repo": repo, "commit": commit,
               "when": time.strftime("%Y-%m-%d %H:%M:%S"),
               "python": sys.version.split()[0], "runs": []}
    out_path = args.out or os.path.join(HERE, "docs", "audit", f"bench_{args.label}.json")
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    for scenario in [s for s in args.scenarios.split(",") if s]:
        conditions = (["0/0"] if scenario in ("start", "scroll_10k")
                      else args.conditions.split(","))
        for condition in conditions:
            runs = [run_one(repo, scenario, condition) for _ in range(args.repeat)]
            median = summarise(scenario, runs)
            results["runs"].append({"scenario": scenario, "condition": condition,
                                    "median": median, "runs": runs})
            metric, limit = headline(scenario)
            verdict = ("" if limit is None or median is None
                       else ("PASS" if median < limit else "FAIL"))
            shown = "n/a" if median is None else f"{median:.3f}"
            print(f"{args.label:5} {scenario:11} {condition:6} {metric or '-':12} "
                  f"{shown:>8} {verdict}", flush=True)
            with open(out_path, "w", encoding="utf-8") as fh:
                json.dump(results, fh, indent=1)
    if args.compare:
        print(compare(results, json.load(open(args.compare, encoding="utf-8"))))
    return 0


def compare(head, base) -> str:
    """A table of head against base; slower means more than 10 % and 50 ms."""
    index = {(r["scenario"], r["condition"]): r for r in base["runs"]}
    lines = [f"| Scenario | Condition | Metric | {base['label']} ({base['commit']}) | "
             f"{head['label']} ({head['commit']}) | Target | Verdict |",
             "|---|---|---|---|---|---|---|"]
    for run in head["runs"]:
        metric, limit = headline(run["scenario"])
        old = index.get((run["scenario"], run["condition"]), {}).get("median")
        new = run["median"]
        verdicts = []
        if limit is not None:
            verdicts.append("meets target" if new is not None and new < limit
                            else "misses target")
        if old is not None and new is not None:
            if new > old * 1.10 and new - old > 0.05:
                verdicts.append("SLOWER than base")
        elif new is None:
            verdicts.append("no result")
        fmt = lambda v: "n/a" if v is None else f"{v:.3f} s"  # noqa: E731
        lines.append(f"| {run['scenario']} | {run['condition']} | {metric} | {fmt(old)} | "
                     f"{fmt(new)} | {'' if limit is None else f'< {limit} s'} | "
                     f"{'; '.join(verdicts)} |")
    return "\n".join(lines)


if __name__ == "__main__":
    raise SystemExit(main())
