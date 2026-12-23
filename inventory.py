"""bacpro inventory model.

Three things live here, all of them derived value rather than network traffic:

*   a per-device round-trip-time model, so timeouts adapt instead of being a
    flat three seconds forever;
*   a per-device circuit breaker, so one silent controller cannot hold up a
    scan that has four hundred other devices to get through;
*   a stable identity registry keyed on the BACnet device instance, with the
    address kept as a *current binding* and a history of where the device has
    been seen.  A device is not an IP address -- keying on the address is what
    produces duplicate rows after a DHCP lease change and loses history when a
    controller is swapped.

The registry is persisted to JSON so a re-scan after a restart still knows the
site.  Writes are throttled and atomic; nothing here holds a lock across I/O.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections import deque
from typing import Optional


# ---------------------------------------------------------------------------
# Adaptive timeouts
# ---------------------------------------------------------------------------
class RttModel:
    """Rolling round-trip-time estimate for one device.

    ``timeout()`` returns ``max(floor, p95 * factor)`` clamped at ``ceiling``.
    Until there are three samples it returns a conservative 1.5 s: guessing low
    on an unknown device produces false negatives, which are far worse than a
    slow first read.

    Each timed-out request doubles the timeout (``missed``), up to that same
    1.5 s or the learned value if it is higher, until a reply is timed again.
    A controller trained down to the floor that then slowed down (a busy
    controller, a congested VPN) otherwise never got a wait as long as its
    reply: nothing was ever heard from it, and every poll showed it as not
    answering while it answered every request.
    """

    UNKNOWN = 1.5

    def __init__(self, floor: float = 0.25, ceiling: float = 5.0, factor: float = 3.0):
        self.samples: deque = deque(maxlen=20)
        self.floor = floor
        self.ceiling = ceiling
        self.factor = factor
        self.last = None
        self.backoff = 1.0

    def record(self, seconds: float) -> None:
        if seconds is None or seconds < 0:
            return
        self.samples.append(float(seconds))
        self.last = float(seconds)
        self.backoff = 1.0

    def missed(self) -> None:
        """A request to this device timed out (see the class note)."""
        self.backoff = min(self.backoff * 2.0, 64.0)

    def p95(self) -> Optional[float]:
        if not self.samples:
            return None
        ordered = sorted(self.samples)
        index = max(0, int(len(ordered) * 0.95) - 1)
        return ordered[index]

    def timeout(self) -> float:
        if len(self.samples) < 3:
            return self.UNKNOWN
        base = min(self.ceiling, max(self.floor, self.p95() * self.factor))
        if self.backoff > 1.0:
            return min(max(base, self.UNKNOWN), base * self.backoff)
        return base

    def as_dict(self) -> dict:
        return {
            "samples": [round(value, 4) for value in self.samples],
            "timeout": round(self.timeout(), 3),
            "backoff": self.backoff,
            "p95": round(self.p95(), 4) if self.samples else None,
        }


_RTT: dict[str, RttModel] = {}
_RTT_GUARD = threading.Lock()


def rtt(key: str) -> RttModel:
    with _RTT_GUARD:
        model = _RTT.get(key)
        if model is None:
            model = RttModel()
            _RTT[key] = model
        return model


def record_rtt(key: str, seconds: float) -> None:
    rtt(key).record(seconds)


def note_timeout(key: str) -> None:
    """A request to *key* timed out: back its timeout off (RttModel.missed).
    A device with no model yet already gets the conservative default."""
    with _RTT_GUARD:
        model = _RTT.get(key)
    if model is not None:
        model.missed()


def timeout_for(key: str, fallback: float = 1.5) -> float:
    model = _RTT.get(key)
    if model is None:
        return fallback
    return model.timeout()


def rtt_snapshot(key: str) -> dict:
    model = _RTT.get(key)
    return model.as_dict() if model else {}


# ---------------------------------------------------------------------------
# Circuit breaker
# ---------------------------------------------------------------------------
BREAK_THRESHOLD = 3
BREAK_SECONDS = 120.0

_BREAKERS: dict[str, dict] = {}
_BREAK_GUARD = threading.Lock()


def breaker_state(key: str) -> dict:
    with _BREAK_GUARD:
        entry = dict(_BREAKERS.get(key)
                     or {"fails": 0, "open_until": 0.0, "reason": None})
    entry["open"] = bool(entry["open_until"] and time.monotonic() < entry["open_until"])
    entry["retry_in"] = round(max(0.0, entry["open_until"] - time.monotonic()), 1)
    return entry


def breaker_allows(key: str) -> bool:
    """False while a device is quarantined after repeated failures."""
    state = breaker_state(key)
    return not (state["open_until"] and time.monotonic() < state["open_until"])


def breaker_fail(key: str, reason: str = "") -> dict:
    with _BREAK_GUARD:
        entry = _BREAKERS.setdefault(key, {"fails": 0, "open_until": 0.0, "reason": None})
        entry["fails"] += 1
        entry["reason"] = reason or entry["reason"]
        if entry["fails"] >= BREAK_THRESHOLD:
            entry["open_until"] = time.monotonic() + BREAK_SECONDS
        return dict(entry)


def breaker_ok(key: str) -> None:
    with _BREAK_GUARD:
        entry = _BREAKERS.get(key)
        if entry:
            entry["fails"] = 0
            entry["open_until"] = 0.0
            entry["reason"] = None


def breaker_reset(key: str) -> None:
    with _BREAK_GUARD:
        _BREAKERS.pop(key, None)


# ---------------------------------------------------------------------------
# Stable identity, keyed on device instance
# ---------------------------------------------------------------------------
IDENTITY: dict[int, dict] = {}
_ID_GUARD = threading.Lock()
_SAVE_LOCK = threading.Lock()      # one writer of the inventory file at a time
_STORE_PATH: Optional[str] = None
_DIRTY = False
_LAST_SAVE = 0.0
SAVE_INTERVAL = 5.0


def configure(path: str) -> None:
    """Point the registry at its JSON file and load what is already there."""
    global _STORE_PATH
    _STORE_PATH = path
    load()


def _binding(address: str, port: int, transport: str) -> dict:
    return {"address": address, "port": port, "transport": transport,
            "first_seen": time.time(), "last_seen": time.time()}


def observe(instance: int, address: str, port: int, transport: str,
            iam: Optional[dict] = None) -> dict:
    """Record a sighting of a device and return its identity record.

    ``address`` is a *binding*, not the key.  A device that moves keeps its
    record, its first-seen date and its old addresses.
    """
    global _DIRTY
    now = time.time()
    with _ID_GUARD:
        record = IDENTITY.get(instance)
        if record is None:
            record = {
                "instance": instance,
                "first_seen": now,
                "last_seen": now,
                "seen_count": 0,
                "vendor_id": None,
                "name": None,
                "model": None,
                "bindings": [],
            }
            IDENTITY[instance] = record
        record["last_seen"] = now
        record["seen_count"] = record.get("seen_count", 0) + 1
        if iam:
            for field in ("vendor_id", "max_apdu", "segmentation"):
                if iam.get(field) is not None:
                    record[field] = iam[field]
        current = None
        for binding in record["bindings"]:
            if (binding["address"] == address and binding["port"] == port
                    and binding["transport"] == transport):
                current = binding
                break
        if current is None:
            current = _binding(address, port, transport)
        else:
            # The last binding is the current one, everywhere it is read: a
            # controller back at an old address has moved there again.
            record["bindings"].remove(current)
        record["bindings"].append(current)
        current["last_seen"] = now
        # Keep the list short: the last ten addresses are plenty of history and
        # stop a flapping DHCP lease from growing the file forever.
        record["bindings"] = record["bindings"][-10:]
        _DIRTY = True
        return json.loads(json.dumps(record))


def describe(instance: int) -> dict:
    with _ID_GUARD:
        record = IDENTITY.get(instance)
        return json.loads(json.dumps(record)) if record else {}


def known_instances() -> list[int]:
    with _ID_GUARD:
        return sorted(IDENTITY)


def known_targets() -> list[tuple[str, int]]:
    """Current IP bindings of every known device, for unicast re-verification."""
    out = []
    with _ID_GUARD:
        for record in IDENTITY.values():
            for binding in reversed(record["bindings"]):
                if binding["transport"] == "ip":
                    out.append((binding["address"], binding["port"]))
                    break
    return out


def update_details(instance: int, name: Optional[str], model: Optional[str],
                   vendor_id: Optional[int]) -> None:
    global _DIRTY
    with _ID_GUARD:
        record = IDENTITY.get(instance)
        if not record:
            return
        changed = False
        for field, value in (("name", name), ("model", model), ("vendor_id", vendor_id)):
            if value and record.get(field) != value:
                record[field] = value
                changed = True
        if changed:
            _DIRTY = True


def forget(instance: int) -> None:
    global _DIRTY
    with _ID_GUARD:
        if IDENTITY.pop(instance, None) is not None:
            _DIRTY = True


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------
def _binding_age(binding: dict) -> float:
    seen = binding.get("last_seen")
    return float(seen) if isinstance(seen, (int, float)) else 0.0


def load() -> None:
    global _DIRTY
    if not _STORE_PATH or not os.path.exists(_STORE_PATH):
        return
    try:
        with open(_STORE_PATH, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
        devices = payload.get("devices", []) if isinstance(payload, dict) else None
        if not isinstance(devices, list):
            raise ValueError("it is not an inventory (no list of devices)")
    except Exception as exc:  # noqa: BLE001 - a corrupt cache must never stop startup
        # Keep it aside: the next save would otherwise write over every
        # device's learned addresses and routes without a trace.
        kept = _STORE_PATH + ".unreadable"
        try:
            os.replace(_STORE_PATH, kept)
            where = f"kept as {os.path.basename(kept)}"
        except OSError as move_exc:
            where = f"and could not be moved aside ({move_exc})"
        logging.getLogger(__name__).warning(
            "%s could not be read (%s); starting with no saved devices, %s",
            _STORE_PATH, exc, where)
        return
    with _ID_GUARD:
        for record in devices:
            try:
                instance = int(record["instance"])
            except (KeyError, TypeError, ValueError):
                continue
            # Oldest first: up to 1.10.0 a return to an old address was saved
            # in that address's old place.
            saved = record.get("bindings")
            record["bindings"] = sorted(
                (b for b in (saved if isinstance(saved, list) else [])
                 if isinstance(b, dict)), key=_binding_age)
            IDENTITY[instance] = record
        _DIRTY = False


def flush() -> None:
    """Write whatever the interval between saves has held back (at exit)."""
    if _DIRTY:
        save(force=True)


def save(force: bool = False) -> None:
    """Write the registry, at most once every few seconds unless forced."""
    global _DIRTY, _LAST_SAVE
    if not _STORE_PATH:
        return
    now = time.monotonic()
    if not force and (not _DIRTY or now - _LAST_SAVE < SAVE_INTERVAL):
        return
    # One writer at a time.  Two saves sharing the .tmp file (a scan finishing
    # while a recheck completes) interleaved their text, and os.replace put the
    # mix over the saved inventory (vigilant-pasteur da67320).  The snapshot is
    # taken inside the same lock, so a later save always writes a newer
    # snapshot: taken outside it, an older snapshot could be written last.
    with _SAVE_LOCK:
        with _ID_GUARD:
            if not _DIRTY and not force:
                return
            payload = {"version": 1, "saved_at": time.time(),
                       "devices": [json.loads(json.dumps(record))
                                   for record in IDENTITY.values()]}
            _DIRTY = False
            _LAST_SAVE = now
        tmp = _STORE_PATH + ".tmp"
        try:
            os.makedirs(os.path.dirname(_STORE_PATH), exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, indent=1)
            os.replace(tmp, _STORE_PATH)
        except Exception as exc:  # noqa: BLE001 - never let a disk problem break a scan
            # Not saved: keep the changes marked so the next save writes them,
            # and say why in the log: a read-only or full data folder is
            # otherwise invisible (friendly-bohr bb27292).
            with _ID_GUARD:
                _DIRTY = True
            logging.getLogger(__name__).warning("could not save %s: %s", _STORE_PATH, exc)
