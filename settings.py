"""bacpro user settings.

One small JSON file next to the inventory cache, so the operator's choices
survive a restart.  The only thing that really matters here is which BACnet
object types are worth discovering: a site controller often carries sixty-odd
Files and eighty Trend Logs that nobody will ever look at from this tool, and
walking them costs round trips that the nine point types need more.

Defaults are chosen so a fresh install behaves the way an operator expects --
every point type on, every non-point type off -- and so that a settings file
written by an older version still loads.
"""

from __future__ import annotations

import json
import os
import threading

# The nine standard point types.  These are what a commissioning engineer
# actually reads, writes and trends, so they are on out of the box.
POINT_TYPES = [0, 1, 2, 3, 4, 5, 13, 14, 19]

# Types that are worth offering but are off by default because they have no
# present-value and add nothing to the point table.
EXTRA_TYPES = [6, 9, 10, 15, 16, 17, 20, 25, 27, 42]

# Device (8) is always read: it is the object list we are walking.
ALWAYS_TYPES = {8}

DEFAULT_ENABLED = POINT_TYPES

MIN_POLL_MS = 1000
MAX_POLL_MS = 60000
DEFAULT_POLL_MS = 4000

_LOCK = threading.Lock()
_PATH = None
_STATE = {
    "enabled_types": list(DEFAULT_ENABLED),
    "poll_ms": DEFAULT_POLL_MS,
}


def configure(path):
    """Point the store at a file and load it."""
    global _PATH
    _PATH = path
    load()


def _clean_types(raw):
    if not isinstance(raw, (list, tuple, set)):
        return list(DEFAULT_ENABLED)
    out = []
    for item in raw:
        try:
            value = int(item)
        except (TypeError, ValueError):
            continue
        if 0 <= value <= 47 and value not in ALWAYS_TYPES and value not in out:
            out.append(value)
    return sorted(out)


def _clean_poll(raw):
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_POLL_MS
    return max(MIN_POLL_MS, min(MAX_POLL_MS, value))


def load():
    if not _PATH or not os.path.exists(_PATH):
        return
    try:
        with open(_PATH, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except Exception:  # noqa: BLE001 - a corrupt file must never stop startup
        return
    if not isinstance(payload, dict):
        return
    with _LOCK:
        if "enabled_types" in payload:
            _STATE["enabled_types"] = _clean_types(payload["enabled_types"])
        if "poll_ms" in payload:
            _STATE["poll_ms"] = _clean_poll(payload["poll_ms"])


def save():
    if not _PATH:
        return
    with _LOCK:
        payload = {
            "version": 1,
            "enabled_types": list(_STATE["enabled_types"]),
            "poll_ms": _STATE["poll_ms"],
        }
    tmp = _PATH + ".tmp"
    try:
        os.makedirs(os.path.dirname(_PATH), exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=1)
        os.replace(tmp, _PATH)
    except Exception:  # noqa: BLE001 - never let a disk problem break the app
        pass


def snapshot():
    with _LOCK:
        return {
            "enabled_types": list(_STATE["enabled_types"]),
            "poll_ms": _STATE["poll_ms"],
        }


def update(enabled_types=None, poll_ms=None):
    with _LOCK:
        if enabled_types is not None:
            _STATE["enabled_types"] = _clean_types(enabled_types)
        if poll_ms is not None:
            _STATE["poll_ms"] = _clean_poll(poll_ms)
    save()
    return snapshot()


def type_enabled(obj_type):
    """Should this object type appear in a device walk?"""
    if obj_type in ALWAYS_TYPES:
        return True
    with _LOCK:
        return obj_type in _STATE["enabled_types"]


def enabled_types():
    with _LOCK:
        return set(_STATE["enabled_types"]) | ALWAYS_TYPES


def poll_ms():
    with _LOCK:
        return _STATE["poll_ms"]
