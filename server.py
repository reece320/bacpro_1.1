"""bacpro — local API + console for BACnet/IP and MS/TP commissioning."""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Optional

from flask import Flask, jsonify, request, send_from_directory

from bacnet import BacnetClient, BacnetSimulator, MstpClient, MstpTransport
from bacnet import firewall, netinfo
from bacnet.client import DEMO_PORT, BacnetTimeout
from bacnet.constants import (
    ANALOG_TYPES, OBJECT_SHORT, OBJECT_TYPES, PROPERTIES, SEGMENTATION,
    SYSTEM_STATUS, VALUE_TYPES, VENDORS, unit_label,
)

import inventory as inv
import settings

APP_NAME = "bacpro"
APP_VERSION = "1.8.6"


def _data_dir() -> str:
    """Per-user writable directory, matching run.py's app_data_dir()."""
    if sys.platform.startswith("win"):
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        if not base:
            base = os.path.join(os.path.expanduser("~"), "AppData", "Local")
        path = os.path.join(base, APP_NAME)
    elif sys.platform == "darwin":
        path = os.path.join(os.path.expanduser("~"), "Library",
                            "Application Support", APP_NAME)
    else:
        base = os.environ.get("XDG_DATA_HOME") or os.path.join(
            os.path.expanduser("~"), ".local", "share")
        path = os.path.join(base, APP_NAME)
    try:
        os.makedirs(path, exist_ok=True)
    except OSError:
        import tempfile
        path = tempfile.gettempdir()
    return path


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


@app.after_request
def add_no_cache_headers(response):
    if request.path == "/" or request.path.endswith((".js", ".css", ".svg", ".html")):
        response.headers["Cache-Control"] = "no-store, max-age=0"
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
    LAST_SEEN["time"] = time.time()
    return jsonify({"ok": True, "app": APP_NAME, "version": APP_VERSION})


simulator = BacnetSimulator(DEMO_PORT)
# The demo network is NOT started automatically.  It used to be, and because
# the client also targeted 127.0.0.1 unconditionally, every scan on a real site
# came back with three simulated devices mixed in with the real controllers.
# A commissioning tool must never invent a device.  The demo starts only when
# the operator asks for it, and the client only targets loopback while it runs.
ip_client = BacnetClient(demo_target=False, timeout=3.0)

# ---------------------------------------------------------------------------
# UDP 47808 ownership
#
# Only one program can own 47808, and only the owner hears an I-Am that a
# controller *broadcasts* (many do), so a bacpro running on an ephemeral port
# can miss controllers.  The watcher below resolves the common cases without
# the operator doing anything:
#   * it names the program that holds the port, so the warning is actionable;
#   * if that program is an older copy of bacpro left running, it closes it;
#   * the moment the port is free, bacpro moves onto it -- no restart.
# It never touches any other program: stealing 47808 from a BMS server would
# break the building, so a foreign owner is only ever reported.
# ---------------------------------------------------------------------------
PORT_STATE: dict = {"owners": [], "closed": [], "reclaimed_at": None,
                    "checked_at": None}
_PORT_WATCH = {"thread": None}


def _check_port() -> None:
    if not getattr(ip_client, "bind_fallback", False):
        PORT_STATE["owners"] = []
        return
    if ip_client.reclaim_port():
        PORT_STATE.update(owners=[], reclaimed_at=time.time())
        return
    owners = netinfo.udp_port_owners(ip_client.port)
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
            print(f"[bacpro] closed an older bacpro (pid {owner['pid']}) that "
                  f"was holding UDP {ip_client.port}")
        except Exception as exc:  # noqa: BLE001 - access denied / already gone
            print(f"[bacpro] could not close pid {owner['pid']}: {exc}")
    if ip_client.reclaim_port():
        PORT_STATE.update(owners=[], reclaimed_at=time.time())


def start_port_watch(interval: float = 3.0) -> None:
    """Start the background 47808 watcher (called by the desktop launcher)."""
    if _PORT_WATCH["thread"] is not None:
        return

    def loop():
        while True:
            try:
                _check_port()
            except Exception:  # noqa: BLE001 - the watcher must never die
                pass
            time.sleep(interval)

    thread = threading.Thread(target=loop, name="bacpro-port-watch", daemon=True)
    _PORT_WATCH["thread"] = thread
    thread.start()


def _port_sharers() -> list:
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
        owners = netinfo.udp_port_owners(ip_client.port)
    except Exception:  # noqa: BLE001
        owners = []
    PORT_STATE["sharers"] = owners
    PORT_STATE["sharers_at"] = now
    return owners


def _port_warning():
    if ip_client.local_port == ip_client.port:
        return None
    owners = PORT_STATE.get("owners") or []
    names = ", ".join(sorted({o["name"] for o in owners}))
    who = (f"{names} is using UDP {ip_client.port}" if names else
           f"Another program on this PC is using UDP {ip_client.port}")
    return (f"{who}, so bacpro is listening on port {ip_client.local_port}. "
            "Controllers that reply directly are still found, but ones that "
            "broadcast their I-Am can be missed. Close "
            f"{names or 'that program'} and bacpro switches to "
            f"{ip_client.port} by itself within a few seconds.")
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
# those round trips, and a per-device semaphore stops one controller from being
# flooded by its own walk (or by a poll racing the walk).
BATCH_POOL = ThreadPoolExecutor(max_workers=32, thread_name_prefix="batch")
DEVICE_CONCURRENCY = 8
_DEVICE_SEMS: dict[str, threading.Semaphore] = {}
_DEVICE_SEMS_GUARD = threading.Lock()


def _device_sem(key: str) -> threading.Semaphore:
    with _DEVICE_SEMS_GUARD:
        sem = _DEVICE_SEMS.get(key)
        if sem is None:
            sem = threading.Semaphore(DEVICE_CONCURRENCY)
            _DEVICE_SEMS[key] = sem
        return sem


def _parallel_read_many(address, groups, key: str, device=None) -> dict:
    """Run independent RPM spec-groups concurrently and merge the results.

    ``groups`` is a list of ``read_many`` spec lists.  Each group becomes one
    request; up to ``DEVICE_CONCURRENCY`` of them are in flight per device.
    Partial results are kept: a single lost datagram must not throw away the
    rest of a controller's object list.
    """
    groups = [g for g in groups if g]
    if not groups:
        return {}
    if len(groups) == 1:
        return read_many(address, groups[0], device=device)

    sem = _device_sem(key)
    errors: list[Exception] = []
    merged: dict = {}

    # Probe with the first group on its own.  If the device rejects that width,
    # the halving path learns the real limit here -- once -- instead of every
    # concurrent group paying the same reject-and-halve.  On a 3,000-point
    # controller that is the difference between one wasted request and dozens.
    remaining = groups[1:]
    try:
        merged.update(read_many(address, groups[0], device=device))
    except Exception as exc:  # noqa: BLE001 - the probe is best-effort
        errors.append(exc)
    width = max((len(p) for _, _, p in groups[0]), default=1)
    learned = LEARNED_BATCH.get(f"{key}|{width}")
    if learned and learned < len(groups[0]):
        flat = [spec for group in remaining for spec in group]
        remaining = [flat[i:i + learned] for i in range(0, len(flat), learned)]

    def work(group):
        with sem:
            return read_many(address, group, device=device)

    futures = [BATCH_POOL.submit(work, group) for group in remaining]
    for future in as_completed(futures):
        try:
            merged.update(future.result())
        except Exception as exc:  # noqa: BLE001 - keep the batches that worked
            errors.append(exc)
    if not merged and errors:
        raise errors[0]
    return merged


def _read_indexed_parallel(address, inst: int, prop: int, indices, batch_size: int,
                           key: str, device=None) -> dict:
    """Read many array indices of one property concurrently.

    Used for the object list.  The result is keyed by array index, not by
    object, because every batch addresses the same Device object.
    """
    indices = list(indices)
    if not indices:
        return {}
    sem = _device_sem(key)

    def work(chunk):
        with sem:
            return read_props(address, 8, inst,
                              [(prop, index) for index in chunk], timeout=None,
                              device=device)

    out: dict = {}
    futures = [BATCH_POOL.submit(work, chunk)
               for chunk in _batches(indices, batch_size)]
    for future in as_completed(futures):
        try:
            values = future.result()
        except Exception:  # noqa: BLE001 - a lost batch is a gap, not a failure
            continue
        for (pid, index), value in values.items():
            if pid == prop:
                out[index] = value
    return out


