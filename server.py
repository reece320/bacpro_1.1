"""bacpro — local API + console for BACnet/IP and MS/TP commissioning."""
from __future__ import annotations

import ipaddress
import itertools
import json
import logging
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from concurrent.futures import TimeoutError as FuturesTimeout
from typing import Optional
from urllib.parse import urlsplit

from flask import Flask, Response, jsonify, request, send_from_directory

from bacnet import BacnetClient, BacnetSimulator, MstpClient, MstpTransport
from bacnet import encoding as enc
from bacnet import adapter_check, adapters, firewall, netinfo, rs485
from bacnet.mstp import choose_mac, probe_baud, survey_line
from bacnet.client import DEMO_PORT, BacnetError, BacnetTimeout, BacnetWriteUnconfirmed
from bacnet.constants import (
    ANALOG_TYPES, OBJECT_SHORT, OBJECT_TYPES, PROPERTIES, SEGMENTATION,
    SYSTEM_STATUS, VALUE_TYPES, VENDORS, unit_label,
)

import audit_log
import cov
import inventory as inv
import paths
import settings

APP_NAME = "bacpro"
APP_VERSION = paths.app_version()     # the VERSION file, the one source


def _data_dir() -> str:
    """Per-user writable directory (paths.data_dir, shared with run.py).

    ``BACPRO_DATA_DIR`` overrides it.  The test suite sets it to a throwaway
    folder (see testenv.py) so a test run never touches an operator's device
    inventory, settings, cached point lists or command log.
    """
    return paths.data_dir()


inv.configure(os.path.join(_data_dir(), "inventory.json"))
settings.configure(os.path.join(_data_dir(), "settings.json"))


def _static_dir() -> str:
    """Locate the bundled static assets both from source and from a PyInstaller exe."""
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        candidate = os.path.join(bundle, "static")
        if os.path.isdir(candidate):
            return candidate
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")


STATIC_DIR = _static_dir()

app = Flask(__name__, static_folder=STATIC_DIR, static_url_path="")


def _finite(value):
    """``value`` with every NaN or infinite float replaced by None."""
    if isinstance(value, float) and (value != value or value in (float("inf"), float("-inf"))):
        return None
    if isinstance(value, dict):
        return {key: _finite(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_finite(item) for item in value]
    return value


class _StrictJSON(app.json_provider_class):
    """Never send a bare NaN or Infinity: they are not JSON, and the console's
    JSON.parse refuses the whole reply (a controller with one failed sensor
    reporting NaN made its point list fail to load).  Such values go out as
    null; the display text names them ("NaN", "+Inf", "-Inf")."""

    def dumps(self, obj, **kwargs):
        kwargs.setdefault("allow_nan", False)
        try:
            return super().dumps(obj, **kwargs)
        except ValueError:
            return super().dumps(_finite(obj), **kwargs)


app.json = _StrictJSON(app)


_LOOPBACK_NAMES = {"127.0.0.1", "localhost", "::1"}


def _loopback_peer(peer) -> bool:
    """Is the TCP peer this machine?  (An empty peer is a test client.)"""
    if not peer:
        return True
    try:
        ip = ipaddress.ip_address(peer)
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    return bool(ip.is_loopback or (mapped is not None and mapped.is_loopback))


@app.before_request
def refuse_forged_requests():
    """Serve the local console only, never a request another web page forged.

    bacpro listens on loopback, but any page open in the technician's browser
    can still aim requests at 127.0.0.1:5001 -- a scan, a write to a live
    controller.  Two checks stop that:

    * Host must be a loopback name.  A DNS-rebinding page reaches this server
      under its own hostname and fails here.
    * An /api/ request may not come from another site.  Browsers label those
      ``Sec-Fetch-Site: cross-site`` and send an Origin that is not this
      server (``null`` from a sandboxed frame).  The console's own calls, a
      typed URL, curl and scripts send neither and pass.
    * Nor from another port on this machine: a page served by some other
      local dev server is ``same-site`` (ports do not count), and an <img>
      GET from it carries no Origin -- enough to start /api/discover, a
      network-wide Who-Is.  Only ``same-origin`` and ``none`` are the console.
    """
    try:
        hostname = urlsplit("//" + (request.host or "")).hostname
    except ValueError:
        hostname = None
    if hostname not in _LOOPBACK_NAMES:
        return jsonify({"error": "bacpro only answers on localhost"}), 403
    # The Host header is chosen by the client, so it proves nothing about
    # *where* the request came from: anyone on the site LAN could send
    # "Host: localhost" to a console bound to 0.0.0.0 (a --host mistake, a
    # port forward) and write to the building's controllers through this
    # laptop.  The peer address cannot be forged on a TCP connection.
    # (claude/safety-review-v1.9)
    if not _loopback_peer(request.remote_addr):
        return jsonify({"error": "bacpro only answers on localhost"}), 403
    if not request.path.startswith("/api/"):
        return None
    if request.headers.get("Sec-Fetch-Site") in ("cross-site", "same-site"):
        return jsonify({"error": "cross-site request refused"}), 403
    origin = request.headers.get("Origin")
    if origin is not None:
        try:
            same = urlsplit(origin).netloc.lower() == (request.host or "").lower()
        except ValueError:
            same = False
        if origin == "null" or not same:
            return jsonify({"error": "cross-origin request refused"}), 403
    return None


@app.before_request
def refuse_json_that_is_not_an_object():
    """Every /api/ body is a JSON object of named fields, or nothing.

    Handlers read ``request.get_json(silent=True) or {}`` and then
    ``body.get(...)``: a list, string or number used to crash them (500),
    and a handler that never reads its body went ahead and acted.

    The raw body is read with caching (so the handler can still read it) and
    parsed here with json, not get_json, so a handler that wants a JSON
    content type still gets ``None`` for any other.  Form bodies are left to
    form parsing, which needs the stream unread.
    """
    if (request.method not in ("POST", "PUT", "PATCH", "DELETE")
            or not request.path.startswith("/api/")
            or request.mimetype in ("multipart/form-data",
                                    "application/x-www-form-urlencoded")):
        return None
    raw = request.get_data(cache=True)
    if not raw:
        return None
    try:
        payload = json.loads(raw)
    except ValueError:
        return None                 # not JSON at all: the handler decides
    if not isinstance(payload, dict):
        return jsonify({"error": "The request body must be a JSON object of named "
                                 "fields. Nothing was done."}), 400
    return None


# The second line against script injection (vigilant 1.8.8): the page may run
# only bacpro's own script files, so markup a device slips into a property
# cannot execute even if a renderer forgets to escape it (N4).  The UI sets
# inline style attributes, which cannot run script, so styles may be inline.
# CSV and log exports are blob: downloads, which the policy does not govern.
CONTENT_SECURITY_POLICY = "; ".join([
    "default-src 'self'",
    "script-src 'self'",
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: blob:",
    "connect-src 'self'",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'none'",
])

SECURITY_HEADERS = {
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",              # no other page may frame the console
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
}


@app.after_request
def add_no_cache_headers(response):
    if request.path == "/" or request.path.endswith((".js", ".css", ".svg", ".html")):
        response.headers["Cache-Control"] = "no-store, max-age=0"
    for name, value in SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)
    return response


# ---------------------------------------------------------------------------
# Desktop launcher heartbeat
#
# run.py polls this to know whether a browser page is still showing the app.
# It is only a fallback: when bacpro launched its own Chromium app window it
# watches that process instead.
# ---------------------------------------------------------------------------
LAST_SEEN = {"time": 0.0}


def last_seen() -> float:
    """Timestamp of the last heartbeat from a browser page (0.0 = never)."""
    return LAST_SEEN["time"]


@app.route("/api/ping", methods=["GET", "POST"])
def api_ping():
    LAST_SEEN["time"] = time.monotonic()
    return jsonify({"ok": True, "app": APP_NAME, "version": APP_VERSION})


simulator = BacnetSimulator(DEMO_PORT)
# The demo network is NOT started automatically.  It used to be, and because
# the client also targeted 127.0.0.1 unconditionally, every scan on a real site
# came back with three simulated devices mixed in with the real controllers.
# A commissioning tool must never invent a device.  The demo starts only when
# the operator asks for it, and the client only targets loopback while it runs.
_SAVED_BACNET_PORT = settings.get("bacnet_port", settings.DEFAULT_BACNET_PORT)
ip_client = BacnetClient(port=_SAVED_BACNET_PORT, bacnet_port=_SAVED_BACNET_PORT,
                         demo_target=False, timeout=3.0)
# Every BACnet/IP request obeys the "Network load" setting (requests in flight
# per controller, per router, per routed controller); read at each request.
ip_client.pace_source = lambda: settings.get("net_pace", "balanced")
# Change-of-value updates for the points on screen, when the operator has
# turned them on.
COV = cov.CovManager(ip_client.subscribe_cov)
ip_client.cov_listener = COV.note

# ---------------------------------------------------------------------------
# UDP 47808 ownership (ported from claude/vigilant-pasteur-20dy6u, 041569a)
#
# Only one program can own 47808, and only the owner hears an I-Am that a
# controller *broadcasts*, so a bacpro running on an ephemeral port can miss
# controllers.  The watcher names the program that holds the port and moves
# bacpro onto it the moment it is free, without a restart.
#
# It never closes the holder.  The branch closed any process whose name began
# with "bacpro"; that also matches a third-party program such as "BACproxy"
# on a BMS server, and a second bacpro window may be part-way through a
# write.  The operator is told who holds the port and decides.
# ---------------------------------------------------------------------------
log = logging.getLogger("bacpro.server")
PORT_STATE: dict = {"owners": [], "reclaimed_at": None, "checked_at": None}
_PORT_WATCH = {"thread": None}


def _check_port() -> None:
    client = ip_client
    if not getattr(client, "bind_fallback", False):
        PORT_STATE["owners"] = []
        # bacpro holds the port; another program may hold it too, on a
        # specific address (a BMS server on this PC).  Then no request may
        # leave from bacpro's receiver (BacnetClient._send_plan).
        client.shared_receiver = bool(_port_sharers())
        return
    client.shared_receiver = False
    if client.reclaim_port():
        PORT_STATE.update(owners=[], reclaimed_at=time.time())
        return
    PORT_STATE["owners"] = netinfo.udp_port_owners(client.port)
    PORT_STATE["checked_at"] = time.time()


def start_port_watch(interval: float = 3.0) -> None:
    """Start the background 47808 watcher (called by the desktop launcher)."""
    if _PORT_WATCH["thread"] is not None:
        return

    def loop():
        while True:
            try:
                _check_port()
            except Exception:  # noqa: BLE001 - the watcher must never die
                log.debug("port watch pass failed", exc_info=True)
            time.sleep(interval)

    thread = threading.Thread(target=loop, name="bacpro-port-watch", daemon=True)
    _PORT_WATCH["thread"] = thread
    thread.start()


def _port_sharers() -> list:
    """Other programs bound to bacpro's BACnet port on this PC.

    bacpro can hold 0.0.0.0:47808 while a BMS server holds <IP>:47808: both
    work, but a controller that always replies to 47808 is answered to the
    server, not to bacpro.  Cached for 30 s: listing sockets is not free.
    (vigilant-pasteur 12ef110.)
    """
    now = time.monotonic()
    cached = PORT_STATE.get("sharers")
    if cached is not None and now - PORT_STATE.get("sharers_at", 0) < 30:
        return cached
    try:
        owners = netinfo.udp_port_owners(ip_client.port)
    except Exception:  # noqa: BLE001 - best effort
        owners = []
    PORT_STATE["sharers"] = owners
    PORT_STATE["sharers_at"] = now
    return owners


def _port_warning():
    client = ip_client
    if client.local_port == client.port:
        return None
    owners = PORT_STATE.get("owners") or []
    names = ", ".join(sorted({o["name"] for o in owners}))
    who = (f"{names} is using UDP {client.port}" if names else
           f"Another program on this PC is using UDP {client.port}")
    return (f"{who}, so bacpro is listening on port {client.local_port}. "
            "Controllers that reply to the request's source port are still "
            "found, and directed targets always work, but controllers that "
            "broadcast their I-Am can be missed. This is normal on the PC that "
            f"runs the BMS server. If you close {names or 'that program'}, "
            f"bacpro switches to {client.port} by itself within a few seconds.")


CACHE: dict[str, dict] = {}

# Points the operator has written or overridden this session, keyed by
# "<device key>/<type>:<instance>".  The table shows a badge on these so a
# manual override is visible at a glance, and it survives polling because it
# lives here rather than in the page.
WRITTEN: dict[str, dict] = {}

EXECUTOR = ThreadPoolExecutor(max_workers=32)

# ReadPropertyMultiple batches are independent requests.  Issuing them one at a
# time spends one full device round trip per batch, so a 3,000-point controller
# (~94 batches) costs 94 x RTT before the first row appears -- which is exactly
# the "loading device takes four minutes" report.  A dedicated pool overlaps
# those round trips, and a per-address semaphore stops one controller (or one
# router and everything behind it) from being flooded by its own walk.
BATCH_POOL = ThreadPoolExecutor(max_workers=32, thread_name_prefix="batch")

# Single ReadProperty requests -- the fallback for a device without RPM.  This
# pool only ever runs leaf work: nothing in it waits on another task.  That is
# the whole point.  The fallback used to be submitted to EXECUTOR from code that
# was itself running in EXECUTOR, so a site with ~32 controllers that answered
# Who-Is but ignored reads filled every thread with a caller waiting on work
# queued behind it.  The pool deadlocked for good and every later scan reported
# every device unreadable until the app was restarted.
READ_POOL = ThreadPoolExecutor(max_workers=32, thread_name_prefix="read")

DEVICE_CONCURRENCY = 8
_DEVICE_SEMS: dict[str, threading.Semaphore] = {}
_DEVICE_SEMS_GUARD = threading.Lock()


def _device_sem(key: str) -> threading.Semaphore:
    """Concurrency limit for one *address* (a controller, or a router).

    Keyed by address, not by device: every controller behind a BACnet router
    shares that router's buffers, so eight requests in flight is the honest
    limit for all of them together.
    """
    with _DEVICE_SEMS_GUARD:
        sem = _DEVICE_SEMS.get(key)
        if sem is None:
            sem = threading.Semaphore(DEVICE_CONCURRENCY)
            _DEVICE_SEMS[key] = sem
        return sem


class DeviceSilent(Exception):
    """The device stopped answering part-way through a sweep.

    Raised instead of returning a half-filled result, so a walk is not cached
    with missing names and a poll can say "showing last values" rather than
    paying a timeout for every remaining batch.  ``partial`` carries whatever
    did come back.
    """

    def __init__(self, key: str, partial=None):
        super().__init__(f"{key} stopped answering")
        self.key = key
        self.partial = partial or {}


# ---------------------------------------------------------------------------
# Liveness
#
# A device that has gone quiet (powered down, rebooting, unplugged) must cost
# one timeout per poll, not one per batch.  A 300-point controller that went
# offline after it was loaded used to make the next poll take 142 seconds and
# send ~4,000 requests: every batch retried, halved, then fell back to a single
# read per property.  The rule here is deliberately conservative so that a
# busy controller is never written off: silence needs at least two timed-out
# datagrams *and* two seconds with nothing at all heard from the device.  A
# reply of any kind -- data, an Error, a Reject -- is proof of life.
# ---------------------------------------------------------------------------
SILENT_AFTER = 2
SILENT_SECONDS = 2.0
_LIVENESS: dict[str, dict] = {}
_LIVENESS_GUARD = threading.Lock()
# Counts replies.  "Was anything heard after this mark?" compares counts, not
# clock readings: on Python 3.11 under Windows time.monotonic() moves in ~15.6 ms
# steps, so a reply and a sweep that started a few milliseconds later had the
# same timestamp and the sweep looked as if it had heard something.
_HEARD_COUNT = itertools.count(1)


def _heard(key: str) -> None:
    with _LIVENESS_GUARD:
        _LIVENESS[key] = {"misses": 0, "heard": time.monotonic(),
                          "seq": next(_HEARD_COUNT)}


def _missed(key: str, count: int = 1) -> None:
    with _LIVENESS_GUARD:
        entry = _LIVENESS.setdefault(key, {"misses": 0, "heard": 0.0})
        entry["misses"] += max(1, count)
    # The next request waits longer: a timeout may only mean the device has
    # slowed down past a timeout learned when it was fast.
    inv.note_timeout(key)


def liveness_mark(key: str) -> tuple:
    """Snapshot to pass to ``silent_since`` once a sweep has finished."""
    with _LIVENESS_GUARD:
        entry = _LIVENESS.get(key) or {"misses": 0, "heard": 0.0}
        return (time.monotonic(), entry["misses"], entry.get("seq", 0))


def silent_since(key: str, mark: tuple) -> bool:
    """Did a sweep that started at *mark* hear nothing, and time out at least once?

    The console's "showing last values" flag must not depend on how long the
    sweep happened to take.  ``device_silent`` needs two seconds of silence,
    and an offline poll that gives up quickly (as it should) used to finish
    inside those two seconds and report every timed-out value as fresh.
    """
    _started, misses, seq = mark
    with _LIVENESS_GUARD:
        entry = _LIVENESS.get(key)
        if not entry:
            return False
        return entry.get("seq", 0) == seq and entry["misses"] > misses


def device_silent(key: str) -> bool:
    """Has this device stopped answering?  See the liveness note above."""
    with _LIVENESS_GUARD:
        entry = _LIVENESS.get(key)
        if not entry:
            return False
        return (entry["misses"] >= SILENT_AFTER
                and time.monotonic() - entry["heard"] >= SILENT_SECONDS)


def _parallel_read_many(address, groups, key: str, device=None,
                        probe: bool = True) -> dict:
    """Run independent RPM spec-groups concurrently and merge the results.

    ``groups`` is a list of ``read_many`` spec lists.  Each group becomes one
    request; up to ``DEVICE_CONCURRENCY`` of them are in flight per address.
    Partial results are kept: a single lost datagram must not throw away the
    rest of a controller's object list.  ``key`` is the device key (see
    ``_dev_key``).  ``probe=False`` skips the serial first request when the
    caller has just sent one itself.

    Raises ``DeviceSilent`` when the device stops answering: the remaining
    groups are skipped instead of each paying a timeout.
    """
    groups = [g for g in groups if g]
    if not groups:
        return {}
    if len(groups) == 1:
        data = read_many(address, groups[0], device=device)
        if not data and device_silent(key):
            raise DeviceSilent(key)
        return data

    sem = _device_sem(_addr_key(address))
    errors: list[Exception] = []
    merged: dict = {}

    # Probe with the first group on its own.  If the device rejects that width,
    # the halving path learns the real limit here -- once -- instead of every
    # concurrent group paying the same reject-and-halve.  On a 3,000-point
    # controller that is the difference between one wasted request and dozens.
    remaining = list(groups)
    quiet = False
    if probe:
        first = remaining.pop(0)
        mark = liveness_mark(key)
        try:
            merged.update(read_many(address, first, device=device))
        except Exception as exc:  # noqa: BLE001 - the probe is best-effort
            errors.append(exc)
        if not merged and device_silent(key):
            raise DeviceSilent(key)
        # The probe heard nothing at all, but the device is not yet "silent"
        # (that needs two seconds with nothing heard).  Fanning the rest out
        # in parallel then sent every group, with its retries, to a
        # controller that had gone offline: ~45 datagrams for 300 points.
        # Go one group at a time instead, each only while the device is not
        # silent; a controller that was only busy is still read in full.
        quiet = not merged and silent_since(key, mark)
    width = _effective_width(key, max((len(p) for _, _, p in remaining[0]),
                                      default=1)) if remaining else 1
    learned = _learned_size(f"{key}|{width}")
    if learned and remaining and learned < len(remaining[0]):
        flat = [spec for group in remaining for spec in group]
        remaining = [flat[i:i + learned] for i in range(0, len(flat), learned)]

    skipped = {"n": 0}

    def work(group):
        with sem:
            if device_silent(key):
                skipped["n"] += 1
                return {}
            return read_many(address, group, device=device)

    if quiet:
        for index, group in enumerate(remaining):
            try:
                got = work(group)
            except Exception as exc:  # noqa: BLE001 - keep the batches that worked
                errors.append(exc)
                continue
            merged.update(got)
            if got and index + 1 < len(remaining):
                # It answers again: the rest can go in parallel as usual.
                futures = [BATCH_POOL.submit(work, g) for g in remaining[index + 1:]]
                for future in as_completed(futures):
                    try:
                        merged.update(future.result())
                    except Exception as exc:  # noqa: BLE001
                        errors.append(exc)
                break
    else:
        futures = [BATCH_POOL.submit(work, group) for group in remaining]
        for future in as_completed(futures):
            try:
                merged.update(future.result())
            except Exception as exc:  # noqa: BLE001 - keep the batches that worked
                errors.append(exc)
    if device_silent(key) and (skipped["n"] or not merged):
        raise DeviceSilent(key, merged)
    if not merged and errors:
        raise errors[0]
    return merged


def _read_indexed_parallel(address, inst: int, prop: int, indices, batch_size: int,
                           key: str, device=None) -> dict:
    """Read many array indices of one property concurrently.

    Used for the object list.  The result is keyed by array index, not by
    object, because every batch addresses the same Device object.  Raises
    ``DeviceSilent`` if the device stops answering, so a walk never caches an
    object list with holes in it.
    """
    indices = list(indices)
    if not indices:
        return {}
    sem = _device_sem(_addr_key(address))
    if device is None:
        device = inst
    dev = _dev_key(address, device)

    def work(chunk):
        with sem:
            if device_silent(dev):
                raise DeviceSilent(dev)
            return read_props(address, 8, inst,
                              [(prop, index) for index in chunk], timeout=None,
                              device=device)

    out: dict = {}
    silent = False
    futures = [BATCH_POOL.submit(work, chunk)
               for chunk in _batches(indices, batch_size)]
    for future in as_completed(futures):
        try:
            values = future.result()
        except DeviceSilent:
            silent = True
            continue
        except Exception:  # noqa: BLE001 - a lost batch is a gap, not a failure
            continue
        for (pid, index), value in values.items():
            if pid == prop:
                out[index] = value
    if silent or (device_silent(dev) and len(out) < len(indices)):
        raise DeviceSilent(dev, out)
    return out

# Largest RPM spec count a device has actually accepted, learned when a
# request is rejected and the halves succeed.  Without this, a controller with
# a small APDU pays a reject-and-halve on *every* batch of every walk: on a
# 2,000-point device that is ~60 batches x 3 doomed requests per poll.
#
# Keyed per device ("<kind>:<addr>/<instance>|<width>"), never per address: the
# controllers behind one router are different products, and the smallest limit
# any of them reported used to apply to all of them.  Entries expire after an
# hour so a value learned under bad conditions -- or carried in a disk cache
# from an older build -- cannot slow a controller down for a week.
LEARNED_BATCH: dict = {}             # "<device>|<width>" -> max specs that worked
LEARNED_AT: dict = {}                # same keys -> when it was learned
LEARN_TTL = 3600.0

# Most properties per object a device accepts in one RPM request.  Plenty of
# controllers implement RPM but reject a request asking for more than two or
# three properties of the same object.  Narrowing the request is the fix; the
# old code halved the *object* count instead, ran out of halves and demoted the
# device to single reads for the whole session (an 8 s open, 3,000 requests per
# poll, on a device that answers a narrow RPM in 0.4 s).
LEARNED_WIDTH: dict = {}             # "<device>" -> max properties per object

# Max-APDU-Length-Accepted per device, from its I-Am or its Device object.  The
# I-Am list in the client is cleared by every Who-Is and only knows addresses,
# so it could not size requests for a routed device or after a rescan.
MAX_APDU: dict = {}                  # "<device>" -> octets


def _set_learned(lkey: str, size: int) -> None:
    LEARNED_BATCH[lkey] = int(size)
    LEARNED_AT[lkey] = time.monotonic()


def _learned_size(lkey: str):
    """The learned batch for ``"<device>|<width>"``, or None (expired/unknown)."""
    size = LEARNED_BATCH.get(lkey)
    if size is None:
        return None
    at = LEARNED_AT.setdefault(lkey, time.monotonic())
    if time.monotonic() - at > LEARN_TTL:
        LEARNED_BATCH.pop(lkey, None)
        LEARNED_AT.pop(lkey, None)
        return None
    return size


def _effective_width(key: str, width: int) -> int:
    """Properties per object a request will actually carry for this device."""
    limit = LEARNED_WIDTH.get(key)
    return min(width, limit) if limit else width


def _learn_width(key: str, width: int) -> None:
    """Remember that this device needs requests of at most ``width`` properties
    per object, and drop batch sizes learned for wider requests: those were
    learned from rejects that were about width, not about size."""
    width = max(1, int(width))
    if LEARNED_WIDTH.get(key, width + 1) <= width:
        return
    LEARNED_WIDTH[key] = width
    prefix = key + "|"
    for lkey in [k for k in list(LEARNED_BATCH) if k.startswith(prefix)]:
        try:
            if int(lkey[len(prefix):]) > width:
                LEARNED_BATCH.pop(lkey, None)
                LEARNED_AT.pop(lkey, None)
        except ValueError:
            continue


def _note_max_apdu(key: str, value) -> None:
    """Record a device's max APDU.  Values under 50 octets are not legal BACnet
    (the minimum is 50) and are ignored rather than trusted."""
    try:
        value = int(value)
    except (TypeError, ValueError):
        return
    if 50 <= value <= 65535:
        MAX_APDU[key] = value

# Approximate encoded size of one property in a ReadPropertyMultiple *reply*.
# The reply is what has to fit in the device's APDU, and the cost varies hugely
# by property: a REAL is five bytes, an object-name or description is up to
# forty.  Sizing every property at the same eight bytes over-filled the request
# for metadata (names and descriptions) and under-filled it for values, which
# cost a reject-and-halve on every batch of every walk.
_PROP_COST = {
    77: 26,    # object-name      (character string, typically 10-30 bytes)
    28: 26,    # description      (character string)
    85: 8,     # present-value    (REAL / enumerated / unsigned)
    111: 6,    # status-flags     (3-4 bits)
    117: 6,    # units            (enumerated)
    74: 6,     # number-of-states (unsigned)
    110: 10,   # state-text       (character string, one per request entry)
}
_DEFAULT_PROP_COST = 10
# One State_Text entry in a reply: property and array index (4-5 octets), the
# value's opening and closing tags (2), the string's own header (2-3) and a
# label of up to about 16 characters.
_STATE_TEXT_COST = 26


