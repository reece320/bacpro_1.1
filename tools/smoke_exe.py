"""Smoke-test a built bacpro: demo scan, load, write, read back, relinquish
(friendly-bohr 248c89b tools/smoke_exe.py, adapted).

    python tools/smoke_exe.py dist\\bacpro.exe
    python tools/smoke_exe.py python tests/guarded_run.py     (from source)

Everything after the script name is the command that starts bacpro; the
script adds ``--headless --port N``.  bacpro gets a data folder of its own.
It starts the demo network, scans it with a Device IP scan (unicast to
127.0.0.1:47809 only: nothing is broadcast, and with a Device IP scan no BBMD
registration is attempted), loads AHU-1, writes AV 101 at priority 8, reads
it back, relinquishes it and reads again.  Exits non-zero on any failure.

The CI exe step (build-windows.yml) only checked that the frozen build serves
/api/status and reports its version; a module left out of the bundle that
only a scan, a point load or a write imports passed it.
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

DEMO = "127.0.0.1:47809"
POINT = {"address": DEMO, "object_type": 2, "instance": 101, "device_instance": 1001}


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def main(command):
    port = int(os.environ.get("BACPRO_SMOKE_PORT") or _free_port())
    base = f"http://127.0.0.1:{port}"

    def call(path, body=None):
        req = urllib.request.Request(
            base + path, data=None if body is None else json.dumps(body).encode(),
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as reply:
                return json.loads(reply.read())
        except urllib.error.HTTPError as exc:
            return json.loads(exc.read() or b"{}") | {"http_status": exc.code}

    data = os.environ.get("BACPRO_DATA_DIR") or tempfile.mkdtemp(prefix="bacpro-smoke-")
    proc = subprocess.Popen(list(command) + ["--headless", "--port", str(port)],
                            env=dict(os.environ, BACPRO_DATA_DIR=data))
    failures = []

    def check(label, ok, detail=""):
        print(("  PASS  " if ok else "  FAIL  ") + label + ("" if ok else f"  {detail}"),
              flush=True)
        if not ok:
            failures.append(label)
        return ok

    try:
        ping = None
        for _ in range(300):
            if proc.poll() is not None:
                break
            try:
                ping = call("/api/ping")
                break
            except Exception:  # noqa: BLE001 - still starting
                time.sleep(0.2)
        if not check("bacpro serves the console", bool(ping) and ping.get("app") == "bacpro",
                     ping):
            return 1
        page = urllib.request.urlopen(base + "/", timeout=10).read().decode()
        check("the page and its script are bundled",
              "app.js" in page and "rail-foot" in page)
        script = urllib.request.urlopen(base + "/app.js", timeout=10).read()
        check("app.js is served", len(script) > 10_000, len(script))
        demo = call("/api/simulator/start", {})
        check("the demo network starts", demo.get("running"), demo)
        job = call("/api/scan/start", {"transport": "ip", "targets": DEMO, "timeout": 2})
        status = {}
        deadline = time.time() + 30
        while job.get("id") and time.time() < deadline:
            status = call(f"/api/scan/status?id={job['id']}")
            if status.get("phase") in ("done", "failed", "cancelled"):
                break
            time.sleep(0.2)
        found = sorted(d.get("instance") for d in status.get("devices", [])
                       if d.get("status") == "identified")
        check("a Device IP scan of the demo identifies AHU-1, VAV-2-14 and CH-1",
              found == [1001, 2002, 3003], (job, status.get("phase"), found))
        device = call(f"/api/device?address={DEMO}&instance=1001")
        objects = device.get("objects", [])
        check("AHU-1 loads its points", len(objects) > 20, len(objects))
        before = call("/api/read", POINT)
        value = 3.5 if before.get("value") == 2.5 else 2.5     # a visible change
        started = time.time()
        wrote = call("/api/write", dict(POINT, value=value, priority=8,
                                        point_name="smoke test", device_name="AHU-1"))
        took = time.time() - started
        check("a write at priority 8 is accepted", wrote.get("ok"), wrote)
        check("the write and its readback take under 1 s", took < 1.0, f"{took:.2f}s")
        read = call("/api/read", POINT)
        try:
            back = float(read.get("value"))
        except (TypeError, ValueError):
            back = None
        check("the value reads back", back is not None and abs(back - value) < 1e-6, read)
        freed = call("/api/write", dict(POINT, relinquish=True, priority=8,
                                        point_name="smoke test", device_name="AHU-1"))
        check("relinquish is accepted", freed.get("ok"), freed)
        after = call("/api/read", POINT)
        check("relinquish returns the point to its earlier value",
              after.get("value") == before.get("value"), (before, after))
        check("the log file is in the data folder",
              os.path.exists(os.path.join(data, "logs", "bacpro.log")))
    except Exception as exc:  # noqa: BLE001 - any error is a failed smoke test
        check("no request failed", False, repr(exc))
    finally:
        if os.name == "nt":
            # A one-file build runs bacpro in a child of the bootloader:
            # stop the whole tree, as closing the window does.
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           capture_output=True)
        else:
            proc.terminate()
        try:
            proc.wait(15)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(5)
        print("smoke test " + ("FAILED: " + ", ".join(failures) if failures else "passed"),
              flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    sys.exit(main(sys.argv[1:]))