# Largest RPM spec count a device has actually accepted, learned when a
# request is rejected and the halves succeed.  Without this, a controller with
# a small APDU pays a reject-and-halve on *every* batch of every walk: on a
# 2,000-point device that is ~60 batches x 3 doomed requests per poll.
LEARNED_BATCH: dict = {}             # "<device>|<width>" -> max specs that worked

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
    width = len(props)

    # BACnet/IP Annex J mandates 1476 bytes, so that is the honest default for
    # a device we have not discovered (loading by address never sees an I-Am).
    # MS/TP and the smaller B-ASC boxes advertise less and will say so with a
    # Reject, which the halving path turns into a learned size.
    try:
        kind, addr = resolve_address(address)
    except Exception:  # noqa: BLE001
        kind, addr = "ip", ""
    max_apdu = 480 if kind == "mstp" else 1476
    if kind == "ip":
        try:
            # The route table keeps what each device announced in its I-Am, by
            # instance, and survives later scans.  Matching the last scan's
            # I-Am list by address instead gave every VAV behind a router the
            # *router's* 1476 bytes, so each batch to a 480-byte ZN341A was
            # oversized and paid a reject-and-halve.
            announced = ip_client.max_apdu_for(addr, device)
            if announced:
                max_apdu = announced
            elif ip_client.is_routed(addr, device):
                max_apdu = 480
        except Exception:  # noqa: BLE001 - fall back to the default
            pass

    per_object = 12 + sum(_prop_cost(p) for p in props)   # 12 = object id + framing
    size = (max(480, max_apdu) - 32) // per_object

    learned = LEARNED_BATCH.get(f"{_dev_key(kind, addr, device)}|{width}")
    if learned:
        size = min(size, learned)
    return max(4, min(cap, size))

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


AUDIT: list[dict] = []

MSTP = {
    "transport": None,
    "client": None,
    "port": None,
    "baud": None,
    "mac": None,
    "max_master": None,
    "connected": False,
    "error": None,
}


# ---------------------------------------------------------------------------
# Transport abstraction: an address is either (host, port) or an MS/TP MAC int
# ---------------------------------------------------------------------------
def mstp_connected() -> bool:
    return bool(MSTP["connected"] and MSTP["transport"])


def resolve_address(value) -> tuple:
    """Return (kind, address) where kind is 'ip' or 'mstp'."""
    if isinstance(value, int):
        return "mstp", value
    if isinstance(value, (tuple, list)) and len(value) == 2:
        return "ip", (str(value[0]), int(value[1]))
    text = str(value or "").strip()
    if text.lower().startswith("mstp:"):
        return "mstp", int(text.split(":", 1)[1])
    if text.isdigit() and mstp_connected():
        return "mstp", int(text)
    return "ip", parse_address(text)


def parse_address(value: str) -> tuple[str, int]:
    value = (value or "").strip()
    if not value:
        raise ValueError("address is required")
    if ":" in value:
        host, port = value.rsplit(":", 1)
        return host, int(port)
    return value, 47808


MAX_DEVICE_INSTANCE = 4194302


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


def _expand_target(chunk: str) -> list[tuple[str, int]]:
    """One typed target -> the addresses it names.

    Accepts ``192.168.1.10``, ``192.168.1.10:47809``, a last-octet range
    ``192.168.1.10-20``, a full range ``192.168.1.10-192.168.1.20`` and a CIDR
    block ``192.168.1.0/24``.  A range or block is capped so a typo cannot turn
    into a sweep of a /8.
    """
    import ipaddress

    chunk = chunk.strip()
    port = 47808
    # A port suffix only makes sense on a single host or a range.
    if chunk.count(":") == 1 and "/" not in chunk:
        chunk, raw_port = chunk.rsplit(":", 1)
        port = int(raw_port)
    if "/" in chunk:
        net = ipaddress.ip_network(chunk, strict=False)
        hosts = list(net.hosts()) or [net.network_address]
        return [(str(h), port) for h in hosts[:MAX_TARGET_HOSTS]]
    if "-" in chunk:
        left, right = (part.strip() for part in chunk.split("-", 1))
        first = ipaddress.ip_address(left)
        if "." in right:
            last = ipaddress.ip_address(right)
        else:
            octets = left.split(".")
            last = ipaddress.ip_address(".".join(octets[:3] + [right]))
        lo, hi = sorted((int(first), int(last)))
        hi = min(hi, lo + MAX_TARGET_HOSTS - 1)
        return [(str(ipaddress.ip_address(n)), port) for n in range(lo, hi + 1)]
    host, port = parse_address(f"{chunk}:{port}")
    ipaddress.ip_address(host)          # reject typos rather than send to them
    return [(host, port)]


def parse_targets(raw: str) -> list[tuple[str, int]]:
    targets: list[tuple[str, int]] = []
    for chunk in (raw or "").replace(";", ",").replace(" ", ",").split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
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
    for chunk in (raw or "").replace(";", ",").replace(" ", ",").split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        try:
            _expand_target(chunk)
        except ValueError:
            bad.append(chunk)
    return bad


def _is_broadcast_target(host: str) -> bool:
    return host == "255.255.255.255" or host.endswith(".255")


def targeted_by_ip(targets) -> bool:
    """True when the operator named devices, not broadcast domains.

    A directed broadcast (``10.0.5.255``) is still a broadcast: it should find
    everything on that subnet.  Plain host addresses mean "only these".
    """
    return bool(targets) and not any(_is_broadcast_target(h) for h, _ in targets)


def filter_to_targets(found, targets):
    """Keep only the I-Ams that came from one of the named addresses.

    A device behind a router at a named IP answers from the router's address,
    so ARCNET and MS/TP controllers behind that router are kept as well.
    """
    if not targeted_by_ip(targets):
        return found
    hosts = {h for h, _ in targets}
    exact = {(h, p) for h, p in targets if p != 47808}
    kept = []
    for iam in found:
        raw = iam.get("address")
        host = raw[0] if isinstance(raw, (tuple, list)) else raw
        port = iam.get("port", 47808)
        if host in hosts and (not exact or (host, port) in exact
                              or not any(h == host for h, _ in exact)):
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
    """Did the device itself refuse the ReadPropertyMultiple service?"""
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


def _learn_batch(key: str, specs, size: int) -> None:
    """Remember that *size* specs is the most this device accepted for a
    request of this width, so the next batch starts there instead of paying
    another reject-and-halve."""
    width = max((len(p) for _, _, p in specs), default=1)
    lkey = f"{key}|{width}"
    prev = LEARNED_BATCH.get(lkey)
    if prev is None or size < prev:
        LEARNED_BATCH[lkey] = size


def _halve_and_retry(address, specs, timeout, out, key, size=None,
                     device=None) -> dict:
    """Split an over-large RPM request in half and read both halves."""
    half = len(specs) // 2
    _learn_batch(key, specs, size if size is not None else half)
    out.update(read_many(address, specs[:half], timeout, device=device))
    out.update(read_many(address, specs[half:], timeout, device=device))
    return out
# Devices that implement RPM but reject a request asking for several properties
# per object.  Asking for name+description+present-value+status-flags+units in
# one request is twice as fast, but a controller that refuses the wider request
# must be walked with metadata only -- otherwise every point comes back
# nameless, valueless and unitless, which is exactly what 1.4.0 shipped.
MERGED_UNSUPPORTED: set = set()


def _dev_key(kind: str, addr, device=None) -> str:
    """Key for per-device learned state (RTT, RPM support, batch sizes ...).

    Usually the address *is* the device.  Behind a BACnet router it is not:
    the router and every MS/TP or ARCNET controller behind it answer from the
    router's IP.  Keying them all on that address let the router's 3 ms round
    trip set the timeout for VAVs that take a second through the token bus,
    and let one VAV's failure demote the whole trunk to single reads.  A
    routed device therefore gets its own key.
    """
    base = f"{kind}:{addr}"
    if kind == "ip" and device is not None:
        try:
            if ip_client.is_routed(addr, int(device)):
                return f"{base}#{int(device)}"
        except Exception:  # noqa: BLE001 - never let keying break a read
            pass
    return base


def _addr_key(address, device=None) -> str:
    kind, addr = resolve_address(address)
    return _dev_key(kind, addr, device)


