"""The launcher stops cleanly and says why it could not start
(friendly-bohr 6741c55 / 248c89b test_run.py, adapted).

* A terminate request (SIGTERM: ``kill``, a service manager) used to kill
  bacpro outright: exit -15, and a BBMD kept this PC in its Foreign Device
  Table, forwarding its subnet's broadcasts here, until the TTL plus grace
  ran out.  Now it is handled like Ctrl+C: exit 0, "stopped" in the log, and
  the FDT entry deleted before the process ends.
* A port that cannot be bound: werkzeug answers with sys.exit(1) after
  printing to stderr, which the windowed build does not have, so bacpro
  vanished with nothing in its log.  Now the reason and a --port hint are
  logged.

Also from the branch's test_run.py, which main had no equivalent of:

* closing the app window ends bacpro and frees the port (a stand-in
  "chromium" plays the window); a terminate request while the window is
  open closes the window too, instead of orphaning it;
* with no window to track, --idle-timeout ends a launch no page reaches,
  and one whose page stopped sending heartbeats ("page closed");
* a second launch on the same port finds the first and exits 0;
* the log file rotates at 2 MB with three backups, in the data folder.

All but the last run the real launcher (tests/guarded_run.py: run.py with
the network guard inside).  The BBMD is bacpro's simulator on loopback: this is a
behaviour test of the launcher, not a conformance test of the BVLC.

The branch's "another program on the port exits 1" check is not ported:
main deliberately moves to the next free port instead (6fb3103, vigilant
041569a), covered by test_launcher_port.py.
"""
from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

import pytest

import testenv
from bacnet.simulator import BacnetSimulator
from conftest import free_port

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _no_browser_env(folder=None):
    """Environment in which run.find_chromium finds nothing (or only the
    stand-in in *folder*) and the default browser is a stand-in that opens
    nothing.

    A fallback through $BROWSER is not enough on Windows: webbrowser always
    keeps "windows-default" (os.startfile) after it, so the runner's real
    default browser was handed the URL; its page then sent heartbeats and
    the idle-timeout launch never ended (CI run 49910088653, timed out after
    40 s).  tests/guarded_run.py swaps webbrowser.open for a recorder when
    BACPRO_TEST_BROWSER_LOG is set, on every platform."""
    empty = tempfile.mkdtemp(prefix="nobrowser-", dir=testenv.DATA_DIR)
    env = {"PROGRAMFILES": empty, "PROGRAMFILES(X86)": empty, "LOCALAPPDATA": empty,
           # Windows re-sets ProgramFiles in every new 64-bit process, so the
           # three above never reached run.py there (CI run 49925020369 found
           # the runner's Chrome); guarded_run.py applies this one in-process.
           "BACPRO_TEST_BROWSER_ROOT": empty,
           "BACPRO_TEST_BROWSER_LOG": os.path.join(empty, "default-browser.txt"),
           # Belt and braces for a run outside guarded_run.py: python with a
           # URL as its script exits at once and opens nothing.
           "BROWSER": sys.executable}
    if os.name != "nt":
        env["PATH"] = folder or _basic_bin()
    return env


def _default_browser_urls(env):
    try:
        with open(env["BACPRO_TEST_BROWSER_LOG"], encoding="utf-8") as fh:
            return fh.read().split()
    except OSError:
        return []


def _basic_bin():
    """A PATH with sh and sleep but no Chromium-family browser."""
    folder = tempfile.mkdtemp(prefix="bin-", dir=testenv.DATA_DIR)
    for tool in ("sh", "sleep"):
        for root in ("/bin", "/usr/bin"):
            if os.path.exists(os.path.join(root, tool)):
                os.symlink(os.path.join(root, tool), os.path.join(folder, tool))
                break
    return folder


def _fake_chromium(seconds):
    """A stand-in "chromium" on PATH that records its arguments and pid,
    then lives *seconds* (POSIX shell)."""
    folder = _basic_bin()
    marker = os.path.join(folder, "window-args")
    fake = os.path.join(folder, "chromium")
    with open(fake, "w") as fh:
        fh.write(f'#!/bin/sh\necho "$$ $@" > "{marker}"\nexec sleep {seconds}\n')
    os.chmod(fake, 0o755)
    return folder, marker


