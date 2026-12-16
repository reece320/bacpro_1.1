"""UDP 47808 held by another program (ported from claude/vigilant-pasteur-20dy6u,
041569a, without its automatic close).

Only the program bound to 47808 hears a controller that *broadcasts* its
I-Am, so a bacpro that fell back to an ephemeral port can miss controllers.
bacpro must (a) name the program that holds the port, (b) never touch it,
and (c) move onto the port by itself, without a restart, once it is free.

The branch also closed the holder when its process name began with
"bacpro".  That is rejected: a prefix match also hits a third-party program
such as "BACproxy" on a BMS server, and a second bacpro window may be in the
middle of a write.  The test below holds the port from a process named
"bacproxy" and requires that it is left running.

A real second process holds a free private UDP port standing in for 47808.
"""
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from bacnet import encoding as enc  # noqa: E402
from bacnet import netinfo  # noqa: E402
from bacnet.client import BacnetClient  # noqa: E402


def _free_udp() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("0.0.0.0", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _hold(executable, port, env=None):
    code = ("import socket,time;"
            "s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM);"
            f"s.bind(('0.0.0.0',{port}));"
            "print('ready',flush=True);time.sleep(60)")
    proc = subprocess.Popen([executable, "-c", code], stdout=subprocess.PIPE, text=True,
                            env=env)
    line = proc.stdout.readline()
    if "ready" not in line:
        proc.kill()
        return None
    return proc


def _iam(port, instance):
    apdu = bytes([0x10, 0x00]) + enc.ctx_objid(0, 8, instance)
    apdu += enc.ctx_uint(1, 480) + enc.ctx_uint(2, 3) + enc.ctx_uint(3, 24)
    npdu = bytes([0x01, 0x00]) + apdu
    frame = bytes([0x81, 0x0B]) + (len(npdu) + 4).to_bytes(2, "big") + npdu
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.sendto(frame, ("127.0.0.1", port))
    s.close()


@pytest.fixture
def held(server):
    """(holder process, client) with the client swapped into the server."""
    procs, clients = [], []
    real = server.ip_client

    def make(executable=sys.executable, env=None):
        port = _free_udp()
        holder = _hold(executable, port, env)
        if holder is None:
            pytest.fail("could not start a stand-in holder process")
        procs.append(holder)
        client = BacnetClient(port=port, demo_target=False)
        clients.append(client)
        server.ip_client = client
        server.PORT_STATE.update(owners=[], reclaimed_at=None, checked_at=None)
        return holder, client

    yield make
    server.ip_client = real
    for client in clients:
        client.close()
    for proc in procs:
        if proc.poll() is None:
            proc.kill()


def test_holder_is_named_and_left_alone(server, held):
    holder, client = held()
    assert client.bind_fallback
    owners = netinfo.udp_port_owners(client.port)
    assert any(o["pid"] == holder.pid for o in owners), owners
    server._check_port()
    assert holder.poll() is None                       # never closed
    name = next(o["name"] for o in owners if o["pid"] == holder.pid)
    warning = server._port_warning() or ""
    assert name in warning and str(client.local_port) in warning, warning
    status = server.app.test_client().get("/api/status").get_json()
    assert any(o["pid"] == holder.pid for o in status["client_port_owners"])


def _renamed_interpreter(tmp):
    """A Python interpreter whose process is called "bacproxy".

    POSIX: a symlink.  Windows: a copy of the base python.exe beside its DLLs,
    with PYTHONHOME pointing at the standard library (a copied exe alone
    cannot find either; this used to be a skip on Windows).
    """
    if os.name != "nt":
        fake = os.path.join(tmp, "bacproxy")
        os.symlink(os.path.realpath(sys.executable), fake)
        return fake, None
    import glob
    base = sys.base_prefix
    fake = os.path.join(tmp, "bacproxy.exe")
    shutil.copy2(os.path.join(base, "python.exe"), fake)
    for dll in (glob.glob(os.path.join(base, "python*.dll"))
                + glob.glob(os.path.join(base, "vcruntime*.dll"))):
        shutil.copy2(dll, tmp)
    env = dict(os.environ, PYTHONHOME=base)
    env.pop("PYTHONPATH", None)
    return fake, env


def test_a_holder_named_like_bacpro_is_still_left_alone(server, held):
    tmp = tempfile.mkdtemp()
    fake, env = _renamed_interpreter(tmp)
    try:
        holder, client = held(fake, env)
        owners = netinfo.udp_port_owners(client.port)
        assert any(o["name"].lower().startswith("bacpro") for o in owners), owners
        for _ in range(3):
            server._check_port()
        time.sleep(0.5)
        assert holder.poll() is None, "bacpro closed another program"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_port_is_reclaimed_once_free(server, held):
    holder, client = held()
    server._check_port()
    holder.terminate()
    holder.wait(5)
    deadline = time.time() + 5
    while client.bind_fallback and time.time() < deadline:
        server._check_port()
        time.sleep(0.1)
    assert not client.bind_fallback and client.local_port == client.port
    assert server._port_warning() is None
    assert server.PORT_STATE["reclaimed_at"]
    _iam(client.port, 4242)
    deadline = time.time() + 2
    while time.time() < deadline and not any(
            i["device_instance"] == 4242 for i in client.iams()):
        time.sleep(0.05)
    assert any(i["device_instance"] == 4242 for i in client.iams())