def _prop_cost(prop) -> int:
    pid = prop[0] if isinstance(prop, (tuple, list)) else prop
    return _PROP_COST.get(pid, _DEFAULT_PROP_COST)


def _apdu_batch_size(address, props, cap: int = 64, device=None) -> int:
    """Objects per ReadPropertyMultiple request, sized to the device's APDU.

    ``props`` is the property list every object in the request asks for (an int
    is accepted for backwards compatibility and treated as that many generic
    properties).  The batch is sized from the *reply*: the request is a handful
    of bytes per property, but the response carries every value, and it is the
    response that must fit in the device's Max APDU Length Accepted.

    Getting this wrong is expensive in both directions.  Too small means extra
    round trips on every poll; too large means a Reject and a halving cascade
    on every batch of every walk.  A controller that has actually rejected a
    size is remembered in ``LEARNED_BATCH`` (and persisted with the device
    cache), so the cost is paid once per device, not once per batch.
    """
    if isinstance(props, int):
        props = [None] * max(1, props)
    props = list(props) or [None]
    max_apdu = _max_apdu_for(address, device)
    try:
        key = _dev_key(address, device)
    except Exception:  # noqa: BLE001
        key = ""

    # A device that takes only a few properties per object gets its request in
    # passes; size each pass from its widest (most expensive) properties.
    width = _effective_width(key, len(props))
    costs = sorted((_prop_cost(p) for p in props), reverse=True)[:width]
    per_object = 12 + sum(costs)                       # 12 = object id + framing
    size = (max_apdu - 32) // per_object

    learned = _learned_size(f"{key}|{width}")
    if learned:
        size = min(size, learned)
    floor = 4 if max_apdu >= 480 else 1
    return max(floor, min(cap, size))


def _max_apdu_for(address, device=None) -> int:
    """The largest reply this device sends, as far as bacpro knows."""
    # BACnet/IP Annex J mandates 1476 bytes, so that is the honest default for  [clause not verified]
    # a device we have not discovered (loading by address never sees an I-Am).
    # MS/TP and the smaller B-ASC boxes advertise less; once we have heard the
    # device say so (I-Am or its Device object) the batch is sized to fit.
    try:
        kind, addr = resolve_address(address)
    except Exception:  # noqa: BLE001
        kind, addr = "ip", ""
    try:
        key = _dev_key(address, device)
    except Exception:  # noqa: BLE001
        key = f"{kind}:{addr}"
    max_apdu = MAX_APDU.get(key)
    if max_apdu is None and kind == "ip":
        try:
            for iam in ip_client.iams():
                if iam.get("address") != addr[0] or iam.get("port") != addr[1]:
                    continue
                if device is not None and iam.get("device_instance") != device:
                    continue
                value = int(iam.get("max_apdu") or 0)
                if value >= 50:
                    max_apdu = value
                break
        except Exception:  # noqa: BLE001 - fall back to the default
            pass
    if max_apdu is None:
        max_apdu = 480 if kind == "mstp" else 1476
    return max_apdu


# One object-list walk per device at a time.  The console polls /api/device
# every few seconds; on a large controller the first walk can still be running
# when the next poll arrives, and without this guard the second poll starts a
# second full walk.  The two then compete for the same device's request queue,
# each making the other slower, and the UI sits on "Loading device..." until
# one of them finally gives up.  A poll that arrives mid-walk now waits for the
# walk in progress and reuses its result.
_LOAD_LOCKS: dict[str, threading.Lock] = {}
_LOAD_LOCKS_GUARD = threading.Lock()


def _load_lock(key: str) -> threading.Lock:
    with _LOAD_LOCKS_GUARD:
        lock = _LOAD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _LOAD_LOCKS[key] = lock
        return lock


# The command log (audit_log.py): kept on disk in the data folder so the record
# of what was written to the plant survives a restart.  AUDIT is its in-memory
# list, newest last.
audit_log.configure(os.path.join(_data_dir(), "audit.jsonl"))
AUDIT: list[dict] = audit_log.entries()

MSTP = {
    "transport": None,
    "client": None,
    "port": None,
    "baud": None,
    "mac": None,
    "max_master": None,
    "max_info_frames": None,
    "adapter": None,
    "auto_baud": None,
    "connected": False,
    "error": None,
}
MSTP_LOCK = threading.Lock()
MSTP_OWNER = "MS/TP"


# ---------------------------------------------------------------------------
# Transport abstraction: an address is either (host, port) or an MS/TP MAC int
# ---------------------------------------------------------------------------
def mstp_connected() -> bool:
    transport = MSTP["transport"]
    return bool(MSTP["connected"] and transport
                and getattr(transport, "running", True))


def scan_uses_mstp(transport: str) -> bool:
    """Whether a scan with this transport setting runs over MS/TP."""
    return transport == "mstp" or (transport == "auto" and mstp_connected())


MSTP_TARGETS_ERROR = ("Device IP applies to BACnet/IP scans, but this scan would run "
                      "over MS/TP. Clear Device IP, or scan with transport=ip.")


def _mstp_mac(raw) -> int:
    """An MS/TP station address as typed: 0-254, never wrapped.

    The frame carries it in one octet; 258 would reach MAC 2, another
    controller.  255 is the broadcast address: every station would act on a
    write and none can confirm it.
    """
    text = str(raw).strip()
    if isinstance(raw, bool) or not text.isdigit():
        raise ValueError(f"MS/TP station address must be a whole number 0-254, got {raw!r}")
    mac = int(text)
    if mac > 254:
        raise ValueError(f"MS/TP station address must be 0-254, got {mac}"
                         + (" (255 is the broadcast address)" if mac == 255 else ""))
    return mac


def _ip_port(raw) -> int:
    """A UDP port typed in an address: 1-65535, whole digits only."""
    text = str(raw).strip()
    if isinstance(raw, bool) or not text.isdigit() or not 1 <= int(text) <= 65535:
        raise ValueError(f"the UDP port must be 1-65535, got {raw!r}")
    return int(text)


def resolve_address(value) -> tuple:
    """Return (kind, address) where kind is 'ip' or 'mstp'."""
    if isinstance(value, int) and not isinstance(value, bool):
        return "mstp", _mstp_mac(value)
    if isinstance(value, (tuple, list)) and len(value) == 2:
        return "ip", (str(value[0]), _ip_port(value[1]))
    text = str(value or "").strip()
    if text.lower().startswith("mstp:"):
        return "mstp", _mstp_mac(text.split(":", 1)[1])
    if text.isdigit() and mstp_connected():
        return "mstp", _mstp_mac(text)
    return "ip", parse_address(text)


def parse_address(value: str) -> tuple[str, int]:
    value = (value or "").strip()
    if not value:
        raise ValueError("address is required")
    if ":" in value:
        host, port = value.rsplit(":", 1)
        return host, _ip_port(port)
    # No port typed: the site's BACnet/IP UDP port (Settings, 47808 unless set).
    return value, ip_client.bacnet_port


MAX_DEVICE_INSTANCE = 4194302
DEFAULT_WRITE_PRIORITY = 8          # ASHRAE 135 Table 19-1: manual operator  [clause not verified]
LIFE_SAFETY_PRIORITIES = (1, 2)     # Table 19-1: manual / automatic life safety  [clause not verified]
# Clause 19.2 / Table 19-1: priority 6 is the device's own minimum on/off  [clause not verified]
# slot.  The device writes it itself to hold a binary output for its minimum
# time; an operator command there, or a NULL that releases it, defeats the
# equipment protection.  Refused for writes and relinquishes alike.
RESERVED_PRIORITY = 6


def instance_ranges_error(raw: str) -> Optional[str]:
    """Why a Device ID filter cannot be used as typed, or None if it can
    (friendly-bohr 6741c55).

    parse_instance_ranges below skips what it cannot read and clamps what is
    out of range, which is right for a saved setting but wrong for a scan:
    "1001,abc" scanned 1001 alone, "99999999" scanned device 4194302 and "-5"
    scanned device 0, each without a word.  A scan refuses the filter
    instead and names the part it could not use.  A range that runs past the
    top ("1001-9999999") still means "to the end" and is accepted.
    """
    hint = f" Use a device ID (0-{MAX_DEVICE_INSTANCE}) or a range such as 1001-1050."
    for part in (raw or "").replace(";", ",").split(","):
        chunk = part.strip()
        if not chunk:
            continue
        text = chunk.replace("..", "-").replace(":", "-")
        low_text, dash, high_text = text.partition("-")
        try:
            if dash and low_text.strip() and high_text.strip():
                low, high = int(low_text.strip()), int(high_text.strip())
                if min(low, high) < 0 or min(low, high) > MAX_DEVICE_INSTANCE:
                    return f"'{chunk}' starts outside the device ID range." + hint
            else:
                value = int(text)
                if not 0 <= value <= MAX_DEVICE_INSTANCE:
                    return f"'{chunk}' is not a valid device ID." + hint
        except ValueError:
            return f"'{chunk}' is not a device ID or range." + hint
    return None


def parse_instance_ranges(raw: str) -> list[tuple[int, int]]:
    """Parse a device-instance selector into inclusive (low, high) ranges.

    Accepts a single id ("1001"), a range ("1001-1050", "1001..1050" or
    "1001:1050") and any comma/semicolon separated mixture of the two.
    Order is normalised, values are clamped to the BACnet instance space and
    overlapping ranges are merged so one Who-Is per range is enough.
    """
    ranges: list[tuple[int, int]] = []
    for chunk in (raw or "").replace(";", ",").split(","):
        chunk = chunk.strip().replace("..", "-")
        if not chunk:
            continue
        if ":" in chunk:
            chunk = chunk.replace(":", "-")
        if "-" in chunk:
            low_text, _, high_text = chunk.partition("-")
            if not low_text.strip() or not high_text.strip():
                # A lone "-5" is a single (invalid, clamped) id, not a range.
                try:
                    low = high = int(chunk)
                except ValueError:
                    continue
            else:
                try:
                    low, high = int(low_text.strip()), int(high_text.strip())
                except ValueError:
                    continue
        else:
            try:
                low = high = int(chunk)
            except ValueError:
                continue
        low = max(0, min(low, MAX_DEVICE_INSTANCE))
        high = max(0, min(high, MAX_DEVICE_INSTANCE))
        if high < low:
            low, high = high, low
        ranges.append((low, high))
    if not ranges:
        return []
    ranges.sort()
    merged = [list(ranges[0])]
    for low, high in ranges[1:]:
        if low <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], high)
        else:
            merged.append([low, high])
    return [(low, high) for low, high in merged]


def instance_in_ranges(instance, ranges) -> bool:
    if not ranges:
        return True
    try:
        value = int(instance)
    except (TypeError, ValueError):
        return False
    return any(low <= value <= high for low, high in ranges)


MAX_TARGET_HOSTS = 1024


def bacnet_port() -> int:
    """The BACnet/IP UDP port in use: what an address typed without a port
    means, and where Who-Is broadcasts go (the "BACnet/IP UDP port" setting)."""
    return ip_client.bacnet_port


def _target_chunks(raw: str) -> list[str]:
    """Split the Device IP box exactly the way the console does.

    Commas, semicolons and any whitespace separate entries (a list pasted from
    a spreadsheet arrives tab-separated), and spaces around a range dash are
    dropped so ``10.0.0.1 - 10.0.0.5`` is one range rather than three entries.
    """
    text = re.sub(r"\s*-\s*", "-", raw or "")
    return [chunk for chunk in re.split(r"[\s,;]+", text) if chunk]


def _target_port(raw: str) -> int:
    port = int(raw)
    if not 1 <= port <= 65535:
        raise ValueError(f"port {port} is out of range")
    return port


def _expand_target(chunk: str) -> list[tuple[str, int]]:
    """One typed target -> the addresses it names.

    Accepts ``192.168.1.10``, ``192.168.1.10:47809``, a last-octet range
    ``192.168.1.10-20``, a full range ``192.168.1.10-192.168.1.20`` and a CIDR
    block ``192.168.1.0/24``.  A range or block is capped so a typo cannot turn
    into a sweep of a /8.  IPv4 only: every bacpro socket is AF_INET, so an
    IPv6 target could never be sent.
    """
    chunk = chunk.strip()
    port = bacnet_port()
    # A port suffix only makes sense on a single host or a range.
    if chunk.count(":") == 1 and "/" not in chunk:
        chunk, raw_port = chunk.rsplit(":", 1)
        port = _target_port(raw_port)
    if "/" in chunk:
        net = ipaddress.IPv4Network(chunk, strict=False)
        # hosts() is lazy -- keep it that way.  list() of a /8 is 16 million
        # objects, and of a /0 exhausts memory before the cap is ever applied.
        hosts = (list(itertools.islice(net.hosts(), MAX_TARGET_HOSTS))
                 or [net.network_address])
        return [(str(h), port) for h in hosts]
    if "-" in chunk:
        left, right = chunk.split("-", 1)
        first = ipaddress.IPv4Address(left)
        if "." in right:
            last = ipaddress.IPv4Address(right)
        else:
            last = ipaddress.IPv4Address(".".join(left.split(".")[:3] + [right]))
        lo, hi = sorted((int(first), int(last)))
        hi = min(hi, lo + MAX_TARGET_HOSTS - 1)
        return [(str(ipaddress.IPv4Address(n)), port) for n in range(lo, hi + 1)]
    host = ipaddress.IPv4Address(chunk)     # reject typos rather than send to them
    return [(str(host), port)]


def parse_targets(raw: str) -> list[tuple[str, int]]:
    targets: list[tuple[str, int]] = []
    for chunk in _target_chunks(raw):
        try:
            expanded = _expand_target(chunk)
        except ValueError:
            continue
        for item in expanded:
            if item not in targets:
                targets.append(item)
            if len(targets) >= MAX_TARGET_HOSTS:
                return targets
    return targets


def bad_targets(raw: str) -> list[str]:
    """The typed targets that are not an address, range or block."""
    bad = []
    for chunk in _target_chunks(raw):
        try:
            _expand_target(chunk)
        except ValueError:
            bad.append(chunk)
    return bad


def targets_error(raw: str) -> Optional[str]:
    """The message for a Device IP box that must not be scanned, else None."""
    typos = bad_targets(raw)
    if not typos:
        return None
    return (f"'{typos[0]}' is not an IP address. Use 192.168.1.10, "
            "192.168.1.10-20 or 192.168.1.0/24.")


def _is_broadcast_target(host: str) -> bool:
    return host == "255.255.255.255" or host.endswith(".255")


def targeted_by_ip(targets) -> bool:
    """True when the operator named devices, not broadcast domains.

    A directed broadcast (``10.0.5.255``) is still a broadcast: it should find
    everything on that subnet.  Plain host addresses mean "only these".

    This judges an already-expanded list, so it cannot tell a typed broadcast
    from an ordinary host that ends in .255 (10.0.0.255 inside 10.0.0.0/23).
    When the typed text is available, use ``scan_by_ip`` instead.
    """
    return bool(targets) and not any(_is_broadcast_target(h) for h, _ in targets)


def _typed_broadcast(chunk: str, local_broadcasts) -> bool:
    """A single typed address that names a broadcast domain, not a device.

    Only a lone address can be a broadcast.  An address produced by expanding a
    range or block is a device: 10.0.0.255 is an ordinary host in 10.0.0.0/23.
    A local subnet's real broadcast (192.168.1.127 on a /25) counts even though
    it does not end in .255.
    """
    host = chunk.split(":", 1)[0]
    if "-" in host or "/" in host:
        return False
    return _is_broadcast_target(host) or host in local_broadcasts


def scan_by_ip(raw: str, targets) -> bool:
    """True when the typed Device IP text names devices, not broadcast domains."""
    if not targets:
        return False
    local = set(netinfo.directed_broadcasts())
    return not any(_typed_broadcast(chunk, local) for chunk in _target_chunks(raw))


def filter_to_targets(found, targets, by_ip: Optional[bool] = None):
    """Keep only the I-Ams that came from one of the named addresses.

    A device behind a router at a named IP answers from the router's address,
    so ARCNET and MS/TP controllers behind that router are kept as well.  A
    bare address accepts a reply from any source port; an explicit ``:port``
    must match.  Typing both forms of one host keeps both.
    """
    if by_ip is None:
        by_ip = targeted_by_ip(targets)
    if not by_ip:
        return found
    wanted = set(targets)
    default = bacnet_port()
    any_port = {h for h, p in targets if p == default}
    kept = []
    for iam in found:
        raw = iam.get("address")
        host = raw[0] if isinstance(raw, (tuple, list)) else raw
        port = iam.get("port", default)
        if host in any_port or (host, port) in wanted:
            kept.append(iam)
    return kept


RPM_UNSUPPORTED: set = set()      # devices that answered "no such service"
# A device is only demoted to single reads after it has *rejected or aborted*
# the RPM service twice in a row.  A lost datagram, a malformed reply or a
# send error used to demote it on the first hiccup, and from then on every
# point cost one round trip each -- which is what made a load that started
# fast suddenly take minutes.
RPM_STRIKES: dict = {}
RPM_STRIKE_LIMIT = 2


def _rpm_rejected(exc: Exception) -> bool:
    """Did the device itself refuse the ReadPropertyMultiple service?

    An Error-PDU (it carries an error class) is judged by its class, not its
    words: class *services* is about the request itself; any other class
    (object, property, ...) is about what was asked for -- an object deleted
    since the object list was read -- and says nothing about RPM.  Word
    matching made "unknown-object" and code names such as
    "unsupported-object-type" or "abort-..." count as refusals of RPM.
    """
    error_class = getattr(exc, "error_class", None)
    if error_class is not None:
        return error_class == 5                  # services
    msg = str(exc).lower()
    return any(word in msg for word in
               ("reject", "abort", "unsupported", "not implemented",
                "no such service", "service not supported"))


def _rpm_service_missing(exc: Exception) -> bool:
    """Is this a definitive "I do not implement RPM" rather than "too big"?

    A Reject with *unrecognized-service* (or an Abort saying the service is not
    implemented) is final: the device will never answer RPM, so waiting for a
    second strike just burns two timeouts on every load.  A Reject for
    *too-many-arguments* or an oversized APDU is different -- halving the batch
    usually recovers it, and demoting the device would be a big loss.
    """
    msg = str(exc).lower()
    if "reason 9" in msg or "unrecognized-service" in msg:
        return True
    return any(word in msg for word in
               ("unrecognized", "not implemented", "no such service",
                "service not supported", "unsupported service"))


def _rpm_failed(key: str, exc: Exception) -> bool:
    """Record a failure; return True if the device should be demoted."""
    if not _rpm_rejected(exc):
        return False
    if _rpm_service_missing(exc):
        # Definitive.  Demote now instead of paying another timeout.
        RPM_STRIKES[key] = RPM_STRIKE_LIMIT
        return True
    strikes = RPM_STRIKES.get(key, 0) + 1
    RPM_STRIKES[key] = strikes
    return strikes >= RPM_STRIKE_LIMIT


def _rpm_ok(key: str) -> None:
    RPM_STRIKES.pop(key, None)
    RPM_WORKS.add(key)


# Devices that have answered at least one ReadPropertyMultiple this session.
RPM_WORKS: set = set()


def _answered(exc: Exception) -> bool:
    """Does this failure prove the device is alive (it sent *something*)?"""
    if isinstance(exc, BacnetTimeout):
        return False
    return isinstance(exc, BacnetError) and "send failed" not in str(exc).lower()


def _learn_batch(key: str, specs, size: int) -> None:
    """Remember that *size* specs is the most this device accepted for a
    request of this width, so the next batch starts there instead of paying
    another reject-and-halve."""
    width = max((len(p) for _, _, p in specs), default=1)
    lkey = f"{key}|{width}"
    prev = _learned_size(lkey)
    if prev is None or size < prev:
        _set_learned(lkey, max(1, int(size)))


# The largest request (spec count, per device and width) that has actually
# been answered.  A request no bigger than that which times out was not too big
# for the device -- the device is simply not answering -- so it is not halved,
# not fanned out to single reads, and nothing is "learned" from it.  Learning
# from timeouts is what made a 15-second outage shrink a device's batch from 48
# to 6 objects for good (and the disk cache carried it into the next week).
_GOOD_BATCH: dict = {}


def _note_good(key: str, specs) -> None:
    width = max((len(p) for _, _, p in specs), default=1)
    lkey = f"{key}|{width}"
    if len(specs) > _GOOD_BATCH.get(lkey, 0):
        _GOOD_BATCH[lkey] = len(specs)


def _halve_and_retry(address, specs, timeout, out, key, size=None,
                     device=None, learn: bool = True, deadline=None) -> dict:
    """Split an over-large RPM request in half and read both halves.

    ``learn=False`` is the timeout case: a dropped reply *may* have been too
    big, but only the halves answering proves it.  Nothing is learned unless
    they do, and the second half is skipped if the device has gone silent.
    """
    half = len(specs) // 2
    if learn:
        _learn_batch(key, specs, size if size is not None else half)
    first = read_many(address, specs[:half], timeout, device=device,
                      deadline=deadline)
    out.update(first)
    if not first and device_silent(key):
        return out
    second = read_many(address, specs[half:], timeout, device=device,
                       deadline=deadline)
    out.update(second)
    if not learn and (first or second):
        _learn_batch(key, specs, half)
    return out


# Devices that implement RPM but reject a request asking for several properties
# per object.  Asking for name+description+present-value+status-flags+units in
# one request is twice as fast, but a controller that refuses the wider request
# must be walked with metadata only -- otherwise every point comes back
# nameless, valueless and unitless, which is exactly what 1.4.0 shipped.
MERGED_UNSUPPORTED: set = set()


def _addr_key(address) -> str:
    """Key for one address: a controller, or a router and everything behind it."""
    kind, addr = resolve_address(address)
    return f"{kind}:{addr}"


def _dev_key(address, device=None) -> str:
    """Key for one *device*: what it supports, how fast it answers, whether it
    is quarantined.

    An address is not a device.  Every controller behind a BACnet router
    answers from the router's IP, so keying these facts by address made one
    B-ASC controller demote all its neighbours to single reads and one dead
    controller quarantine every healthy one on the same router.  The format
    matches the object-list cache key, ``"<kind>:<addr>/<instance>"``.
    """
    base = _addr_key(address)
    if device is None:
        return base
    try:
        return f"{base}/{int(device)}"
    except (TypeError, ValueError):
        return base


def _round_trip(kind: str, started: float) -> float:
    """What the read that just ended took on the wire, for the adaptive timeout.

    Over IP that is the client's send-to-reply time for the request that was
    answered (BacnetClient.last_round_trip).  Timed around the call it also
    held the wait for an in-flight slot and the wait for any lost datagram,
    so each loss raised the timeout and the next loss cost more: a
    3,000-point load at 40 ms with 2 % loss took 5.6 s, one lost reply
    waiting 3.3 s (tests/test_rtt_learning.py).  Over MS/TP the call's own
    time is kept, as before.
    """
    if kind == "ip":
        measured = ip_client.last_round_trip()
        if measured is not None:
            return measured
    return time.perf_counter() - started


def link_rpm(address, specs, timeout=4.0, device=None):
    kind, addr = resolve_address(address)
    if kind == "mstp":
        if not mstp_connected():
            raise RuntimeError("MS/TP is not connected")
        return MSTP["client"].read_property_multiple(addr, specs, timeout=timeout,
                                                    device=device)
    return ip_client.read_property_multiple(addr, specs, timeout=timeout,
                                            device=device)


def read_props(address, obj_type, obj_instance, props, timeout=None,
               device=None, budget: Optional[float] = None) -> dict:
    """Read several properties of one object, RPM first and ReadProperty second.

    ReadPropertyMultiple is the difference between a 3,000-point controller
    taking minutes and taking seconds: one request instead of three per point.
    It is not mandatory for B-ASC devices, though, so a Reject/Abort from a
    given device permanently demotes that device to single reads.  A timeout is
    not treated as "unsupported" -- it is far more often congestion or a lost
    datagram, and demoting on it would slow every later read.

    ``timeout`` defaults to the device's adaptive RTT-derived value: a healthy
    IP controller converges to a few hundred milliseconds, an MS/TP bus behind
    a router keeps a much larger one.  ``budget`` caps the whole call in
    seconds, retries and fallback included -- the scan uses it so one silent
    controller costs a bounded time instead of tying up a worker.

    This is ``read_many`` for a single object, so it shares the same width
    narrowing, liveness and fallback rules.
    """
    if device is None and obj_type == 8:
        # The Device object's instance *is* the device: never let a read of it
        # fall back to "whichever device last answered from this address".
        device = obj_instance
    wanted = [p if isinstance(p, (tuple, list)) else (p, None) for p in props]
    got = read_many(address, [(obj_type, obj_instance, wanted)], timeout=timeout,
                    device=device, budget=budget)
    entry = got.get((obj_type, obj_instance), {})
    values = {}
    for prop_id, index in wanted:
        # A plain property id when there is no array index.  Returning
        # (pid, None) made every caller's ``values.get(PROPERTIES["object-
        # name"])`` miss, so a device without RPM showed every point as
        # nameless with no value and no units.
        prop_key = prop_id if index is None else (prop_id, index)
        values[prop_key] = entry.get(prop_key)
    return values


def _spec_props(props):
    for prop in props:
        yield prop if isinstance(prop, (tuple, list)) else (prop, None)