def _launch(*args, env_extra=None, data=None, browser_env=None):
    data = data or tempfile.mkdtemp(prefix="bacpro-stop-", dir=testenv.DATA_DIR)
    guard = os.path.join(data, "guard.log")
    env = dict(os.environ, BACPRO_DATA_DIR=data, BACPRO_GUARD_LOG=guard)
    env.update(browser_env or _no_browser_env())
    env.update(env_extra or {})
    # On Windows a console process group lets the test send Ctrl+Break
    # (SIGBREAK), the one terminate request Windows delivers as a signal.
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "tests", "guarded_run.py"),
                             *args], cwd=ROOT, env=env, creationflags=flags,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return proc, data, guard


def _close_app_windows(data):
    """Kill any browser a launch started as its app window (pid from the log),
    so a failing test cannot leave a page beating on the machine."""
    import re
    for pid in re.findall(r"app window started \(pid (\d+)\)", _log(data)):
        try:
            import psutil
            proc = psutil.Process(int(pid))
            for child in proc.children(recursive=True):
                child.kill()
            proc.kill()
        except Exception:  # noqa: BLE001 - already gone, or psutil missing
            pass


def _terminate_request(proc):
    """SIGTERM where there is one; Ctrl+Break (SIGBREAK) on Windows, where
    Popen.terminate() is TerminateProcess and cannot be handled at all."""
    if os.name == "nt":
        proc.send_signal(signal.CTRL_BREAK_EVENT)
    else:
        proc.send_signal(signal.SIGTERM)