def link_rpm(address, specs, timeout=4.0, device=None):
    kind, addr = resolve_address(address)
    if kind == "mstp":
        if not mstp_connected():
            raise RuntimeError("MS/TP is not connected")
        return MSTP["client"].read_property_multiple(addr, specs, timeout=timeout,
                                                    device=device)
    return ip_client.read_property_multiple(addr, specs, timeout=timeout,
                                            device=device)


def _answers_at_all(address, obj_type, instance, prop, index=None,
                    timeout=None, device=None) -> bool:
    """One plain ReadProperty: does this device answer anything right now?

    Used after a ReadPropertyMultiple has timed out twice.  Falling back to one
    read per property is right for a device that simply lacks RPM, but for a
    device that is offline it multiplies one timeout into dozens -- and on a
    trunk behind a router those doomed reads hold the router's few request
    slots, starving the healthy controllers next to it.  Any answer, even an
    Error, means the device is alive; only a timeout means it is not.
    """
    try:
        link_read(address, obj_type, instance, prop, index=index,
                  timeout=timeout or 2.0, device=device, retries=0)
        return True
    except BacnetTimeout:
        return False
    except Exception:  # noqa: BLE001 - an Error/Reject is still an answer
        return True


def _rpm_dropped(address, kind, addr, key, obj_type, instance, prop, index,
                 timeout, device):
    """After one silent ReadPropertyMultiple: is RPM being *ignored*?

    Some devices -- Carel pCOWeb cards are the common one -- neither answer
    nor reject ReadPropertyMultiple; they just drop it.  Retrying RPM then
    burned the whole time budget (a device summary gave up after 4 s and the
    controller was reported unreadable, although a plain ReadProperty answers
    in milliseconds).  So after the first silent RPM, ask one plain read:

    * it answers -> the device is alive.  One more one-property RPM decides
      between "ignores RPM" and "that one reply was lost": silent again means
      the device drops RPM, so demote it to single reads now (``"dropped"``);
      answered means RPM works, so keep it (``None``, the caller retries).
      Demoting on a single silent request used to switch an RPM-capable
      controller to single reads for the whole session after one lost
      datagram -- every later point load many times slower;
    * it does not -> the device is silent: stop (returns ``"silent"``).

    Devices behind a router are left to the normal retry: on a busy token bus
    a slow RPM is congestion, not a missing service, and demoting a VAV that
    does support RPM would make every point load slower.
    """
    if kind == "ip" and device is not None and ip_client.is_routed(addr, device):
        # Behind a router, only use the probe to stop early on an offline
        # device; an answer just means "slow", so RPM is retried as usual.
        if _answers_at_all(address, obj_type, instance, prop, index, timeout, device):
            return None
        return "silent"
    if not _answers_at_all(address, obj_type, instance, prop, index, timeout,
                           device):
        return "silent"
    try:
        link_rpm(address, [(obj_type, instance, [(prop, index)])],
                 timeout=timeout or 2.0, device=device)
        return None                    # RPM answered: the first reply was lost
    except BacnetTimeout:
        RPM_UNSUPPORTED.add(key)
        return "dropped"
    except Exception as exc:  # noqa: BLE001 - Reject/Abort: the normal path decides
        if _rpm_failed(key, exc):
            RPM_UNSUPPORTED.add(key)
            return "dropped"
        return None


def read_props(address, obj_type, obj_instance, props, timeout=None,
               device=None) -> dict:
    """Read several properties of one object, RPM first and ReadProperty second.

    ReadPropertyMultiple is the difference between a 3,000-point controller
    taking minutes and taking seconds: one request instead of three per point.
    It is not mandatory for B-ASC devices, though, so a Reject/Abort from a
    given device permanently demotes that device to single reads.  A timeout is
    not treated as "unsupported" -- it is far more often congestion or a lost
    datagram, and demoting on it would slow every later read.

    ``timeout`` defaults to the device's adaptive RTT-derived value: a healthy
    IP controller converges to a few hundred milliseconds, an MS/TP bus behind
    a router keeps a much larger one.  A flat three seconds was both too slow
    on good networks and too short on bad ones.
    """
    kind, addr = resolve_address(address)
    key = _dev_key(kind, addr, device)
    if timeout is None:
        timeout = inv.timeout_for(key, 1.5)
    wanted = [p if isinstance(p, (tuple, list)) else (p, None) for p in props]
    alive = False

    if key not in RPM_UNSUPPORTED:
        for attempt in range(2):
            started = time.time()
            try:
                result = link_rpm(address, [(obj_type, obj_instance, wanted)],
                                  timeout=timeout * (1.0 if attempt == 0 else 1.8),
                                  device=device)
                entry = result.get((obj_type, obj_instance))
                if entry is not None:
                    _rpm_ok(key)
                    inv.record_rtt(key, time.time() - started)
                    values = {}
                    for prop_id, index in wanted:
                        prop_key = prop_id if index is None else (prop_id, index)
                        values[prop_key] = entry["properties"].get(prop_key)
                    return values
                break
            except BacnetTimeout:
                if attempt == 0 and wanted:
                    verdict = _rpm_dropped(address, kind, addr, key, obj_type,
                                           obj_instance, wanted[0][0],
                                           wanted[0][1], timeout, device)
                    if verdict == "silent":
                        return {pid if index is None else (pid, index): None
                                for pid, index in wanted}
                    if verdict == "dropped":
                        alive = True
                        break
                if attempt == 1:
                    break              # fall through, keep RPM on
            except Exception as exc:   # noqa: BLE001 - Reject/Abort/Error
                if _rpm_failed(key, exc):
                    RPM_UNSUPPORTED.add(key)
                break

    # Before fanning out one read per property, make sure the device answers
    # at all.  For a device without RPM this costs one extra round trip; for
    # one that is offline it saves a timeout per property.
    if not alive and wanted and len(wanted) > 1 and not _answers_at_all(
            address, obj_type, obj_instance, wanted[0][0], wanted[0][1],
            timeout, device):
        return {pid if index is None else (pid, index): None
                for pid, index in wanted}

    # RPM is unavailable: read the properties in parallel rather than one after
    # another.  Sequential fallback used to cost 2 s per unsupported property,
    # which is what made a device summary take half a minute on a B-ASC box.
    futures = {
        EXECUTOR.submit(safe_read, address, obj_type, obj_instance, pid, index,
                        None, 1, device): (pid, index)
        for pid, index in wanted
    }
    values = {}
    for future in as_completed(futures):
        pid, index = futures[future]
        # Same key shape as the RPM path above: a plain property id when there
        # is no array index.  Returning (pid, None) here made every caller's
        # ``values.get(PROPERTIES["object-name"])`` miss, so a device without
        # RPM showed every point as nameless with no value and no units.
        values[pid if index is None else (pid, index)] = future.result()
    return values


