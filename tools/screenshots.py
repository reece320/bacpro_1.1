"""Retake the README screenshots and docs/audit/phase5/*_after_*.png.

Starts bacpro (with the tests' network guard, in a throwaway data folder)
and the BACnet simulator on loopback, then drives Chromium with
tools/screenshots.js.  Run it where nothing can leave the machine, for
example inside a network namespace: the scan sends Who-Is.

    python tools/screenshots.py
"""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests"))
sys.path.insert(0, ROOT)


def main() -> int:
    from bacnet import simulator as simmod
    from conftest import start_guarded_app, stop_guarded_app

    # A router role too: the summary then shows an MS/TP / ARCNET segment
    # behind a router, as a real site does (and as the README describes).
    sim = simmod.BacnetSimulator(port=0, router_net=100)
    sim.start()
    data = tempfile.mkdtemp(prefix="bacpro-shots-")
    log = os.path.join(data, "guard.log")
    proc, base = start_guarded_app(data, log)
    try:
        return subprocess.run(["node", os.path.join(ROOT, "tools", "screenshots.js"), base,
                               f"127.0.0.1:{sim.port}", ROOT], cwd=ROOT).returncode
    finally:
        stop_guarded_app(proc, log)
        sim.stop()
        shutil.rmtree(data, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
