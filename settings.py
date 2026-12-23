"""bacpro user settings.

One small JSON file next to the inventory cache, so the operator's choices
survive a restart.  Everything a commissioning engineer expects to be able to
tune lives here: which object types are walked, how fast the open device is
polled, how discovery behaves, what a write defaults to, how points are
displayed, how routers and BBMDs are reached, which adapter is pinned, how long
the on-disk cache is trusted, and what an export looks like.

The design rule is that this module is the *only* place that knows what a
setting means.  Every key has a cleaner, a clamp and a default, so a settings
file written by an older version (or hand-edited into nonsense) still loads and
still behaves.  Nothing here raises: a bad value falls back to the default.
"""

from __future__ import annotations

import json
import logging
import os
import threading

# The standard point types: the nine classic ones plus Integer Value (45),
# Large Analog Value (46) and Positive Integer Value (48).  These are what a
# commissioning engineer actually reads, writes and trends, so they are on
# out of the box.
POINT_TYPES = [0, 1, 2, 3, 4, 5, 13, 14, 19, 45, 46, 48]
# The default before 1.10 added 45, 46 and 48.  A settings file of version 2
# or older whose list is exactly this one never chose to leave them out, so
# it gains them on load (load()); any other list is the operator's choice.
OLD_DEFAULT_TYPES = [0, 1, 2, 3, 4, 5, 13, 14, 19]
NEW_POINT_TYPES = [45, 46, 48]
SETTINGS_VERSION = 3

# Types that are worth offering but are off by default because they have no
# present-value and add nothing to the point table.
EXTRA_TYPES = [6, 9, 10, 15, 16, 17, 20, 25, 27, 42]

# Device (8) is always read: it is the object list we are walking.
ALWAYS_TYPES = {8}

DEFAULT_ENABLED = POINT_TYPES

MIN_POLL_MS = 1000
MAX_POLL_MS = 60000
DEFAULT_POLL_MS = 4000

MIN_TIMEOUT = 1.0
MAX_TIMEOUT = 30.0
DEFAULT_TIMEOUT = 3.0

MIN_PRIORITY = 1
MIN_DEFAULT_PRIORITY = 3
MAX_PRIORITY = 16
DEFAULT_PRIORITY = 8

MIN_TTL = 30
MAX_TTL = 3600
DEFAULT_TTL = 300

MIN_CACHE_HOURS = 0
MAX_CACHE_HOURS = 720
DEFAULT_CACHE_HOURS = 168

# The BACnet/IP UDP port of the site's B/IP network.  47808 (0xBAC0) is the
# default; a site may run its BACnet on another port (47809 and up are
# common).  Below 1024 is refused: those are other services' well-known ports
# and need administrator rights to bind on Linux.
DEFAULT_BACNET_PORT = 47808
MIN_BACNET_PORT = 1024
MAX_BACNET_PORT = 65535

DENSITIES = ("comfortable", "compact")
PACES = ("gentle", "balanced", "fast")
SCALES = ("auto", "80", "90", "100", "110", "125", "150", "175", "200")
EXPORT_FORMATS = ("csv", "json")

_LOCK = threading.Lock()


# --------------------------------------------------------------------- cleaners
def _as_bool(raw, default):
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)):
        return bool(raw)
    if isinstance(raw, str):
        text = raw.strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off", ""):
            return False
    return default


def _as_int(raw, default, low, high):
    try:
        value = int(float(raw))
    except (TypeError, ValueError, OverflowError):      # int(float("inf")) overflows
        return default
    return max(low, min(high, value))


def _as_float(raw, default, low, high):
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError):
        return default
    if value != value:  # NaN
        return default
    return max(low, min(high, value))


def _as_text(raw, default="", limit=400):
    if raw is None:
        return default
    if not isinstance(raw, str):
        raw = str(raw)
    return raw.strip()[:limit]


def _as_choice(raw, default, choices):
    text = _as_text(raw).lower()
    return text if text in choices else default


def _clean_types(raw):
    if not isinstance(raw, (list, tuple, set)):
        return list(DEFAULT_ENABLED)
    out = []
    for item in raw:
        try:
            value = int(item)
        except (TypeError, ValueError, OverflowError):
            continue
        # 0-63: the standard object types (48 Positive Integer Value was
        # refused by the old 0-47 limit, so it could never be enabled).
        if 0 <= value <= 63 and value not in ALWAYS_TYPES and value not in out:
            out.append(value)
    return sorted(out)


