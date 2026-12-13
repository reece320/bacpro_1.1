"""The desktop launcher (run.py), run as a real process.

* --headless serves the console and logs to the data folder's log file
* a second launch finds the first (single instance) and only re-opens a window
* a foreign program on the port is reported, not mistaken for bacpro
* closing the app window ends the process (a stand-in "chromium" plays the
  window), and nothing is left running
* with no window to track, --idle-timeout ends a launch no page connects to
* a port that cannot be bound is a clean exit 1 with the reason logged
* the log file rotates at 2 MB (three backups)
* BACPRO_DATA_DIR moves the data folder (portable mode)

Linux / macOS (POSIX shell for the stand-in browser); skipped on Windows.

Run:  PYTHONPATH=. python3 test_run.py
"""
import testenv  # noqa: F401  (first: a private data folder for this run)
import http.server
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
PASS = 0
FAIL = 0


def check(label, condition, detail=""):
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  PASS  {label}")
    else:
        FAIL += 1
        print(f"  FAIL  {label}  {detail}")


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def launch(*args, data=None, path=None, env_extra=None):
    env = dict(os.environ)
    env["BACPRO_DATA_DIR"] = data or tempfile.mkdtemp(prefix="bacpro-run-", dir=testenv.DATA_DIR)
    env["BROWSER"] = "true"          # webbrowser.open() does nothing
    if path is not None:
        env["PATH"] = path
    env.update(env_extra or {})
    proc = subprocess.Popen([sys.executable, os.path.join(HERE, "run.py"), *args],
                            env=env, cwd=HERE, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    return proc, env["BACPRO_DATA_DIR"]


def ping(port, timeout=1.0):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=timeout) as r:
            return json.loads(r.read().decode())
    except Exception:  # noqa: BLE001
        return None


def wait(predicate, limit):
    deadline = time.time() + limit
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.1)
    return False


def read_log(data):
    path = os.path.join(data, "logs", "bacpro.log")
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    except OSError:
        return ""


def no_bin_path():
    """A PATH with the basics but no Chromium-family browser."""
    folder = tempfile.mkdtemp(prefix="bin-", dir=testenv.DATA_DIR)
    for tool in ("sh", "sleep"):
        for root in ("/bin", "/usr/bin"):
            if os.path.exists(os.path.join(root, tool)):
                os.symlink(os.path.join(root, tool), os.path.join(folder, tool))
                break
    return folder


def test_headless_and_single_instance():
    print("== --headless, single instance, portable data folder ==")
    port = free_port()
    proc, data = launch("--headless", "--port", str(port), path=no_bin_path())
    try:
        up = wait(lambda: ping(port) is not None, 30)
        check("--headless serves the console", up)
        reply = ping(port) or {}
        check("it is bacpro answering", reply.get("app") == "bacpro", reply)
        log = read_log(data)
        check("BACPRO_DATA_DIR holds the log file (portable mode)",
              "listening on" in log, log[-300:])
        second, _ = launch("--no-browser", "--port", str(port), data=data, path=no_bin_path())
        code = second.wait(15)
        check("a second launch finds the first and exits 0", code == 0, code)
        check("the second launch said so in the log",
              "already running" in read_log(data), read_log(data)[-300:])
        check("the first instance is still serving", ping(port) is not None)
    finally:
        proc.terminate()
        proc.wait(10)
    check("terminated headless instance has exited", proc.poll() is not None)
    # SIGTERM used to kill bacpro outright (exit -15), leaving a BBMD
    # registration and the serial port behind.  Now it shuts down cleanly.
    check("a terminate request exits cleanly (code 0)", proc.returncode == 0,
          proc.returncode)
    check("and logs the shutdown", "stopped" in read_log(data), read_log(data)[-300:])


def test_foreign_program_on_the_port():
    print("== another program on the port ==")
    port = free_port()

    class Other(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"<html>someone else</html>")

        def log_message(self, *args):
            pass

    other = http.server.HTTPServer(("127.0.0.1", port), Other)
    thread = threading.Thread(target=other.serve_forever, daemon=True)
    thread.start()
    try:
        proc, data = launch("--port", str(port), path=no_bin_path())
        code = proc.wait(20)
        log = read_log(data)
        check("bacpro does not open a window to another program's page", code == 1, code)
        check("the log names the port and the --port fix",
              f"TCP port {port} is used by another program" in log
              and f"--port {port + 1}" in log, log[-400:])
    finally:
        other.shutdown()
        other.server_close()


