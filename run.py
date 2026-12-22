"""bacpro desktop launcher.

Starts the local service in a background thread, then opens the console in a
chromeless app window (Edge/Chrome ``--app``) or the default browser.

Behaviour
---------
* single instance - if the port is already bound it just re-opens the window
* the window owns the process: close the window and bacpro exits, leaving no
  orphaned background process behind
* if no Chromium-family browser is available the default browser is used and a
  page heartbeat decides when the app has been closed
* windowed (no console) builds write everything to a log file, and fatal
  errors are shown in a message box instead of vanishing
* ``--port`` / ``--no-browser`` / ``--headless`` / ``--keep-alive`` switches

This file is the PyInstaller entry point (see bacpro.spec).
"""
from __future__ import annotations

import argparse
import logging
import logging.handlers
import os
import socket
import sys
import tempfile
import threading
import time
import traceback
import webbrowser

import paths

APP_NAME = "bacpro"
DEFAULT_PORT = 5001
HOST = "127.0.0.1"
WINDOW_SIZE = "1500,940"

log = logging.getLogger(APP_NAME)


# --------------------------------------------------------------------------- paths
def app_data_dir() -> str:
    """Per-user writable directory for logs and the app-window profile.

    The same folder as server._data_dir(): both call paths.data_dir(), which
    honours ``BACPRO_DATA_DIR``.
    """
    return paths.data_dir()


LOG_PATH = os.path.join(app_data_dir(), "logs", "bacpro.log")


def setup_logging(verbose: bool = False) -> None:
    """Log to file always; to stderr only when a console exists."""
    try:
        os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
    except OSError:
        pass
    handlers: list[logging.Handler] = []
    try:
        handlers.append(logging.handlers.RotatingFileHandler(
            LOG_PATH, maxBytes=2_000_000, backupCount=3, encoding="utf-8"))
    except OSError:
        pass
    if sys.stderr is not None and sys.stderr.isatty():
        handlers.append(logging.StreamHandler(sys.stderr))
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        handlers=handlers or [logging.NullHandler()],
    )
    log.info("=" * 68)
    log.info("%s starting - python %s on %s", APP_NAME,
             sys.version.split()[0], sys.platform)
    log.info("log file: %s", LOG_PATH)


