"""The launcher checks what is on its TCP port before trusting it (vigilant
041569a / da67320 run.identify, adapted).

run.py took anything listening on 127.0.0.1:5001 for a running bacpro: it
opened a window on it and exited.  5001 is also the default port of
ASP.NET Core development servers and other tools, so on such a PC bacpro
never started, and the window showed another program.

Now the launcher asks /api/ping who is there:

* nothing: start;
* bacpro of the same version: open a window on it (as before);
* another program: start on the next free port, reusing a same-version
  bacpro already running on one of those ports instead of starting twice;
* bacpro of another version: say so and open that one.  Vigilant closed
  it to start the new one; this port does not, because the running console
  may be mid-write and its record of which priorities it wrote lives in
  that process (see BRANCH_RECONCILIATION.md).
"""
import http.server
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def _free():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _serve(httpd):
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def _foreign(port=0):
    return _serve(http.server.HTTPServer(("127.0.0.1", port), _Quiet))


@pytest.fixture
def ours(server):
    from werkzeug.serving import make_server
    httpd = _serve(make_server("127.0.0.1", 0, server.app, threaded=True))
    yield httpd
    httpd.shutdown()


def test_an_empty_port_is_free():
    import run
    port = _free()
    assert run.identify("127.0.0.1", port) is None
    assert run.startup_plan(None, "1.0.0") == "start"


def test_another_program_moves_bacpro_to_the_next_free_port():
    import run
    foreign = _foreign()
    try:
        port = foreign.server_address[1]
        found = run.identify("127.0.0.1", port)
        assert found == {"foreign": True}, found
        assert run.startup_plan(found, "1.0.0") == "relocate"
        plan, other, _ = run.relocate("127.0.0.1", port, "1.0.0")
        assert plan == "start" and other not in (None, port), (plan, other)
        assert run.identify("127.0.0.1", other) is None
    finally:
        foreign.shutdown()


def test_a_running_bacpro_is_recognised(ours, server):
    import run
    found = run.identify("127.0.0.1", ours.server_port)
    assert (found or {}).get("app") == "bacpro", found
    assert found.get("version") == server.APP_VERSION
    assert run.startup_plan(found, server.APP_VERSION) == "reuse"
    assert run.startup_plan(found, server.APP_VERSION + "-other") == "other-version"


def test_relocating_reuses_a_bacpro_already_on_a_following_port(server):
    """Started twice on a PC where 5001 is taken: the second launch opens the
    first bacpro (which moved to 5002) rather than starting a third on 5003."""
    import run
    from werkzeug.serving import make_server
    for _ in range(50):
        base = _free()
        try:
            foreign = _foreign(base)
        except OSError:
            continue
        try:
            moved = _serve(make_server("127.0.0.1", base + 1, server.app, threaded=True))
        except OSError:
            foreign.shutdown()
            continue
        break
    else:
        pytest.fail("no two adjacent free ports on loopback")
    try:
        plan, port, found = run.relocate("127.0.0.1", base, server.APP_VERSION)
        assert (plan, port) == ("reuse", base + 1), (plan, port, found)
        plan, port, _ = run.relocate("127.0.0.1", base, server.APP_VERSION + "-x")
        assert plan == "start" and port not in (base, base + 1), (plan, port)
    finally:
        moved.shutdown()
        foreign.shutdown()


def test_the_launcher_starts_beside_another_program():
    """The real launcher (run.py --headless, network guard inside), with a
    foreign web server on its port: it must come up on another port, and the
    foreign server must be left running."""
    from conftest import stop_guarded_app
    foreign = _foreign()
    port = foreign.server_address[1]
    data = tempfile.mkdtemp(prefix="bacpro-launch-")
    guard = os.path.join(data, "guard.log")
    env = dict(os.environ, BACPRO_DATA_DIR=data, BACPRO_GUARD_LOG=guard)
    proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "tests", "guarded_run.py"),
                             "--headless", "--port", str(port)], cwd=ROOT, env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        import run
        found_at = None
        deadline = time.time() + 30
        while time.time() < deadline and found_at is None:
            if proc.poll() is not None:
                break
            for p in range(port + 1, port + 21):
                info = run.identify("127.0.0.1", p)
                if info and info.get("app") == "bacpro":
                    found_at = p
                    break
            time.sleep(0.3)
        assert proc.poll() is None, "the launcher exited instead of starting elsewhere"
        assert found_at is not None, "bacpro did not start on a following port"
        assert run.identify("127.0.0.1", port) == {"foreign": True}, "the other program was disturbed"
        with open(os.path.join(data, "logs", "bacpro.log"), encoding="utf-8") as fh:
            text = fh.read()
        assert f"port {port} is used by another program" in text, text[-600:]
    finally:
        stop_guarded_app(proc, guard)
        foreign.shutdown()