def read_many(address, specs, timeout=None, device=None) -> dict:
    """Read many objects in one ReadPropertyMultiple request.

    ``specs`` is ``[(obj_type, obj_instance, [prop, ...]), ...]``.  RPM is a
    SEQUENCE OF ReadAccessSpecification, so one datagram can carry dozens of
    objects.  Reading one object per request is what made a 3,000-point
    controller crawl: the console polls every few seconds, and a request per
    point saturates the device so hard that nothing else gets through.

    Returns ``{(obj_type, obj_instance): {prop_key: value}}``.  Objects the
    device did not answer are simply absent from the result.
    """
    out = {}
    if not specs:
        return out
    kind, addr = resolve_address(address)
    key = _dev_key(kind, addr, device)
    if timeout is None:
        timeout = inv.timeout_for(key, 1.5)

    if key not in RPM_UNSUPPORTED:
        # Retry a timed-out RPM once before degrading to single reads.  UDP
        # loses datagrams; a single lost reply used to turn one 28-property
        # request into 28 separate round trips, which is what made a load
        # that started fast crawl halfway through.
        result = None
        for attempt in range(2):
            try:
                result = link_rpm(address, specs,
                                  timeout=timeout * (1.0 if attempt == 0 else 1.8),
                                  device=device)
                break
            except BacnetTimeout:
                if attempt == 0 and len(specs) <= 8 and specs[0][2]:
                    # A small request that went unanswered: either the device
                    # ignores RPM or it is offline.  One plain read tells which
                    # (see _rpm_dropped).  Wide requests are left to the
                    # halving below -- their silence is usually an oversized
                    # reply, not a missing service.
                    first = specs[0][2][0]
                    pid, index = (first if isinstance(first, (tuple, list))
                                  else (first, None))
                    verdict = _rpm_dropped(address, kind, addr, key, specs[0][0],
                                           specs[0][1], pid, index, timeout, device)
                    if verdict == "silent":
                        return out
                    if verdict == "dropped":
                        break
                if attempt == 1:
                    # Two timeouts on a wide request usually means the reply
                    # did not fit the device's APDU and was dropped rather than
                    # rejected.  Halving recovers the batch in two requests;
                    # falling through to single reads would cost one round trip
                    # per property for the whole group.
                    if len(specs) > 8:
                        return _halve_and_retry(address, specs, timeout, out, key,
                                                device=device)
                    break
            except Exception as exc:   # noqa: BLE001 - Reject / Abort / Error
                # A Reject here is often just "that request was too big" (a
                # device with a 480-byte APDU, or a spec count limit), not
                # "RPM is unsupported".  Halve the batch and try again before
                # condemning the device to single reads for the session.
                if len(specs) > 4:
                    return _halve_and_retry(address, specs, timeout, out, key,
                                            device=device)
                if _rpm_failed(key, exc):
                    RPM_UNSUPPORTED.add(key)
                break
        if result is not None:
            _rpm_ok(key)
            for obj_type, obj_instance, props in specs:
                entry = result.get((obj_type, obj_instance))
                if entry is None:
                    continue
                values = {}
                for prop in props:
                    pid, index = prop if isinstance(prop, (tuple, list)) else (prop, None)
                    prop_key = pid if index is None else (pid, index)
                    values[prop_key] = entry["properties"].get(prop_key)
                out[(obj_type, obj_instance)] = values
            return out
        if specs and specs[0][2] and sum(len(p) for _t, _i, p in specs) > 1:
            obj_type, obj_instance, props = specs[0]
            first = props[0]
            pid, index = first if isinstance(first, (tuple, list)) else (first, None)
            if not _answers_at_all(address, obj_type, obj_instance, pid, index,
                                   timeout, device):
                # Offline, not RPM-less: one-read-per-property would only
                # multiply the timeout.  The objects stay absent from ``out``.
                return out

    futures = {}
    for obj_type, obj_instance, props in specs:
        for prop in props:
            pid, index = prop if isinstance(prop, (tuple, list)) else (prop, None)
            futures[EXECUTOR.submit(safe_read, address, obj_type, obj_instance,
                                    pid, index, None, 1, device)] = (
                obj_type, obj_instance, pid, index)
    for future in as_completed(futures):
        obj_type, obj_instance, pid, index = futures[future]
        out.setdefault((obj_type, obj_instance), {})[
            pid if index is None else (pid, index)] = future.result()
    return out


def link_read(address, obj_type, instance, prop, index=None, timeout=2.0,
              device=None, retries=None):
    kind, addr = resolve_address(address)
    extra = {} if retries is None else {"retries": retries}
    if kind == "mstp":
        if not mstp_connected():
            raise RuntimeError("MS/TP is not connected")
        return MSTP["client"].read_property(addr, obj_type, instance, prop,
                                            array_index=index, timeout=timeout,
                                            device=device, **extra)
    return ip_client.read_property(addr, obj_type, instance, prop,
                                   array_index=index, timeout=timeout,
                                   device=device, **extra)


def link_write(address, obj_type, instance, prop, value, priority=None,
               index=None, timeout=None, device=None):
    kind, addr = resolve_address(address)
    # A flat four seconds is what made every write feel like a five-second
    # operation: the ladder spent its budget before the device ever answered.
    # Use the same RTT-derived timeout the reads use, with a floor that leaves
    # room for a slow MS/TP hop.
    if timeout is None:
        timeout = max(1.0, inv.timeout_for(_dev_key(kind, addr, device), 1.5))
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


def json_safe(value):
    if isinstance(value, bytes):
        return value.hex()
    if isinstance(value, list):
        return [json_safe(item) for item in value]
    if isinstance(value, dict):
        return {key: json_safe(item) for key, item in value.items()}
    return value


def safe_read(address, obj_type, instance, prop, index=None, timeout=None,
              retries=1, device=None):
    kind, addr = resolve_address(address)
    key = _dev_key(kind, addr, device)
    if timeout is None:
        timeout = inv.timeout_for(key, 1.5)
    started = time.time()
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
        inv.record_rtt(key, time.time() - started)
        return value
    except Exception:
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
    return VENDORS.get(vendor_id, f"Vendor {vendor_id}")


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


def format_value(value, obj_type: int, state_text=None):
    if value is None:
        return "\u2014"
    if obj_type in (3, 4, 5) and isinstance(value, int):
        return "On" if value else "Off"
    if obj_type in (13, 14, 19) and isinstance(value, int):
        if state_text and 1 <= value <= len(state_text):
            return state_text[value - 1]
        return str(value)
    if isinstance(value, float):
        return f"{value:.2f}"
    if isinstance(value, list):
        return ", ".join(str(item) for item in value)
    if isinstance(value, dict):
        return f"{value.get('type')}:{value.get('instance')}"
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
            # Offline first: it is by far the more common cause, and the port
            # explanation used to be given for every silent controller on a
            # BMS server -- dead ones included.
            return (f"Answered Who-Is but not any read. Most likely the controller "
                    f"is offline, busy or still booting: check it in {names} or "
                    f"press Try again. If {names} can read it and bacpro cannot, "
                    f"the controller probably sends every reply to UDP 47808, which "
                    f"{names} owns on this PC; read it from another PC.")
        return ip_client.explain(addr, device)
    except Exception:  # noqa: BLE001 - never let diagnostics break a scan
        return ("Answered Who-Is but did not answer ReadProperty. Usually a "
                "firewall dropping unicast UDP 47808, NAT, or a device still "
                "booting.")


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
    kind, addr = resolve_address(address)
    # A controller behind a router (MS/TP, ARCNET) is reached through a token
    # bus and a router that is throttled to a request or two at a time, so it
    # gets a longer bound.  Four seconds is what wrote off healthy ALC VAVs as
    # "unreadable" whenever the scan read the whole trunk at once.
    routed = iam.get("snet") is not None or (
        kind == "ip" and ip_client.is_routed(addr, inst))
    # Non-routed: one RPM timeout, one plain read to tell "ignores RPM" from
    # "offline", then the single reads -- comfortably inside eight seconds.
    bound = 15.0 if routed else 8.0
    try:
        read = EXECUTOR.submit(read_props, address, 8, inst,
                               list(props.values()), None, device=inst).result(timeout=bound)
    except Exception:  # noqa: BLE001 - timeout or protocol failure
        read = {}
    values = {key: read.get(prop) for key, prop in props.items()}
    readable = any(value is not None for value in values.values())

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
        "rtt_ms": round(inv.rtt(_addr_key(address, inst)).last * 1000)
        if inv.rtt(_addr_key(address, inst)).last else None,
    }


def read_object_metadata(address, inst: int, obj_type: int, obj_instance: int) -> dict:
    return read_metadata_batch(address, inst, [(obj_type, obj_instance)],
                               device=inst)[0]


META_BATCH = 48          # objects per ReadPropertyMultiple request

# Object types that turned out not to answer present-value, per device.  The
# capability map in constants is the primary rule; this is the self-correction
# for a controller that disagrees with it, so we pay for the discovery once
# instead of on every poll.
NO_VALUE_TYPES: set = set()          # (device_key, obj_type)


def _has_value(obj_type: int, key: str) -> bool:
    """Does this object type carry a present-value on this device?"""
    return obj_type in VALUE_TYPES and (key, obj_type) not in NO_VALUE_TYPES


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


