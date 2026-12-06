"""UDP 47808 ownership: name the holder, close a stale bacpro, take the port back.

Only one program can own 47808, and only the owner hears an I-Am that a
controller *broadcasts* (many do), so a bacpro running on an ephemeral port
can miss controllers.  The watcher resolves the common cases without the
operator doing anything:

* it names the program that holds the port, so the warning is actionable;
* if that program is an older copy of bacpro left running, it closes it;
* the moment the port is free, bacpro moves onto it -- no restart.

It never touches any other program: stealing 47808 from a BMS server would
break the building, so a foreign owner is only ever reported.

The BACnet client is looked up through a callable on every use (see
``configure``), so the server -- or a test -- can swap it.
"""
from __future__ import annotations

import logging
import threading
import time

from bacnet import netinfo

log = logging.getLogger("bacpro.portwatch")

_GET_CLIENT = None


def configure(get_client) -> None:
    """Tell the watcher how to find the current BACnet client."""
    global _GET_CLIENT
    _GET_CLIENT = get_client


def _client():
    return _GET_CLIENT()

PORT_STATE: dict = {"owners": [], "closed": [], "reclaimed_at": None,
                    "checked_at": None}
_PORT_WATCH = {"thread": None}


def check_port() -> None:
    if not getattr(_client(), "bind_fallback", False):
        PORT_STATE["owners"] = []
        return
    if _client().reclaim_port():
        PORT_STATE.update(owners=[], reclaimed_at=time.time())
        return
    owners = netinfo.udp_port_owners(_client().port)
    PORT_STATE["owners"] = owners
    PORT_STATE["checked_at"] = time.time()
    closed_pids = {c["pid"] for c in PORT_STATE["closed"]}
    stale = [o for o in owners
             if netinfo.is_bacpro_process(o) and o["pid"] not in closed_pids]
    if not stale or netinfo.psutil is None:
        return
    for owner in stale:
        try:
            proc = netinfo.psutil.Process(owner["pid"])
            proc.terminate()
            try:
                proc.wait(timeout=4)
            except Exception:  # noqa: BLE001 - still exiting; the next pass retries
                pass
            PORT_STATE["closed"].append(dict(owner, at=time.time()))
            log.info("closed an older bacpro (pid %s) that was holding UDP %s",
                     owner["pid"], _client().port)
        except Exception as exc:  # noqa: BLE001 - access denied / already gone
            log.warning("could not close pid %s: %s", owner["pid"], exc)
    if _client().reclaim_port():
        PORT_STATE.update(owners=[], reclaimed_at=time.time())


def start_port_watch(interval: float = 3.0) -> None:
    """Start the background 47808 watcher (called by the desktop launcher)."""
    if _PORT_WATCH["thread"] is not None:
        return

    def loop():
        while True:
            try:
                check_port()
            except Exception:  # noqa: BLE001 - the watcher must never die
                pass
            time.sleep(interval)

    thread = threading.Thread(target=loop, name="bacpro-port-watch", daemon=True)
    _PORT_WATCH["thread"] = thread
    thread.start()


def port_sharers() -> list:
    """Other programs bound to UDP 47808 on this PC while bacpro also is.

    bacpro can hold 0.0.0.0:47808 while a BMS server holds <IP>:47808; both
    work, but replies a controller sends to 47808 reach the server, not us.
    Cached for 30 s: listing sockets is not free.
    """
    now = time.time()
    cached = PORT_STATE.get("sharers")
    if cached is not None and now - PORT_STATE.get("sharers_at", 0) < 30:
        return cached
    try:
        owners = netinfo.udp_port_owners(_client().port)
    except Exception:  # noqa: BLE001
        owners = []
    PORT_STATE["sharers"] = owners
    PORT_STATE["sharers_at"] = now
    return owners


def port_warning():
    if _client().local_port == _client().port:
        return None
    owners = PORT_STATE.get("owners") or []
    names = ", ".join(sorted({o["name"] for o in owners}))
    who = (f"{names} is using UDP {_client().port}" if names else
           f"Another program on this PC is using UDP {_client().port}")
    return (f"{who}, so bacpro is listening on port {_client().local_port}. "
            "Controllers that reply directly are still found, but ones that "
            "broadcast their I-Am can be missed. Close "
            f"{names or 'that program'} and bacpro switches to "
            f"{_client().port} by itself within a few seconds.")
