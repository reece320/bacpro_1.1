"""Smoke-test a built bacpro executable: demo scan, load, read, write.

    python tools/smoke_exe.py dist/bacpro.exe        (or dist/bacpro)

Starts the executable headless with its own data folder, starts the demo
network, scans it with a Device IP scan (unicast to 127.0.0.1:47809 only,
nothing is broadcast), loads AHU-1, writes AV 101 at priority 8, reads it
back and relinquishes it.  Exits non-zero on any failure.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

PORT = 5098
BASE = f"http://127.0.0.1:{PORT}"
DEMO = "127.0.0.1:47809"


def call(path, body=None):
    req = urllib.request.Request(BASE + path,
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as reply:
        return json.loads(reply.read())


def main(exe):
    data = tempfile.mkdtemp(prefix="bacpro-smoke-")
    proc = subprocess.Popen([exe, "--headless", "--port", str(PORT)],
                            env=dict(os.environ, BACPRO_DATA_DIR=data))
    failures = []

    def check(label, ok, detail=""):
        print(("  PASS  " if ok else "  FAIL  ") + label + ("" if ok else f"  {detail}"))
        if not ok:
            failures.append(label)

    try:
        ping = None
        for _ in range(150):
            try:
                ping = call("/api/ping")
                break
            except Exception:  # noqa: BLE001 - still starting
                time.sleep(0.2)
        check("the executable serves the console", ping and ping.get("app") == "bacpro", ping)
        page = urllib.request.urlopen(BASE + "/", timeout=10).read().decode()
        check("the page and its script are bundled", "app.js" in page and "rail-foot" in page)
        demo = call("/api/simulator/start", {})
        check("the demo network starts", demo.get("running"), demo)
        job = call("/api/scan/start", {"transport": "ip", "targets": DEMO, "timeout": 2})
        deadline = time.time() + 30
        status = {}
        while time.time() < deadline:
            status = call(f"/api/scan/status?id={job['id']}")
            if status["phase"] in ("done", "failed", "cancelled"):
                break
            time.sleep(0.2)
        found = sorted(d["instance"] for d in status.get("devices", [])
                       if d["status"] == "identified")
        check("a demo scan identifies AHU-1, VAV-2-14 and CH-1", found == [1001, 2002, 3003], found)
        device = call(f"/api/device?address={DEMO}&instance=1001")
        check("AHU-1 loads its points", len(device.get("objects", [])) > 20,
              len(device.get("objects", [])))
        target = {"address": DEMO, "object_type": 2, "instance": 101, "device_instance": 1001}
        started = time.time()
        wrote = call("/api/write", dict(target, value=2.5, priority=8))
        check("a write lands in under 1 s", wrote.get("ok") and time.time() - started < 1.0, wrote)
        read = call("/api/read", target)
        check("the value reads back", abs(float(read.get("value", 0)) - 2.5) < 1e-6, read)
        freed = call("/api/write", dict(target, relinquish=True))
        check("relinquish returns the point to its default", freed.get("ok"), freed)
        check("the log file is in the data folder",
              os.path.exists(os.path.join(data, "logs", "bacpro.log")))
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
    print("smoke test " + ("FAILED: " + ", ".join(failures) if failures else "passed"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