def redirect_streams() -> None:
    """Windowed builds have no stdout/stderr; give them a file so prints work."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        os.makedirs(os.path.join(app_data_dir(), "logs"), exist_ok=True)
        stream = open(os.path.join(app_data_dir(), "logs", "console.log"),
                      "a", encoding="utf-8", buffering=1)
    except OSError:
        return
    if sys.stdout is None:
        sys.stdout = stream
    if sys.stderr is None:
        sys.stderr = stream


def install_excepthook() -> None:
    """Log uncaught errors and, on Windows, tell the user instead of dying mute."""
    def hook(exc_type, exc, tb):
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        log.critical("unhandled exception\n%s", text)
        if sys.platform.startswith("win"):
            try:
                import ctypes
                ctypes.windll.user32.MessageBoxW(
                    None,
                    f"bacpro hit an unexpected error and has to close.\n\n"
                    f"{exc_type.__name__}: {exc}\n\nDetails were written to:\n{LOG_PATH}",
                    "bacpro", 0x10,
                )
            except Exception:
                pass
    sys.excepthook = hook
    try:
        threading.excepthook = lambda args: hook(
            args.exc_type, args.exc_value, args.exc_traceback)
    except Exception:
        pass


# --------------------------------------------------------------------------- net
def port_is_open(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.35)
        return sock.connect_ex((host, port)) == 0


def identify(host: str, port: int):
    """What is listening on *port*: None (nothing), the ping reply of a running
    bacpro (``{"app": "bacpro", "version": ...}``), or ``{"foreign": True}``.

    Anything on the port used to be taken for a running bacpro, so bacpro
    opened a window on some other program (5001 is also ASP.NET Core's default
    development port) and exited (vigilant 1.8.8).
    """
    if not port_is_open(host, port):
        return None
    import json
    import urllib.request
    # No proxy: a site laptop's HTTP_PROXY must not answer for 127.0.0.1.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://{host}:{port}/api/ping", timeout=1.5) as res:
            data = json.loads(res.read().decode("utf-8", "replace"))
        if isinstance(data, dict) and data.get("app") == APP_NAME:
            return data
    except Exception:  # noqa: BLE001 - not HTTP, not JSON, not bacpro
        pass
    return {"foreign": True}


def startup_plan(found, my_version: str) -> str:
    """``start`` (port free), ``reuse`` (this version of bacpro is there),
    ``other-version`` (another bacpro version is there) or ``relocate``
    (another program holds the port).

    A running bacpro of another version is never closed: it may be in the
    middle of a write, and its record of which priorities it wrote (what a
    relinquish releases) lives in that process.  The operator closes it.
    """
    if found is None:
        return "start"
    if found.get("foreign"):
        return "relocate"
    if str(found.get("version") or "") == str(my_version):
        return "reuse"
    return "other-version"


def relocate(host: str, start: int, my_version: str, span: int = 20):
    """Another program holds *start*: return ``(plan, port, found)`` for the
    first following port that is free (``start``) or already serves this
    version of bacpro (``reuse``), so a second launch opens the first bacpro
    instead of starting another.  ``(None, None, None)`` if none of *span*
    ports will do."""
    for port in range(start + 1, start + 1 + span):
        found = identify(host, port)
        if found is None:
            return "start", port, None
        if startup_plan(found, my_version) == "reuse":
            return "reuse", port, found
    return None, None, None


def _message_box(text: str, flags: int = 0x40) -> None:
    """A Windows message box (information by default); nothing elsewhere."""
    if not sys.platform.startswith("win"):
        return
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, APP_NAME, flags)
    except Exception:  # noqa: BLE001
        pass


def wait_for_server(host: str, port: int, timeout: float = 30.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if port_is_open(host, port):
            return True
        time.sleep(0.15)
    return False


# ------------------------------------------------------------------------ window
def find_chromium() -> str | None:
    """Return a Chromium-family browser that supports ``--app=``."""
    if sys.platform.startswith("win"):
        roots = [
            os.environ.get("PROGRAMFILES", r"C:\Program Files"),
            os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
            os.environ.get("LOCALAPPDATA", ""),
        ]
        candidates = [
            r"Microsoft\Edge\Application\msedge.exe",
            r"Google\Chrome\Application\chrome.exe",
            r"Chromium\Application\chrome.exe",
            r"BraveSoftware\Brave-Browser\Application\brave.exe",
        ]
        for root in roots:
            if not root:
                continue
            for rel in candidates:
                path = os.path.join(root, rel)
                if os.path.isfile(path):
                    return path
    elif sys.platform == "darwin":
        for rel in ("Google Chrome.app/Contents/MacOS/Google Chrome",
                    "Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
                    "Chromium.app/Contents/MacOS/Chromium"):
            path = os.path.join("/Applications", rel)
            if os.path.isfile(path):
                return path
    else:
        for name in ("google-chrome", "google-chrome-stable", "chromium",
                     "chromium-browser", "microsoft-edge", "brave-browser"):
            for folder in os.environ.get("PATH", "").split(os.pathsep):
                path = os.path.join(folder, name)
                if os.path.isfile(path) and os.access(path, os.X_OK):
                    return path
    return None


def open_window(url: str):
    """Open the console in an app window. Returns the browser process or None.

    The browser is given its own throwaway profile so the returned process is
    exclusively ours: when the user closes the window that process exits, which
    is how the launcher knows to shut the service down.
    """
    browser = find_chromium()
    if not browser:
        log.info("no Chromium-family browser found; using the default browser")
        webbrowser.open(url)
        return None

    profile = os.path.join(app_data_dir(), "window")
    try:
        os.makedirs(profile, exist_ok=True)
    except OSError:
        profile = os.path.join(tempfile.gettempdir(), APP_NAME + "-window")

    args = [
        browser,
        f"--app={url}",
        f"--window-size={WINDOW_SIZE}",
        f"--user-data-dir={profile}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-features=Translate,MediaRouter",
        "--disable-background-mode",
        "--disable-session-crashed-bubble",
    ]
    try:
        import subprocess
        kwargs = {}
        if sys.platform.startswith("win"):
            kwargs["creationflags"] = 0x00000008  # DETACHED_PROCESS
        proc = subprocess.Popen(args, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, **kwargs)
        log.info("app window started (pid %s) using %s", proc.pid, browser)
        return proc
    except Exception as exc:  # noqa: BLE001
        log.warning("could not start %s (%s); falling back to the default browser",
                    browser, exc)
        webbrowser.open(url)
        return None


# ------------------------------------------------------------------------ server
def start_server(port: int):
    """Start the Flask app on a werkzeug server we can shut down cleanly."""
    from server import app as flask_app
    from werkzeug.serving import make_server
    try:
        # Keep an eye on UDP 47808: name whoever holds it and take the port
        # back as soon as it is free.
        from server import start_port_watch
        start_port_watch()
    except Exception as exc:  # noqa: BLE001 - never block start-up on this
        log.warning("port watcher not started: %s", exc)

    httpd = make_server(HOST, port, flask_app, threaded=True)
    thread = threading.Thread(target=httpd.serve_forever,
                              name="bacpro-http", daemon=True)
    thread.start()
    return httpd, thread


def _stop_on_signals() -> None:
    """Treat a terminate request like Ctrl+C, so bacpro shuts down cleanly
    (friendly-bohr 6741c55).

    ``kill`` or a service manager sends SIGTERM; Ctrl+Break on a Windows
    console sends SIGBREAK.  Unhandled, the process died at once (exit -15),
    leaving a BBMD forwarding broadcasts to this PC and the serial port open.
    """
    import signal

    def stop(_signum, _frame):
        raise KeyboardInterrupt

    for name in ("SIGTERM", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            signal.signal(sig, stop)
        except (ValueError, OSError):   # not the main thread, or unsupported
            pass


def _close(httpd) -> None:
    """Stop serving, then let the building go: BBMD, MS/TP, Modbus."""
    try:
        httpd.shutdown()
    except Exception:  # noqa: BLE001
        pass
    try:
        from server import shutdown
        shutdown()
    except Exception as exc:  # noqa: BLE001
        log.warning("clean shutdown incomplete: %s", exc)


def main() -> int:
    parser = argparse.ArgumentParser(
        prog=APP_NAME, description="bacpro BACnet / Modbus commissioning console")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--no-browser", action="store_true", help="do not open a window")
    parser.add_argument("--headless", action="store_true",
                        help="serve only, no window (Ctrl+C to stop)")
    parser.add_argument("--keep-alive", action="store_true",
                        help="keep running after the window closes")
    parser.add_argument("--idle-timeout", type=float, default=180.0,
                        help="seconds without a page heartbeat before exiting "
                             "when the window process cannot be tracked")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    redirect_streams()
    setup_logging(args.verbose)
    install_excepthook()

    my_version = paths.app_version()
    found = identify(HOST, args.port)
    plan = startup_plan(found, my_version)
    if plan == "relocate":
        wanted = args.port
        plan, port, found = relocate(HOST, wanted, my_version)
        if plan is None:
            log.error("port %s is used by another program and none of the next "
                      "20 ports is free", wanted)
            _message_box(f"bacpro could not start: port {wanted} is used by another "
                         "program and none of the next 20 ports is free.\n\n"
                         f"Start bacpro with --port to choose one. Details:\n{LOG_PATH}",
                         0x10)
            return 1
        log.warning("port %s is used by another program; using %s instead", wanted, port)
        args.port = port
    url = f"http://{HOST}:{args.port}/"

    if plan == "reuse":
        log.info("%s %s already running on port %s - opening a window",
                 APP_NAME, my_version, args.port)
        if not (args.no_browser or args.headless):
            open_window(url)
        return 0
    if plan == "other-version":
        running = found.get("version") or "another version"
        log.warning("%s %s is already running on port %s; not starting %s beside it",
                    APP_NAME, running, args.port, my_version)
        if args.no_browser or args.headless:
            return 1
        _message_box(f"bacpro {running} is already running. It is opened now.\n\n"
                     f"To use {my_version}, close that bacpro first (it may be in the "
                     "middle of a write, so bacpro does not close it for you), then "
                     "start this one again.")
        open_window(url)
        return 0

    try:
        httpd, thread = start_server(args.port)
    except (Exception, SystemExit) as exc:  # noqa: BLE001
        # werkzeug answers a port it cannot bind with sys.exit(1) after
        # printing to stderr, which the windowed build does not have: without
        # catching SystemExit bacpro vanished with nothing in its log.
        trace = not isinstance(exc, SystemExit)
        if not trace:
            exc = OSError(f"TCP port {args.port} could not be opened (in use or reserved)")
        log.error("could not start the local service: %s. Another program may be "
                  "using the port: start bacpro with --port %s", exc, args.port + 1,
                  exc_info=trace)
        if not (args.no_browser or args.headless):   # a console run has the log
            _message_box(f"bacpro could not start its local service on port {args.port}."
                         f"\n\n{exc}\n\nAnother program may be using that port: start "
                         f"bacpro with --port {args.port + 1}. Details:\n{LOG_PATH}", 0x10)
        return 1

    _stop_on_signals()

    if not wait_for_server(HOST, args.port):
        log.error("service did not answer on %s", url)
        return 1
    log.info("%s listening on %s", APP_NAME, url)

    if args.no_browser or args.headless:
        log.info("running without a window - press Ctrl+C to stop")
        try:
            while thread.is_alive():
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
        _close(httpd)
        log.info("stopped")
        return 0

    window = open_window(url)
    exit_reason = "window closed"

    try:
        if args.keep_alive:
            exit_reason = "Ctrl+C"
            while thread.is_alive():
                time.sleep(0.5)
        elif window is not None:
            # The window process is ours alone: its exit means the user closed the app.
            while window.poll() is None:
                time.sleep(0.4)
            log.info("app window closed (exit code %s)", window.returncode)
        else:
            # No trackable window: fall back to the page heartbeat.
            from server import last_seen
            started = time.monotonic()
            while thread.is_alive():
                time.sleep(0.5)
                beat = last_seen()
                if beat:
                    if time.monotonic() - beat > args.idle_timeout:
                        exit_reason = "page closed"
                        break
                elif time.monotonic() - started > args.idle_timeout:
                    exit_reason = "no page connected"
                    break
    except KeyboardInterrupt:
        exit_reason = "stopped" if args.keep_alive else "stop requested"
        if window is not None and window.poll() is None:
            try:
                window.terminate()   # do not leave an orphaned app window
            except OSError:
                pass

    log.info("shutting down (%s)", exit_reason)
    _close(httpd)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