def read_metadata_batch(address, inst: int, object_ids, with_live: bool = False,
                        device=None) -> list[dict]:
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
    kind, addr = resolve_address(address)
    key = _dev_key(kind, addr, device if device is not None else inst)
    merged = with_live and key not in MERGED_UNSUPPORTED

    def build(live: bool):
        """RPM spec-groups for the object list, with or without live values."""
        # Size the request from a representative (analog) object: it is the
        # widest spec we will send, so the batch never over-fills the APDU.
        sample = [PROPERTIES["object-name"], PROPERTIES["description"]]
        if live:
            sample += _value_props(0, key)
        size = _apdu_batch_size(address, sample, META_BATCH,
                                device=device if device is not None else inst)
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
                data.update(_parallel_read_many(address, groups[1:], key,
                                                device=device))
    else:
        data = _parallel_read_many(address, groups, key, device=device)

    # Record the width this controller accepted, so the next walk (and the
    # next session, via the device cache) starts at the right size instead of
    # re-discovering it.  ``setdefault`` means a halve that already happened
    # keeps its smaller, correct value.
    try:
        width = len(groups[0][0][2]) if groups and groups[0] else 0
        if width:
            LEARNED_BATCH.setdefault(f"{key}|{width}", batch_size)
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

    state_groups = []
    for batch in _batches(list(counts), batch_size):
        state_groups.append([
            (obj_type, obj_instance,
             [(PROPERTIES["state-text"], i)
              for i in range(1, counts[(obj_type, obj_instance)] + 1)])
            for obj_type, obj_instance in batch
        ])
    state_data = (_parallel_read_many(address, state_groups, key, device=device)
                  if state_groups else {})

    out = []
    for obj_type, obj_instance in object_ids:
        values = data.get((obj_type, obj_instance), {})
        name = values.get(PROPERTIES["object-name"])
        description = values.get(PROPERTIES["description"])
        state_text = None
        if (obj_type, obj_instance) in counts:
            texts = state_data.get((obj_type, obj_instance), {})
            state_text = [texts.get((PROPERTIES["state-text"], i))
                          for i in range(1, counts[(obj_type, obj_instance)] + 1)]
        item = {
            "type": obj_type,
            "type_name": OBJECT_TYPES.get(obj_type, f"Object {obj_type}"),
            "short": OBJECT_SHORT.get(obj_type, str(obj_type)),
            "instance": obj_instance,
            "name": name or f"{OBJECT_SHORT.get(obj_type, obj_type)}-{obj_instance}",
            "description": description or "",
            "state_text": state_text,
            "commandable": obj_type in (1, 2, 4, 5, 14, 19),
        }
        if with_live:
            present = values.get(PROPERTIES["present-value"])
            flags = values.get(PROPERTIES["status-flags"])
            units_id = (values.get(PROPERTIES["units"])
                        if obj_type in (0, 1, 2) else None)
            item["present_value"] = json_safe(present)
            item["present_value_display"] = format_value(present, obj_type, state_text)
            item["units_id"] = units_id
            item["units"] = unit_label(units_id)
            item["status_flags"] = json_safe(flags)
            item["status"] = status_from_flags(flags)
        out.append(item)
    return out


LIVE_BATCH = 48          # objects per ReadPropertyMultiple request


def read_live_batch(address, objects, device=None) -> list[dict]:
    """Present value, status flags and units for many objects, batched.

    Batches run concurrently: the 4 s poll used to read a 3,000-point device
    one batch at a time, so each poll took longer than the poll interval and
    the UI never caught up.
    """
    objects = list(objects)
    if not objects:
        return []
    kind, addr = resolve_address(address)
    key = _dev_key(kind, addr, device)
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
        if specs:
            groups.append(specs)
    data = _parallel_read_many(address, groups, key, device=device) if groups else {}
    if groups:
        # Record the width the specs actually used, not the sizing sample: an
        # analog object asks for units and a binary one does not, and mixing
        # the two keys made a later narrow sweep start at a size the device had
        # already rejected.
        try:
            LEARNED_BATCH.setdefault(f"{key}|{len(groups[0][0][2])}", batch_size)
        except (IndexError, TypeError):
            pass

    # Self-correction: if a type the capability map says has values came back
    # with nothing at all for every one of its objects -- while other types in
    # the same pass answered fine, so the device is definitely talking to us --
    # then this controller does not answer present-value for that type.
    # Remember it so the next poll skips it instead of paying the timeout again.
    seen: dict = {}
    answered_elsewhere = False
    for obj in objects:
        t = obj["type"]
        got = data.get((t, obj["instance"]), {})
        hit = got.get(PROPERTIES["present-value"]) is not None
        if got:
            answered_elsewhere = True
        if t not in VALUE_TYPES:
            continue
        hits, total = seen.get(t, (0, 0))
        seen[t] = (hits + (1 if hit else 0), total + 1)
    if answered_elsewhere:
        for t, (hits, total) in seen.items():
            if total and hits == 0:
                NO_VALUE_TYPES.add((key, t))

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
        # unknown point until the device was reloaded.
        if present is None and obj.get("present_value") is not None:
            present = obj["present_value"]
        if flags is None and obj.get("status_flags") is not None:
            flags = obj["status_flags"]
        item["present_value"] = json_safe(present)
        item["present_value_display"] = format_value(
            present, obj["type"], obj.get("state_text"))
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


def _walk_device(address, kind: str, addr: str, inst: int) -> dict:
    """Read a device's whole object list and every object's metadata + value."""
    # One small RPM first.  It costs a single round trip on a normal device,
    # and it is how a device that silently ignores RPM (a Carel pCOWeb, for
    # one) is recognised in seconds -- otherwise the first wide metadata batch
    # would discover it only after a long chain of halvings and timeouts.
    try:
        read_props(address, 8, inst, [PROPERTIES["object-name"]], device=inst)
    except Exception:  # noqa: BLE001 - the walk below reports real failures
        pass
    # Read the count first: it is one cheap request and it tells us whether a
    # whole-array read is even worth attempting.  On a small device the indexed
    # path is a single batch anyway; on a large one the whole array turns ~94
    # round trips into one.
    count = safe_read(address, 8, inst, PROPERTIES["object-list"], 0,
                      timeout=None, retries=0, device=inst)
    whole_list = None
    # The whole array only helps when it fits in one reply.  Requests go out
    # without "segmented response accepted", so a list longer than the APDU
    # (five octets per object identifier) is always aborted by the device --
    # on a 480-byte MS/TP controller that is any list over ~90 objects, and
    # the doomed request used to cost a full routed timeout on every walk.
    try:
        max_apdu = (480 if kind == "mstp" else
                    ip_client.max_apdu_for(addr, inst)
                    or (480 if ip_client.is_routed(addr, inst) else 1476))
    except Exception:  # noqa: BLE001
        max_apdu = 1476
    fits_whole = isinstance(count, int) and count * 5 + 24 <= max_apdu
    if isinstance(count, int) and count > 64 and fits_whole:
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

    kind_key = _dev_key(kind, addr, inst)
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
    objects = read_metadata_batch(address, inst, object_ids, with_live=True,
                                  device=inst)
    objects.sort(key=lambda item: (item["type"], item["instance"]))

    return {
        "objects": objects,
        "loaded_at": time.time(),
        "reported_count": reported,
        "truncated": truncated,
        "skipped_types": skipped,
    }


# ---------------------------------------------------------------------------
# Device cache on disk
#
# The object list, names, descriptions and units of a controller do not change
# between sessions, but they were only ever held in memory.  Every app restart
# re-walked every controller from scratch -- the slowest part of the load.  The
# walk is now written to the user's data directory and reused when the device
# still reports the same object count, so reopening a commissioned controller
# costs one count read plus the value sweep, not a full metadata walk.
# ---------------------------------------------------------------------------
DEVICE_CACHE_TTL = 7 * 24 * 3600.0


def _learned_for(key: str, dev=None) -> dict:
    """The learned RPM batch widths for one device, keyed by request width."""
    dev = dev or key.rsplit("/", 1)[0]
    prefix = dev + "|"
    return {k[len(prefix):]: v for k, v in LEARNED_BATCH.items()
            if k.startswith(prefix)}


def _restore_learned(key: str, learned, dev=None) -> None:
    if not isinstance(learned, dict):
        return
    dev = dev or key.rsplit("/", 1)[0]
    for width, size in learned.items():
        try:
            width = int(width)
            size = int(size)
        except (TypeError, ValueError):
            continue
        if 1 <= width <= 64 and 1 <= size <= 1024:
            LEARNED_BATCH[f"{dev}|{width}"] = size


def _device_cache_path(key: str) -> str:
    import hashlib
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
    return os.path.join(_data_dir(), "devices", digest + ".json")


def _load_device_cache(key: str, address, inst: int):
    path = _device_cache_path(key)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            blob = json.load(fh)
    except (OSError, ValueError):
        return None
    if blob.get("instance") != inst:
        return None
    ttl = settings.cache_seconds()
    if ttl <= 0:
        return None
    if time.time() - blob.get("saved_at", 0) > ttl:
        return None
    if blob.get("enabled") != sorted(settings.enabled_types()):
        return None
    objects = blob.get("objects")
    if not isinstance(objects, list) or not objects:
        return None
    # One cheap read tells us whether the point set is unchanged.  If the
    # controller was reprogrammed the count moves and we re-walk instead of
    # showing a stale object list.
    try:
        count = safe_read(address, 8, inst, PROPERTIES["object-list"], 0,
                          timeout=None, retries=0, device=inst)
    except Exception:  # noqa: BLE001
        return None
    if count != blob.get("count"):
        return None
    _restore_learned(key, blob.get("learned"),
                     _dev_key(*resolve_address(address), inst))
    for o in objects:
        o["present_value"] = None
        o["present_value_display"] = "\u2014"
        o["status_flags"] = None
    return {
        "objects": objects,
        "loaded_at": 0.0,
        "reported_count": blob.get("count"),
        "truncated": False,
        "skipped_types": blob.get("skipped_types", 0),
        "from_disk": True,
    }