def read_many(address, specs, timeout=None, device=None,
              budget: Optional[float] = None, deadline: Optional[float] = None) -> dict:
    """Read many objects in one ReadPropertyMultiple request.

    ``specs`` is ``[(obj_type, obj_instance, [prop, ...]), ...]``.  RPM is a
    SEQUENCE OF ReadAccessSpecification, so one datagram can carry dozens of
    objects.  Reading one object per request is what made a 3,000-point
    controller crawl: the console polls every few seconds, and a request per
    point saturates the device so hard that nothing else gets through.

    Returns ``{(obj_type, obj_instance): {prop_key: value}}``.  Objects the
    device did not answer are simply absent from the result.

    ``budget`` (seconds) or ``deadline`` (absolute time) bounds the call.
    """
    out: dict = {}
    specs = list(specs)
    if not specs:
        return out
    if deadline is None and budget is not None:
        deadline = time.monotonic() + budget
    key = _dev_key(address, device)
    if timeout is None:
        timeout = inv.timeout_for(key, 1.5)

    def left():
        return None if deadline is None else deadline - time.monotonic()

    if key not in RPM_UNSUPPORTED:
        limit = LEARNED_WIDTH.get(key)
        if limit and any(len(p) > limit for _, _, p in specs):
            return _read_in_passes(address, specs, limit, timeout, device,
                                   deadline, out)
        # Retry a timed-out RPM once before degrading.  UDP loses datagrams; a
        # single lost reply used to turn one 28-property request into 28
        # separate round trips.  A device already judged silent gets one try:
        # that is the cheap "is it back?" probe a poll needs.
        attempts = 1 if device_silent(key) else 2
        result = None
        refused = None
        timed_out = 0
        for attempt in range(attempts):
            if attempt and device_silent(key):
                # It crossed the silence line during the first attempt (an
                # offline controller, a few groups into a poll): that attempt
                # was its one try.  The retry went out once per source socket.
                break
            wait = timeout * (1.0 if attempt == 0 else 1.8)
            remaining = left()
            if remaining is not None:
                if remaining < 0.05:
                    break
                wait = min(wait, remaining)
            started = time.perf_counter()
            try:
                result = link_rpm(address, specs, timeout=wait, device=device)
                # Batch reads are most of the traffic, so they are what the
                # adaptive timeout has to learn from.  They used not to be
                # recorded at all, which left every device on the 1.5 s default.
                inv.record_rtt(key, _round_trip(resolve_address(address)[0], started))
                break
            except BacnetTimeout:
                timed_out += 1
                if attempt == 0 and attempts > 1 and len(specs) <= 8:
                    # One silent RPM: one plain read tells "ignores RPM"
                    # from "offline" (see _after_silent_rpm).  Wide requests
                    # are left to the halving below: their silence is usually
                    # an oversized reply, not a missing service.
                    verdict = _after_silent_rpm(address, specs, key, device,
                                                timeout, left())
                    if verdict == "silent":
                        _missed(key, timed_out + 1)
                        return out
                    if verdict == "dropped":
                        return _single_reads(address, specs, key, device,
                                             deadline, out)
            except Exception as exc:   # noqa: BLE001 - Reject / Abort / Error
                refused = exc
                break
        if result is not None:
            _heard(key)
            _rpm_ok(key)
            _note_good(key, specs)
            for obj_type, obj_instance, props in specs:
                entry = result.get((obj_type, obj_instance))
                if entry is None:
                    continue
                values = {}
                for pid, index in _spec_props(props):
                    prop_key = pid if index is None else (pid, index)
                    values[prop_key] = entry["properties"].get(prop_key)
                out[(obj_type, obj_instance)] = values
            return out
        if refused is not None:
            if _answered(refused):
                _heard(key)
            return _rpm_refused(address, specs, timeout, out, key, refused,
                                device, deadline)

        # Every attempt timed out, or the budget ran out first.
        if timed_out:
            _missed(key, timed_out)
        remaining = left()
        if device_silent(key) or (remaining is not None and remaining < 0.1):
            return out
        width = max((len(p) for _, _, p in specs), default=1)
        if len(specs) <= _GOOD_BATCH.get(f"{key}|{width}", 0):
            # This device has answered a request this size before, so it is
            # not choking on the size.  Either it is not answering at all, or
            # it has stopped answering RPM; one plain read tells which.  This
            # used to return at once, so a controller that stopped answering
            # RPM (replaced at the same address, a gateway under load) showed
            # every point with no value although each plain read answered.
            verdict = _after_silent_rpm(address, specs, key, device, timeout, left())
            if verdict == "dropped":
                return _single_reads(address, specs, key, device, deadline, out)
            if verdict == "silent":
                _missed(key, 1)
            return out
        if len(specs) > 8:
            # Two timeouts on a wide request can mean the reply did not fit the
            # device's APDU and was dropped rather than rejected.  The halves
            # answering is the proof; only then is a smaller size learned.
            return _halve_and_retry(address, specs, timeout, out, key,
                                    device=device, learn=False,
                                    deadline=deadline)
        fallback = _single_reads(address, specs, key, device, deadline, out)
        if key not in RPM_WORKS and any(
                value is not None for values in fallback.values()
                for value in values.values()):
            # Single reads answered straight after RPM was ignored twice: this
            # device drops RPM silently instead of rejecting it.
            RPM_STRIKES[key] = RPM_STRIKES.get(key, 0) + 1
            if RPM_STRIKES[key] >= RPM_STRIKE_LIMIT:
                RPM_UNSUPPORTED.add(key)
        return fallback

    return _single_reads(address, specs, key, device, deadline, out)


def _after_silent_rpm(address, specs, key, device, timeout, remaining):
    """After one silent ReadPropertyMultiple: is RPM being *ignored*?

    Some devices (Carel pCOWeb cards are the common one) neither answer nor
    reject ReadPropertyMultiple; they drop it.  Retrying RPM then used the
    whole scan budget, and a controller that answers a plain ReadProperty in
    milliseconds was reported as unreadable.  So ask one plain read of the
    first property (from vigilant-pasteur 12ef110):

    * no answer -> ``"silent"``: the device is offline; stop now instead of
      paying a second, longer RPM timeout;
    * an answer from a controller directly on this BACnet/IP network that has
      never answered RPM this session -> one more one-property RPM decides
      (vigilant-pasteur d702117, H1).  Silent again: the device drops RPM, so
      it goes to single reads now (``"dropped"``).  Answered: the first reply
      was lost, RPM stays on and the caller retries (``None``).  Demoting on
      one silent request switched an RPM-capable controller to single reads
      for the session after one lost datagram;
    * an answer from a routed controller or an MS/TP one -> ``None``: a slow
      RPM there is congestion, not a missing service, and RPM is retried as
      usual;
    * a controller that has answered RPM before gets the same one-property
      RPM.  Answered: congestion, ``None``.  Silent: it has stopped answering
      RPM (replaced at the same address, or a gateway that drops RPM under
      load), so this read is served by single reads (``"dropped"``) and the
      device is no longer trusted for RPM; it is demoted only if it is silent
      again.  It used to be exempt, so after a cache clear every point loaded
      with no value although each plain read answered.
    """
    if remaining is not None and remaining < 0.05:
        return None
    wait = timeout if remaining is None else min(timeout, remaining)
    obj_type, obj_instance, props = specs[0]
    first = next(_spec_props(props), None)
    if first is None:
        return None
    pid, index = first
    kind, addr = resolve_address(address)
    started = time.perf_counter()
    try:
        if kind == "mstp":
            if not mstp_connected():
                return None
            MSTP["client"].read_property(addr, obj_type, obj_instance, pid,
                                         array_index=index, timeout=wait,
                                         retries=0, device=device)
        else:
            ip_client.read_property(addr, obj_type, obj_instance, pid,
                                    array_index=index, timeout=wait,
                                    retries=0, device=device)
        inv.record_rtt(key, _round_trip(kind, started))
    except BacnetTimeout:
        return "silent"
    except Exception as exc:  # noqa: BLE001 - an Error PDU still means "alive"
        if not _answered(exc):
            return None       # not sent (no route, link down): decide nothing
    _heard(key)
    if kind != "ip":
        return None
    try:
        routed = device is not None and ip_client.is_routed(addr, device)
    except Exception:  # noqa: BLE001
        routed = True
    if routed:
        return None
    left = None if remaining is None else remaining - (time.perf_counter() - started)
    if left is not None and left < 0.05:
        return None
    try:
        link_rpm(address, [(obj_type, obj_instance, [(pid, index)])],
                 timeout=timeout if left is None else min(timeout, left),
                 device=device)
        return None                    # RPM answered: the first reply was lost
    except BacnetTimeout:
        pass
    except Exception as exc:  # noqa: BLE001 - Reject / Abort / Error
        if _rpm_failed(key, exc):
            RPM_UNSUPPORTED.add(key)
            return "dropped"
        return None
    if key in RPM_WORKS:
        # It answered RPM earlier this session.  Read this batch one property
        # at a time, and trust RPM again only once it answers one (_rpm_ok).
        RPM_WORKS.discard(key)
        return "dropped"
    RPM_STRIKES[key] = RPM_STRIKE_LIMIT
    RPM_UNSUPPORTED.add(key)
    return "dropped"