def _log(data):
    try:
        with open(os.path.join(data, "logs", "bacpro.log"), encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return ""


def _diagnose(port, data, browser=None, seconds=6.0):
    """What kept a launch alive: the launcher's own browser lines, the URLs
    the stand-in default browser recorded, and every process that talks to
    *port* or names it on its command line (sampled for *seconds*, since a
    page's requests come and go).  For a failure message only."""
    lines = [ln for ln in _log(data).splitlines()
             if any(w in ln for w in ("browser", "window", "Chromium", "listening",
                                      "shutting down", "no page"))]
    out = ["launcher: " + " | ".join(ln[24:] for ln in lines[:12])]
    if browser:
        out.append(f"recorded default-browser URLs: {_default_browser_urls(browser)}")
    try:
        import psutil
    except ImportError:
        return "\n".join(out + ["(psutil missing: no process list)"])

    def describe(pid):
        try:
            p = psutil.Process(pid)
            chain = []
            for q in [p] + p.parents()[:3]:
                try:
                    chain.append(f"{q.pid}:{q.name()} {' '.join(q.cmdline())[:160]}")
                except psutil.Error:
                    chain.append(f"{q.pid}:?")
            return " <- ".join(chain)
        except psutil.Error as exc:
            return f"{pid}: {exc!r}"

    seen = {}
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            for c in psutil.net_connections(kind="tcp"):
                if c.raddr and c.raddr[1] == port and c.pid and c.pid not in seen:
                    seen[c.pid] = describe(c.pid)
        except psutil.Error as exc:
            out.append(f"net_connections: {exc!r}")
            break
        time.sleep(0.05)
    out.append("clients of the port: " + ("; ".join(seen.values()) or "none seen"))
    named = []
    for p in psutil.process_iter(["pid", "name", "cmdline"]):
        cmd = " ".join(p.info.get("cmdline") or [])
        if f":{port}" in cmd and p.pid != os.getpid():
            named.append(describe(p.pid))
    out.append("processes naming the port: " + ("; ".join(named) or "none"))
    browsers = ("msedge", "chrome", "firefox", "iexplore", "brave", "chromium")
    tops = []
    for p in psutil.process_iter(["pid", "name", "ppid"]):
        name = (p.info.get("name") or "").lower()
        if not name.startswith(browsers):
            continue
        try:
            parent = (psutil.Process(p.info["ppid"]).name() or "").lower()
        except psutil.Error:
            parent = ""
        if not parent.startswith(browsers):        # the browser's own root
            tops.append(describe(p.pid))
    out.append("browser processes (roots): " + ("; ".join(tops[:4]) or "none"))
    return "\n".join(out)


def _post(base, path, body):
    req = urllib.request.Request(base + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode())


def _wait_up(base, proc, limit=30.0):
    deadline = time.time() + limit
    while time.time() < deadline:
        if proc.poll() is not None:
            return False
        try:
            urllib.request.urlopen(base + "/api/ping", timeout=0.5)
            return True
        except Exception:  # noqa: BLE001
            time.sleep(0.2)
    return False


def _guard_clean(guard):
    assert os.path.exists(guard), "bacpro ran without the network guard"
    bad = testenv.forbidden(testenv.read_guard_log(guard))
    assert not bad, f"bacpro tried to reach a real network: {sorted(set(bad))[:5]}"


def test_a_terminate_request_unregisters_and_exits_cleanly():
    bbmd = BacnetSimulator(port=free_port())
    bbmd.start()
    port = free_port(socket.SOCK_STREAM)
    proc, data, guard = _launch("--headless", "--port", str(port))
    base = f"http://127.0.0.1:{port}"
    try:
        assert _wait_up(base, proc), _log(data)[-600:]
        reply = _post(base, "/api/bbmd/register",
                      {"bbmd": f"127.0.0.1:{bbmd.port}", "ttl": 300})
        assert reply.get("ok"), reply
        assert bbmd.fdt_entries(), "registration did not reach the BBMD"
        second, _, second_guard = _launch("--no-browser", "--port", str(port), data=data)
        assert second.wait(20) == 0, "a second launch did not hand over to the first"
        assert "already running" in _log(data), _log(data)[-600:]
        assert _wait_up(base, proc, 2), "the first instance stopped serving"
        _terminate_request(proc)
        code = proc.wait(20)
        assert code == 0, f"exit {code}, log: {_log(data)[-600:]}"
        assert "stopped" in _log(data), _log(data)[-600:]
        assert bbmd.fdt_entries() == [], (
            "the BBMD still lists this PC after bacpro stopped: it would keep "
            "forwarding broadcasts here for TTL + 30 s")
        _guard_clean(guard)
    finally:
        if proc.poll() is None:
            proc.kill()
        bbmd.stop()


def test_a_port_that_cannot_be_bound_is_logged_with_the_fix():
    holder = socket.socket()
    holder.bind(("127.0.0.1", 0))      # bound, not listening: connect fails, bind fails
    port = holder.getsockname()[1]
    try:
        proc, data, guard = _launch("--headless", "--port", str(port))
        code = proc.wait(30)
        log = _log(data)
        assert code == 1, (code, log[-600:])
        assert "could not start the local service" in log, log[-600:]
        assert f"--port {port + 1}" in log, log[-600:]
        _guard_clean(guard)
    finally:
        holder.close()


def _pid_alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:                                  # a zombie is not a live window
        with open(f"/proc/{pid}/stat") as fh:
            return fh.read().split(")")[-1].split()[0] != "Z"
    except OSError:
        return True


def _port_free(port):
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=0.3)
        return False
    except Exception:  # noqa: BLE001
        return True


def _until(predicate, limit):
    deadline = time.time() + limit
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.1)
    return False


def test_closing_the_app_window_ends_bacpro():
    if os.name == "nt":
        pytest.skip("platform: the stand-in browser is a POSIX shell script; "
                    "Windows looks for a browser .exe under Program Files")
    folder, marker = _fake_chromium(3)
    port = free_port(socket.SOCK_STREAM)
    started = time.time()
    proc, data, guard = _launch("--port", str(port), env_extra={"PATH": folder})
    try:
        assert _wait_up(f"http://127.0.0.1:{port}", proc), _log(data)[-600:]
        code = proc.wait(30)
        assert code == 0, (code, _log(data)[-600:])
        assert time.time() - started < 25
        with open(marker) as fh:
            args = fh.read()
        assert f"--app=http://127.0.0.1:{port}/" in args, args
        assert f"--user-data-dir={os.path.join(data, 'window')}" in args, args
        assert _until(lambda: _port_free(port), 5), "the server outlived its window"
        assert "shutting down (window closed)" in _log(data), _log(data)[-600:]
        _guard_clean(guard)
    finally:
        if proc.poll() is None:
            proc.kill()


