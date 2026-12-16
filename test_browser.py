"""The console in a real browser (Chromium via Playwright), end to end
(friendly-bohr 248c89b test_browser.py, adapted: tests/e2e/ui_flow.js).

Starts the console in this process on a free port, with the demo network
behind a simulated router, a 20,000-point controller and two controllers the
test can switch off, all on loopback (testenv's network guard drops anything
else).  tools/ui_e2e.js then drives the page the way a technician does and
prints PASS / FAIL lines; any browser console error fails the run.

Needs Node and the playwright package.  Without them it is skipped, or
failed under BACPRO_REQUIRE_ORACLES=1 (both CI workflows set it).

Run:  PYTHONPATH=. python3 test_browser.py
"""
import testenv  # noqa: F401  (first: a private data folder, loopback-only network)
import http.server
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time

import server as S
from bacnet.simulator import BacnetSimulator

HERE = os.path.dirname(os.path.abspath(__file__))


class OneDevice(BacnetSimulator):
    """A simulator that carries only the controllers it is given."""

    def __init__(self, port, keep=None, instance=None, name=None, **kw):
        super().__init__(port=port, **kw)
        if keep is not None:
            self.devices = {k: v for k, v in self.devices.items() if k == keep}
        if instance is not None:
            dev = dict(self.devices[1001])
            dev.update(instance=instance, name=name or f"DEV-{instance}")
            self.devices = {instance: dev}


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def node_has_playwright():
    if shutil.which("node") is None:
        return False
    done = subprocess.run(["node", "-e", "require('playwright')"], capture_output=True)
    return done.returncode == 0


def main():
    if not node_has_playwright():
        testenv.skip("node with the playwright package is not installed; "
                     "the browser test was not run")
        return 0

    sims = {
        "big": OneDevice(0, keep=4004, large_points=20000),
        "fading": OneDevice(0, instance=710001, name="FADING-1"),
        "gone": OneDevice(0, instance=720001, name="GONE-1"),
        # A router whose own device object never answers Who-Is, with three
        # controllers on network 7 behind it: the architecture tree draws
        # the router as a ghost node.
        "router": OneDevice(0, router_net=7),
    }
    sims["router"].devices = {k: v for k, v in sims["router"].devices.items()
                              if k in (7001, 7002, 7003)}
    for sim in sims.values():
        sim.start()

    class Control(http.server.BaseHTTPRequestHandler):
        """/stop/<name> and /start/<name>, so the page test can take a
        controller offline at the moment it needs to."""

        def do_GET(self):
            _, action, name = self.path.split("/")[:3]
            sim = sims.get(name)
            if sim is None:
                self.send_response(404)
            else:
                (sim.stop if action == "stop" else sim.start)()
                self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    control = http.server.HTTPServer(("127.0.0.1", 0), Control)
    threading.Thread(target=control.serve_forever, daemon=True).start()

    import logging
    logging.getLogger("werkzeug").setLevel(logging.WARNING)
    from werkzeug.serving import make_server
    port = free_port()
    httpd = make_server("127.0.0.1", port, S.app, threaded=True)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    # The demo network also stands in for a router with controllers behind
    # it, so the architecture tree has a routed segment to draw.
    api = S.app.test_client()
    api.post("/api/simulator/start", json={"router_net": 5})
    time.sleep(0.5)

    shots = os.environ.get("BACPRO_UI_SHOTS", "")
    env = dict(os.environ, BACPRO_UI_SHOTS=shots)
    started = time.time()
    try:
        done = subprocess.run(
            ["node", os.path.join(HERE, "tests", "e2e", "ui_flow.js"),
             f"http://127.0.0.1:{port}", f"http://127.0.0.1:{control.server_port}",
             json.dumps({name: sim.port for name, sim in sims.items()})],
            env=env, timeout=600)
        code = done.returncode
    finally:
        httpd.shutdown()
        control.shutdown()
        api.post("/api/simulator/stop", json={})
        for sim in sims.values():
            sim.stop()
    print(f"  (browser run took {time.time() - started:.0f} s)")
    others = [b for b in testenv.BLOCKED
              if not (b[0] == "udp" and b[2] == 47808
                      and (b[1] == "255.255.255.255" or b[1].endswith(".255")))]
    if others:
        print(f"  FAIL  traffic other than Who-Is broadcasts tried to leave loopback: {others[:5]}")
        code = code or 1
    return code


if __name__ == "__main__":
    sys.exit(main())