def parse_bacnet_port(raw) -> int:
    """The port as a whole number in range, or ValueError saying why.

    Strict, for the API: a port is never clamped or rounded, because the
    nearest valid number may be another site's BACnet network."""
    if isinstance(raw, bool) or raw is None:
        raise ValueError("The BACnet/IP UDP port must be a whole number")
    if isinstance(raw, float):
        if not raw.is_integer():
            raise ValueError(f"The BACnet/IP UDP port must be a whole number, got {raw}")
        raw = int(raw)
    if isinstance(raw, str):
        text = raw.strip()
        if not text.isdigit():
            raise ValueError(f"The BACnet/IP UDP port must be a whole number, got {raw!r}")
        raw = int(text)
    if not isinstance(raw, int):
        raise ValueError("The BACnet/IP UDP port must be a whole number")
    if not MIN_BACNET_PORT <= raw <= MAX_BACNET_PORT:
        raise ValueError(f"The BACnet/IP UDP port must be {MIN_BACNET_PORT}-"
                         f"{MAX_BACNET_PORT}, got {raw}")
    return raw


def _clean_bacnet_port(raw):
    """For a settings file: a bad value loads the default, never a clamp."""
    try:
        return parse_bacnet_port(raw)
    except ValueError:
        return DEFAULT_BACNET_PORT


def _clean_poll(raw):
    return _as_int(raw, DEFAULT_POLL_MS, MIN_POLL_MS, MAX_POLL_MS)


# ------------------------------------------------------------------------ spec
# key -> (cleaner, default).  Order here is the order the UI receives them in.
RESERVED_PRIORITY = 6


def _clean_priority(raw):
    value = _as_int(raw, DEFAULT_PRIORITY, MIN_DEFAULT_PRIORITY, MAX_PRIORITY)
    return DEFAULT_PRIORITY if value == RESERVED_PRIORITY else value


SPEC = {
    # what to walk
    "enabled_types": (_clean_types, list(DEFAULT_ENABLED)),
    # how hard bacpro may push a live network: requests in flight per
    # controller, per router and per routed controller (BacnetClient.PACE_LIMITS)
    "net_pace": (lambda v: _as_choice(v, "balanced", PACES), "balanced"),
    # polling
    "poll_ms": (_clean_poll, DEFAULT_POLL_MS),
    "poll_pause_hidden": (lambda v: _as_bool(v, True), True),
    # Off by default: a subscription takes a place in the controller's own
    # table, which the site's BMS front end uses too (cov.py).
    "poll_cov": (lambda v: _as_bool(v, False), False),
    # discovery
    "disc_timeout": (lambda v: _as_float(v, DEFAULT_TIMEOUT, MIN_TIMEOUT, MAX_TIMEOUT),
                     DEFAULT_TIMEOUT),
    "disc_global": (lambda v: _as_bool(v, True), True),
    "disc_networks": (lambda v: _as_text(v, "", 200), ""),
    "disc_reverify": (lambda v: _as_bool(v, False), False),
    "disc_report_missing": (lambda v: _as_bool(v, True), True),
    # writes
    # The *default* can never be a life-safety slot (1-2); a one-off write at
    # 1 or 2 is still possible from the drawer, behind its own confirmation.
    # Nor priority 6: the device's own minimum on/off slot (clause 19.2).  [clause not verified]
    "write_priority": (lambda v: _clean_priority(v), DEFAULT_PRIORITY),
    # Kept for old settings files but always True: the write confirmation
    # cannot be switched off.
    "write_confirm": (lambda v: True, True),
    # Off by default: Relinquish releases only the slot the operator chose.
    "write_relinquish_all": (lambda v: _as_bool(v, False), False),
    # display
    "disp_units": (lambda v: _as_bool(v, True), True),
    "disp_decimals": (lambda v: _as_int(v, 1, 0, 4), 1),
    "disp_description": (lambda v: _as_bool(v, True), True),
    "disp_density": (lambda v: _as_choice(v, "comfortable", DENSITIES), "comfortable"),
    # UI zoom: "auto" fits the console to the window; or a fixed percentage.
    "disp_scale": (lambda v: _as_choice(str(v), "auto", SCALES), "auto"),
    "disp_tab": (lambda v: _as_text(v, "all", 24) or "all", "all"),
    "disp_sort": (lambda v: _as_choice(v, "inst", ("inst", "name", "type", "value")), "inst"),
    # routing
    "route_bbmd": (lambda v: _as_text(v, "", 120), ""),
    "route_ttl": (lambda v: _as_int(v, DEFAULT_TTL, MIN_TTL, MAX_TTL), DEFAULT_TTL),
    "route_foreign": (lambda v: _as_bool(v, False), False),
    "route_networks": (lambda v: _as_text(v, "", 200), ""),
    # adapters
    "bacnet_port": (_clean_bacnet_port, DEFAULT_BACNET_PORT),
    "adapt_iface": (lambda v: _as_text(v, "", 120), ""),
    "adapt_extra": (lambda v: _as_text(v, "", 200), ""),
    # cache / export
    "cache_hours": (lambda v: _as_int(v, DEFAULT_CACHE_HOURS, MIN_CACHE_HOURS, MAX_CACHE_HOURS),
                    DEFAULT_CACHE_HOURS),
    "export_format": (lambda v: _as_choice(v, "csv", EXPORT_FORMATS), "csv"),
}