def test_a_terminate_request_closes_the_app_window_too():
    if os.name == "nt":
        pytest.skip("platform: the stand-in browser is a POSIX shell script; "
                    "Windows looks for a browser .exe under Program Files")
    folder, marker = _fake_chromium(60)
    port = free_port(socket.SOCK_STREAM)
    proc, data, guard = _launch("--port", str(port), env_extra={"PATH": folder})
    try:
        assert _wait_up(f"http://127.0.0.1:{port}", proc), _log(data)[-600:]
        assert _until(lambda: os.path.exists(marker), 10), "no window was opened"
        with open(marker) as fh:
            window_pid = int(fh.read().split()[0])
        _terminate_request(proc)
        code = proc.wait(20)
        assert code == 0, (code, _log(data)[-600:])
        assert "shutting down (stop requested)" in _log(data), _log(data)[-600:]
        assert _until(lambda: not _pid_alive(window_pid), 5), "the app window was orphaned"
        _guard_clean(guard)
    finally:
        if proc.poll() is None:
            proc.kill()


def test_idle_timeout_ends_a_launch_no_page_reaches():
    port = free_port(socket.SOCK_STREAM)
    browser = _no_browser_env()
    proc, data, guard = _launch("--port", str(port), "--idle-timeout", "2",
                                browser_env=browser)
    try:
        try:
            code = proc.wait(40)
        except subprocess.TimeoutExpired:
            pytest.fail("the launch did not end:\n" + _diagnose(port, data, browser)
                        + "\n" + _log(data)[-600:])
        assert code == 0, (code, _log(data)[-600:])
        assert "no Chromium-family browser found" in _log(data), _log(data)[-600:]
        assert "no page connected" in _log(data), _log(data)[-600:]
        # With no Chromium found the console URL went to the default browser
        # (here the stand-in), once; nothing real was opened.
        assert _default_browser_urls(browser) == [f"http://127.0.0.1:{port}/"], \
            (_default_browser_urls(browser), _log(data)[-600:])
        _guard_clean(guard)
    finally:
        if proc.poll() is None:
            proc.kill()
        _close_app_windows(data)


def test_a_page_that_keeps_beating_keeps_the_launch_alive():
    """The heartbeat path the Windows runner's own browser took: while a page
    pings, the launch stays up past the idle timeout; once the pings stop it
    ends with "page closed"."""
    port = free_port(socket.SOCK_STREAM)
    base = f"http://127.0.0.1:{port}"
    proc, data, guard = _launch("--port", str(port), "--idle-timeout", "2")
    try:
        assert _wait_up(base, proc), _log(data)[-600:]
        until = time.time() + 5.0              # 2.5 idle timeouts of beats
        while time.time() < until:
            urllib.request.urlopen(base + "/api/ping", timeout=2).read()
            assert proc.poll() is None, ("ended while a page was beating",
                                         _log(data)[-600:])
            time.sleep(0.5)
        try:
            code = proc.wait(20)
        except subprocess.TimeoutExpired:
            pytest.fail("the launch outlived its page:\n" + _diagnose(port, data)
                        + "\n" + _log(data)[-600:])
        assert code == 0, (code, _log(data)[-600:])
        assert "shutting down (page closed)" in _log(data), _log(data)[-600:]
        _guard_clean(guard)
    finally:
        if proc.poll() is None:
            proc.kill()
        _close_app_windows(data)


def test_the_log_rotates_at_2_mb_with_three_backups():
    import logging
    import logging.handlers
    import run
    root = logging.getLogger()
    saved = list(root.handlers)
    for handler in saved:
        root.removeHandler(handler)
    try:
        run.setup_logging()
        rotating = [h for h in root.handlers
                    if isinstance(h, logging.handlers.RotatingFileHandler)]
        assert rotating, root.handlers
        assert (rotating[0].maxBytes, rotating[0].backupCount) == (2_000_000, 3)
        assert os.path.abspath(run.LOG_PATH).startswith(os.path.abspath(testenv.DATA_DIR)), \
            run.LOG_PATH
    finally:
        for handler in list(root.handlers):
            root.removeHandler(handler)
            handler.close()
        for handler in saved:
            root.addHandler(handler)