def _save_device_cache(key: str, meta: dict, inst: int, dev=None) -> None:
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
            "skipped_types": meta.get("skipped_types", 0),
            "enabled": sorted(settings.enabled_types()),
            # Persist the RPM batch width this controller accepted, so the
            # first sweep after an app restart does not pay the reject-and-
            # halve that the previous session already discovered.
            "learned": _learned_for(key, dev),
            "objects": objects,
        }
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(blob, fh)
        os.replace(tmp, path)
    except OSError:
        pass


def load_device(address, inst: int, refresh: bool = False,
                only_types=None) -> dict:
    kind, addr = resolve_address(address)
    key = f"{kind}:{addr}/{inst}"
    # A refresh that lands within a couple of seconds of a completed walk is
    # almost always a double-click or a poll racing a button press.  Reuse the
    # result instead of walking the device again.
    fresh_window = 2.0

    def cached(force: bool):
        entry = CACHE.get(key)
        if entry is None:
            return None
        if force and time.time() - entry.get("loaded_at", 0) > fresh_window:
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
                breaker_key = _dev_key(kind, addr, inst)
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
                        _save_device_cache(key, meta, inst, breaker_key)
                        walked_now = True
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
    if walked_now and has_live:
        live_objects = [dict(o) for o in meta["objects"]]
    elif not refresh and time.time() - meta.get("loaded_at", 0) <= fresh_window and has_live:
        live_objects = [dict(o) for o in meta["objects"]]
    elif only_types:
        # Refresh just the point types the operator is looking at.  The rest of
        # the table keeps the values it already had, so pressing Refresh on the
        # Analog tab does not re-read ninety binary values over a slow MS/TP
        # link.
        subset = [o for o in meta["objects"] if o["type"] in only_types]
        fresh = {(o["type"], o["instance"]): o
                 for o in read_live_batch(address, subset, device=inst)}
        live_objects = []
        for o in meta["objects"]:
            updated = fresh.get((o["type"], o["instance"]))
            live_objects.append(dict(updated) if updated else dict(o))
        meta["objects"] = [dict(o) for o in live_objects]
        meta["loaded_at"] = time.time()
    else:
        live_objects = read_live_batch(address, meta["objects"], device=inst)
        # Keep the cache in step with what the operator is now looking at, so
        # the next poll shows the refreshed values instead of the pre-refresh
        # ones it was holding.
        meta["objects"] = [dict(o) for o in live_objects]
        meta["loaded_at"] = time.time()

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
        },
    }


def audit(entry: dict):
    AUDIT.append(entry)
    del AUDIT[:-500]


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
SCAN_POOL = ThreadPoolExecutor(max_workers=16, thread_name_prefix="scan")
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
    entry = {"t": round(time.time() - job["started"], 3), "kind": kind,
             "message": message}
    entry.update(extra)
    job["log"].append(entry)
    del job["log"][:-400]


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
        port = iam.get("port", 47808)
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
    for row in job["rows"].values():
        status = row.get("status") or "probing"
        counts[status] = counts.get(status, 0) + 1
        if status != "silent":
            counts["discovered"] += 1
    job["counts"] = counts


def _presence(job: dict, params: dict) -> None:
    """Phase 1: Who-Is and I-Am, with no per-device reads at all."""
    timeout = params["timeout"]
    transport = params["transport"]
    ranges = params["ranges"]
    targets = params["targets"]
    previous = params["previous"]

    if transport == "mstp" or (transport == "auto" and mstp_connected()):
        if not mstp_connected():
            raise RuntimeError("MS/TP is not connected")
        found = MSTP["transport"].who_is(timeout=timeout)
        used = "mstp"
        if ranges:
            found = [iam for iam in found
                     if instance_in_ranges(iam.get("device_instance"), ranges)]
    else:
        iface = params["iface"]
        if iface:
            ip_client.set_local_ip(iface)
        # Unicast Who-Is to every known address first: it re-verifies the
        # instance <-> address binding without disturbing the broadcast domain,
        # and it is the cheap half of an incremental scan.  The broadcast pass
        # still runs, for devices that are new or have moved.
        # Scanning by IP: the operator named controllers, so ask exactly those
        # addresses and keep only their answers.  No broadcast, no re-verify
        # sweep of every known device -- that is what makes a targeted scan
        # come back in a fraction of a second on a site with 200 controllers.
        by_ip = targeted_by_ip(targets)
        known = ([tuple(t) for t in inv.known_targets()]
                 if params["reverify"] and not by_ip else [])
        explicit = list(targets)
        for item in known:
            if item not in explicit:
                explicit.append(item)
        routed = dict(networks=params.get("networks") or None,
                      global_broadcast=params.get("global", True))
        found = ip_client.who_is(targets=explicit or None, ranges=ranges,
                                 timeout=timeout, broadcasts=params["broadcasts"] or None,
                                 unicast_only=by_ip, **routed)
        found = filter_to_targets(found, targets)
        if by_ip:
            _scan_log(job, "phase",
                      f"Directed Who-Is to {len(targets)} address"
                      + ("es" if len(targets) != 1 else ""))
        used = "ip"
        if not found and iface and not targets:
            ip_client.set_local_ip("")
            found = ip_client.who_is(targets=None, ranges=ranges, timeout=timeout,
                                     broadcasts=params["broadcasts"] or None, **routed)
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
    job["presence_ms"] = round((time.time() - job["started"]) * 1000)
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
        started = time.time()
        try:
            summary = read_device_summary(address, iam)
            return row, summary, None
        except Exception as exc:  # noqa: BLE001
            return row, None, str(exc)

    def apply(row, summary, error) -> None:
        if summary:
            for field, value in summary.items():
                if field in ("status", "detail"):
                    continue
                row[field] = value
            row["status"] = summary.get("status", "identified")
            row["detail"] = summary.get("detail")
            _scan_log(job, "read",
                      f"{row['instance']} {row['name']} \u2014 "
                      f"{row['status']} in {round((time.time() - job['started']) * 1000)} ms",
                      instance=row["instance"])
        else:
            row["status"] = "refused" if error and (
                "reject" in error.lower() or "abort" in error.lower()
                or "error" in error.lower()) else "unreadable"
            row["detail"] = error or "The device did not answer the summary read."
            _scan_log(job, "error", f"{row['instance']} \u2014 {row['status']}: {error}",
                      instance=row["instance"])

    futures = {SCAN_POOL.submit(work, row): row for row in pending}
    for future in as_completed(futures):
        row, summary, error = future.result()
        done += 1
        if error == "cancelled":
            continue
        apply(row, summary, error)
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
    job["finished"] = time.time()
    inv.save()


def _prune_scans() -> None:
    now = time.time()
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
        "started": time.time(),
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
        job["finished"] = time.time()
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
        "elapsed_ms": round((time.time() - job["started"]) * 1000),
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


def _scan_params(source) -> dict:
    raw_ranges = (source.get("instances") or "").strip()
    ranges = parse_instance_ranges(raw_ranges)
    if raw_ranges and not ranges:
        raise ValueError(f"'{raw_ranges}' is not a device ID or range. "
                         "Use 1001 or 1001-1050.")
    raw_targets = (source.get("targets") or "").strip()
    typos = bad_targets(raw_targets)
    if typos:
        # A mistyped IP must not quietly become a broadcast of the whole site.
        raise ValueError(f"'{typos[0]}' is not an IP address. Use 192.168.1.10, "
                         "192.168.1.10-20 or 192.168.1.0/24.")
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

    raw_iface = (source.get("iface") or "").strip()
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
        "targets": parse_targets(source.get("targets", "")),
        "iface": raw_iface or (saved.get("adapt_iface") or "").strip(),
        "broadcasts": broadcasts,
        "networks": parse_networks(raw_networks),
        "global": _flag("global", "disc_global"),
        "reverify": _flag("reverify", "disc_reverify"),
        "report_missing": _flag("missing", "disc_report_missing"),
        "previous": set(inv.known_instances()),
    }


