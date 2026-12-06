"""UDP 47808 ownership: name the holder, close a stale bacpro, reclaim the port.

Only the owner of 47808 hears a broadcast I-Am, so a bacpro that fell back to an
ephemeral port can miss controllers.  These tests hold the port from a real
second process and check that bacpro (a) names that process, (b) never touches
a foreign program, (c) closes an older copy of itself, and (d) moves onto
47808 by itself once it is free -- without a restart.

Run:  python test_port.py
"""
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, ".")

from bacnet import netinfo
from bacnet.client import BacnetClient

PASS = 0
FAIL = 0
PORT = 47911          # a private stand-in for 47808, so a real BACnet tool is unaffected

HOLDER = ("import socket,time,sys;"
          "s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM);"
          f"s.bind(('0.0.0.0',{PORT}));"
          "print('ready',flush=True);time.sleep(60)")


def check(name, condition, detail=""):
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}  {detail}")


def hold(executable):
    proc = subprocess.Popen([executable, "-c", HOLDER], stdout=subprocess.PIPE,
                            text=True)
    proc.stdout.readline()
    return proc


def iam_to(port, instance):
    from bacnet import encoding as enc
    apdu = bytes([0x10, 0x00]) + enc.ctx_objid(0, 8, instance)
    apdu += enc.ctx_uint(1, 480) + enc.ctx_uint(2, 3) + enc.ctx_uint(3, 24)
    npdu = bytes([0x01, 0x00]) + apdu
    frame = bytes([0x81, 0x0B]) + (len(npdu) + 4).to_bytes(2, "big") + npdu
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.sendto(frame, ("127.0.0.1", port))
    s.close()


def test_foreign_owner_is_named_and_left_alone():
    print("== a foreign program holds the port ==")
    import server
    holder = hold(sys.executable)
    client = BacnetClient(port=PORT, demo_target=False)
    real = server.ip_client
    server.ip_client = client
    try:
        check("bacpro falls back while the port is held", client.bind_fallback)
        owners = netinfo.udp_port_owners(PORT)
        check("the holding process is identified",
              any(o["pid"] == holder.pid for o in owners), owners)
        server._check_port()
        check("a foreign program is never closed", holder.poll() is None)
        warning = server._port_warning() or ""
        name = next((o["name"] for o in owners if o["pid"] == holder.pid), "?")
        check("the warning names the program", name in warning, warning)

        holder.terminate()
        holder.wait(5)
        server._check_port()
        check("the port is reclaimed once it is free",
              not client.bind_fallback and client.local_port == PORT,
              client.local_port)
        check("the warning clears", server._port_warning() is None)
        iam_to(PORT, 4242)
        deadline = time.time() + 2
        while time.time() < deadline and not any(
                i["device_instance"] == 4242 for i in client.iams()):
            time.sleep(0.05)
        check("an I-Am sent to the well-known port is now heard",
              any(i["device_instance"] == 4242 for i in client.iams()))
    finally:
        server.ip_client = real
        client.close()
        if holder.poll() is None:
            holder.kill()


def test_stale_bacpro_is_closed():
    print("== an older copy of bacpro holds the port ==")
    import server
    tmp = tempfile.mkdtemp()
    fake = os.path.join(tmp, "bacpro-old" + (".exe" if os.name == "nt" else ""))
    # A symlink keeps the "bacpro" process name and still finds Python's
    # standard library; Windows needs a real copy of the launcher.
    if os.name == "nt":
        shutil.copy(sys.executable, fake)
    else:
        os.symlink(os.path.realpath(sys.executable), fake)
    try:
        holder = hold(fake)
    except OSError:
        holder = None
    if holder is None or holder.poll() is not None:
        # A copied interpreter cannot always start on its own (on Windows it
        # needs its DLLs beside it).  That is a limit of the stand-in, not of
        # bacpro, so skip rather than fail.
        print("  SKIP  could not start a stand-in bacpro process here")
        shutil.rmtree(tmp, ignore_errors=True)
        return
    client = BacnetClient(port=PORT, demo_target=False)
    real = server.ip_client
    server.ip_client = client
    server.PORT_STATE["closed"] = []
    try:
        owners = netinfo.udp_port_owners(PORT)
        check("the stand-in is recognised as bacpro",
              any(netinfo.is_bacpro_process(o) for o in owners), owners)
        server._check_port()
        try:
            holder.wait(5)
        except subprocess.TimeoutExpired:
            pass
        check("the stale bacpro was closed", holder.poll() is not None)
        if client.bind_fallback:
            server._check_port()
        check("and bacpro took the port", not client.bind_fallback, client.local_port)
        check("the closure is reported",
              any(c["pid"] == holder.pid for c in server.PORT_STATE["closed"]))
    finally:
        server.ip_client = real
        client.close()
        if holder.poll() is None:
            holder.kill()
        shutil.rmtree(tmp, ignore_errors=True)


def test_launcher_identifies_what_holds_its_port():
    print("== the launcher checks what is on its TCP port ==")
    import http.server
    import threading
    import run
    import server
    from werkzeug.serving import make_server

    def serve(httpd):
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd

    def free():
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        return port

    empty = free()
    check("an empty port is reported as empty", run.identify("127.0.0.1", empty) is None)

    foreign = serve(http.server.HTTPServer(("127.0.0.1", 0),
                                           http.server.SimpleHTTPRequestHandler))
    port = foreign.server_address[1]
    found = run.identify("127.0.0.1", port)
    check("another web server is recognised as foreign", found == {"foreign": True}, found)
    check("which moves bacpro to another port, instead of opening that program",
          run.startup_plan(found, "1.8.8") == "relocate")
    nxt = run.free_port("127.0.0.1", port)
    check("the next free port is found", nxt is not None and nxt != port, nxt)
    foreign.shutdown()

    ours = serve(make_server("127.0.0.1", 0, server.app, threaded=True))
    port = ours.server_port
    found = run.identify("127.0.0.1", port)
    check("a running bacpro is recognised", (found or {}).get("app") == "bacpro", found)
    version = found.get("version")
    check("the same version is reused", run.startup_plan(found, version) == "reuse")
    check("a different version is replaced",
          run.startup_plan(found, version + "-other") == "replace")
    ours.shutdown()


if __name__ == "__main__":
    test_foreign_owner_is_named_and_left_alone()
    test_stale_bacpro_is_closed()
    test_launcher_identifies_what_holds_its_port()
    print(f"\n{PASS} passed, {FAIL} failed")
    raise SystemExit(1 if FAIL else 0)