def test_window_close_exits():
    print("== closing the app window ends bacpro ==")
    port = free_port()
    folder = no_bin_path()
    marker = os.path.join(folder, "window-args")
    fake = os.path.join(folder, "chromium")
    with open(fake, "w") as handle:
        handle.write(f'#!/bin/sh\necho "$@" > "{marker}"\nsleep 3\nexit 0\n')
    os.chmod(fake, 0o755)
    started = time.time()
    proc, data = launch("--port", str(port), path=folder)
    try:
        up = wait(lambda: ping(port) is not None, 30)
        check("the service is up while the window is open", up)
        code = proc.wait(30)
        took = time.time() - started
        check("bacpro exits when the window closes", code == 0, code)
        check("and soon after (the window lived 3 s)", took < 25, round(took, 1))
        with open(marker) as handle:
            args = handle.read()
        check("the window was opened as an app window on the console URL",
              f"--app=http://127.0.0.1:{port}/" in args, args)
        check("with its own profile in the data folder",
              f"--user-data-dir={os.path.join(data, 'window')}" in args, args)
        check("the port is free again: no orphaned server",
              wait(lambda: ping(port, 0.3) is None, 5))
        check("the log records why it stopped", "shutting down (window closed)" in read_log(data),
              read_log(data)[-300:])
    finally:
        if proc.poll() is None:
            proc.kill()


def test_idle_timeout_without_window():
    print("== no trackable window: --idle-timeout ==")
    port = free_port()
    proc, data = launch("--port", str(port), "--idle-timeout", "2", path=no_bin_path())
    try:
        code = proc.wait(40)
        check("a launch no page connects to exits after the idle timeout", code == 0, code)
        check("it logs why", "no page connected" in read_log(data), read_log(data)[-300:])
    finally:
        if proc.poll() is None:
            proc.kill()


def test_unbindable_port():
    print("== a port that cannot be bound ==")
    holder = socket.socket()
    holder.bind(("127.0.0.1", 0))          # bound, not listening: connect fails, bind fails
    port = holder.getsockname()[1]
    try:
        proc, data = launch("--headless", "--port", str(port), path=no_bin_path())
        code = proc.wait(30)
        log = read_log(data)
        check("startup failure exits 1", code == 1, code)
        check("the reason and the --port fix are logged",
              "could not start" in log and "--port" in log, log[-400:])
    finally:
        holder.close()


def test_log_rotation():
    print("== log rotation ==")
    import logging
    import logging.handlers
    import run
    root = logging.getLogger()
    saved = list(root.handlers)
    for handler in saved:
        root.removeHandler(handler)
    try:
        run.setup_logging()
        rotating = [h for h in logging.getLogger().handlers
                    if isinstance(h, logging.handlers.RotatingFileHandler)]
        check("the log file rotates", bool(rotating))
        if rotating:
            check("at 2 MB with three backups",
                  rotating[0].maxBytes == 2_000_000 and rotating[0].backupCount == 3,
                  (rotating[0].maxBytes, rotating[0].backupCount))
            check("in the data folder", run.LOG_PATH.startswith(testenv.DATA_DIR), run.LOG_PATH)
    finally:
        for handler in list(logging.getLogger().handlers):
            logging.getLogger().removeHandler(handler)
            handler.close()
        for handler in saved:
            root.addHandler(handler)


if __name__ == "__main__":
    if os.name == "nt":
        testenv.skip("the launcher test needs a POSIX shell for its stand-in browser",
                     required=False)
        raise SystemExit(0)
    test_headless_and_single_instance()
    test_foreign_program_on_the_port()
    test_window_close_exits()
    test_idle_timeout_without_window()
    test_unbindable_port()
    test_log_rotation()
    print(f"\n{PASS} passed, {FAIL} failed")
    raise SystemExit(1 if FAIL else 0)