@app.route("/api/scan/start", methods=["POST", "GET"])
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

    This is the "Retry unreadable" button on the Discovered devices page.  A
    controller that missed the scan's summary read -- a busy MS/TP trunk, a
    device that was rebooting -- usually answers a moment later, and asking
    just those devices is seconds instead of a whole new Who-Is sweep.
    """
    body = request.get_json(silent=True) or {}
    wanted = body.get("devices") or []
    if not isinstance(wanted, list) or not wanted:
        return jsonify({"error": "devices is required"}), 400
    rows = []
    for item in wanted[:256]:
        try:
            inst = int(item["instance"])
        except (KeyError, TypeError, ValueError):
            continue
        transport = item.get("transport") or "ip"
        if transport == "mstp":
            try:
                address = int(item.get("mac"))
            except (TypeError, ValueError):
                continue
        else:
            try:
                address = (str(item["address"]), int(item.get("port") or 47808))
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
            row["drift"] = item.get("drift") if item.get("drift") != "missing" else None
        else:
            row["status"] = "unreadable"
            row["detail"] = error or "The device did not answer the summary read."
        out.append(row)
    # Keep the most recent scan in step, so a page reload shows the result.
    with _SCAN_GUARD:
        latest = max(SCANS.values(), key=lambda job: job["started"], default=None)
    if latest is not None:
        for row in out:
            for existing in latest["rows"].values():
                if (existing.get("instance") == row.get("instance")
                        and existing.get("address") == row.get("address")):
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
        record["rtt"] = inv.rtt_snapshot(f"ip:{record['bindings'][-1]['address']}:"
                                         f"{record['bindings'][-1]['port']}"
                                         if record.get("bindings") else "")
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
    mstp_status = MSTP["transport"].status() if mstp_connected() else None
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
        "firewall": firewall.ensure_rule(),
        "firewall_warning": firewall.warning(),
        "client_port_ok": ip_client.local_port == 47808,
        "client_port_warning": _port_warning(),
        "client_port_owners": PORT_STATE.get("owners") or [],
        "client_port_closed": [
            c for c in PORT_STATE.get("closed", [])
            if time.time() - c.get("at", 0) < 60],
        "client_port_reclaimed_at": PORT_STATE.get("reclaimed_at"),
        "transport": "mstp" if mstp_connected() else "ip",
        "mstp": {
            "connected": MSTP["connected"],
            "port": MSTP["port"],
            "baud": MSTP["baud"],
            "mac": MSTP["mac"],
            "max_master": MSTP["max_master"],
            "error": MSTP["error"],
            "status": mstp_status,
        },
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
        # Optional: stand in for a BACnet router as well, so the demo network
        # shows the same architecture view a real site with ARCNET / MS-TP
        # downstream devices produces.
        body = request.get_json(silent=True) or {}
        net = body.get("router_net")
        if net:
            simulator.router_net = int(net)
            simulator.devices = dict(simulator.devices)
            from bacnet.simulator import _build_routed_devices
            simulator.devices.update(_build_routed_devices(int(net)))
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
    started = time.time()
    raw_ranges = (request.args.get("instances") or "").strip()
    ranges = parse_instance_ranges(raw_ranges)
    if raw_ranges and not ranges:
        # A typo must not silently turn a targeted scan into a full sweep of
        # the network -- on a busy site that is minutes of Who-Is traffic.
        return jsonify({
            "error": f"'{raw_ranges}' is not a device ID or range. "
                     "Use 1001 or 1001-1050."
        }), 400

    if transport == "mstp" or (transport == "auto" and mstp_connected()):
        if not mstp_connected():
            return jsonify({"error": "MS/TP is not connected"}), 400
        try:
            found = MSTP["transport"].who_is(timeout=timeout)
        except Exception as exc:  # noqa: BLE001
            return jsonify({"error": str(exc)}), 502
        # MS/TP Who-Is is a plain broadcast, so a device-instance range is
        # applied to the replies rather than to the request.
        if ranges:
            found = [iam for iam in found
                     if instance_in_ranges(iam.get("device_instance"), ranges)]
        addresses = [iam["mac"] for iam in found]
    else:
        targets = parse_targets(request.args.get("targets", ""))
        iface = (request.args.get("iface") or saved.get("adapt_iface") or "").strip()
        if iface:
            ip_client.set_local_ip(iface)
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
            by_ip = targeted_by_ip(targets)
            found = ip_client.who_is(targets=targets, ranges=ranges, timeout=timeout,
                                     broadcasts=extra or None, unicast_only=by_ip,
                                     **routed)
            found = filter_to_targets(found, targets)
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
                iam.get("port", 47808),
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
        "elapsed_ms": round((time.time() - started) * 1000),
        "transport": "mstp" if (transport == "mstp" or
                                (transport == "auto" and mstp_connected())) else "ip",
        "demo_target": bool(simulator.running and ip_client.demo_target
                                and not mstp_connected()),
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
                              only_types=only_types)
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
    """
    if request.method == "POST":
        body = request.get_json(silent=True) or {}
        before = settings.snapshot()
        after = settings.update(**body)
        if (after.get("enabled_types") != before.get("enabled_types")
                or after.get("cache_hours") != before.get("cache_hours")):
            CACHE.clear()
            NO_VALUE_TYPES.clear()
        audit({"time": time.time(), "action": "settings",
               "changed": sorted(k for k in after if after.get(k) != before.get(k))})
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
    return jsonify(payload)


@app.route("/api/settings/reset", methods=["POST"])
def api_settings_reset():
    """Factory defaults for every key, then drop the stale object lists."""
    settings.reset()
    CACHE.clear()
    NO_VALUE_TYPES.clear()
    audit({"time": time.time(), "action": "settings-reset"})
    return api_settings()


@app.route("/api/cache/clear", methods=["POST"])
def api_cache_clear():
    """Forget everything learned about devices: memory, disk and batching.

    Used after a controller is reprogrammed, and by the Settings view's
    "Clear device cache" button.  The learned RPM batch widths go too -- they
    describe the old object list and would only cost a reject to unlearn.
    """
    body = request.get_json(silent=True) or {}
    what = str(body.get("what") or "all").lower()
    removed = 0
    if what in ("all", "memory"):
        CACHE.clear()
        NO_VALUE_TYPES.clear()
        RPM_UNSUPPORTED.clear()
        MERGED_UNSUPPORTED.clear()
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
        LEARNED_BATCH.clear()
    audit({"time": time.time(), "action": "cache-clear", "what": what,
           "removed": removed})
    return jsonify({"ok": True, "what": what, "removed": removed,
                    "cache_entries": len(CACHE)})