def _rpm_refused(address, specs, timeout, out, key, exc, device, deadline) -> dict:
    """The device answered the RPM with a Reject, Abort or Error."""
    if _rpm_rejected(exc) and not _rpm_service_missing(exc):
        # A Reject here is often just "that request was too big" (a 480-byte
        # APDU, or a spec count limit), not "RPM is unsupported".  Halve the
        # batch first...
        if len(specs) > 4:
            return _halve_and_retry(address, specs, timeout, out, key,
                                    device=device, deadline=deadline)
        # ...and when a handful of objects is still refused, the problem is
        # the number of properties per object.  Ask for fewer at a time
        # instead of condemning the device to single reads for the session.
        width = max((len(p) for _, _, p in specs), default=1)
        if width > 1:
            _learn_width(key, (width + 1) // 2)
            return _read_in_passes(address, specs, LEARNED_WIDTH[key], timeout,
                                   device, deadline, out)
    if _rpm_failed(key, exc):
        RPM_UNSUPPORTED.add(key)
    return _single_reads(address, specs, key, device, deadline, out)


def _read_in_passes(address, specs, width, timeout, device, deadline, out=None) -> dict:
    """Read ``specs`` as several RPM requests of at most ``width`` properties
    per object, merging the answers per object.

    The same object cannot simply appear twice in one request: the reply is
    keyed by object, so it goes into a separate request per pass.
    """
    out = {} if out is None else out
    width = max(1, int(width))
    chunked = []
    for obj_type, obj_instance, props in specs:
        props = list(props)
        chunked.append((obj_type, obj_instance,
                        [props[n:n + width] for n in range(0, len(props), width)]))
    passes = max((len(chunks) for _, _, chunks in chunked), default=0)
    key = _dev_key(address, device)
    for n in range(passes):
        pass_specs = [(t, i, chunks[n]) for t, i, chunks in chunked
                      if n < len(chunks)]
        got = read_many(address, pass_specs, timeout, device=device,
                        deadline=deadline)
        for obj, values in got.items():
            out.setdefault(obj, {}).update(values)
        if not got and device_silent(key):
            break
    return out


def _single_reads(address, specs, key, device, deadline, out=None) -> dict:
    """One ReadProperty per property, in parallel on the leaf pool."""
    out = {} if out is None else out
    jobs = [(t, i, pid, index) for t, i, props in specs
            for pid, index in _spec_props(props)]
    if not jobs:
        return out
    per_read = inv.timeout_for(key, 1.5)
    retries = 1
    if deadline is not None:
        remaining = deadline - time.monotonic()
        if remaining < 0.05:
            return out
        per_read = min(per_read, remaining)
        retries = 0

    def store(job, value):
        t, i, pid, index = job
        out.setdefault((t, i), {})[pid if index is None else (pid, index)] = value

    if device_silent(key):
        # One read decides whether the device is back before fanning out.
        first = jobs.pop(0)
        store(first, safe_read(address, first[0], first[1], first[2], first[3],
                               per_read, 0, device))
        if device_silent(key):
            return out

    def one(job):
        if device_silent(key):
            return job, None
        t, i, pid, index = job
        return job, safe_read(address, t, i, pid, index, per_read, retries, device)

    futures = [READ_POOL.submit(one, job) for job in jobs]
    wait = None if deadline is None else max(0.05, deadline - time.monotonic()) + 0.05
    try:
        for future in as_completed(futures, timeout=wait):
            job, value = future.result()
            store(job, value)
    except FuturesTimeout:
        for future in futures:
            future.cancel()
    return out

def link_read(address, obj_type, instance, prop, index=None, timeout=2.0,
              device=None):
    kind, addr = resolve_address(address)
    if kind == "mstp":
        if not mstp_connected():
            raise RuntimeError("MS/TP is not connected")
        return MSTP["client"].read_property(addr, obj_type, instance, prop,
                                            array_index=index, timeout=timeout,
                                            device=device)
    return ip_client.read_property(addr, obj_type, instance, prop,
                                   array_index=index, timeout=timeout,
                                   device=device)


def link_write(address, obj_type, instance, prop, value, priority=None,
               index=None, timeout=None, device=None):
    kind, addr = resolve_address(address)
    # A flat four seconds is what made every write feel like a five-second
    # operation: the ladder spent its budget before the device ever answered.
    # Use the same RTT-derived timeout the reads use, with a floor that leaves
    # room for a slow MS/TP hop.
    if timeout is None:
        timeout = max(1.0, inv.timeout_for(_dev_key(address, device), 1.5))
    if kind == "mstp":
        if not mstp_connected():
            raise RuntimeError("MS/TP is not connected")
        return MSTP["client"].write_property(addr, obj_type, instance, prop,
                                             value, priority=priority,
                                             array_index=index, timeout=timeout,
                                             device=device)
    return ip_client.write_property(addr, obj_type, instance, prop, value,
                                    priority=priority, array_index=index,
                                    timeout=timeout, device=device)


def _cached_point(cache_key: str, obj_type: int, instance: int):
    """The cached row for one point of a loaded device, or None."""
    cached = CACHE.get(cache_key) or {}
    for row in cached.get("objects", []):
        if row.get("type") == obj_type and row.get("instance") == instance:
            return row
    return None


def json_safe(value):
    if isinstance(value, bytes):
        return value.hex()
    if isinstance(value, float) and (value != value or value in (float("inf"), float("-inf"))):
        return None                     # not JSON; format_value names it
    if isinstance(value, list):
        return [json_safe(item) for item in value]
    if isinstance(value, dict):
        return {key: json_safe(item) for key, item in value.items()}
    return value


def safe_read(address, obj_type, instance, prop, index=None, timeout=None,
              retries=1, device=None):
    """One ReadProperty that never raises: ``None`` on any failure.

    Every outcome feeds the device's liveness: a value or an Error PDU is proof
    of life, a timeout is a miss (see ``device_silent``).
    """
    if device is None and obj_type == 8:
        device = instance
    kind, addr = resolve_address(address)
    key = _dev_key(address, device)
    if timeout is None:
        timeout = inv.timeout_for(key, 1.5)
    started = time.perf_counter()
    try:
        if kind == "mstp":
            if not mstp_connected():
                return None
            value = MSTP["client"].read_property(addr, obj_type, instance, prop,
                                                 array_index=index, timeout=timeout,
                                                 retries=retries, device=device)
        else:
            value = ip_client.read_property(addr, obj_type, instance, prop,
                                            array_index=index, timeout=timeout,
                                            retries=retries, device=device)
        inv.record_rtt(key, _round_trip(kind, started))
        _heard(key)
        return value
    except BacnetTimeout:
        _missed(key, max(1, int(retries) + 1))
        return None
    except Exception as exc:  # noqa: BLE001 - an Error PDU still means "alive"
        if _answered(exc):
            _heard(key)
        return None

def _hex_mac(raw) -> Optional[str]:
    """Render a downstream MAC (bytes) as a compact hex string, or None."""
    if raw is None:
        return None
    if isinstance(raw, str):
        return raw or None
    try:
        data = bytes(raw)
    except (TypeError, ValueError):
        return None
    if not data:
        return None
    return ".".join(f"{b:02X}" for b in data)


def vendor_label(vendor_id: Optional[int]) -> str:
    if vendor_id is None:
        return "Unknown"
    # A device can answer Vendor_Identifier with any datatype, a list
    # included: only an Unsigned is looked up.
    if isinstance(vendor_id, int) and not isinstance(vendor_id, bool):
        return VENDORS.get(vendor_id, f"Vendor {vendor_id}")
    return f"Vendor {vendor_id}"


def status_from_flags(flags) -> Optional[str]:
    """Status label from a BACnet status-flags array.

    Returns ``None`` when the device did not answer the property at all, so
    the caller can keep the previous status instead of flashing "Unknown".
    A controller that returns a short, tuple, or dict-shaped array is still
    read correctly rather than being treated as an error -- that shape
    mismatch was what made AI and other points intermittently show "Unknown"
    until the device was reloaded.
    """
    if flags is None:
        return None
    if isinstance(flags, dict):
        flags = [flags.get(k) for k in
                 ("in-alarm", "fault", "overridden", "out-of-service")]
    if not isinstance(flags, (list, tuple)) or not flags:
        return None
    flags = list(flags) + [False] * (4 - len(flags))
    in_alarm, fault, overridden, out_of_service = flags[:4]
    if fault:
        return "Fault"
    if in_alarm:
        return "Alarm"
    if out_of_service:
        return "Out of Service"
    if overridden:
        return "Overridden"
    return "Normal"


# BACnet Date and Time as bacpypes3 prints them (primitivedata.Date and
# Time __str__): "*" for an unspecified (X'FF') octet, months 13 and 14 for
# odd and even months, days 32, 33 and 34 for the last, odd and even days.
# Clause numbers not verified.
_MONTH_TEXT = {13: "odd", 14: "even"}
_DAY_TEXT = {32: "last", 33: "odd", 34: "even"}
_WEEKDAY_TEXT = {1: "mon", 2: "tue", 3: "wed", 4: "thu", 5: "fri", 6: "sat", 7: "sun"}
_DATE_KEYS = frozenset(("year", "month", "day", "weekday"))
_TIME_KEYS = frozenset(("hour", "minute", "second", "hundredths"))


def _date_text(d: dict) -> str:
    def part(v, names):
        return "*" if v is None else names.get(v, str(v))
    return (f"{part(d['year'], {})}-{part(d['month'], _MONTH_TEXT)}-"
            f"{part(d['day'], _DAY_TEXT)} {part(d['weekday'], _WEEKDAY_TEXT)}")


def _time_text(t: dict) -> str:
    def part(v):
        return "*" if v is None else f"{v:02d}"
    return (f"{part(t['hour'])}:{part(t['minute'])}:{part(t['second'])}."
            f"{part(t['hundredths'])}")


def _dict_text(value: dict) -> str:
    """A decoded Date, Time or object identifier.  Every dict used to be
    printed as an object identifier, so a date read "None:None"."""
    if _DATE_KEYS <= value.keys():
        return _date_text(value)
    if _TIME_KEYS <= value.keys():
        return _time_text(value)
    return f"{value.get('type')}:{value.get('instance')}"


def format_value(value, obj_type: int, state_text=None, binary_text=None):
    """The present value as the table and the export show it.

    ``binary_text`` is a binary object's {"active", "inactive"} texts: the
    state is then named in the controller's words next to On/Off
    ("On (Occupied)"), unless the text only repeats the word.
    """
    if value is None:
        return "\u2014"
    if obj_type in (3, 4, 5) and isinstance(value, int):
        word = "On" if value else "Off"
        text = (binary_text or {}).get("active" if value else "inactive")
        if text and text.lower() not in (word.lower(), "active" if value else "inactive"):
            return f"{word} ({text})"
        return word
    if obj_type in (13, 14, 19) and isinstance(value, int):
        if state_text and 1 <= value <= len(state_text) and state_text[value - 1]:
            return state_text[value - 1]
        return str(value)
    if isinstance(value, float):
        if value != value:
            return "NaN"
        if value in (float("inf"), float("-inf")):
            return "+Inf" if value > 0 else "-Inf"
        if value != 0 and abs(value) < 0.005:
            # Two places would show a non-zero reading as 0.00 (a duct static
            # of 0.004 inWC, a small negative pressure): show its digits.
            return f"{value:.2g}"
        return f"{value:.2f}"
    if isinstance(value, list):
        if (len(value) == 2 and all(isinstance(item, dict) for item in value)
                and _DATE_KEYS <= value[0].keys() and _TIME_KEYS <= value[1].keys()):
            return f"{_date_text(value[0])} {_time_text(value[1])}"   # a DateTime
        return ", ".join(_dict_text(item) if isinstance(item, dict) else str(item)
                         for item in value)
    if isinstance(value, dict):
        return _dict_text(value)
    return str(value)


def _unreachable_detail(address, device=None) -> str:
    """Explain a failed read using what the transport actually learned.

    "Check that UDP 47808 is not blocked" is the wrong advice most of the time.
    A device behind a BACnet router, or one relayed by a BBMD, answers Who-Is
    and then ignores a plain unicast because the reply carries no routing
    information -- nothing to do with a firewall.  The client records the route
    it saw and every strategy it tried, so say that instead of guessing.
    """
    kind, addr = resolve_address(address)
    if kind != "ip":
        return "The MS/TP bus did not answer the read."
    try:
        sharing = _port_sharers()
        if (sharing and not ip_client.is_routed(addr, device)
                and not ip_client.route_for(addr, device).get("via")):
            names = ", ".join(sorted({o["name"] for o in sharing}))
            # Offline first: it is by far the more common cause, and naming
            # the port for every silent controller on a BMS server misleads.
            return (f"Answered Who-Is but not any read. Most likely the controller "
                    f"is offline, busy or still booting: check it in {names} or "
                    f"press Try again. If {names} can read it and bacpro cannot, "
                    f"the controller probably sends every reply to UDP "
                    f"{ip_client.bacnet_port}, which {names} also holds on this PC; read "
                    f"it from another PC.")
        return ip_client.explain(addr, device)
    except Exception:  # noqa: BLE001 - never let diagnostics break a scan
        return ("Answered Who-Is but did not answer ReadProperty. Usually a "
                f"firewall dropping unicast UDP {ip_client.bacnet_port}, NAT, or a device "
                "still booting.")


# Whole-summary budget per device during a scan: two RPM attempts and, for a
# device without RPM, the parallel single reads -- never more than this.
SUMMARY_BUDGET = 3.5

# Summary reads in flight per address.  The scan pool is wide so silent devices
# on different IPs overlap, but a router forwarding onto a slow MS/TP trunk
# must not be handed dozens of requests at once.
SCAN_PER_ADDRESS = 16
_SCAN_SLOTS: dict[str, threading.Semaphore] = {}
_SCAN_SLOTS_GUARD = threading.Lock()


def _scan_slot(key: str) -> threading.Semaphore:
    with _SCAN_SLOTS_GUARD:
        sem = _SCAN_SLOTS.get(key)
        if sem is None:
            sem = threading.Semaphore(SCAN_PER_ADDRESS)
            _SCAN_SLOTS[key] = sem
        return sem


# Device properties the standard types as Unsigned (or Unsigned16) and as
# CharacterString.  A controller that answers one of them with another type --
# a CharacterString Max_APDU, a REAL Firmware_Revision, an OctetString name --
# has not told us the value, so the field is shown as unknown rather than as
# text that looks like the number, or bytes the page cannot show (vigilant
# 1.8.8; the text side is new here).
SUMMARY_NUMBERS = ("vendor_id", "protocol_version", "protocol_revision",
                   "max_apdu", "database_revision", "system_status", "segmentation")
SUMMARY_TEXTS = ("name", "model", "firmware", "software", "location", "vendor_name")


def _typed_summary(values: dict) -> dict:
    typed = dict(values)
    for key in SUMMARY_NUMBERS:
        value = typed.get(key)
        if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
            typed[key] = None
    for key in SUMMARY_TEXTS:
        if typed.get(key) is not None and not isinstance(typed[key], str):
            typed[key] = None
    return typed


def read_device_summary(address, iam: dict) -> dict:
    inst = iam["device_instance"]
    props = {
        "name": PROPERTIES["object-name"],
        "model": PROPERTIES["model-name"],
        "firmware": PROPERTIES["firmware-revision"],
        "software": PROPERTIES["application-software-version"],
        "location": PROPERTIES["location"],
        "vendor_name": PROPERTIES["vendor-name"],
        "vendor_id": PROPERTIES["vendor-identifier"],
        "protocol_version": PROPERTIES["protocol-version"],
        "protocol_revision": PROPERTIES["protocol-revision"],
        "system_status": PROPERTIES["system-status"],
        "max_apdu": PROPERTIES["max-apdu-length-accepted"],
        "segmentation": PROPERTIES["segmentation-supported"],
        "database_revision": PROPERTIES["database-revision"],
    }

    # The summary must never hold up a scan.  A device that answers Who-Is but
    # ignores ReadProperty (a mis-addressed router, a device still booting, a
    # firewall dropping unicast) used to add ~14 s per device here -- the
    # "discovery takes forever" report.  Bound the whole read and fall back to
    # what the I-Am already told us.  The inner timeout is adaptive, so a
    # healthy controller answers in tens of milliseconds.
    #
    # The budget is enforced *inside* the read, in this thread.  It used to be
    # a ``result(timeout=4)`` on work submitted to the shared pool: the scan
    # moved on, but the abandoned read kept running and queued thirteen more
    # reads into the same pool -- the deadlock behind "every device shows
    # unreadable until I restart".
    dev = _dev_key(address, inst)
    _note_max_apdu(dev, iam.get("max_apdu"))
    try:
        with _scan_slot(_addr_key(address)):
            read = read_props(address, 8, inst, list(props.values()), None,
                              device=inst, budget=SUMMARY_BUDGET)
    except Exception:  # noqa: BLE001 - timeout or protocol failure
        read = {}
    values = _typed_summary({key: read.get(prop) for key, prop in props.items()})
    readable = any(value is not None for value in values.values())
    _note_max_apdu(dev, values.get("max_apdu"))

    vendor_id = values.get("vendor_id")
    if vendor_id is None:
        vendor_id = iam.get("vendor_id")
    vendor_name = values.get("vendor_name") or vendor_label(vendor_id)
    system_status = values.get("system_status")
    segmentation = values.get("segmentation")

    kind, addr = resolve_address(address)
    address_text = addr[0] if kind == "ip" else f"MS/TP {addr}"
    port = addr[1] if kind == "ip" else 0
    name = values.get("name") or f"Device-{inst}"

    # Stable identity: the instance is the key, this address is just where the
    # device is answering today.
    inv.observe(inst, address_text, port, kind, iam)
    inv.update_details(inst, name if readable else None,
                       values.get("model") if readable else None, vendor_id)

    return {
        "instance": inst,
        "name": name,
        "address": address_text,
        "port": port,
        "mac": addr if kind == "mstp" else None,
        "transport": kind,
        "vendor": vendor_name,
        "vendor_id": vendor_id,
        "model": values.get("model") or "\u2014",
        "firmware": values.get("firmware") or "\u2014",
        "software": values.get("software") or "\u2014",
        "location": values.get("location") or "\u2014",
        "protocol_version": values.get("protocol_version"),
        "protocol_revision": values.get("protocol_revision"),
        "system_status": SYSTEM_STATUS.get(system_status, "Unknown")
        if isinstance(system_status, int) else "Unknown",
        "max_apdu": values.get("max_apdu"),
        "segmentation": SEGMENTATION.get(segmentation, "Unknown")
        if isinstance(segmentation, int) else "Unknown",
        "database_revision": values.get("database_revision"),
        "max_apdu_from_iam": iam.get("max_apdu"),
        "segmentation_from_iam": iam.get("segmentation"),
        # A device behind a router answers from the router's IP.  Carry the
        # network number and MAC the I-Am reported so the list can say
        # "via router, net 100, MAC 5" instead of showing three identical IPs.
        "network": iam.get("snet"),
        "remote_mac": _hex_mac(iam.get("sadr")),
        "via_router": iam.get("snet") is not None,
        "status": "identified" if readable else "unreadable",
        "detail": None if readable else _unreachable_detail(address, inst),
        "rtt_ms": round(inv.rtt(dev).last * 1000)
        if inv.rtt(dev).last else None,
    }


def read_object_metadata(address, inst: int, obj_type: int, obj_instance: int) -> dict:
    return read_metadata_batch(address, inst, [(obj_type, obj_instance)],
                               device=inst)[0]


META_BATCH = 48          # objects per ReadPropertyMultiple request

# Object types that turned out not to answer present-value, per device.  The
# capability map in constants is the primary rule; this is the self-correction
# for a controller that disagrees with it, so we pay for the discovery once
# instead of on every poll.
NO_VALUE_TYPES: dict = {}            # (device_key, obj_type) -> when it was learned
NO_VALUE_MISSES: dict = {}           # same key -> sweeps in a row with no answer
NO_VALUE_SWEEPS = 3                  # silence counts only after this many
NO_VALUE_TTL = 600.0                 # then the type is asked again


def _forget_no_value_types() -> None:
    NO_VALUE_TYPES.clear()
    NO_VALUE_MISSES.clear()


def _has_value(obj_type: int, key: str) -> bool:
    """Does this object type carry a present-value on this device?"""
    if obj_type not in VALUE_TYPES:
        return False
    learned = NO_VALUE_TYPES.get((key, obj_type))
    if learned is None:
        return True
    if time.monotonic() - learned <= NO_VALUE_TTL:
        return False
    NO_VALUE_TYPES.pop((key, obj_type), None)
    return True


def _value_props(obj_type: int, key: str) -> list:
    """The live properties worth asking this object type for.

    Asking a File or a Trend Log for a present-value is not merely wasted: a
    controller that silently drops an inapplicable request makes each one cost
    a full timeout.  On a site controller with 64 Files and 79 Trend Logs that
    was 648 doomed requests and a 72-second load.
    """
    if not _has_value(obj_type, key):
        return []
    props = [PROPERTIES["present-value"], PROPERTIES["status-flags"]]
    if obj_type in ANALOG_TYPES:
        props.append(PROPERTIES["units"])
    return props


def _live_props(obj: dict, key: str) -> list:
    """Live properties to re-read for an object that is already in the cache.

    Units are a static engineering-unit enumeration: once the walk has read
    them they never change, so a poll or a Refresh does not ask for them
    again.  That drops the per-point request width from three properties to
    two -- a third fewer bytes and, on a device without RPM, a third fewer
    round trips on every single poll.
    """
    if not _has_value(obj["type"], key):
        return []
    props = [PROPERTIES["present-value"], PROPERTIES["status-flags"]]
    if obj["type"] in ANALOG_TYPES and obj.get("units_id") is None:
        props.append(PROPERTIES["units"])
    return props


def _read_binary_texts(address, object_ids, key: str, batch_size: int,
                       device=None) -> dict:
    """Active_Text and Inactive_Text for the binary objects of a walk.

    A pass of its own after the metadata, never folded into it: the texts
    are optional, and a controller that drops a request naming a property
    it lacks would otherwise lose names and values with them.  One request
    per batch of binary objects; skipped on a controller without
    ReadPropertyMultiple (two ReadProperty requests per point) and on any
    failure -- the drawer still reads them when a point opens.  What comes
    back also fills the drawer's cache (``BINARY_TEXT``).
    """
    ids = [(t, i) for t, i in object_ids if t in (3, 4, 5)]
    if not ids or key in RPM_UNSUPPORTED:
        return {}
    groups = [[(t, i, [INACTIVE_TEXT, ACTIVE_TEXT]) for t, i in batch]
              for batch in _batches(ids, batch_size)]
    try:
        data = _parallel_read_many(address, groups, key, device=device)
    except Exception:  # noqa: BLE001 - labels are a nicety, never an error
        return {}
    out = {}
    for t, i in ids:
        if (t, i) not in data:
            continue
        got = data[(t, i)]
        texts = {}
        for prop, name in ((ACTIVE_TEXT, "active"), (INACTIVE_TEXT, "inactive")):
            value = got.get(prop)
            if isinstance(value, str) and value.strip():
                texts[name] = value.strip()
        BINARY_TEXT[(key, t, i)] = {f"{n}_text": v for n, v in texts.items()}
        if texts:
            out[(t, i)] = texts
    return out


def _label(value) -> Optional[str]:
    """A name, description or state text as text.  A controller that answers
    with another datatype (an OctetString, say) used to make its whole point
    list impossible to save or show."""
    if value is None or isinstance(value, str):
        return value
    return str(json_safe(value))


def _state_text_layers(counts: dict, max_apdu: int) -> list:
    """The requests for every state label, each with a reply that fits.

    ``counts`` is ``{(type, instance): number of states}``.  The batches used
    to hold as many objects as a name-and-value request, whatever the number
    of states, so the reply for 17 eight-state points was asked for in one
    1476-octet APDU: the controller refused it, every batch was halved, and
    the small size learned from that also slowed later polls.

    Returns layers of groups.  An object with more labels than fit continues
    in the next layer: it must not appear twice in one request, nor in two
    that run together (their answers are merged per object).
    """
    prop = PROPERTIES["state-text"]
    room = max(1, max_apdu - 32)
    per_text = _STATE_TEXT_COST
    most = max(1, (room - 12) // per_text)
    layers = []
    todo = {point: list(range(1, count + 1)) for point, count in counts.items()}
    while todo:
        groups, group, used = [], [], 0
        for (obj_type, obj_instance), left in todo.items():
            now = left[:most]
            cost = 12 + per_text * len(now)
            if group and (used + cost > room or len(group) >= META_BATCH):
                groups.append(group)
                group, used = [], 0
            group.append((obj_type, obj_instance, [(prop, i) for i in now]))
            used += cost
        groups.append(group)
        layers.append(groups)
        todo = {point: left[most:] for point, left in todo.items() if left[most:]}
    return layers


def read_metadata_batch(address, inst: int, object_ids, with_live: bool = False,
                        device=None,
                        unread: Optional[set] = None) -> list[dict]:
    """Names, descriptions (and optionally live values) for many objects.

    The batches are independent, so they run concurrently -- see
    ``_parallel_read_many``.  ``with_live`` folds present-value, status-flags
    and units into the same request as the metadata, which halves the number of
    round trips on a first load: the walk no longer has to be followed
    immediately by a full live sweep.
    """
    object_ids = list(object_ids)
    if not object_ids:
        return []
    if device is None:
        device = inst
    key = _dev_key(address, device)
    merged = with_live and key not in MERGED_UNSUPPORTED

    def build(live: bool):
        """RPM spec-groups for the object list, with or without live values."""
        # Size the request from a representative (analog) object: it is the
        # widest spec we will send, so the batch never over-fills the APDU.
        sample = [PROPERTIES["object-name"], PROPERTIES["description"]]
        if live:
            sample += _value_props(0, key)
        size = _apdu_batch_size(address, sample, META_BATCH, device=device)
        groups = []
        for batch in _batches(object_ids, size):
            specs = []
            for obj_type, obj_instance in batch:
                # The Device object itself is already described by the I-Am and
                # the device read, and not every controller carries a
                # description on it.  Asking for one there can cost a timeout
                # on a controller that drops inapplicable properties.
                props = [PROPERTIES["object-name"]]
                if obj_type != 8:
                    props.append(PROPERTIES["description"])
                if live:
                    props += _value_props(obj_type, key)
                # Multi-state objects carry their state labels in a second
                # array.  MSI (13) and MSO (14) were missed here, so their
                # present value was a bare number instead of the state name.
                if obj_type in (13, 14, 19):
                    props.append(PROPERTIES["number-of-states"])
                specs.append((obj_type, obj_instance, props))
            groups.append(specs)
        return groups, size

    groups, batch_size = build(merged)
    if merged:
        # Probe with the first batch before committing to the whole walk.  A
        # device that rejects the wide request then costs one request, not a
        # full pass, and the rest of the walk is metadata-only.
        try:
            probe = _parallel_read_many(address, [groups[0]], key, device=device)
        except DeviceSilent:
            # Silence is not "the wide request was refused": do not demote the
            # device to metadata-only walks for the rest of the session.
            raise
        except Exception:  # noqa: BLE001 - a reject is a fallback, not a failure
            probe = {}
        if not any(values.get(PROPERTIES["object-name"])
                   for values in probe.values()):
            MERGED_UNSUPPORTED.add(key)
            merged = False
            groups, batch_size = build(False)
            data = _parallel_read_many(address, groups, key, device=device)
        else:
            data = dict(probe)
            if len(groups) > 1:
                # The first group was the probe: go straight to parallel for
                # the rest instead of probing (one more serial round trip) again.
                data.update(_parallel_read_many(address, groups[1:], key,
                                                device=device, probe=False))
    else:
        data = _parallel_read_many(address, groups, key, device=device)

    # Record the width this controller accepted, so the next walk (and the
    # next session, via the device cache) starts at the right size instead of
    # re-discovering it.  ``setdefault`` means a halve that already happened
    # keeps its smaller, correct value.
    try:
        width = len(groups[0][0][2]) if groups and groups[0] else 0
        # Only when the request went out at that width: a device that needed
        # narrower passes was sized for the wide request, and recording that
        # size under the narrow width would cap every later poll at it.
        if width and _effective_width(key, width) == width:
            lkey = f"{key}|{width}"
            if _learned_size(lkey) is None:
                _set_learned(lkey, batch_size)
    except (IndexError, TypeError):
        pass

    # State text needs a second pass: the count is only known once the first
    # reply lands.  Those requests are independent too, so batch them in
    # parallel rather than one object at a time.
    counts = {}
    for obj_type, obj_instance in object_ids:
        values = data.get((obj_type, obj_instance), {})
        count = values.get(PROPERTIES["number-of-states"])
        if obj_type in (13, 14, 19) and isinstance(count, int) and 0 < count <= 64:
            counts[(obj_type, obj_instance)] = count

    state_data: dict = {}
    for groups in _state_text_layers(counts, _max_apdu_for(address, device)):
        for point, texts in _parallel_read_many(address, groups, key,
                                                device=device).items():
            state_data.setdefault(point, {}).update(texts)
    binary = _read_binary_texts(address, object_ids, key, batch_size, device)

    out = []
    for obj_type, obj_instance in object_ids:
        values = data.get((obj_type, obj_instance), {})
        name = _label(values.get(PROPERTIES["object-name"]))
        if name is None and unread is not None:
            unread.add((obj_type, obj_instance))
        description = _label(values.get(PROPERTIES["description"]))
        state_text = None
        if (obj_type, obj_instance) in counts:
            texts = state_data.get((obj_type, obj_instance), {})
            state_text = [_label(texts.get((PROPERTIES["state-text"], i)))
                          for i in range(1, counts[(obj_type, obj_instance)] + 1)]
            if not any(state_text):
                # Number_Of_States without State_Text: there are no names.
                state_text = None
        item = {
            "type": obj_type,
            "type_name": OBJECT_TYPES.get(obj_type, f"Object {obj_type}"),
            "short": OBJECT_SHORT.get(obj_type, str(obj_type)),
            "instance": obj_instance,
            "name": name or f"{OBJECT_SHORT.get(obj_type, obj_type)}-{obj_instance}",
            "description": description or "",
            "state_text": state_text,
            # Active_Text and Inactive_Text: never in state_text, which the
            # console builds multi-state editors and writes from.
            "binary_text": binary.get((obj_type, obj_instance)),
            # Until the priority array is read, a value object that may have
            # one counts as commandable: the console then reads it, and a
            # point without one becomes a direct write.  Counting it as not
            # commandable showed a commandable point as a direct write.
            "commandable": PRIORITY_ARRAY_PRESENT.get(
                _priority_array_key(address, obj_type, obj_instance, device),
                obj_type in (1, 4, 14) or obj_type in OPTIONAL_COMMANDABLE),
        }
        if with_live:
            present = values.get(PROPERTIES["present-value"])
            flags = values.get(PROPERTIES["status-flags"])
            # Every type whose units the metadata read asked for (the live
            # read uses the same set): 45, 46 and 48 lost theirs here.
            units_id = (values.get(PROPERTIES["units"])
                        if obj_type in ANALOG_TYPES else None)
            item["present_value"] = json_safe(present)
            item["present_value_display"] = format_value(present, obj_type, state_text,
                                                         item["binary_text"])
            item["units_id"] = units_id
            item["units"] = unit_label(units_id)
            item["status_flags"] = json_safe(flags)
            item["status"] = status_from_flags(flags)
        out.append(item)
    return out


LIVE_BATCH = 48          # objects per ReadPropertyMultiple request


def _learn_no_value_types(key: str, objects, asked: set, data: dict) -> None:
    """Self-correction after a sweep the device answered: a type the
    capability map says has values, but that this controller never gives one
    for, is left out of the next polls instead of costing each a timeout.

    A lost batch looks almost the same, and dropping its type would freeze
    those points at their old values with nothing to show it.  So a type that
    has ever shown a value is never dropped, and one that was not answered at
    all has to stay silent for several sweeps in a row.
    """
    if not any(data.values()):
        return
    types: dict = {}
    for obj in objects:
        point = (obj["type"], obj["instance"])
        if point not in asked:
            continue
        got = data.get(point) or {}
        seen = types.setdefault(obj["type"], {"value": False, "answered": False})
        seen["value"] |= (got.get(PROPERTIES["present-value"]) is not None
                          or obj.get("present_value") is not None)
        seen["answered"] |= bool(got)
    for obj_type, seen in types.items():
        entry = (key, obj_type)
        if seen["value"]:
            NO_VALUE_MISSES.pop(entry, None)
            continue
        NO_VALUE_MISSES[entry] = NO_VALUE_MISSES.get(entry, 0) + 1
        if seen["answered"] or NO_VALUE_MISSES[entry] >= NO_VALUE_SWEEPS:
            NO_VALUE_MISSES.pop(entry, None)
            NO_VALUE_TYPES[entry] = time.monotonic()


def read_live_batch(address, objects, device=None) -> list[dict]:
    """Present value, status flags and units for many objects, batched.

    Batches run concurrently: the 4 s poll used to read a 3,000-point device
    one batch at a time, so each poll took longer than the poll interval and
    the UI never caught up.
    """
    objects = list(objects)
    if not objects:
        return []
    key = _dev_key(address, device)
    # Size from the widest spec we will actually send (an analog object asks
    # for units as well as value and status).  Derive it from the objects
    # themselves: a synthetic sample that claims units for objects that do not
    # carry them sizes the batch against the wrong learned entry.
    sample = None
    for obj in objects:
        props = _live_props(obj, key)
        if props:
            sample = props
            break
    sample = sample or [PROPERTIES["present-value"], PROPERTIES["status-flags"]]
    batch_size = _apdu_batch_size(address, sample, LIVE_BATCH, device=device)

    groups = []
    # The rows whose present-value this sweep asks for: one of them that does
    # not come back is shown with its last value, marked ``stale``.
    asked = set()
    for batch in _batches(objects, batch_size):
        specs = []
        for obj in batch:
            # Objects with no present-value (File, Trend Log, Program,
            # Calendar, ...) are left out of the request entirely.  Asking a
            # controller for a property the object cannot have costs a round
            # trip that some controllers answer with unknown-property and
            # others simply drop, turning it into a timeout.
            props = _live_props(obj, key)
            if not props:
                continue
            specs.append((obj["type"], obj["instance"], props))
            if PROPERTIES["present-value"] in props:
                asked.add((obj["type"], obj["instance"]))
        if specs:
            groups.append(specs)
    silent = False
    try:
        data = (_parallel_read_many(address, groups, key, device=device)
                if groups else {})
    except DeviceSilent as exc:
        # The device stopped answering: one probe, not a timeout per batch.
        # Whatever did come back is used; every other row keeps its last value
        # (below), and ``load_device`` reports the device as not answering.
        data = exc.partial
        silent = True
    if groups and not silent:
        # Record the width the specs actually used, not the sizing sample: an
        # analog object asks for units and a binary one does not, and mixing
        # the two keys made a later narrow sweep start at a size the device had
        # already rejected.
        try:
            width = len(groups[0][0][2])
            if _effective_width(key, width) == width:
                lkey = f"{key}|{width}"
                if _learned_size(lkey) is None:
                    _set_learned(lkey, batch_size)
        except (IndexError, TypeError):
            pass

    if not silent:
        _learn_no_value_types(key, objects, asked, data)

    out = []
    for obj in objects:
        values = data.get((obj["type"], obj["instance"]), {})
        present = values.get(PROPERTIES["present-value"])
        flags = values.get(PROPERTIES["status-flags"])
        units_id = (values.get(PROPERTIES["units"])
                    if obj["type"] in ANALOG_TYPES else None)
        item = dict(obj)
        # A property that did not come back is not a change: keep the last
        # good value and status rather than blanking the row or flashing
        # "Unknown".  One lost datagram used to make a healthy AI look like an
        # unknown point until the device was reloaded.  But say so: a value
        # carried over from an earlier sweep is marked ``stale``, or a lost
        # batch among answered ones shows old values as live (the device
        # answered, so the device-wide flag stays clear).
        item["stale"] = bool(present is None and obj.get("present_value") is not None
                             and (obj["type"], obj["instance"]) in asked)
        if present is None and obj.get("present_value") is not None:
            present = obj["present_value"]
        if flags is None and obj.get("status_flags") is not None:
            flags = obj["status_flags"]
        item["present_value"] = json_safe(present)
        item["present_value_display"] = format_value(
            present, obj["type"], obj.get("state_text"), obj.get("binary_text"))
        if units_id is None and obj.get("units_id") is not None:
            units_id = obj["units_id"]
        item["units_id"] = units_id
        item["units"] = unit_label(units_id)
        item["status_flags"] = json_safe(flags)
        item["status"] = status_from_flags(flags) or obj.get("status") or "Unknown"
        out.append(item)
    return out


def read_live(address, obj: dict, device=None) -> dict:
    return read_live_batch(address, [obj], device=device)[0]


MAX_OBJECTS = 20000          # sanity guard, not a product limit


def _batches(items, size: int):
    """Yield successive lists of at most *size* items."""
    items = list(items)
    for start in range(0, len(items), size):
        yield items[start:start + size]


def _list_stamp(address, inst: int) -> tuple:
    """(object count, Database_Revision) of a controller, in one request.

    The count is None when it could not be read.  The revision is None when it
    could not be read or the controller does not take ReadPropertyMultiple: it
    is not worth a request of its own there.
    """
    count_spec = (PROPERTIES["object-list"], 0)
    count = revision = None
    if _dev_key(address, inst) not in RPM_UNSUPPORTED:
        try:
            got = read_props(address, 8, inst,
                             [count_spec, PROPERTIES["database-revision"]], device=inst)
        except Exception:  # noqa: BLE001 - the plain read below still tries
            got = {}
        count, revision = got.get(count_spec), got.get(PROPERTIES["database-revision"])
    if not _is_count(count):
        count = safe_read(address, 8, inst, PROPERTIES["object-list"], 0,
                          timeout=None, retries=0, device=inst)
    return (count if _is_count(count) else None,
            revision if _is_count(revision) else None)


def _is_count(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _walk_device(address, kind: str, addr: str, inst: int, with_live: bool = True) -> dict:
    """Read a device's whole object list and every object's metadata + value.

    ``with_live=False`` leaves the values out (the check of a saved list).
    """
    # One small RPM first.  It costs one round trip on a normal device, and it
    # is how a device that silently ignores RPM is recognised in seconds;
    # otherwise the first wide metadata batch would find out only after a
    # long chain of halvings and timeouts (vigilant-pasteur 12ef110).
    key = _dev_key(address, inst)
    count = revision = None
    if key not in RPM_WORKS and key not in RPM_UNSUPPORTED:
        mark = liveness_mark(key)
        # The probe also asks for the object count (Object_List[0]): the
        # count read below is then skipped, one round trip fewer on every
        # first open (Phase 4 bench).
        count_spec = (PROPERTIES["object-list"], 0)
        try:
            first = read_props(address, 8, inst,
                               [PROPERTIES["object-name"], count_spec,
                                PROPERTIES["database-revision"]], device=inst)
        except Exception:  # noqa: BLE001 - the walk below reports real failures
            first = {}
        if _is_count(first.get(count_spec)):
            count = first[count_spec]
        if _is_count(first.get(PROPERTIES["database-revision"])):
            revision = first[PROPERTIES["database-revision"]]
        if (first.get(PROPERTIES["object-name"]) is None
                and silent_since(key, mark) and device_silent(key)):
            # The RPM and the plain read after it both went unanswered, and
            # the device has not been heard from since: it is offline.  The
            # object-list reads below would only add their own timeouts.
            raise RuntimeError(
                f"Device {inst} answered Who-Is but not ReadProperty, so its "
                f"object list could not be read. {_unreachable_detail(address, inst)}")
    # Read the count first: it is one cheap request and it tells us whether a
    # whole-array read is even worth attempting.  On a small device the indexed
    # path is a single batch anyway; on a large one the whole array turns ~94
    # round trips into one.
    # Every read here names the device.  Behind a BACnet router the address
    # is the router's, and a read without the instance went to whichever
    # controller had answered last -- so only that one could ever be opened.
    #
    # The revision comes with the count, before the walk: read afterwards, a
    # change made during the walk would pass for the list just read.
    if count is None:
        count, revision = _list_stamp(address, inst)
    whole_list = None
    if isinstance(count, int) and count > 64:
        whole = safe_read(address, 8, inst, PROPERTIES["object-list"], None,
                          timeout=None, retries=0, device=inst)
        if isinstance(whole, list):
            items = [item for item in whole
                     if isinstance(item, dict) and "type" in item]
            # Only trust a whole-array reply that actually covers the count;
            # a truncated one would silently lose points.
            if len(items) >= min(count, MAX_OBJECTS):
                whole_list = items
                count = len(items)

    if whole_list is None and not isinstance(count, int):
        # Some devices refuse an indexed read of the object list but return the
        # whole array happily.
        whole = safe_read(address, 8, inst, PROPERTIES["object-list"], None,
                          timeout=None, retries=0, device=inst)
        if isinstance(whole, list):
            whole_list = [item for item in whole
                          if isinstance(item, dict) and "type" in item]
            count = len(whole_list)
    if not isinstance(count, int):
        raise RuntimeError(
            f"Device {inst} answered Who-Is but not ReadProperty, so its object "
            f"list could not be read. {_unreachable_detail(address, inst)}")

    # Devices routinely expose several thousand objects.  Read the whole
    # list; the only ceiling is a sanity guard against a corrupt count.
    reported = count
    count = max(0, min(count, MAX_OBJECTS))
    truncated = reported > count

    kind_key = _dev_key(address, inst)
    incomplete = False
    if whole_list is not None:
        object_ids = whole_list[:count]
    else:
        # Indexed read, in parallel batches.  RPM carries many indices per
        # request; devices that reject RPM fall back to parallel single reads
        # inside read_props.
        batch_size = 32 if kind_key not in RPM_UNSUPPORTED else 64
        values = _read_indexed_parallel(address, inst, PROPERTIES["object-list"],
                                        range(1, count + 1), batch_size, kind_key,
                                        device=inst)
        # A lost batch is a gap in the list: read it again before going on.
        gaps = [i for i in range(1, count + 1) if values.get(i) is None]
        if gaps:
            values.update(_read_indexed_parallel(
                address, inst, PROPERTIES["object-list"], gaps, batch_size, kind_key,
                device=inst))
            incomplete = any(values.get(i) is None for i in gaps)
        object_ids = []
        for index in range(1, count + 1):
            value = values.get(index)
            if isinstance(value, dict) and "type" in value:
                object_ids.append((value["type"], value["instance"]))
    object_ids = [(item["type"], item["instance"])
                  if isinstance(item, dict) else item for item in object_ids]
    # Drop the object types the operator has switched off.  This is the single
    # biggest lever on load time: a site controller with 64 Files and 79 Trend
    # Logs is 162 objects that will never be read in this tool, and every one
    # of them used to cost a round trip.
    wanted = settings.enabled_types()
    skipped = 0
    kept = []
    for obj_type, obj_instance in object_ids:
        if obj_type in wanted:
            kept.append((obj_type, obj_instance))
        else:
            skipped += 1
    object_ids = kept
    object_ids.sort(key=lambda item: (item[0], item[1]))

    # Metadata *and* live values in one pass, a batch of objects per request.
    # Splitting these into two passes was half the first-load time.
    unread: set = set()
    objects = read_metadata_batch(address, inst, object_ids, with_live=with_live,
                                  device=inst, unread=unread)
    if unread:
        # Every object has a name: these were lost on the way.  Once more.
        lost = [point for point in object_ids if point in unread]
        unread = set()
        again = {(o["type"], o["instance"]): o for o in
                 read_metadata_batch(address, inst, lost, with_live=with_live,
                                     device=inst, unread=unread)}
        objects = [again.get((o["type"], o["instance"]), o) for o in objects]
        incomplete = incomplete or bool(unread)
    objects.sort(key=lambda item: (item["type"], item["instance"]))

    return {
        "objects": objects,
        "loaded_at": time.monotonic(),
        "reported_count": reported,
        "truncated": truncated,
        "skipped_types": skipped,
        "database_revision": revision,
        # Points or names still missing: the background check reads the list
        # again, and a write reads its point's name first.
        "list_state": "unchecked" if incomplete else "checked",
        "list_changes": 0,
        "incomplete": incomplete,
    }


# ---------------------------------------------------------------------------
# Device cache on disk
#
# The object list, names, descriptions and units of a controller do not change
# between sessions, but they were only ever held in memory.  Every app restart
# re-walked every controller from scratch -- the slowest part of the load.  The
# walk is now written to the user's data directory and reused when the device
# still reports the same object count and Database_Revision, so reopening a
# commissioned controller shows its points after one read.
#
# They do change, though: a controller reprogrammed with the same number of
# objects kept its old names here for a week, and the write confirmation names
# the point from this list.  Neither number is proof (the revision is optional
# reading here, and nothing says it moves when only a label is edited), so a
# saved list is "unchecked" until every name has been read again in the
# background (_check_saved_list), and the console checks a point by itself
# (/api/point/check) before it asks to confirm a write from an unchecked list.
# ---------------------------------------------------------------------------
DEVICE_CACHE_TTL = 7 * 24 * 3600.0


def _learned_for(key: str) -> dict:
    """The learned RPM batch sizes for one device, keyed by request width.

    ``key`` is the device key (``"<kind>:<addr>/<instance>"``).  Batch sizes
    used to be keyed by address, which a router shares with every controller
    behind it.
    """
    prefix = key + "|"
    out = {}
    for lkey in list(LEARNED_BATCH):
        if lkey.startswith(prefix):
            size = _learned_size(lkey)
            if size is not None:
                out[lkey[len(prefix):]] = size
    return out


def _restore_learned(key: str, learned, max_width=None) -> None:
    if isinstance(learned, dict):
        for width, size in learned.items():
            try:
                width = int(width)
                size = int(size)
            except (TypeError, ValueError):
                continue
            if 1 <= width <= 64 and 1 <= size <= 1024:
                _set_learned(f"{key}|{width}", size)
    try:
        max_width = int(max_width) if max_width is not None else None
    except (TypeError, ValueError):
        max_width = None
    if max_width and 1 <= max_width <= 64:
        _learn_width(key, max_width)


def _forget_point_facts(key: str) -> None:
    """The controller has been reprogrammed: which of its points have a
    priority array, and their Active/Inactive texts, must be read again."""
    for facts in (PRIORITY_ARRAY_PRESENT, BINARY_TEXT):
        for item in [k for k in list(facts) if k[0] == key]:
            facts.pop(item, None)


def _device_cache_path(key: str) -> str:
    import hashlib
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
    return os.path.join(_data_dir(), "devices", digest + ".json")


def _good_rows(objects) -> bool:
    """Is this the point list bacpro saves (and not empty)?"""
    return (isinstance(objects, list) and bool(objects)
            and all(isinstance(o, dict) and isinstance(o.get("type"), int)
                    and isinstance(o.get("instance"), int)
                    and isinstance(o.get("name"), str) for o in objects))


def _load_device_cache(key: str, address, inst: int):
    path = _device_cache_path(key)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            blob = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(blob, dict) or not _good_rows(blob.get("objects")) \
            or not isinstance(blob.get("saved_at"), (int, float)):
        return None                     # damaged: walk the controller instead
    if blob.get("instance") != inst:
        return None
    ttl = settings.cache_seconds()
    if ttl <= 0:
        return None
    if time.time() - blob.get("saved_at", 0) > ttl:
        return None
    if blob.get("enabled") != sorted(settings.enabled_types()):
        return None
    objects = blob["objects"]
    # One cheap read tells us whether the point set is unchanged.  If the
    # controller was reprogrammed one of them moves, and we re-walk instead of
    # showing a stale object list.  A list saved before the revision was kept,
    # or from a controller that gives none, goes by the count alone.
    try:
        count, revision = _list_stamp(address, inst)
    except Exception:  # noqa: BLE001
        return None
    if count is None:
        return None
    if count != blob.get("count") or (
            None not in (revision, blob.get("database_revision"))
            and revision != blob["database_revision"]):
        _forget_point_facts(key)
        return None
    _restore_learned(key, blob.get("learned"), blob.get("max_width"))
    for o in objects:
        o["present_value"] = None
        o["present_value_display"] = "\u2014"
        o["status_flags"] = None
        o["status"] = "Unknown"
    return {
        "objects": objects,
        "loaded_at": 0.0,
        "reported_count": blob.get("count"),
        "truncated": False,
        "skipped_types": blob.get("skipped_types", 0),
        "database_revision": revision,
        "from_disk": True,
        "list_state": "unchecked",
        "list_changes": 0,
    }


def _save_device_cache(key: str, meta: dict, inst: int) -> None:
    if meta.get("incomplete"):
        return                              # never offer a list with holes later
    path = _device_cache_path(key)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        objects = []
        for o in meta.get("objects", []):
            objects.append({k: v for k, v in o.items()
                            if k not in ("present_value", "present_value_display",
                                         "status_flags", "written", "status")})
        blob = {
            "saved_at": time.time(),
            "instance": inst,
            "count": meta.get("reported_count"),
            "database_revision": meta.get("database_revision"),
            "skipped_types": meta.get("skipped_types", 0),
            "enabled": sorted(settings.enabled_types()),
            # Persist the RPM batch width this controller accepted, so the
            # first sweep after an app restart does not pay the reject-and-
            # halve that the previous session already discovered.
            "learned": _learned_for(key),
            # And how many properties per object it takes in one request.
            "max_width": LEARNED_WIDTH.get(key),
            "objects": objects,
        }
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(blob, fh)
        os.replace(tmp, path)
    except OSError:
        pass


def _with_report(row: dict, values: dict) -> dict:
    """*row* with what the controller reported for it (COV)."""
    row = dict(row)
    present = values.get(PROPERTIES["present-value"])
    if present is not None:
        row["present_value"] = json_safe(present)
        row["present_value_display"] = format_value(
            present, row["type"], row.get("state_text"), row.get("binary_text"))
        row["stale"] = False
    flags = values.get(PROPERTIES["status-flags"])
    if flags is not None:
        row["status_flags"] = json_safe(flags)
        row["status"] = status_from_flags(flags) or row.get("status")
    return row


def _with_reports(key: str, rows: list, since: int) -> list:
    """*rows* of a sweep that began at *since*, with every later report.

    A sweep of a large controller takes seconds: a point that changed after
    its batch was read would go back to its old value until the next one.
    """
    late = {point: values for point, values, _at in COV.changes(key, since)[1]}
    return [_with_report(o, late[(o["type"], o["instance"])])
            if (o["type"], o["instance"]) in late else o for o in rows]


# What a saved list can be wrong about.  Values, status and units are not
# here: every poll reads those.
LIST_FIELDS = ("name", "description", "state_text", "binary_text")
# Leaf work waits in BATCH_POOL, never here, so a check cannot starve a poll.
CHECK_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="listcheck")
_CHECKING: set = set()
_CHECKING_GUARD = threading.Lock()
# A check that could not be finished is tried again after this long, then
# after twice as long each time, to an hour.
CHECK_RETRY_SECONDS, CHECK_RETRY_MAX = 60.0, 3600.0


def _start_list_check(key: str, address, kind: str, addr: str, inst: int,
                      meta: dict) -> None:
    """Read the names of an unchecked list again, in the background, once."""
    if meta.get("list_state") != "unchecked" or time.monotonic() < meta.get("check_after", 0):
        return
    with _CHECKING_GUARD:
        if key in _CHECKING:
            return
        _CHECKING.add(key)

    def run():
        try:
            _check_saved_list(key, address, kind, addr, inst, meta)
        except Exception:  # noqa: BLE001 - it stays unchecked, and says so
            wait = min(meta.get("check_wait", CHECK_RETRY_SECONDS / 2) * 2, CHECK_RETRY_MAX)
            meta["check_wait"] = wait
            meta["check_after"] = time.monotonic() + wait
        finally:
            with _CHECKING_GUARD:
                _CHECKING.discard(key)
    CHECK_POOL.submit(run)


def _lost_in_reading(old: dict, new: dict) -> bool:
    """True when *new* lacks what *old* has because it was not read: a lost
    reply must not replace a good name with bacpro's own placeholder."""
    placeholder = f"{new['short']}-{new['instance']}"
    return ((new["name"] == placeholder and old["name"] != placeholder)
            or any(old.get(f) and not new.get(f) for f in ("state_text", "binary_text")))


def _with_live_fields(new: dict, old) -> dict:
    """*new*'s names with the value *old* already shows."""
    row = dict(new)
    for field in ("present_value", "units_id", "units", "status_flags", "status", "stale",
                  "written"):
        if old and field in old:
            row[field] = old[field]
    row.setdefault("present_value", None)
    row.setdefault("status_flags", None)
    row.setdefault("status", "Unknown")
    row["present_value_display"] = (
        "\u2014" if row["present_value"] is None
        else format_value(row["present_value"], row["type"], row.get("state_text"),
                          row.get("binary_text")))
    return row


def _check_saved_list(key: str, address, kind: str, addr: str, inst: int, meta: dict) -> None:
    fresh = _walk_device(address, kind, addr, inst, with_live=False)
    if fresh["incomplete"]:
        raise RuntimeError("part of the list was not read")
    with _load_lock(key):
        if CACHE.get(key) is not meta:
            return                          # cleared or replaced meanwhile
        old = {(o["type"], o["instance"]): o for o in meta["objects"]}
        rows, changes = [], 0
        for item in fresh["objects"]:
            before = old.pop((item["type"], item["instance"]), None)
            if before is not None and _lost_in_reading(before, item):
                raise RuntimeError("part of the list was not read")
            if before is None or any((before.get(f) or None) != (item.get(f) or None)
                                     for f in LIST_FIELDS):
                changes += 1
            rows.append(_with_live_fields(item, before))
        changes += len(old)                 # points that are gone
        fresh.update(objects=rows, loaded_at=meta.get("loaded_at", 0.0),
                     list_changes=changes)
        # A new object, not an edit of the old one: a poll that is reading now
        # writes its rows, with the old names, into the one it started from.
        CACHE[key] = fresh
        _save_device_cache(key, fresh, inst)


def check_point(address, inst: int, obj_type: int, instance: int) -> dict:
    """Read one point's name and labels again and correct the list with them.

    Raises when they could not be read: the caller must not go on as if the
    point had been checked.
    """
    kind, addr = resolve_address(address)
    key = f"{kind}:{addr}/{inst}"
    old = _cached_point(key, obj_type, instance)
    if old is None:
        raise RuntimeError("This point is not in the open controller's list.")
    # On its own first: it raises where a batch would leave a gap.
    link_read(addr, obj_type, instance, PROPERTIES["object-name"], device=inst,
              timeout=max(0.75, inv.timeout_for(key, 1.5)))
    new = read_metadata_batch(addr, inst, [(obj_type, instance)], device=inst)[0]
    if _lost_in_reading(old, new):
        # Gone from the controller, or just not read?  Only its own refusal
        # says they are gone.
        prop, index = ((PROPERTIES["state-text"], 1) if old.get("state_text")
                       else (ACTIVE_TEXT, None))
        try:
            link_read(addr, obj_type, instance, prop, index=index, device=inst)
        except BacnetTimeout:
            raise
        except BacnetError:
            pass
        else:
            raise RuntimeError("The point could not be read in full. Try again.")
    changed = any((old.get(f) or None) != (new.get(f) or None) for f in LIST_FIELDS)
    was = {f: old.get(f) for f in LIST_FIELDS}
    row = _with_live_fields(new, old)
    row["commandable"] = old.get("commandable", new["commandable"])
    with _load_lock(key):
        current = _cached_point(key, obj_type, instance)
        if current is not None:
            current.update({f: row[f] for f in LIST_FIELDS + ("present_value_display",)})
    return {"changed": changed, "was": was, "point": row}


def load_device(address, inst: int, refresh: bool = False,
                only_types=None, quick: bool = False) -> dict:
    """The points of a controller and their values.

    ``quick``: when the list comes from an earlier session, return it before
    any value is read (``values_pending``); the caller asks again for them.
    """
    kind, addr = resolve_address(address)
    key = f"{kind}:{addr}/{inst}"
    # A refresh that lands within a couple of seconds of a completed walk is
    # almost always a double-click or a poll racing a button press.  Reuse the
    # result instead of walking the device again.
    fresh_window = 2.0

    opened_now = CACHE.get(key) is None

    def cached(force: bool):
        entry = CACHE.get(key)
        if entry is None:
            return None
        if force and time.monotonic() - entry.get("loaded_at", 0) > fresh_window:
            return None
        return entry

    meta = cached(False)
    walked_now = False
    if meta is None:
        # Serialise the walk per device.  A poll that arrives while the first
        # walk is still running waits here instead of launching a competing
        # walk, then picks up the result the first caller cached.
        with _load_lock(key):
            meta = cached(False)
            if meta is None:
                # Circuit breaker: after three consecutive failures the device
                # is quarantined instead of being re-walked on every poll.  One
                # dead controller must not cost the operator four seconds every
                # four seconds for the rest of the session.
                # Per device: one dead controller behind a router used to
                # quarantine every healthy one that shares its address.
                breaker_key = key
                if not inv.breaker_allows(breaker_key):
                    state = inv.breaker_state(breaker_key)
                    raise RuntimeError(
                        f"Device {inst} is quarantined after {state['fails']} "
                        "consecutive failed reads. It answered Who-Is but not "
                        "ReadProperty. Check the firewall, then press Refresh "
                        "to try again.")
                try:
                    meta = _load_device_cache(key, address, inst)
                    if meta is None:
                        meta = _walk_device(address, kind, addr, inst)
                        _save_device_cache(key, meta, inst)
                        walked_now = True
                except DeviceSilent as exc:
                    # Nothing is cached: an object list with holes in it would
                    # be served from disk for a week.
                    message = (f"Device {inst} stopped answering while its points "
                               "were being read. Press Refresh to try again.")
                    inv.breaker_fail(breaker_key, message)
                    raise RuntimeError(message) from exc
                except Exception as exc:
                    inv.breaker_fail(breaker_key, str(exc))
                    raise
                inv.breaker_ok(breaker_key)
                CACHE[key] = meta
            else:
                # A disk-cache hit still belongs in the in-memory cache, or the
                # next concurrent poll re-reads the disk and re-does the live
                # pass instead of sharing this one.
                CACHE[key] = meta

    if quick and opened_now and not refresh and meta.get("from_disk") \
            and not meta.get("loaded_at"):
        rows = sorted((dict(o) for o in meta["objects"]),
                      key=lambda item: (item["type"], item["instance"]))
        return {"objects": rows, "stats": {
            "objects": len(rows),
            "points": sum(1 for o in rows if o["type"] != 8),
            # Not 0: nobody has looked yet.
            "alarms": None, "faults": None, "overrides": None,
            "reported_count": meta.get("reported_count", len(rows)),
            "truncated": False, "skipped_types": meta.get("skipped_types", 0),
            "stale": False, "sweep_ms": None, "values_pending": True,
            "list_state": meta.get("list_state", "checked"), "list_changes": 0,
            "incomplete": False}}

    # Refresh also asks whether the controller has been reprogrammed since its
    # list was read: the list was otherwise kept for the whole session.
    if refresh and not opened_now and meta.get("list_state") == "checked" \
            and meta.get("database_revision") is not None:
        count, revision = _list_stamp(address, inst)
        if None not in (count, revision) and \
                (count, revision) != (meta.get("reported_count"), meta["database_revision"]):
            meta["list_state"] = "unchecked"
            _forget_point_facts(key)

    # A walk now returns metadata *and* live values, so a load that just
    # completed does not need a second full sweep.  Only a later poll does.
    # The check is on an actual value, not just the key: a device that refuses
    # the merged request leaves ``present_value`` present-but-None, and treating
    # that as "already live" is what showed every point as blank.
    #
    # Refresh is different: it is an explicit instruction to re-read every
    # point value, so it always sweeps.  It reuses the cached object list
    # rather than walking the controller again -- the point set does not
    # change between polls, and re-walking made the button feel slow for no
    # gain.  A device that has never been walked still gets a full walk above.
    has_live = any(o.get("present_value") is not None
                   for o in meta["objects"] if o["type"] != 8)
    # A walk that just finished already carried the live values in the same
    # request, so sweeping again would read present-value and status-flags a
    # second time for every point -- a third of the requests on a first load,
    # and pure waste on a device without RPM where each read is a round trip.
    # ``stale``: the device did not answer this sweep (powered down, rebooting,
    # unplugged).  The sweep gave up after one probe and every row keeps its
    # last value, so the console can say so instead of hanging for minutes.
    stale = False
    # How long a full value sweep took.  The console waits at least four
    # sweep-times between polls, so polling never keeps a slow device (an
    # MS/TP trunk behind a router, an old controller) more than ~20% busy.
    sweep_ms = None
    if walked_now and has_live:
        live_objects = [dict(o) for o in meta["objects"]]
    elif not refresh and time.monotonic() - meta.get("loaded_at", 0) <= fresh_window and has_live:
        live_objects = [dict(o) for o in meta["objects"]]
    elif only_types:
        # Refresh just the point types the operator is looking at.  The rest of
        # the table keeps the values it already had, so pressing Refresh on the
        # Analog tab does not re-read ninety binary values over a slow MS/TP
        # link.
        subset = [o for o in meta["objects"] if o["type"] in only_types]
        mark = liveness_mark(key)
        reported = COV.mark()
        fresh = {(o["type"], o["instance"]): o
                 for o in _with_reports(key, read_live_batch(address, subset, device=inst),
                                        reported)}
        live_objects = []
        for o in meta["objects"]:
            updated = fresh.get((o["type"], o["instance"]))
            live_objects.append(dict(updated) if updated else dict(o))
        stale = device_silent(key) or silent_since(key, mark)
        meta["objects"] = [dict(o) for o in live_objects]
        if not stale:
            meta["loaded_at"] = time.monotonic()
    else:
        mark = liveness_mark(key)
        reported, sweep_started = COV.mark(), time.perf_counter()
        live_objects = _with_reports(
            key, read_live_batch(address, meta["objects"], device=inst), reported)
        sweep_ms = round((time.perf_counter() - sweep_started) * 1000)
        stale = device_silent(key) or silent_since(key, mark)
        # Keep the cache in step with what the operator is now looking at, so
        # the next poll shows the refreshed values instead of the pre-refresh
        # ones it was holding.
        meta["objects"] = [dict(o) for o in live_objects]
        if not stale:
            meta["loaded_at"] = time.monotonic()

    if not stale:
        _start_list_check(key, address, kind, addr, inst, meta)

    # Flag the points the operator has written this session.  Done on the way
    # out so a poll can never clear the badge.
    for o in live_objects:
        o["written"] = WRITTEN.get(f"{key}/{o['type']}:{o['instance']}")
    live_objects.sort(key=lambda item: (item["type"], item["instance"]))

    points = [o for o in live_objects if o["type"] != 8]
    alarms = sum(1 for o in points if o["status"] == "Alarm")
    faults = sum(1 for o in points if o["status"] == "Fault")
    overrides = sum(1 for o in points if o["status"] == "Overridden")

    return {
        "objects": live_objects,
        "stats": {
            "objects": len(live_objects),
            "points": len(points),
            "alarms": alarms,
            "faults": faults,
            "overrides": overrides,
            "reported_count": meta.get("reported_count", len(live_objects)),
            "truncated": meta.get("truncated", False),
            "skipped_types": meta.get("skipped_types", 0),
            "stale": stale,
            "sweep_ms": sweep_ms,
            "values_pending": False,
            "list_state": meta.get("list_state", "checked"),
            "list_changes": meta.get("list_changes", 0),
            "incomplete": bool(meta.get("incomplete")),
        },
    }


def audit(entry: dict):
    audit_log.record(entry)


# ---------------------------------------------------------------------------
# Scan engine
#
# Discovery is not one action, it is a small pipeline: presence (Who-Is / I-Am,
# one broadcast, N replies) then depth (Device object + summary, one unicast
# read per device).  The console used to wait for both before painting a single
# row, which made a 200-device site feel broken even when it was working.  Now
# presence returns in a second or two and the depth phase streams into the rows
# that are already on screen.
# ---------------------------------------------------------------------------
import uuid

SCANS: dict[str, dict] = {}
_SCAN_GUARD = threading.Lock()
# Wide enough that controllers which answer Who-Is but ignore reads overlap
# instead of queueing: each costs at most SUMMARY_BUDGET, and per-address
# traffic is still capped by SCAN_PER_ADDRESS.
SCAN_POOL = ThreadPoolExecutor(max_workers=32, thread_name_prefix="scan")
SCAN_KEEP = 8
SCAN_TTL = 1800.0

STATUS_LABELS = {
    "probing": "Reading",
    "identified": "Identified",
    "unreadable": "Unreadable",
    "refused": "Refused",
    "conflict": "Conflict",
    "silent": "Silent",
}


def _scan_log(job: dict, kind: str, message: str, **extra):
    entry = {"t": round(time.monotonic() - job["started"], 3), "kind": kind,
             "message": message}
    entry.update(extra)
    job["log"].append(entry)
    del job["log"][:-400]


def _log_unsent(job: dict) -> None:
    """Put datagrams the OS refused in the scan log, rather than let a refused
    send read as "no device there"."""
    stats = getattr(ip_client, "last_who_is", None)
    if stats and stats.get("failed"):
        _scan_log(job, "warn",
                  f"{stats['failed']} of {stats['sent']} Who-Is datagrams could not be "
                  f"sent ({stats['error']}); those destinations were never asked.")


def _row_key(instance: int, address: str, port: int, transport: str) -> str:
    return f"{instance}|{transport}:{address}:{port}"


def _row_from_iam(iam: dict, transport: str) -> dict:
    inst = int(iam.get("device_instance"))
    if transport == "mstp":
        mac = iam.get("mac")
        address, port = f"MS/TP {mac}", 0
    else:
        raw = iam.get("address")
        address = raw[0] if isinstance(raw, (tuple, list)) else raw
        port = iam.get("port", ip_client.bacnet_port)
    return {
        "key": _row_key(inst, address, port, transport),
        "instance": inst,
        "name": f"Device-{inst}",
        "address": address,
        "port": port,
        "mac": iam.get("mac") if transport == "mstp" else None,
        "transport": transport,
        "vendor": vendor_label(iam.get("vendor_id")),
        "vendor_id": iam.get("vendor_id"),
        "model": "\u2014",
        "firmware": "\u2014",
        "software": "\u2014",
        "location": "\u2014",
        "protocol_version": None,
        "protocol_revision": None,
        "system_status": "Unknown",
        "max_apdu": None,
        "segmentation": "Unknown",
        "database_revision": None,
        "max_apdu_from_iam": iam.get("max_apdu"),
        "segmentation_from_iam": iam.get("segmentation"),
        "network": iam.get("snet"),
        "remote_mac": _hex_mac(iam.get("sadr")),
        "via_router": iam.get("snet") is not None,
        "status": "probing",
        "detail": "Answered Who-Is. Reading the Device object\u2026",
        "rtt_ms": None,
        "drift": None,
    }


def _recount(job: dict) -> None:
    counts = {"discovered": 0, "identified": 0, "unreadable": 0, "refused": 0,
              "conflict": 0, "silent": 0, "probing": 0}
    for row in list(job["rows"].values()):
        status = row.get("status") or "probing"
        counts[status] = counts.get(status, 0) + 1
        if status != "silent":
            counts["discovered"] += 1
    job["counts"] = counts


_AUTO_FOREIGN = {"target": None, "failed_at": 0.0, "error": None}
AUTO_FOREIGN_RETRY = 60.0


def _auto_foreign(saved: Optional[dict] = None) -> Optional[str]:
    """Settings, Routing & BBMD, "Register as a foreign device automatically"
    (friendly-bohr 6741c55).

    Before a broadcast BACnet/IP scan, register with the saved BBMD so it
    distributes the scan's Who-Is on its own subnet too.  Nothing happens
    unless the toggle is on and an address is saved, or when this PC is
    already registered there.  A failure is reported, never fatal to the
    scan, and the same BBMD is not tried again for a minute, so an
    unreachable one does not add its timeout to every scan.  Returns a line
    for the scan log, or None.
    """
    saved = settings.snapshot() if saved is None else saved
    raw = str(saved.get("route_bbmd") or "").strip()
    if not saved.get("route_foreign") or not raw:
        return None
    try:
        target = _bbmd_target(raw)
    except Exception as exc:  # noqa: BLE001
        return f"Automatic BBMD registration skipped: '{raw}' is not an address ({exc})"
    current = ip_client.foreign_status()
    if current and current.get("bbmd") == f"{target[0]}:{target[1]}":
        return None
    if (_AUTO_FOREIGN["target"] == target
            and time.monotonic() - _AUTO_FOREIGN["failed_at"] < AUTO_FOREIGN_RETRY):
        return None
    ttl = int(saved.get("route_ttl") or 300)
    try:
        result = ip_client.start_foreign_registration(target, ttl)
        ok, message = bool(result.get("ok")), result.get("message") or ""
    except Exception as exc:  # noqa: BLE001
        ok, message = False, str(exc) or type(exc).__name__
    audit({"time": time.time(), "action": "bbmd-register", "target": raw,
           "ttl": ttl, "ok": ok, "automatic": True})
    if ok:
        _AUTO_FOREIGN.update(target=None, failed_at=0.0, error=None)
        return f"Registered with BBMD {raw} as a foreign device (TTL {ttl} s)"
    _AUTO_FOREIGN.update(target=target, failed_at=time.monotonic(), error=message)
    return f"Automatic BBMD registration with {raw} failed: {message}"


def _presence(job: dict, params: dict) -> None:
    """Phase 1: Who-Is and I-Am, with no per-device reads at all."""
    timeout = params["timeout"]
    transport = params["transport"]
    ranges = params["ranges"]
    targets = params["targets"]
    previous = params["previous"]

    if scan_uses_mstp(transport):
        if not mstp_connected():
            raise RuntimeError("MS/TP is not connected")
        found = MSTP["transport"].who_is(timeout=timeout, ranges=ranges or None,
                                         global_broadcast=params.get("global", True))
        used = "mstp"
        if ranges:
            found = [iam for iam in found
                     if instance_in_ranges(iam.get("device_instance"), ranges)]
    else:
        iface = params["iface"]
        ip_client.use_adapter(iface)
        # Unicast Who-Is to every known address first: it re-verifies the
        # instance <-> address binding without disturbing the broadcast domain,
        # and it is the cheap half of an incremental scan.  The broadcast pass
        # still runs, for devices that are new or have moved.
        # Scanning by IP: the operator named controllers, so ask exactly those
        # addresses and keep only their answers.  No broadcast, no re-verify
        # sweep of every known device -- that is what makes a targeted scan
        # come back in a fraction of a second on a site with 200 controllers.
        by_ip = params.get("by_ip", targeted_by_ip(targets))
        if not by_ip:
            note = _auto_foreign()
            if note:
                _scan_log(job, "phase", note)
        known = ([tuple(t) for t in inv.known_targets()]
                 if params["reverify"] and not by_ip else [])
        explicit = list(targets)
        for item in known:
            if item not in explicit:
                explicit.append(item)
        routed = dict(networks=params.get("networks") or None,
                      global_broadcast=params.get("global", True))
        ip_client.last_who_is = None
        found = ip_client.who_is(targets=explicit or None, ranges=ranges,
                                 timeout=timeout, broadcasts=params["broadcasts"] or None,
                                 unicast_only=by_ip, **routed)
        found = filter_to_targets(found, targets, by_ip)
        if by_ip:
            _scan_log(job, "phase",
                      f"Directed Who-Is to {len(targets)} address"
                      + ("es" if len(targets) != 1 else "")
                      + (f" (capped at {MAX_TARGET_HOSTS:,})"
                         if len(targets) >= MAX_TARGET_HOSTS else ""))
        _log_unsent(job)
        foreign = ip_client.foreign_status()
        if by_ip and not found and foreign:
            # Registered with a BBMD: behind NAT or a VPN it can be the only way
            # to that subnet.  Ask it to distribute the Who-Is (what 1.8.0 always
            # did), and still keep only the named addresses' answers.
            _scan_log(job, "phase", f"No direct answer; asking BBMD {foreign['bbmd']} "
                                    "to distribute the Who-Is")
            ip_client.last_who_is = None
            found = ip_client.who_is(targets=explicit or None, ranges=ranges,
                                     timeout=timeout, unicast_only=True,
                                     distribute=True, **routed)
            found = filter_to_targets(found, targets, by_ip)
            _log_unsent(job)
        used = "ip"
        if not found and iface and not targets:
            ip_client.set_local_ip("")
            ip_client.last_who_is = None
            found = ip_client.who_is(targets=None, ranges=ranges, timeout=timeout,
                                     broadcasts=params["broadcasts"] or None, **routed)
            _log_unsent(job)
        if ranges:
            found = [iam for iam in found
                     if instance_in_ranges(iam.get("device_instance"), ranges)]

    job["transport"] = used
    job["phase"] = "reading"

    for iam in found:
        row = _row_from_iam(iam, used)
        existing = job["rows"].get(row["key"])
        if existing:
            continue
        # Same instance from a second address is a duplicate identity -- a real
        # commissioning fault, and never something to overwrite silently.
        clash = next((other for other in job["rows"].values()
                      if other["instance"] == row["instance"]
                      and other["key"] != row["key"]), None)
        if clash:
            row["status"] = "conflict"
            row["detail"] = (f"Device instance {row['instance']} is answering from "
                             f"two addresses: {clash['address']} and {row['address']}. "
                             "One of them is misconfigured.")
            clash["status"] = "conflict"
            clash["detail"] = row["detail"]
            _scan_log(job, "conflict",
                      f"Instance {row['instance']} answered from two addresses",
                      instance=row["instance"])
        elif row["instance"] not in previous:
            row["drift"] = "new"
        else:
            prior = inv.describe(row["instance"])
            old = [b["address"] for b in prior.get("bindings", []) if b["transport"] == "ip"]
            if old and row["transport"] == "ip" and old[-1] != row["address"]:
                row["drift"] = "moved"
                row["detail"] = f"Moved from {old[-1]} to {row['address']}."
        job["rows"][row["key"]] = row
        _scan_log(job, "iam",
                  f"I-Am {row['instance']} from {row['address']}"
                  + (f" ({row['vendor']})" if row["vendor"] != "Unknown" else ""),
                  instance=row["instance"])

    # Drift, the other direction: devices we knew about that stayed silent.
    if params["report_missing"] and not ranges and not targets:
        for instance in sorted(previous):
            if any(row["instance"] == instance for row in job["rows"].values()):
                continue
            record = inv.describe(instance)
            binding = next((b for b in reversed(record.get("bindings", []))
                            if b["transport"] == "ip"), None)
            if not binding:
                continue
            job["rows"][f"{instance}|missing"] = {
                "key": f"{instance}|missing",
                "instance": instance,
                "name": record.get("name") or f"Device-{instance}",
                "address": binding["address"],
                "port": binding["port"],
                "mac": None,
                "transport": "ip",
                "vendor": vendor_label(record.get("vendor_id")),
                "vendor_id": record.get("vendor_id"),
                "model": record.get("model") or "\u2014",
                "firmware": "\u2014", "software": "\u2014", "location": "\u2014",
                "protocol_version": None, "protocol_revision": None,
                "system_status": "Unknown", "max_apdu": None,
                "segmentation": "Unknown", "database_revision": None,
                "max_apdu_from_iam": None, "segmentation_from_iam": None,
                "status": "silent",
                "detail": ("Seen on a previous scan but did not answer this one. "
                           "Powered down, off the network, or behind a router."),
                "rtt_ms": None,
                "drift": "missing",
            }
            _scan_log(job, "silent", f"{instance} did not answer this scan",
                      instance=instance)

    job["total"] = sum(1 for row in job["rows"].values()
                       if row["status"] == "probing")
    _recount(job)
    job["presence_ms"] = round((time.monotonic() - job["started"]) * 1000)
    _scan_log(job, "phase",
              f"Presence complete in {job['presence_ms']} ms: "
              f"{job['counts']['discovered']} device(s) answered")


def _enrich(job: dict, params: dict) -> None:
    """Phase 2: read the Device object for each row, streaming as we go."""
    pending = [row for row in list(job["rows"].values())
               if row["status"] == "probing"]
    done = 0

    def work(row):
        if job["cancelled"]:
            return row, None, "cancelled"
        if row["transport"] == "mstp":
            address = row["mac"]
        else:
            address = (row["address"], row["port"])
        iam = {"device_instance": row["instance"],
               "address": row["address"], "port": row["port"],
               "vendor_id": row.get("vendor_id"),
               "max_apdu": row.get("max_apdu_from_iam"),
               "segmentation": row.get("segmentation_from_iam"),
               "snet": row.get("network"), "sadr": row.get("remote_mac"),
               "mac": row.get("mac")}
        try:
            summary = read_device_summary(address, iam)
            return row, summary, None
        except Exception as exc:  # noqa: BLE001
            return row, None, str(exc)

    futures = {SCAN_POOL.submit(work, row): row for row in pending}
    for future in as_completed(futures):
        row, summary, error = future.result()
        done += 1
        if error == "cancelled":
            continue
        if summary:
            for field, value in summary.items():
                if field in ("status", "detail"):
                    continue
                row[field] = value
            row["status"] = summary.get("status", "identified")
            row["detail"] = summary.get("detail")
            _scan_log(job, "read",
                      f"{row['instance']} {row['name']} \u2014 "
                      f"{row['status']} in {round((time.monotonic() - job['started']) * 1000)} ms",
                      instance=row["instance"])
        else:
            row["status"] = "refused" if error and (
                "reject" in error.lower() or "abort" in error.lower()
                or "error" in error.lower()) else "unreadable"
            row["detail"] = error or "The device did not answer the summary read."
            _scan_log(job, "error", f"{row['instance']} \u2014 {row['status']}: {error}",
                      instance=row["instance"])
        job["completed"] = done
        _recount(job)

    job["completed"] = done
    _recount(job)
    if job["cancelled"]:
        job["phase"] = "cancelled"
        _scan_log(job, "phase", f"Cancelled after {done} of {len(pending)} devices")
    else:
        job["phase"] = "done"
        _scan_log(job, "phase",
                  f"Complete: {job['counts']['identified']} identified, "
                  f"{job['counts']['unreadable']} unreadable, "
                  f"{job['counts']['conflict']} conflicts, "
                  f"{job['counts']['silent']} silent")
    job["finished"] = time.monotonic()
    inv.save()


def _prune_scans() -> None:
    now = time.monotonic()
    with _SCAN_GUARD:
        stale = [sid for sid, job in SCANS.items()
                 if job.get("finished") and now - job["finished"] > SCAN_TTL]
        for sid in stale:
            SCANS.pop(sid, None)
        if len(SCANS) > SCAN_KEEP:
            ordered = sorted(SCANS.values(), key=lambda job: job["started"])
            for job in ordered[:-SCAN_KEEP]:
                if job.get("finished"):
                    SCANS.pop(job["id"], None)


def start_scan(params: dict) -> dict:
    """Run phase 1 synchronously, then hand phase 2 to a background thread."""
    _prune_scans()
    job = {
        "id": uuid.uuid4().hex[:12],
        "started": time.monotonic(),
        "finished": None,
        "phase": "presence",
        "cancelled": False,
        "rows": {},
        "log": [],
        "counts": {},
        "total": 0,
        "completed": 0,
        "presence_ms": None,
        "transport": params["transport"],
        "error": None,
    }
    with _SCAN_GUARD:
        SCANS[job["id"]] = job
    try:
        _presence(job, params)
    except Exception as exc:  # noqa: BLE001 - a failed scan is a result, not a crash
        job["phase"] = "failed"
        job["error"] = str(exc)
        job["finished"] = time.monotonic()
        _scan_log(job, "error", str(exc))
        return job
    threading.Thread(target=_enrich, args=(job, params), daemon=True,
                     name=f"scan-{job['id']}").start()
    return job


def scan_payload(job: dict, log_tail: int = 60) -> dict:
    rows = sorted(job["rows"].values(),
                  key=lambda row: (row["instance"], row["address"]))
    return {
        "id": job["id"],
        "phase": job["phase"],
        "done": job["phase"] in ("done", "cancelled", "failed"),
        "cancelled": job["cancelled"],
        "error": job["error"],
        "transport": job["transport"],
        "elapsed_ms": round((time.monotonic() - job["started"]) * 1000),
        "presence_ms": job["presence_ms"],
        "total": job["total"],
        "completed": job["completed"],
        "counts": job["counts"],
        "devices": rows,
        "log": job["log"][-log_tail:],
    }


def parse_networks(raw) -> list:
    """Parse a comma/space separated list of BACnet network numbers.

    A network number is the DNET of a segment behind a BACnet router -- an
    ARCNET or MS/TP LAN that a Who-Is only reaches when it is addressed to that
    network (or to the global broadcast).  Values are clamped to 1..0xFFFE;
    anything unparseable is ignored rather than aborting the scan.
    """
    nets = []
    for token in str(raw or "").replace(";", ",").replace(" ", ",").split(","):
        token = token.strip()
        if not token:
            continue
        try:
            net = int(token, 0)
        except (TypeError, ValueError):
            continue
        if 1 <= net <= 0xFFFE and net not in nets:
            nets.append(net)
    return nets


def _iface_param(raw, saved) -> str:
    """The adapter address to scan from; "" is every adapter.

    "all" is the operator's choice of every adapter.  Nothing given means the
    saved "Preferred adapter".
    """
    raw = str(raw or "").strip()
    if raw.lower() == "all":
        return ""
    return raw or (saved.get("adapt_iface") or "").strip()


def _scan_params(source) -> dict:
    raw_ranges = (source.get("instances") or "").strip()
    ranges = parse_instance_ranges(raw_ranges)
    problem = instance_ranges_error(raw_ranges)
    if problem or (raw_ranges and not ranges):
        raise ValueError(problem or f"'{raw_ranges}' is not a device ID or range. "
                                    "Use 1001 or 1001-1050.")
    raw_targets = (source.get("targets") or "").strip()
    problem = targets_error(raw_targets)
    if problem:
        # A mistyped IP must not quietly become a broadcast of the whole site.
        raise ValueError(problem)
    targets = parse_targets(raw_targets)
    if targets and scan_uses_mstp(source.get("transport", "auto")):
        # An MS/TP Who-Is is a serial broadcast: the address would be ignored
        # and the operator would get every MS/TP device instead of "only this".
        raise ValueError(MSTP_TARGETS_ERROR)
    saved = settings.snapshot()

    def _flag(name, fallback):
        raw = source.get(name)
        if raw is None or raw == "":
            return bool(saved.get(fallback, True))
        return str(raw).strip().lower() not in ("0", "false", "no", "off")

    raw_timeout = source.get("timeout")
    if raw_timeout in (None, ""):
        timeout = float(saved.get("disc_timeout") or 3.0)
    else:
        try:
            timeout = float(raw_timeout)
        except (TypeError, ValueError):
            timeout = float(saved.get("disc_timeout") or 3.0)
    timeout = min(max(timeout, 1.0), 15.0)

    raw_broadcasts = (source.get("broadcasts") or "").strip()
    raw_networks = (source.get("networks") or "").strip()
    broadcasts = [addr.strip() for addr in
                  (raw_broadcasts or saved.get("adapt_extra") or "").split(",")
                  if addr.strip()]
    if not raw_networks:
        raw_networks = (saved.get("disc_networks")
                        or saved.get("route_networks") or "")
    return {
        "timeout": timeout,
        "transport": source.get("transport", "auto"),
        "ranges": ranges,
        "targets": targets,
        "by_ip": scan_by_ip(raw_targets, targets),
        "iface": _iface_param(source.get("iface"), saved),
        "broadcasts": broadcasts,
        "networks": parse_networks(raw_networks),
        "global": _flag("global", "disc_global"),
        "reverify": _flag("reverify", "disc_reverify"),
        "report_missing": _flag("missing", "disc_report_missing"),
        "previous": set(inv.known_instances()),
    }


@app.route("/api/scan/start", methods=["POST"])
def api_scan_start():
    source = request.get_json(silent=True) or request.args
    try:
        params = _scan_params(source)
    except (ValueError, TypeError) as exc:
        return jsonify({"error": str(exc)}), 400
    job = start_scan(params)
    if job["phase"] == "failed":
        return jsonify({"error": job["error"], "scan_id": job["id"]}), 502
    return jsonify(scan_payload(job))


@app.route("/api/scan/status")
def api_scan_status():
    scan_id = request.args.get("id", "")
    with _SCAN_GUARD:
        job = SCANS.get(scan_id)
    if job is None:
        return jsonify({"error": "unknown scan"}), 404
    return jsonify(scan_payload(job))


@app.route("/api/scan/cancel", methods=["POST"])
def api_scan_cancel():
    body = request.get_json(silent=True) or {}
    scan_id = body.get("id") or request.args.get("id", "")
    with _SCAN_GUARD:
        job = SCANS.get(scan_id)
    if job is None:
        return jsonify({"error": "unknown scan"}), 404
    job["cancelled"] = True
    _scan_log(job, "phase", "Cancel requested \u2014 keeping completed results")
    return jsonify(scan_payload(job))


@app.route("/api/devices/recheck", methods=["POST"])
def api_devices_recheck():
    """Re-read the Device object of a few controllers, without a full scan.

    The "Retry unreadable" button on Discovered devices, and the one automatic
    retry after a scan (vigilant-pasteur 12256f8, 12ef110).  A controller that
    missed the scan's summary read -- a busy MS/TP trunk, a device that was
    rebooting -- usually answers a moment later, and asking just those devices
    takes seconds instead of a whole new Who-Is sweep.  Reads only.
    """
    body = request.get_json(silent=True) or {}
    wanted = body.get("devices") if isinstance(body, dict) else None
    if not isinstance(wanted, list) or not wanted:
        return jsonify({"error": "devices is required"}), 400
    rows = []
    for item in wanted[:256]:
        if not isinstance(item, dict):
            continue
        try:
            inst = int(item["instance"])
        except (KeyError, TypeError, ValueError):
            continue
        if not 0 <= inst <= 4194302:
            continue
        transport = item.get("transport") or "ip"
        try:
            if transport == "mstp":
                address = int(item.get("mac"))
            else:
                address = (str(item["address"]), int(item.get("port") or ip_client.bacnet_port))
        except (KeyError, TypeError, ValueError):
            continue
        iam = {"device_instance": inst,
               "address": item.get("address"), "port": item.get("port"),
               "vendor_id": item.get("vendor_id"),
               "max_apdu": item.get("max_apdu_from_iam"),
               "segmentation": item.get("segmentation_from_iam"),
               "snet": item.get("network"), "sadr": item.get("remote_mac"),
               "mac": item.get("mac")}
        rows.append((item, address, iam))

    def work(entry):
        item, address, iam = entry
        try:
            return item, read_device_summary(address, iam), None
        except Exception as exc:  # noqa: BLE001
            return item, None, str(exc)

    out = []
    futures = [SCAN_POOL.submit(work, entry) for entry in rows]
    for future in as_completed(futures):
        item, summary, error = future.result()
        row = dict(item)
        if summary:
            row.update(summary)
            row["status"] = summary.get("status", "identified")
            row["detail"] = summary.get("detail")
            if row.get("drift") == "missing":
                row["drift"] = None
        else:
            # The same classification as the scan's own summary pass.
            row["status"] = "refused" if error and (
                "reject" in error.lower() or "abort" in error.lower()
                or "error" in error.lower()) else "unreadable"
            row["detail"] = error or "The device did not answer the summary read."
        out.append(row)
    # Keep the most recent scan in step, so a page reload shows the result.
    with _SCAN_GUARD:
        latest = next(reversed(SCANS.values()), None)    # kept in starting order
    if latest is not None:
        for row in out:
            for existing in latest["rows"].values():
                if (existing.get("instance") == row.get("instance")
                        and existing.get("address") == row.get("address")
                        and existing.get("port") == row.get("port")):
                    existing.update({k: v for k, v in row.items() if k != "key"})
        _recount(latest)
    inv.save()
    out.sort(key=lambda r: r.get("instance") or 0)
    ok = sum(1 for r in out if r.get("status") == "identified")
    return jsonify({"devices": json_safe(out), "recovered": ok, "asked": len(out)})


@app.route("/api/inventory")
def api_inventory():
    """The persisted identity registry, with address history per device."""
    devices = []
    for instance in inv.known_instances():
        record = inv.describe(instance)
        binding = (record.get("bindings") or [None])[-1]
        record["rtt"] = (inv.rtt_snapshot(_dev_key(
            (binding["address"], binding["port"]), instance))
            if binding and binding.get("transport", "ip") == "ip" else {})
        devices.append(record)
    return jsonify({"devices": devices, "count": len(devices),
                    "path": os.path.join(_data_dir(), "inventory.json")})


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
@app.route("/")
def index():
    return send_from_directory(STATIC_DIR, "index.html")


@app.route("/api/status")
def api_status():
    return jsonify({
        "app": APP_NAME,
        "version": APP_VERSION,
        "simulator": {
            "running": simulator.running,
            "port": simulator.port,
            "devices": simulator.summary() if simulator.running else [],
            "requests": simulator.requests,
        },
        "client_port": ip_client.local_port,
        # Owning UDP 47808 is the ideal: it is the only way to hear an I-Am
        # that a device *broadcasts*.  But it is not required to discover, and
        # on a host machine it is usually impossible because the BMS server
        # already holds the port.  In that state bacpro sends the Who-Is from
        # its own ephemeral socket, and a device that answers the request's
        # source address -- which is what ASHRAE 135 requires -- replies
        # straight back to us.  So this is a note, not a failure.
        "firewall": firewall.ensure_rule(ip_client.bacnet_port),
        "firewall_warning": firewall.warning(ip_client.bacnet_port),
        "client_port_ok": ip_client.local_port == ip_client.port,
        "client_port_wanted": ip_client.port,
        # The site's BACnet/IP UDP port (Settings): broadcasts and addresses
        # typed without a port.
        "bacnet_port": ip_client.bacnet_port,
        "client_port_warning": _port_warning(),
        "client_port_owners": PORT_STATE.get("owners") or [],
        "client_port_reclaimed_at": PORT_STATE.get("reclaimed_at"),
        "transport": "mstp" if mstp_connected() else "ip",
        "mstp": mstp_summary(),
        "bbmd": {
            "foreign": ip_client.foreign_status(),
            "simulator_bdt": simulator.bdt_entries() if simulator.running else [],
            "simulator_fdt": simulator.fdt_entries() if simulator.running else [],
        },
        "server_time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "settings": settings.snapshot(),
    })


@app.route("/api/simulator/start", methods=["POST"])
def api_simulator_start():
    try:
        if not simulator.running and simulator.port == ip_client.port:
            return jsonify({"error": f"The demo network needs UDP {simulator.port}, which "
                                     "is the BACnet/IP UDP port set in Settings. Choose "
                                     "another BACnet/IP UDP port to run the demo."}), 409
        # Optional: stand in for a BACnet router as well, so the demo network
        # shows the same architecture view a real site with ARCNET / MS-TP
        # downstream devices produces.
        body = request.get_json(silent=True) or {}
        net = _int_field(body, "router_net", 0, 0, 0xFFFE)
        if net:
            simulator.router_net = net
            simulator.devices = dict(simulator.devices)
            from bacnet.simulator import _build_routed_devices
            simulator.devices.update(_build_routed_devices(net))
        simulator.start()
        # Only now does a scan include the simulated building.
        ip_client.demo_target = True
        return jsonify({"running": simulator.running, "devices": simulator.summary()})
    except OSError as exc:
        return jsonify({"error": f"Could not start simulator: {exc}"}), 500


@app.route("/api/simulator/stop", methods=["POST"])
def api_simulator_stop():
    simulator.stop()
    ip_client.demo_target = False
    return jsonify({"running": simulator.running})


@app.route("/api/interfaces")
def api_interfaces():
    """The PC's IPv4 adapters, so the operator can pick the BACnet VLAN.

    A commissioning laptop is usually on several networks at once (wired to the
    plant, Wi-Fi to the office, VPN to head office).  The OS sends a limited
    broadcast out of whichever one owns the default route, which is often not
    the BACnet subnet -- so we expose the list and let the operator choose.
    """
    adapters = netinfo.list_adapters()
    return jsonify({
        "adapters": adapters,
        "broadcasts": netinfo.directed_broadcasts(adapters),
        "bound_ip": ip_client.local_ip or "",
        "local_port": ip_client.local_port,
    })


@app.route("/api/discover")
def api_discover():
    saved = settings.snapshot()

    def _arg(name):
        raw = request.args.get(name)
        return raw if raw not in (None, "") else None

    def _flag(name, key):
        raw = _arg(name)
        if raw is None:
            return bool(saved.get(key, True))
        return raw.strip().lower() not in ("0", "false", "no", "off")

    try:
        timeout = float(_arg("timeout") or saved.get("disc_timeout") or 3.0)
    except (TypeError, ValueError):
        timeout = 3.0
    timeout = min(max(timeout, 1.0), 15.0)
    transport = request.args.get("transport", "auto")
    started = time.perf_counter()
    raw_ranges = (request.args.get("instances") or "").strip()
    ranges = parse_instance_ranges(raw_ranges)
    problem = instance_ranges_error(raw_ranges)
    if problem or (raw_ranges and not ranges):
        # A typo must not silently turn a targeted scan into a full sweep of
        # the network -- on a busy site that is minutes of Who-Is traffic.
        return jsonify({
            "error": problem or f"'{raw_ranges}' is not a device ID or range. "
                                "Use 1001 or 1001-1050."
        }), 400

    foreign_note = None
    if scan_uses_mstp(transport):
        if (request.args.get("targets") or "").strip():
            return jsonify({"error": MSTP_TARGETS_ERROR}), 400
        if not mstp_connected():
            return jsonify({"error": "MS/TP is not connected"}), 400
        try:
            found = MSTP["transport"].who_is(
                timeout=timeout, ranges=ranges or None,
                global_broadcast=_flag("global", "disc_global"))
        except Exception as exc:  # noqa: BLE001
            return jsonify({"error": str(exc)}), 502
        # The ranges went into the Who-Is; filter the replies as well, for
        # devices that answer a ranged Who-Is they are outside of.
        if ranges:
            found = [iam for iam in found
                     if instance_in_ranges(iam.get("device_instance"), ranges)]
        addresses = [iam["mac"] for iam in found]
    else:
        raw_targets = (request.args.get("targets") or "").strip()
        problem = targets_error(raw_targets)
        if problem:
            # Same rule as /api/scan/start: a typo is refused, never broadcast.
            return jsonify({"error": problem}), 400
        targets = parse_targets(raw_targets)
        by_ip = scan_by_ip(raw_targets, targets)
        iface = _iface_param(request.args.get("iface"), saved)
        ip_client.use_adapter(iface)
        if not by_ip:
            foreign_note = _auto_foreign(saved)
        raw_broadcasts = _arg("broadcasts")
        if raw_broadcasts is None:
            raw_broadcasts = saved.get("adapt_extra") or ""
        extra = [addr for addr in
                 (a.strip() for a in raw_broadcasts.split(","))
                 if addr]
        raw_networks = _arg("networks")
        if raw_networks is None:
            raw_networks = (saved.get("disc_networks")
                            or saved.get("route_networks") or "")
        routed = dict(networks=parse_networks(raw_networks),
                      global_broadcast=_flag("global", "disc_global"))
        try:
            found = ip_client.who_is(targets=targets, ranges=ranges, timeout=timeout,
                                     broadcasts=extra or None, unicast_only=by_ip,
                                     **routed)
            found = filter_to_targets(found, targets, by_ip)
            if by_ip and not found and ip_client.foreign_status():
                # Same fallback as the scan engine: the BBMD may be the only
                # way in, so let it distribute, then keep only the named hosts.
                found = ip_client.who_is(targets=targets, ranges=ranges,
                                         timeout=timeout, unicast_only=True,
                                         distribute=True, **routed)
                found = filter_to_targets(found, targets, by_ip)
            # If an adapter was pinned and it found nothing, the pin is more
            # likely to be wrong than the whole network is empty: the saved
            # address may belong to a previous site, or the adapter may be the
            # management port rather than the BACnet VLAN.  One retry across
            # every adapter costs a couple of seconds and turns a dead scan into
            # a working one far more often than it is wasted time.
            if not found and iface and not targets:
                ip_client.set_local_ip("")
                found = ip_client.who_is(targets=targets, ranges=ranges,
                                         timeout=timeout, broadcasts=extra or None,
                                         **routed)
        except Exception as exc:  # noqa: BLE001
            return jsonify({"error": str(exc)}), 502
        if ranges:
            found = [iam for iam in found
                     if instance_in_ranges(iam.get("device_instance"), ranges)]
        addresses = [
            (
                iam["address"][0]
                if isinstance(iam.get("address"), (tuple, list))
                else iam.get("address"),
                iam.get("port", ip_client.bacnet_port),
            )
            for iam in found
        ]

    # Do NOT wipe the object-list cache on every scan.  A rescan only refreshes
    # the device list; throwing away every cached object list meant that
    # clicking a device straight after a scan re-walked the whole controller,
    # which is the slowest thing the tool does.  Live values are always re-read,
    # and the Refresh button forces a fresh walk when the object list changes.
    devices = []
    futures = {
        EXECUTOR.submit(read_device_summary, addr, iam): iam
        for addr, iam in zip(addresses, found)
    }
    for future in as_completed(futures):
        iam = futures[future]
        try:
            devices.append(future.result())
        except Exception:
            devices.append({
                "instance": iam["device_instance"],
                "name": f"Device-{iam['device_instance']}",
                "address": (iam["address"][0] if isinstance(iam.get("address"), (tuple, list))
                            else iam.get("address", "?")),
                "port": iam.get("port", 0),
                "mac": iam.get("mac"),
                "transport": iam.get("transport", "ip"),
                "vendor": vendor_label(iam.get("vendor_id")),
                "vendor_id": iam.get("vendor_id"),
                "model": "\u2014", "firmware": "\u2014", "software": "\u2014",
                "location": "\u2014", "protocol_version": None,
                "protocol_revision": None, "system_status": "Unknown",
                "max_apdu": None, "segmentation": "Unknown",
                "database_revision": None,
                "network": iam.get("snet"),
                "remote_mac": _hex_mac(iam.get("sadr")),
                "via_router": iam.get("snet") is not None,
            })

    devices.sort(key=lambda d: d["instance"])
    return jsonify({
        "devices": devices,
        "instances": [[low, high] for low, high in ranges],
        "elapsed_ms": round((time.perf_counter() - started) * 1000),
        "transport": "mstp" if scan_uses_mstp(transport) else "ip",
        "demo_target": bool(simulator.running and ip_client.demo_target
                                and not mstp_connected()),
        "bbmd_note": foreign_note,
    })


@app.route("/api/device")
def api_device():
    raw_address = request.args.get("address", "")
    try:
        kind, address = resolve_address(raw_address)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    try:
        instance = int(request.args.get("instance", ""))
    except ValueError:
        return jsonify({"error": "instance is required"}), 400

    refresh = request.args.get("refresh", "0") in ("1", "true", "yes")
    only_types = None
    raw_types = request.args.get("types", "").strip()
    if raw_types:
        try:
            only_types = {int(t) for t in raw_types.split(",") if t.strip()}
        except ValueError:
            only_types = None
    try:
        payload = load_device(address, instance, refresh=refresh,
                              only_types=only_types,
                              quick=request.args.get("quick") == "1")
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 502

    if request.args.get("live") != "1":
        iam = {"device_instance": instance, "address": address[0] if kind == "ip" else "",
               "port": address[1] if kind == "ip" else 0, "vendor_id": None,
               "mac": address if kind == "mstp" else None}
        payload["device"] = read_device_summary(address, iam)
    payload["loaded_at"] = time.strftime("%H:%M:%S")
    return jsonify(payload)


@app.route("/api/settings", methods=["GET", "POST"])
def api_settings():
    """Read or change every tunable in the tool.

    The POST body is a flat dict of the keys in ``settings.SPEC``; anything
    unknown is ignored and anything out of range is clamped, so a half-filled
    form or an old client can never corrupt the file.  Changing the object-type
    filter or the cache lifetime invalidates the cached object lists, because
    they were built under the old rules.

    The BACnet/IP UDP port is the exception to clamping: a port outside
    1024-65535, or not a whole number, refuses the whole form (400) and
    nothing is saved, because the nearest valid number could be another
    BACnet network.  A new port moves the receiver at once.
    """
    if request.method == "POST":
        body = request.get_json(silent=True) or {}
        if isinstance(body, dict) and "bacnet_port" in body:
            try:
                port = settings.parse_bacnet_port(body["bacnet_port"])
            except ValueError as exc:
                return jsonify({"error": f"{exc}. Nothing was saved."}), 400
            if (port != ip_client.bacnet_port and simulator.running
                    and port == simulator.port):
                return jsonify({"error": f"The demo network is using UDP {port}. Stop the "
                                         "demo network first, or choose another port. "
                                         "Nothing was saved."}), 409
        before = settings.snapshot()
        after = settings.update(**body)
        _apply_bacnet_port(after)
        if (after.get("enabled_types") != before.get("enabled_types")
                or after.get("cache_hours") != before.get("cache_hours")):
            CACHE.clear()
            _forget_no_value_types()
        audit({"time": time.time(), "action": "settings",
               "changed": sorted(k for k in after if after.get(k) != before.get(k))})
    return _settings_payload()


def _settings_payload():
    """The settings in use, with their limits, for the Settings view."""
    payload = settings.snapshot()
    payload["point_types"] = settings.POINT_TYPES
    payload["extra_types"] = settings.EXTRA_TYPES
    payload["types"] = [
        {"id": tid, "name": OBJECT_TYPES.get(tid, f"Type {tid}")}
        for tid in sorted(set(settings.POINT_TYPES) | set(settings.EXTRA_TYPES))
    ]
    payload["min_poll_ms"] = settings.MIN_POLL_MS
    payload["max_poll_ms"] = settings.MAX_POLL_MS
    payload["min_timeout"] = settings.MIN_TIMEOUT
    payload["max_timeout"] = settings.MAX_TIMEOUT
    payload["min_priority"] = settings.MIN_PRIORITY
    payload["max_priority"] = settings.MAX_PRIORITY
    payload["min_ttl"] = settings.MIN_TTL
    payload["max_ttl"] = settings.MAX_TTL
    payload["min_cache_hours"] = settings.MIN_CACHE_HOURS
    payload["max_cache_hours"] = settings.MAX_CACHE_HOURS
    payload["defaults"] = settings.DEFAULTS
    payload["cache_entries"] = len(CACHE)
    # The values apply either way; a disk that refused them means they are
    # for this session only, and the Settings view must say so.
    payload["save_error"] = settings.save_error()
    # The file could not be read at start: bacpro is on the defaults.
    payload["load_error"] = settings.load_error()
    return jsonify(payload)


def _apply_bacnet_port(saved: dict) -> None:
    """Move the BACnet/IP receiver to the saved port if it changed.  Devices
    already found keep the port they answered from (BacnetClient.set_port)."""
    port = saved.get("bacnet_port") or settings.DEFAULT_BACNET_PORT
    if port != ip_client.port or port != ip_client.bacnet_port:
        ip_client.set_port(port)
        PORT_STATE.pop("sharers", None)


@app.route("/api/settings/reset", methods=["POST"])
def api_settings_reset():
    """Factory defaults for every key, then drop the stale object lists."""
    _apply_bacnet_port(settings.reset())
    CACHE.clear()
    _forget_no_value_types()
    audit({"time": time.time(), "action": "settings-reset"})
    # Not api_settings(): inside this POST it would run an empty update and
    # log a second, empty "settings" entry.
    return _settings_payload()


@app.route("/api/cache/clear", methods=["POST"])
def api_cache_clear():
    """Forget everything learned about devices: memory, disk and batching.

    Used after a controller is reprogrammed, and by the Settings view's
    "Clear device cache" button.  The learned RPM batch sizes and widths go
    too: they describe the old controller, and a width never expires.
    """
    body = request.get_json(silent=True) or {}
    what = str(body.get("what") or "all").lower()
    removed = 0
    if what in ("all", "memory"):
        CACHE.clear()
        _forget_no_value_types()
        # What each controller can do.  The priority arrays matter most: a
        # point that lost its array in the new program would be written as if
        # it still had one, with no warning that the value stays for good.
        for facts in (PRIORITY_ARRAY_PRESENT, BINARY_TEXT, RPM_UNSUPPORTED,
                      MERGED_UNSUPPORTED, RPM_STRIKES, RPM_WORKS):
            facts.clear()
    if what in ("all", "disk"):
        folder = os.path.join(_data_dir(), "devices")
        try:
            for name in os.listdir(folder):
                if name.endswith(".json"):
                    try:
                        os.remove(os.path.join(folder, name))
                        removed += 1
                    except OSError:
                        pass
        except OSError:
            pass
    if what in ("all", "learned"):
        for sizes in (LEARNED_BATCH, LEARNED_AT, LEARNED_WIDTH, _GOOD_BATCH, MAX_APDU):
            sizes.clear()
    audit({"time": time.time(), "action": "cache-clear", "what": what,
           "removed": removed})
    return jsonify({"ok": True, "what": what, "removed": removed,
                    "cache_entries": len(CACHE)})


@app.route("/api/diagnose")
def api_diagnose():
    """Why did this device answer Who-Is and then ignore every read?

    Tries each way of reaching it from each of bacpro's sockets -- direct on
    the address and port it answered from, routed with DNET/SADR when the I-Am
    came from a router, and back through a BBMD when it was relayed -- and
    reports what each one did.  The destination is always the device's own
    address and port (BacnetClient._send_plan).
    """
    raw_address = request.args.get("address", "")
    try:
        kind, address = resolve_address(raw_address)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    try:
        instance = int(request.args.get("instance", "0") or 0)
    except ValueError:
        instance = 0
    if kind != "ip":
        return jsonify({"error": "Diagnose is for BACnet/IP devices. "
                                 "Check the MS/TP bus instead."}), 400
    try:
        report = ip_client.diagnose(address, instance)
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 502
    # Explain only a failure: a controller a route just reached is not
    # "answered Who-Is but not any read" (friendly-bohr 248c89b).
    report["detail"] = (None if report.get("working")
                        else _unreachable_detail(address, instance))   # 0 is a device
    return jsonify(report)


def _object_fields(body) -> tuple:
    """(object type, instance, property) of a request, each a whole number a
    BACnet object identifier can carry.  Raises BadInput (HTTP 400)."""
    return (_int_field(body, "object_type", None, 0, enc.MAX_OBJECT_TYPE),
            _int_field(body, "instance", None, 0, enc.MAX_INSTANCE),
            _int_field(body, "property", PROPERTIES["present-value"], 0, enc.MAX_INSTANCE))


def _device_arg(raw):
    """A device instance from a request, or None when it was not given."""
    if raw in (None, ""):
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    # 4194303 is the wildcard instance (135 12.11.1 / 15.5.1.1.1, clauses
    # not verified), not a
    # device: it must never select the controller a write goes to.
    return value if 0 <= value <= MAX_DEVICE_INSTANCE else None


@app.route("/api/read", methods=["POST"])
def api_read():
    body = request.get_json(silent=True) or {}
    try:
        address = body.get("address", "")
        obj_type, instance, prop = _object_fields(body)
    except (ValueError, KeyError, TypeError) as exc:
        return jsonify({"error": f"bad request: {exc}"}), 400
    device = _device_arg(body.get("device_instance"))
    try:
        value = link_read(address, obj_type, instance, prop,
                          index=body.get("array_index"), device=device)
        return jsonify({"value": json_safe(value)})
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 502


@app.route("/api/cov", methods=["POST"])
def api_cov():
    """Keep the points on screen subscribed, and return what has changed.

    The console calls this about once a second; it costs no network traffic
    once the subscriptions are made.  ``since`` is the last ``seq`` it had.
    """
    body = request.get_json(silent=True) or {}
    try:
        kind, addr = resolve_address(body["address"])
        inst, since = int(body["instance"]), int(body.get("since") or 0)
        points = [(int(t), int(i)) for t, i in body.get("points") or []]
    except (ValueError, KeyError, TypeError) as exc:
        return jsonify({"error": f"bad request: {exc}"}), 400
    key = f"{kind}:{addr}/{inst}"
    # Looked up once: "Clear device cache" may empty CACHE at any moment.
    cached = CACHE.get(key)
    if not settings.get("poll_cov", False) or kind != "ip" or cached is None:
        return jsonify({"state": "off", "detail": "", "seq": 0, "rows": []})
    # Only points of the open list, and only ones that have a value.
    known = {(o["type"], o["instance"]) for o in cached["objects"]
             if o["type"] in VALUE_TYPES}
    COV.watch(key, addr, inst, [p for p in points if p in known])
    state, detail = COV.state(key)
    seq, changes = COV.changes(key, since)
    rows = []
    for (obj_type, instance), values, _at in changes:
        row = _cached_point(key, obj_type, instance)
        if row is None:
            continue
        row.update(_with_report(row, values))
        rows.append(dict(row))
    return jsonify({"state": state, "detail": detail, "seq": seq, "rows": rows})


@app.route("/api/point/check", methods=["POST"])
def api_point_check():
    """Read one point's name and state labels again (nothing is written).

    The console calls it before it asks to confirm a write to a point whose
    name comes from a list saved by an earlier session.
    """
    body = request.get_json(silent=True) or {}
    try:
        address = body["address"]
        obj_type, instance, _prop = _object_fields(body)
        inst = _int_field(body, "device_instance", None, 0, MAX_DEVICE_INSTANCE)
        resolve_address(address)
    except (ValueError, KeyError, TypeError) as exc:
        return jsonify({"error": f"bad request: {exc}"}), 400
    try:
        return jsonify(check_point(address, inst, obj_type, instance))
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 502


@app.route("/api/priority")
def api_priority():
    try:
        address = request.args.get("address", "")
        obj_type, instance, _prop = _object_fields(request.args)
    except (ValueError, KeyError, TypeError) as exc:
        return jsonify({"error": f"bad request: {exc}"}), 400
    device = _device_arg(request.args.get("device"))
    try:
        timeout = max(0.75, inv.timeout_for(_dev_key(address, device), 1.5))
        try:
            values = link_read(address, obj_type, instance,
                               PROPERTIES["priority-array"], timeout=timeout,
                               device=device)
        except BacnetError as exc:
            if obj_type in OPTIONAL_COMMANDABLE and \
                    getattr(exc, "error_code", None) == UNKNOWN_PROPERTY:
                note_priority_array(address, obj_type, instance, device, False)
                payload = {"priority_array": None, "commandable": False}
                if obj_type == 5:
                    payload.update(binary_texts(address, obj_type, instance, device,
                                                timeout))
                return jsonify(payload)
            raise
        if obj_type in OPTIONAL_COMMANDABLE:
            note_priority_array(address, obj_type, instance, device, True)
        if not isinstance(values, list):
            values = []
        values = (values + [None] * 16)[:16]
        payload = {"priority_array": json_safe(values), "commandable": True}
        if obj_type in (3, 4, 5):
            payload.update(binary_texts(address, obj_type, instance, device, timeout))
        return jsonify(payload)
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 502


@app.route("/api/binary_texts")
def api_binary_texts():
    """Active_Text / Inactive_Text of one binary object (BI, BO, BV).

    /api/priority returns them for commandable objects; a Binary Input has no
    priority array, so its drawer showed On/Off where the controller says
    "Proven" or "Alarm" (TEST_REPORT section 4, risk 12).
    """
    try:
        address = request.args.get("address", "")
        obj_type = int(request.args["object_type"])
        instance = int(request.args["instance"])
    except (ValueError, KeyError, TypeError) as exc:
        return jsonify({"error": f"bad request: {exc}"}), 400
    if obj_type not in (3, 4, 5):
        return jsonify({"error": "state texts belong to binary objects (types 3, 4, 5)"}), 400
    device = _device_arg(request.args.get("device"))
    timeout = max(0.75, inv.timeout_for(_dev_key(address, device), 1.5))
    return jsonify(binary_texts(address, obj_type, instance, device, timeout))


# Active_Text / Inactive_Text of binary objects, read once per object when its
# drawer opens.  They are optional properties, so they stay out of the walk:
# a controller that times out on unknown properties would make every walk pay
# for them.  One bounded best-effort read per opened point costs nothing.
BINARY_TEXT: dict = {}
ACTIVE_TEXT, INACTIVE_TEXT = 4, 46


def binary_texts(address, obj_type, instance, device, timeout) -> dict:
    key = (_dev_key(address, device), obj_type, instance)
    if key not in BINARY_TEXT:
        texts = {}
        try:
            got = read_props(address, obj_type, instance, [INACTIVE_TEXT, ACTIVE_TEXT],
                             timeout=min(timeout, 1.0), device=device, budget=1.5)
            for prop, name in ((ACTIVE_TEXT, "active_text"),
                               (INACTIVE_TEXT, "inactive_text")):
                value = got.get(prop)
                if isinstance(value, str) and value.strip():
                    texts[name] = value.strip()
        except Exception:  # noqa: BLE001 - labels are a nicety, never an error
            pass
        BINARY_TEXT[key] = texts
    return dict(BINARY_TEXT[key])


# Priority_Array is optional on Analog, Binary and Multi-state Value objects,
# and on Integer, Large Analog and Positive Integer Value objects (45, 46, 48),
# and always there on the Output objects (clause not verified; bacpypes3's
# value objects have none, and its object definitions list priorityArray as
# optional on 45, 46 and 48).  Without one a write ignores the priority and
# replaces the value for good, and a NULL "relinquish" is refused, so the
# console must not call such a point commandable.  Learnt once per point,
# from /api/priority or a read before the first write.
OPTIONAL_COMMANDABLE = (2, 5, 19, 45, 46, 48)
PRIORITY_ARRAY_PRESENT: dict = {}     # (dev key, type, instance) -> bool
UNKNOWN_PROPERTY = 32                 # BACnetErrorCode unknown-property


def _priority_array_key(address, obj_type, instance, device):
    return (_dev_key(address, device), obj_type, instance)


def note_priority_array(address, obj_type, instance, device, present: bool) -> None:
    PRIORITY_ARRAY_PRESENT[_priority_array_key(address, obj_type, instance, device)] = present
    try:
        kind, addr = resolve_address(address)
    except (TypeError, ValueError):
        return
    cached = CACHE.get(f"{kind}:{addr}/{device if device is not None else 0}")
    for o in (cached or {}).get("objects", []):
        if o["type"] == obj_type and o["instance"] == instance:
            o["commandable"] = present


def has_priority_array(address, obj_type, instance, device):
    """True or False for a value object once known; None if the device would
    not say (no answer, or an error other than unknown-property)."""
    if obj_type not in OPTIONAL_COMMANDABLE:
        return obj_type in (1, 4, 14)
    key = _priority_array_key(address, obj_type, instance, device)
    if key in PRIORITY_ARRAY_PRESENT:
        return PRIORITY_ARRAY_PRESENT[key]
    timeout = max(0.75, inv.timeout_for(_dev_key(address, device), 1.5))
    try:
        link_read(address, obj_type, instance, PROPERTIES["priority-array"],
                  timeout=timeout, device=device)
    except BacnetError as exc:
        if getattr(exc, "error_code", None) == UNKNOWN_PROPERTY:
            note_priority_array(address, obj_type, instance, device, False)
            return False
        return None
    except Exception:  # noqa: BLE001 - no answer: decide nothing, write as before
        return None
    note_priority_array(address, obj_type, instance, device, True)
    return True


# Seconds the read-back after a lost write reply may take.
UNCONFIRMED_BUDGET = 3.0


def _same_written(obj_type: int, one, other) -> bool:
    """Would both values go on the wire as the same octets?"""
    try:
        return enc.encode_write_value(obj_type, one) == enc.encode_write_value(obj_type, other)
    except Exception:  # noqa: BLE001 - not a value of this type: not the same
        return False


def _settle_unconfirmed(wkey, address, obj_type, instance, prop, device, value,
                        slots, owned, stamp, relinquish) -> str:
    """After a write whose reply was lost: read back what it was meant to
    change, record which priorities bacpro may hold, and say what was found.

    A slot that cannot be read counts as held.  One that reads back empty, or
    with a value bacpro did not write, does not: releasing it later could drop
    another system's command.
    """
    direct = slots == [None]
    wanted = PROPERTIES["present-value"] if direct else PROPERTIES["priority-array"]
    if prop != PROPERTIES["present-value"]:
        return ""
    got = None
    try:
        got = read_props(address, obj_type, instance, [wanted], device=device,
                         budget=UNCONFIRMED_BUDGET).get(wanted)
    except Exception:  # noqa: BLE001 - said below: it could not be read back
        log.debug("read-back after a lost write reply failed", exc_info=True)
    if direct:
        if got is None:
            said, held = "The point could not be read back.", True
        else:
            held = _same_written(obj_type, got, value)
            said = f"Read back: the present value is {format_value(got, obj_type)}."
        if held:
            WRITTEN[wkey] = {"priority": None, "priorities": [], "value": json_safe(value),
                             "time": stamp, "direct": True, "unconfirmed": True}
        return said
    landed = True                           # unless the slot shows otherwise
    if not isinstance(got, list) or not got:
        if relinquish:
            return "The priority array could not be read back."      # still held, as before
        keep, said = owned | set(slots), "The priority array could not be read back."
    else:
        array = (got + [None] * 16)[:16]
        said = "Read back: " + ", ".join(
            f"priority {p} " + ("is empty" if array[p - 1] is None
                                else f"holds {format_value(array[p - 1], obj_type)}")
            for p in slots) + "."
        landed = not relinquish and _same_written(obj_type, array[slots[0] - 1], value)
        keep = {p for p in owned if p not in slots or array[p - 1] is not None}
        if landed:
            keep |= set(slots)
    if not keep:
        WRITTEN.pop(wkey, None)
    elif landed:
        WRITTEN[wkey] = {"priority": slots[0], "priorities": sorted(keep),
                         "value": json_safe(value), "time": stamp, "unconfirmed": True}
    else:
        WRITTEN[wkey] = dict(WRITTEN.get(wkey) or {}, priorities=sorted(keep),
                             priority=min(keep))
    return said


@app.route("/api/write", methods=["POST"])
def api_write():
    body = request.get_json(silent=True) or {}
    try:
        address = body.get("address", "")
        # Whole numbers in range or nothing: int() turned instance 1.9 into 1
        # and priority 8.7 into 8, and the write went to another point or slot.
        obj_type, instance, prop = _object_fields(body)
        priority = body.get("priority")
        priority = (_int_field(body, "priority", None, 1, 16)
                    if priority not in (None, "", "auto") else None)
        relinquish = bool(body.get("relinquish"))
        relinquish_all = bool(body.get("relinquish_all")) or (
            relinquish and body.get("relinquish_all") is None)
        value = None if relinquish else body.get("value")
        point_name = body.get("point_name", "")
        device_name = body.get("device_name", "")
        device_instance = _int_field(body, "device_instance", 0, 0, enc.MAX_INSTANCE)
    except (ValueError, KeyError, TypeError) as exc:
        return jsonify({"error": f"bad request: {exc}"}), 400
    # Behind a BACnet router every controller shares the router's address: a
    # write that does not name its device goes to whichever one answered last.
    device = _device_arg(body.get("device_instance"))

    if priority == RESERVED_PRIORITY:
        return jsonify({"error": "Priority 6 is reserved for the device's own "
                                 "minimum on/off timing and is never written "
                                 "or relinquished by bacpro. Use priority 8."}), 400
    if priority in LIFE_SAFETY_PRIORITIES and body.get("confirm_life_safety") is not True:
        # ASHRAE 135 Table 19-1: 1 = manual life safety, 2 = automatic life  [clause not verified]
        # safety.  Writing or releasing one overrides fire/smoke logic, so the
        # caller must say so explicitly; the console asks the operator first.
        return jsonify({"error": f"Priority {priority} is reserved for life safety. "
                                 "Resend with confirm_life_safety: true only if a "
                                 "life-safety command is really intended."}), 400
    if not relinquish and value in (None, ""):
        return jsonify({"error": "value is required"}), 400
    try:
        kind, addr = resolve_address(address)
    except (TypeError, ValueError) as exc:
        return jsonify({"error": f"bad address: {exc}"}), 400
    wkey = f"{kind}:{addr}/{device_instance}/{obj_type}:{instance}"
    if not relinquish and prop == PROPERTIES["present-value"]:
        # Refuse a value the device could act on in a way nobody intended
        # (NaN, infinity, state 0, a typo read as Inactive) before anything
        # is sent.  The encoder applies the same rule on every data link.
        cached_row = _cached_point(f"{kind}:{addr}/{device_instance}", obj_type, instance)
        problem = enc.write_value_problem(obj_type, value,
                                          (cached_row or {}).get("state_text"))
        if problem:
            return jsonify({"error": problem}), 400
    # The priorities bacpro itself holds on this point.  A relinquish never
    # releases anything else: the array is shared with fire and smoke
    # control, demand limiting, the BMS front end and the controller's own
    # program, and releasing their command can drop an output to its
    # relinquish default (claude/safety-review-v1.9, combined with D-01).
    held = WRITTEN.get(wkey) or {}
    owned = set(held.get("priorities") or ([held["priority"]] if held.get("priority") else []))
    slots: list = []
    if relinquish:
        if priority is None:
            if not (relinquish_all and owned):
                return jsonify({"error": "Choose the priority to relinquish: bacpro "
                                         "has not written this point in this session, "
                                         "so it will not guess which slot is yours."}), 400
            slots = sorted(owned)
        else:
            chosen = {priority}
            if relinquish_all:
                # Never a slot *above* the operator's (D-01): those belong to
                # life safety, critical equipment or minimum on/off.
                chosen |= {p for p in owned if p >= priority}
            slots = sorted(chosen)
        if any(p in LIFE_SAFETY_PRIORITIES for p in slots) and \
                body.get("confirm_life_safety") is not True:
            return jsonify({"error": "This relinquish would release a life-safety "
                                     "priority (1-2). Resend with confirm_life_safety: "
                                     "true only if that is really intended."}), 400
    if device is None:
        try:
            kind_, ip_addr = resolve_address(address)
        except (ValueError, TypeError):
            kind_, ip_addr = None, None
        if kind_ == "ip":
            # Device 0 is a device: test "is not None", not truthiness.
            sharing = {key[2] for key, _entry in ip_client._routes_for_address(ip_addr)
                       if len(key) > 2 and key[2] is not None}
            if len(sharing) > 1:
                # Several controllers answer from this address (a router and
                # the devices behind it).  Without an instance the write would
                # go to whichever answered last -- refuse to guess.
                return jsonify({"error": f"{len(sharing)} BACnet devices share "
                                         f"{ip_addr[0]}:{ip_addr[1]} (a router). "
                                         "Name the target with device_instance."}), 400

    direct = False
    if prop == PROPERTIES["present-value"] and obj_type in OPTIONAL_COMMANDABLE \
            and has_priority_array(address, obj_type, instance, device) is False:
        if relinquish:
            return jsonify({"error": "This point has no priority array, so there is "
                                     "nothing to relinquish: the device keeps the last "
                                     "value written. Nothing was sent. Write the value "
                                     "it should have instead.",
                            "no_priority_array": True}), 409
        if body.get("confirm_no_priority_array") is not True:
            return jsonify({"error": "This point has no priority array: the device "
                                     "ignores the priority, replaces the value directly "
                                     "and keeps it until someone writes another; it "
                                     "cannot be relinquished. Nothing was written. "
                                     "Resend with confirm_no_priority_array: true to "
                                     "write it anyway.",
                            "no_priority_array": True}), 409
        # There is no slot to name: send the write without a priority, and
        # never record one as held.
        direct, priority, owned = True, None, set()

    started = time.perf_counter()
    entry = {
        "time": time.strftime("%H:%M:%S"),
        "timestamp": time.time(),
        "device": device_name,
        "address": str(address),
        "object": f"{OBJECT_SHORT.get(obj_type, obj_type)} {instance}",
        "point": point_name,
        "value": value,
        "priority": priority,
        "action": "relinquish" if relinquish else "write",
        "outcome": "pending",
        "elapsed_ms": None,
        "error": None,
    }
    if direct:
        entry["direct"] = True
    lost_reply = False
    try:
        if relinquish:
            cleared, failures = [], []
            for slot in slots:
                try:
                    link_write(address, obj_type, instance, prop, None,
                               priority=slot, device=device)
                    cleared.append(slot)
                except Exception as exc:  # noqa: BLE001 - keep clearing the rest
                    failures.append(f"P{slot}: {exc}")
                    lost_reply = lost_reply or isinstance(exc, BacnetWriteUnconfirmed)
            entry["priorities_cleared"] = cleared
            if failures:
                entry["priorities_failed"] = failures
            if not cleared:
                raise RuntimeError("No priority accepted the relinquish ("
                                   + "; ".join(failures) + ")")
        else:
            link_write(address, obj_type, instance, prop, value, priority=priority,
                       device=device)
        entry["outcome"] = "ok"
    except Exception as exc:  # noqa: BLE001
        entry["outcome"] = "failed"
        entry["error"] = str(exc)
        if lost_reply or isinstance(exc, BacnetWriteUnconfirmed):
            # Not "failed": the plant may have moved.  Look, say what is
            # there, and keep hold of a slot bacpro may be commanding.
            entry["outcome"] = "unconfirmed"
            entry["may_have_applied"] = True
            entry["error"] += " " + _settle_unconfirmed(
                wkey, address, obj_type, instance, prop, device,
                None if relinquish else value, slots if relinquish else [priority],
                owned, entry["time"], relinquish)
        entry["elapsed_ms"] = round((time.perf_counter() - started) * 1000)
        audit(entry)
        row = _cached_point(f"{kind}:{addr}/{device_instance}", obj_type, instance)
        if row is not None:
            row["written"] = WRITTEN.get(wkey)
        return jsonify({"error": entry["error"], "audit": entry,
                        "written": WRITTEN.get(wkey)}), 502

    entry["elapsed_ms"] = round((time.perf_counter() - started) * 1000)
    audit(entry)

    # Remember that this point was touched by hand, so the table can badge it,
    # and which priorities bacpro holds, so a relinquish releases exactly
    # those and nothing that belongs to another system.
    if prop != PROPERTIES["present-value"]:
        # Not a command: the priority array belongs to Present_Value.  Noting
        # a slot here made "relinquish all" release one bacpro never wrote.
        pass
    elif relinquish:
        left = owned - set(entry.get("priorities_cleared") or [])
        if left:
            WRITTEN[wkey] = dict(held, priorities=sorted(left), priority=min(left))
        else:
            WRITTEN.pop(wkey, None)
    else:
        WRITTEN[wkey] = {
            "priority": priority,
            "priorities": sorted(owned | ({priority} if priority else set())),
            "value": json_safe(value),
            "time": entry["time"],
        }
        if direct:
            WRITTEN[wkey]["direct"] = True

    # Read back what the point now is, so the UI can update without waiting
    # for a poll, and which priority is in control: a write at 8 to a point
    # held at 5 lands in slot 8 and changes nothing the operator can see.  One
    # ReadPropertyMultiple carries all three properties: a single round trip.
    priority_array = None
    try:
        kind, addr = resolve_address(address)
        timeout = max(0.75, inv.timeout_for(_dev_key(address, device), 1.5))
        props = [PROPERTIES["present-value"], PROPERTIES["status-flags"]]
        if not direct and obj_type in (1, 2, 4, 5, 14, 19):
            props.append(PROPERTIES["priority-array"])
        values = read_props(address, obj_type, instance, props, timeout=timeout,
                            device=device)
        new_value = values.get(PROPERTIES["present-value"])
        flags = values.get(PROPERTIES["status-flags"])
        array = values.get(PROPERTIES["priority-array"])
        if isinstance(array, list) and array:
            priority_array = (list(array) + [None] * 16)[:16]
    except Exception:
        new_value, flags = None, None
    # The highest occupied slot (1 beats 16); None when the relinquish default
    # applies, and also when the array could not be read (then the answer
    # carries no priority_array either).
    active_priority = None
    if priority_array is not None:
        active_priority = next((slot + 1 for slot, v in enumerate(priority_array)
                                if v is not None), None)

    # A report from before the write must not bring the old value back.
    COV.forget(f"{kind}:{addr}/{device_instance}", (obj_type, instance))

    # Keep the cached row in step so a poll that reuses the cache in the next
    # couple of seconds shows the value we just wrote, not the pre-write one.
    cached = CACHE.get(f"{kind}:{addr}/{device_instance}")
    state_text = binary_text = None
    if cached:
        for o in cached.get("objects", []):
            if o["type"] == obj_type and o["instance"] == instance:
                state_text = o.get("state_text")
                binary_text = o.get("binary_text")
                if new_value is not None:
                    o["present_value"] = json_safe(new_value)
                    o["present_value_display"] = format_value(
                        new_value, obj_type, state_text, binary_text)
                if flags is not None:
                    o["status_flags"] = json_safe(flags)
                    o["status"] = status_from_flags(flags) or o.get("status")
                o["written"] = WRITTEN.get(wkey)
                break

    return jsonify({
        "ok": True,
        "audit": entry,
        "written": WRITTEN.get(wkey),
        "present_value": json_safe(new_value),
        "present_value_display": format_value(new_value, obj_type, state_text,
                                              binary_text),
        "status_flags": json_safe(flags),
        "status": status_from_flags(flags),
        "priority_array": json_safe(priority_array),
        "active_priority": active_priority,
    })


@app.route("/api/audit")
def api_audit():
    # "unsaved" entries are in memory only: the disk refused them (disk_error).
    return jsonify({"entries": audit_log.recent(200), **audit_log.status()})


@app.route("/api/audit/export")
def api_audit_export():
    """The whole command log as CSV, oldest first, for the job file."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    return Response(audit_log.export_csv(), mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition":
                             f'attachment; filename="bacpro-command-log-{stamp}.csv"'})


# ---------------------------------------------------------------------------
# MS/TP
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# BBMD / foreign device
# ---------------------------------------------------------------------------
class BadInput(ValueError):
    """Operator input that is answered with HTTP 400, never a 500."""


def _int_field(body, key, default, low, high, what=None):
    raw = body.get(key, default)
    if raw in (None, ""):
        raw = default
    if isinstance(raw, bool):
        raise BadInput(f"{what or key} must be a number")
    if isinstance(raw, float) and raw.is_integer():
        raw = int(raw)                  # 8.0 is 8; 8.7 is refused, never cut to 8
    try:
        value = int(str(raw).strip(), 10) if not isinstance(raw, int) else raw
    except (TypeError, ValueError):
        raise BadInput(f"{what or key} must be a whole number, got {raw!r}") from None
    if not low <= value <= high:
        raise BadInput(f"{what or key} must be {low}-{high}, got {value}")
    return value


@app.errorhandler(BadInput)
def _bad_input(exc):
    return jsonify({"error": str(exc)}), 400


def _bbmd_target(raw: str):
    host, port = parse_address(raw)
    return (host, port)


@app.route("/api/bbmd/status")
def api_bbmd_status():
    return jsonify({
        "foreign": ip_client.foreign_status(),
        "simulator": {
            "running": simulator.running,
            "port": simulator.port,
            "bdt": simulator.bdt_entries() if simulator.running else [],
            "fdt": simulator.fdt_entries() if simulator.running else [],
        },
    })


@app.route("/api/bbmd/register", methods=["POST"])
def api_bbmd_register():
    body = request.get_json(force=True, silent=True) or {}
    raw = str(body.get("bbmd", "")).strip()
    if not raw:
        return jsonify({"error": "A BBMD address is required"}), 400
    # J.5.2.1: Time-to-Live is an Unsigned16 number of seconds.  [clause not verified]
    # The shortest one is Settings' own: renewals are at least 10 s apart, so
    # a shorter registration can lapse before it is renewed.
    ttl = _int_field(body, "ttl", 300, settings.MIN_TTL, 65535, "TTL (seconds)")
    try:
        target = _bbmd_target(raw)
        result = ip_client.start_foreign_registration(target, ttl)
        audit({"time": time.time(), "action": "bbmd-register",
               "target": raw, "ttl": ttl, "ok": result.get("ok")})
        return jsonify(result)
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 502


@app.route("/api/bbmd/unregister", methods=["POST"])
def api_bbmd_unregister():
    result = ip_client.stop_foreign_registration()
    if result is not None:
        audit({"time": time.time(), "action": "bbmd-unregister",
               "ok": result.get("ok"), "message": result.get("message")})
    return jsonify({"ok": True, "foreign": None, "deleted": result})


@app.route("/api/bbmd/bdt")
def api_bbmd_bdt():
    raw = str(request.args.get("bbmd", "")).strip()
    if not raw:
        return jsonify({"error": "A BBMD address is required"}), 400
    try:
        return jsonify({"entries": ip_client.read_bdt(_bbmd_target(raw))})
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 502


@app.route("/api/bbmd/fdt")
def api_bbmd_fdt():
    raw = str(request.args.get("bbmd", "")).strip()
    if not raw:
        return jsonify({"error": "A BBMD address is required"}), 400
    try:
        return jsonify({"entries": ip_client.read_fdt(_bbmd_target(raw))})
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 502


@app.route("/api/bbmd/delete", methods=["POST"])
def api_bbmd_delete():
    body = request.get_json(force=True, silent=True) or {}
    raw = str(body.get("bbmd", "")).strip()
    address = str(body.get("address", "")).strip()
    port = _int_field(body, "port", ip_client.bacnet_port, 1, 65535, "port")
    if not raw or not address:
        return jsonify({"error": "bbmd and address are required"}), 400
    try:
        result = ip_client.delete_fdt_entry(_bbmd_target(raw), address, port)
        return jsonify(result)
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 502


@app.route("/api/mstp/ports")
def api_mstp_ports():
    try:
        import serial  # noqa: F401
    except ImportError:
        return jsonify({"ports": [], "error": "pyserial is not installed (pip install pyserial)"})
    ports = []
    for entry in rs485.list_ports():
        ports.append({
            "device": entry["device"],
            "label": entry.get("label") or entry["device"],
            "description": entry.get("description") or "",
            "hwid": entry.get("hwid") or "",
            "adapter": entry.get("adapter"),
            "novus": bool(entry.get("novus")),
            "ftdi": bool(entry.get("ftdi")),
            "chip": entry.get("chip"),
            "serial_number": entry.get("serial_number"),
            "latency_ms": entry.get("latency_ms"),
            # On Linux bacpro lowers the timer itself when it opens the port
            # (ASYNC_LOW_LATENCY); elsewhere the driver setting is final.
            "latency_advice": rs485.latency_advice(entry)
            if entry.get("ftdi") and not sys.platform.startswith("linux") else None,
            "in_use_by": rs485.holder(entry["device"]),
            "family": entry.get("family"),
            "product": entry.get("product"),
            "carrier_usb_l": bool(entry.get("carrier_usb_l")),
            "default_baud": entry.get("default_baud"),
            "notes": entry.get("notes") or [],
            "problems": entry.get("problems") or [],
        })
    # Converters on the USB bus that have no usable port (driver missing or
    # failed, grabbed by another service): exactly when the list looks empty.
    problems = adapters.driver_problems(max_age=0 if request.args.get("refresh") else 10)
    return jsonify({"ports": ports, "baud_rates": list(rs485.MSTP_BAUD_RATES),
                    "directions": list(rs485.DIRECTIONS), "problems": problems})


def _mstp_reopen(port: str, info: dict, get_baud, direction: str = "auto"):
    """Reopen the adapter after a USB unplug (it may come back under a new name)."""
    state = {"device": port}

    def reopen():
        device = rs485.find_port(info.get("serial_number"), info.get("vid"),
                                 info.get("pid"), fallback=state["device"])
        if not device:
            raise rs485.PortOpenError(f"{state['device']} is not present", kind="not-found")
        if device != state["device"]:
            rs485.claim(device, MSTP_OWNER)
            rs485.release(state["device"], MSTP_OWNER)
        ser, new_info = rs485.open_port(device, get_baud(), direction=direction)
        state["device"] = device
        MSTP["port"] = device
        MSTP["adapter"] = new_info
        return ser, new_info

    return reopen


def _close_quietly(serial_port) -> None:
    try:
        serial_port.close()
    except Exception:  # noqa: BLE001 - the port is being given up anyway
        pass


@app.route("/api/mstp/connect", methods=["POST"])
def api_mstp_connect():
    body = request.get_json(silent=True) or {}
    port = str(body.get("port", "")).strip()
    baud_text = str(body.get("baud", 38400)).strip().lower()
    auto_mac = str(body.get("mac", "auto")).strip().lower() in ("auto", "", "none")
    mac = 1 if auto_mac else _int_field(body, "mac", 1, 0, 127, "MAC address")
    max_master = _int_field(body, "max_master", 127, 0, 127, "Max Master")
    max_info_frames = _int_field(body, "max_info_frames", 4, 1, 100, "Max Info Frames")
    try:
        join_wait = float(body.get("join_wait", 6.0))
    except (TypeError, ValueError):
        raise BadInput("join_wait must be a number of seconds") from None
    direction = str(body.get("direction") or "auto").lower()
    if direction not in rs485.DIRECTIONS:
        return jsonify({"error": "direction must be one of "
                                 + ", ".join(rs485.DIRECTIONS)}), 400
    auto = baud_text in ("auto", "", "0")
    baud = 38400
    if not auto:
        try:
            baud = int(baud_text)
        except ValueError:
            return jsonify({"error": "Baud rate must be a number or 'auto'"}), 400
        if baud not in rs485.MSTP_BAUD_RATES:
            # An MS/TP node runs at one of these rates only (clause not
            # verified); any other rate garbles every frame on the trunk.
            return jsonify({"error": "MS/TP baud rate must be one of "
                                     + ", ".join(str(b) for b in rs485.MSTP_BAUD_RATES)
                                     + " (or auto)"}), 400
    if max_master < mac and not auto_mac:
        return jsonify({"error": f"Max Master ({max_master}) must be at least bacpro's "
                                 f"own MAC ({mac}), or no master would ever pass the "
                                 "token to it"}), 400
    if not port:
        return jsonify({"error": "Select the serial port of the RS-485 adapter"}), 400

    with MSTP_LOCK:
        disconnect_mstp()
        try:
            rs485.claim(port, MSTP_OWNER)
        except rs485.PortOpenError as exc:
            MSTP["error"] = str(exc)
            return jsonify({"error": str(exc), "kind": exc.kind}), 409
        try:
            serial_port, info = rs485.open_port(port, baud, direction=direction)
        except rs485.PortOpenError as exc:
            rs485.release(port, MSTP_OWNER)
            MSTP["error"] = str(exc)
            return jsonify({"error": str(exc), "kind": exc.kind}), 502

        probe = None
        if auto:
            try:
                probe = probe_baud(serial_port, candidates=info.get("probe_order")
                                   or rs485.MSTP_BAUD_RATES_PROBE)
            except Exception as exc:  # noqa: BLE001 - reported to the operator
                probe = {"baud": None, "results": [], "error": str(exc)}
            if probe.get("baud") is None:
                _close_quietly(serial_port)
                rs485.release(port, MSTP_OWNER)
                heard = sum(r.get("octets", 0) for r in probe.get("results") or [])
                if heard:
                    MSTP["error"] = (
                        f"Bytes arrive on {port} but none decode as MS/TP at any baud rate "
                        "(9600-115200): swap the two data wires, check the line bias. "
                        + adapter_check.ARC156_HINT)
                else:
                    MSTP["error"] = (
                        f"Nothing was heard on {port} at any baud rate. Check the wiring "
                        "and that a controller is powered, or choose the baud rate by hand "
                        "(bacpro then polls the line itself as sole master)."
                        + (" On an ALC controller's Local Access port use 115200."
                           if info.get("carrier_usb_l") or info.get("family") == "cp210x"
                           else ""))
                return jsonify({"error": MSTP["error"], "kind": "no-traffic",
                                "probe": probe}), 502
            baud = probe["baud"]
            try:
                serial_port.baudrate = baud
                serial_port.reset_input_buffer()
            except Exception:  # noqa: BLE001 - a fake port may lack these
                pass

        choice = None
        listen = None
        if auto_mac:
            # Map the ring without transmitting, then take the free address
            # the ring will poll soonest (see mstp.choose_mac).  The survey is
            # the listen-before-talk, so the transport's own can be short.
            listen = 0.3
            try:
                survey = survey_line(serial_port, max_time=3.0)
            except Exception:  # noqa: BLE001 - no survey: choose from nothing
                survey = {}
            choice = choose_mac(survey, max_master=max_master, ready_in=listen + 0.15)
            if choice.get("mac") is None:
                _close_quietly(serial_port)
                rs485.release(port, MSTP_OWNER)
                MSTP["error"] = ("Every MAC address up to Max Master is in use on this "
                                 "trunk; raise Max Master or free an address.")
                return jsonify({"error": MSTP["error"], "kind": "no-free-mac"}), 409
            mac = choice["mac"]
            choice["masters"] = survey.get("masters") or []
            choice["rotation_ms"] = (round(survey["rotation"] * 1000, 1)
                                     if survey.get("rotation") else None)

        line_baud = baud
        transport = MstpTransport(
            serial_port, mac=mac, max_master=max_master,
            max_info_frames=max_info_frames, baud=baud, adapter=info,
            reopen=_mstp_reopen(port, info, lambda: line_baud, direction),
            **({"listen_time": listen} if listen is not None else {}))
        transport.start()
        MSTP.update({
            "transport": transport,
            "client": MstpClient(transport),
            "port": port,
            "baud": baud,
            "mac": mac,
            "max_master": max_master,
            "max_info_frames": max_info_frames,
            "adapter": info,
            "auto_baud": probe,
            "mac_choice": choice,
            "connected": True,
            "error": None,
        })
    audit({"time": time.time(), "action": "mstp-connect", "port": port, "baud": baud,
           "mac": mac, "max_master": max_master, "adapter": info.get("adapter")})
    # Joining an existing ring takes as long as the masters' polling cycle;
    # wait a little so a healthy trunk reports "in ring" straight away, and
    # let the UI poll /api/mstp/status for the rest.
    in_ring = transport.wait_for_ring(max(0.0, min(join_wait, 30.0)))
    return jsonify({"connected": True, "in_ring": in_ring, "port": port, "baud": baud,
                    "mac": mac, "mac_choice": choice, "auto_baud": probe,
                    "adapter": info, "status": transport.status()})


@app.route("/api/mstp/check", methods=["POST"])
def api_mstp_check():
    """Identify the converter on a port and test it; explain any failure."""
    body = request.get_json(silent=True) or {}
    port = str(body.get("port", "")).strip()
    if not port:
        return jsonify({"error": "Select the serial port of the RS-485 adapter"}), 400
    baud = str(body.get("baud", "auto")).strip().lower() or "auto"
    if baud != "auto":
        try:
            if int(baud) not in rs485.MSTP_BAUD_RATES:
                raise ValueError
        except ValueError:
            return jsonify({"error": "baud must be an MS/TP rate or 'auto'"}), 400
    direction = str(body.get("direction") or "auto").lower()
    if direction not in rs485.DIRECTIONS:
        return jsonify({"error": "direction must be one of "
                                 + ", ".join(rs485.DIRECTIONS)}), 400
    transport = MSTP.get("transport")
    live = transport if (transport and MSTP.get("port") and
                         rs485._canonical(MSTP["port"]) == rs485._canonical(port)) else None
    holder = None if live else rs485.holder(port)
    owner = "Adapter test"
    claimed = False
    if not live and not holder:
        try:
            rs485.claim(port, owner)
            claimed = True
        except rs485.PortOpenError:
            holder = rs485.holder(port) or owner
    try:
        report = adapter_check.diagnose(
            port, baud, transport=live, holder=holder, direction=direction,
            transmit=bool(body.get("transmit", True)),
            problems=adapters.driver_problems(max_age=0))
    finally:
        if claimed:
            rs485.release(port, owner)
    audit({"time": time.time(), "action": "adapter-check", "port": port,
           "adapter": report.get("adapter"), "verdict": report.get("verdict")})
    return jsonify(report)


@app.route("/api/mstp/disconnect", methods=["POST"])
def api_mstp_disconnect():
    with MSTP_LOCK:
        disconnect_mstp()
    return jsonify({"connected": False})


def disconnect_mstp():
    transport = MSTP.get("transport")
    if transport:
        try:
            transport.stop()
        except Exception:  # noqa: BLE001 - stopping must never fail a disconnect
            pass
    if MSTP.get("port"):
        rs485.release(MSTP["port"], MSTP_OWNER)
    MSTP.update({"transport": None, "client": None, "connected": False})


def shutdown() -> None:
    """Leave the building cleanly when bacpro exits (friendly-bohr 6741c55).

    Unregisters from a BBMD (left registered, it keeps forwarding its
    subnet's broadcasts to this PC for the TTL plus grace), stops the MS/TP
    node so the token stops being passed to it, and closes any Modbus link
    so the serial port is free for the next program.  Every step is
    best-effort and bounded: exiting must never hang on a device that does
    not answer, or on an MS/TP request that holds the line.
    """
    log = logging.getLogger("bacpro")
    # Saves are at most one every few seconds: write what the last one skipped
    # (a recheck just after a scan) before anything below can take its time.
    inv.flush()
    try:
        COV.stop()
    except Exception as exc:  # noqa: BLE001
        log.warning("shutdown: cancelling COV subscriptions failed: %s", exc)
    try:
        ip_client.stop_foreign_registration(unregister=True)
    except Exception as exc:  # noqa: BLE001
        log.warning("shutdown: BBMD unregister failed: %s", exc)
    if MSTP_LOCK.acquire(timeout=5.0):
        try:
            disconnect_mstp()
        except Exception as exc:  # noqa: BLE001
            log.warning("shutdown: MS/TP stop failed: %s", exc)
        finally:
            MSTP_LOCK.release()
    else:
        log.warning("shutdown: MS/TP busy for 5 s; leaving the port to the OS")
    try:
        from modbus import api as modbus_api
        modbus_api._disconnect()
    except Exception as exc:  # noqa: BLE001
        log.warning("shutdown: Modbus close failed: %s", exc)


def mstp_summary() -> dict:
    transport = MSTP.get("transport")
    status = transport.status() if transport else None
    return {
        "connected": mstp_connected(),
        "port": MSTP["port"],
        "baud": MSTP["baud"],
        "mac": MSTP["mac"],
        "max_master": MSTP["max_master"],
        "max_info_frames": MSTP.get("max_info_frames"),
        "adapter": MSTP.get("adapter"),
        "auto_baud": MSTP.get("auto_baud"),
        "mac_choice": MSTP.get("mac_choice"),
        "error": MSTP["error"] if not transport else (status or {}).get("error"),
        "status": status,
    }


@app.route("/api/mstp/status")
def api_mstp_status():
    if not MSTP.get("transport"):
        return jsonify({"connected": False, "error": MSTP.get("error")})
    return jsonify(mstp_summary())


# ---------------------------------------------------------------------------
# Modbus master section (routes live in modbus/api.py)
# ---------------------------------------------------------------------------
try:
    from modbus.api import register as register_modbus_api
    register_modbus_api(app, audit, pace=lambda: settings.get("net_pace", "balanced"))
except Exception as exc:  # noqa: BLE001
    # The exe has no console, so a print here was lost: log it instead.
    log.warning("Modbus section unavailable: %s", exc, exc_info=True)


if __name__ == "__main__":
    # Loopback only, like run.py: the API can write to live controllers and
    # has no authentication, so it must not be reachable from the LAN.
    app.run(host="127.0.0.1", port=5001, threaded=True, use_reloader=False)