DEFAULTS = {key: default for key, (_, default) in SPEC.items()}

_PATH = None
_SAVE_ERROR = None        # why the last save() failed; None once one succeeds
_LOAD_ERROR = None        # why the file could not be read at start (load())
_STATE = dict(DEFAULTS)
_STATE["enabled_types"] = list(DEFAULT_ENABLED)


def configure(path):
    """Point the store at a file and load it."""
    global _PATH
    _PATH = path
    load()


def load():
    global _LOAD_ERROR
    _LOAD_ERROR = None
    if not _PATH or not os.path.exists(_PATH):
        return
    try:
        with open(_PATH, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
        if not isinstance(payload, dict):
            raise ValueError("it is not a JSON object")
    except Exception as exc:  # noqa: BLE001 - a corrupt file must never stop startup
        _set_aside(exc)
        return
    with _LOCK:
        for key, (clean, _default) in SPEC.items():
            if key in payload:
                _STATE[key] = clean(payload[key])
        try:
            version = int(payload.get("version", 1))
        except (TypeError, ValueError, OverflowError):
            version = 1
        if version < 3 and _STATE["enabled_types"] == OLD_DEFAULT_TYPES:
            _STATE["enabled_types"] = sorted(OLD_DEFAULT_TYPES + NEW_POINT_TYPES)


def _set_aside(exc):
    """Keep an unreadable settings file as settings.json.unreadable, so the
    first save cannot write over the site's settings, and say why."""
    global _LOAD_ERROR
    kept = _PATH + ".unreadable"
    try:
        os.replace(_PATH, kept)
        where = f"the file was kept as {os.path.basename(kept)}"
    except OSError as move_exc:
        where = f"the file could not be moved aside either ({move_exc})"
    _LOAD_ERROR = (f"The settings file could not be read ({exc}). bacpro is using "
                   f"the defaults; {where}.")
    logging.getLogger(__name__).warning("%s: %s", _PATH, _LOAD_ERROR)


def load_error():
    """Why the settings file could not be read at start, or None.  Cleared by
    the next good save, once the settings in use are the operator's again."""
    return _LOAD_ERROR


def save():
    """Write the settings file.  A disk problem never breaks the app -- the
    values still apply for this session -- but it is kept for save_error(),
    so the reply can say the change was not saved."""
    global _SAVE_ERROR, _LOAD_ERROR
    if not _PATH:
        return
    with _LOCK:
        payload = {"version": SETTINGS_VERSION}
        for key in SPEC:
            value = _STATE[key]
            payload[key] = list(value) if isinstance(value, list) else value
    tmp = _PATH + ".tmp"
    try:
        os.makedirs(os.path.dirname(_PATH), exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=1)
        os.replace(tmp, _PATH)
    except Exception as exc:  # noqa: BLE001 - never let a disk problem break the app
        _SAVE_ERROR = str(exc) or type(exc).__name__
    else:
        _SAVE_ERROR = None
        _LOAD_ERROR = None


def save_error():
    """Why the last save failed, or None if it succeeded."""
    return _SAVE_ERROR


def snapshot():
    with _LOCK:
        out = {}
        for key in SPEC:
            value = _STATE[key]
            out[key] = list(value) if isinstance(value, list) else value
        return out


def update(**changes):
    """Apply any subset of the known keys, clamped, then persist."""
    with _LOCK:
        for key, (clean, _default) in SPEC.items():
            if key in changes and changes[key] is not None:
                _STATE[key] = clean(changes[key])
    save()
    return snapshot()


def reset():
    """Back to factory defaults (used by the Settings view's Reset button)."""
    with _LOCK:
        for key, (_clean, default) in SPEC.items():
            _STATE[key] = list(default) if isinstance(default, list) else default
    save()
    return snapshot()


# ------------------------------------------------------------------- accessors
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


def get(key, default=None):
    with _LOCK:
        value = _STATE.get(key, default)
        return list(value) if isinstance(value, list) else value


def cache_seconds():
    """How long the on-disk device cache is trusted, in seconds (0 = never)."""
    with _LOCK:
        return float(_STATE["cache_hours"]) * 3600.0