@app.route("/api/diagnose")
def api_diagnose():
    """Why did this device answer Who-Is and then ignore every read?

    Tries each way of reaching it -- direct on the port it answered from, direct
    on 47808, routed with DNET/SADR when the I-Am came from a router, and back
    through a BBMD when it was relayed -- and reports what each one did.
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
    report["detail"] = _unreachable_detail(address, instance or None)
    return jsonify(report)


@app.route("/api/read", methods=["POST"])
def api_read():
    body = request.get_json(silent=True) or {}
    try:
        address = body.get("address", "")
        obj_type = int(body["object_type"])
        instance = int(body["instance"])
        prop = int(body.get("property", PROPERTIES["present-value"]))
        # Instance 0 is a valid device, so test for "missing", not falsiness.
        device = body.get("device_instance")
        if device in (None, ""):
            device = body.get("device")
        device = int(device) if device not in (None, "") else None
    except (ValueError, KeyError, TypeError) as exc:
        return jsonify({"error": f"bad request: {exc}"}), 400
    try:
        value = link_read(address, obj_type, instance, prop,
                          index=body.get("array_index"), device=device)
        return jsonify({"value": json_safe(value)})
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 502


@app.route("/api/priority")
def api_priority():
    try:
        address = request.args.get("address", "")
        obj_type = int(request.args["object_type"])
        instance = int(request.args["instance"])
        # The controller's instance.  Behind a router several controllers
        # share one address, so without it the read could reach a neighbour.
        device = request.args.get("device")
        device = int(device) if device not in (None, "") else None
    except (ValueError, KeyError, TypeError) as exc:
        return jsonify({"error": f"bad request: {exc}"}), 400
    try:
        kind, addr = resolve_address(address)
        timeout = max(0.75, inv.timeout_for(_dev_key(kind, addr, device), 1.5))
        values = link_read(address, obj_type, instance,
                           PROPERTIES["priority-array"], timeout=timeout,
                           device=device)
        if not isinstance(values, list):
            values = []
        values = (values + [None] * 16)[:16]
        return jsonify({"priority_array": json_safe(values)})
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 502


@app.route("/api/write", methods=["POST"])
def api_write():
    body = request.get_json(silent=True) or {}
    try:
        address = body.get("address", "")
        obj_type = int(body["object_type"])
        instance = int(body["instance"])
        prop = int(body.get("property", PROPERTIES["present-value"]))
        priority = body.get("priority")
        priority = int(priority) if priority not in (None, "", "auto") else None
        relinquish = bool(body.get("relinquish"))
        relinquish_all = bool(body.get("relinquish_all")) or (
            relinquish and body.get("relinquish_all") is None)
        value = None if relinquish else body.get("value")
        point_name = body.get("point_name", "")
        device_name = body.get("device_name", "")
        device_instance = int(body.get("device_instance") or 0)
        # Behind a router several controllers share one address, so a write
        # must name its controller or it can land on a neighbouring VAV.
        # Instance 0 is a valid device: only a missing field means "unknown".
        device = (device_instance
                  if body.get("device_instance") not in (None, "") else None)
    except (ValueError, KeyError, TypeError) as exc:
        return jsonify({"error": f"bad request: {exc}"}), 400

    if priority is not None and not 1 <= priority <= 16:
        return jsonify({"error": "priority must be 1-16"}), 400
    if not relinquish and value in (None, ""):
        return jsonify({"error": "value is required"}), 400

    started = time.time()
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
    try:
        if relinquish and relinquish_all:
            # Relinquish every priority that is actually driving the point,
            # not just the one the operator happened to select.  A point held
            # by the control program at P16 and by an operator at P8 needs both
            # cleared before it returns to its own logic.
            kind, addr = resolve_address(address)
            timeout = max(0.75, inv.timeout_for(_dev_key(kind, addr, device), 1.5))
            try:
                arr = link_read(address, obj_type, instance,
                                PROPERTIES["priority-array"], timeout=timeout,
                                device=device)
            except Exception:  # noqa: BLE001
                arr = None
            if isinstance(arr, list) and arr:
                slots = [i + 1 for i, v in enumerate(arr[:16]) if v is not None]
            else:
                slots = list(range(1, 17))
            if not slots:
                slots = [priority] if priority else list(range(1, 17))
            cleared = []
            for slot in slots:
                try:
                    link_write(address, obj_type, instance, prop, None,
                               priority=slot, device=device)
                    cleared.append(slot)
                except Exception:  # noqa: BLE001 - keep clearing the rest
                    pass
            entry["priorities_cleared"] = cleared
            if not cleared:
                raise RuntimeError("No priority accepted a relinquish")
        else:
            link_write(address, obj_type, instance, prop, value, priority=priority,
                       device=device)
        entry["outcome"] = "ok"
    except Exception as exc:  # noqa: BLE001
        entry["outcome"] = "failed"
        entry["error"] = str(exc)
        entry["elapsed_ms"] = round((time.time() - started) * 1000)
        audit(entry)
        return jsonify({"error": str(exc), "audit": entry}), 502

    entry["elapsed_ms"] = round((time.time() - started) * 1000)
    audit(entry)

    # Remember that this point was touched by hand, so the table can badge it.
    kind, addr = resolve_address(address)
    wkey = f"{kind}:{addr}/{device_instance}/{obj_type}:{instance}"
    if relinquish and relinquish_all:
        WRITTEN.pop(wkey, None)
    else:
        WRITTEN[wkey] = {
            "priority": priority,
            "value": json_safe(value),
            "time": entry["time"],
        }

    # Return the new value so the UI can update without waiting for a poll.
    # One ReadPropertyMultiple carries both properties, so this costs a single
    # round trip instead of two sequential reads.
    try:
        kind, addr = resolve_address(address)
        timeout = max(0.75, inv.timeout_for(_dev_key(kind, addr, device), 1.5))
        values = read_props(address, obj_type, instance,
                            [PROPERTIES["present-value"],
                             PROPERTIES["status-flags"]], timeout=timeout,
                            device=device)
        new_value = values.get(PROPERTIES["present-value"])
        flags = values.get(PROPERTIES["status-flags"])
    except Exception:
        new_value, flags = None, None

    # Keep the cached row in step so a poll that reuses the cache in the next
    # couple of seconds shows the value we just wrote, not the pre-write one.
    cached = CACHE.get(f"{kind}:{addr}/{device_instance}")
    if cached:
        for o in cached.get("objects", []):
            if o["type"] == obj_type and o["instance"] == instance:
                if new_value is not None:
                    o["present_value"] = json_safe(new_value)
                    o["present_value_display"] = format_value(
                        new_value, obj_type, o.get("state_text"))
                if flags is not None:
                    o["status_flags"] = json_safe(flags)
                    o["status"] = status_from_flags(flags) or o.get("status")
                o["written"] = WRITTEN.get(wkey)
                break

    return jsonify({
        "ok": True,
        "audit": entry,
        "present_value": json_safe(new_value),
        "status_flags": json_safe(flags),
        "status": status_from_flags(flags),
    })


@app.route("/api/audit")
def api_audit():
    return jsonify({"entries": list(reversed(AUDIT[-200:]))})


# ---------------------------------------------------------------------------
# MS/TP
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# BBMD / foreign device
# ---------------------------------------------------------------------------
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
    ttl = int(body.get("ttl") or 300)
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
    ip_client.stop_foreign_registration()
    return jsonify({"ok": True, "foreign": None})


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
    port = int(body.get("port") or 47808)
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
        from serial.tools import list_ports
    except ImportError:
        return jsonify({"ports": [], "error": "pyserial not installed"})
    ports = []
    for info in list_ports.comports():
        ports.append({
            "device": info.device,
            "description": info.description or "",
            "hwid": info.hwid or "",
        })
    return jsonify({"ports": ports})


@app.route("/api/mstp/connect", methods=["POST"])
def api_mstp_connect():
    body = request.get_json(silent=True) or {}
    port = str(body.get("port", "")).strip()
    baud = int(body.get("baud", 38400))
    mac = int(body.get("mac", 1))
    max_master = int(body.get("max_master", 127))

    if not port:
        return jsonify({"error": "serial port is required"}), 400
    if not 0 <= mac <= 127:
        return jsonify({"error": "MAC address must be 0-127"}), 400

    disconnect_mstp()
    try:
        import serial
        serial_port = serial.Serial(port=port, baudrate=baud, bytesize=8,
                                    parity="N", stopbits=1, timeout=0.05,
                                    write_timeout=1.0)
    except Exception as exc:  # noqa: BLE001
        MSTP["error"] = f"Could not open {port}: {exc}"
        return jsonify({"error": MSTP["error"]}), 502

    transport = MstpTransport(serial_port, mac=mac, max_master=max_master)
    transport.start()
    MSTP.update({
        "transport": transport,
        "client": MstpClient(transport),
        "port": port,
        "baud": baud,
        "mac": mac,
        "max_master": max_master,
        "connected": True,
        "error": None,
    })
    time.sleep(0.8)  # let the token state machine settle
    return jsonify({"connected": True, "status": transport.status()})


@app.route("/api/mstp/disconnect", methods=["POST"])
def api_mstp_disconnect():
    disconnect_mstp()
    return jsonify({"connected": False})


def disconnect_mstp():
    transport = MSTP.get("transport")
    if transport:
        try:
            transport.stop()
        except Exception:
            pass
    MSTP.update({"transport": None, "client": None, "connected": False})


@app.route("/api/mstp/status")
def api_mstp_status():
    if not mstp_connected():
        return jsonify({"connected": False, "error": MSTP.get("error")})
    return jsonify({"connected": True, "port": MSTP["port"], "baud": MSTP["baud"],
                    "status": MSTP["transport"].status()})


# ---------------------------------------------------------------------------
# Modbus master section (routes live in modbus/api.py)
# ---------------------------------------------------------------------------
try:
    from modbus.api import register as register_modbus_api
    register_modbus_api(app, audit)
except Exception as exc:  # noqa: BLE001
    print(f"[bacpro] Modbus section unavailable: {exc}")


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5001, threaded=True, use_reloader=False)
