"""The command log: every write, relinquish, Modbus write and setting change.

It is the record of what was changed on site, so it outlives the session
(ported from vigilant 1.8.8).  Each entry is appended as one JSON line to
``audit.jsonl`` in the data folder the moment it happens, and flushed to disk
before the request returns, so closing bacpro or a crash cannot lose it.  The
most recent entries are loaded back at start-up.  Past ``MAX_BYTES`` the file
is rotated, keeping one previous file, so it can never fill a disk.

A disk problem never stops a write: the entry stays in memory, marked
``"saved": False``, the Command log still shows it and says how many entries
are in memory only and why, and the CSV export still carries it.  It is lost
when bacpro stops, which the Command log says too.

The CSV export uses the rules of every other bacpro export (static/csv.js):
UTF-8 byte-order mark, every cell quoted, CRLF, and an apostrophe before a
cell that would start a formula.  Point and device names come from the
device, so they are not trusted to be plain text.
"""
from __future__ import annotations

import io
import json
import os
import re
import threading
import time

MEMORY = 500                      # entries kept in memory for the Command view
MAX_BYTES = 5 * 1024 * 1024       # rotate the file past this size

_ENTRIES: list[dict] = []
_LOCK = threading.Lock()
_PATH: str | None = None
_UNSAVED = 0                      # entries the disk refused since configure()
_DISK_ERROR: str | None = None    # why, the last time it refused

CSV_FIELDS = ["date", "time", "action", "outcome", "device", "address", "object",
              "point", "value", "priority", "priorities_cleared", "priorities_failed",
              "unit", "values", "target", "kind", "elapsed_ms", "error", "what",
              "changed", "ttl"]

# The same two patterns as static/csv.js, so both exports agree cell for cell.
_FORMULA = re.compile("^[=+\\-@\t\r＝＋－＠]")
_NUMBER = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$")


def configure(path: str) -> None:
    """Use *path* for the log and load its most recent entries."""
    global _PATH, _UNSAVED, _DISK_ERROR
    loaded = _read(path)
    with _LOCK:
        _PATH = path
        _ENTRIES[:] = loaded[-MEMORY:]
        _UNSAVED, _DISK_ERROR = 0, None


def path() -> str | None:
    return _PATH


def _read(file_path: str) -> list[dict]:
    entries: list[dict] = []
    try:
        with open(file_path, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue            # a torn last line after a crash
                if isinstance(entry, dict):
                    entries.append(entry)
    except OSError:
        pass
    return entries


def record(entry: dict) -> None:
    """Add one entry: in memory for the UI, and on disk for the record."""
    global _UNSAVED, _DISK_ERROR
    entry = dict(entry)
    stamp = entry.get("time")
    entry.setdefault("timestamp", stamp if isinstance(stamp, (int, float)) else time.time())
    line = json.dumps(entry, default=str) + "\n"
    with _LOCK:
        _ENTRIES.append(entry)
        del _ENTRIES[:-MEMORY]
        if not _PATH:
            return
        try:
            folder = os.path.dirname(_PATH)
            if folder:
                os.makedirs(folder, exist_ok=True)
            if os.path.exists(_PATH) and os.path.getsize(_PATH) + len(line) > MAX_BYTES:
                os.replace(_PATH, _PATH + ".1")
            with open(_PATH, "a+b") as fh:
                data = line.encode("utf-8")
                # A crash mid-line leaves no newline; start a fresh line so
                # this entry is not glued to the torn one and lost with it.
                if fh.seek(0, os.SEEK_END):
                    fh.seek(-1, os.SEEK_END)
                    if fh.read(1) != b"\n":
                        data = b"\n" + data
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
        except OSError as exc:
            # Never let a disk problem block a write -- but never pretend the
            # entry is on record either: the view and the export both say so.
            entry["saved"] = False
            _UNSAVED += 1
            _DISK_ERROR = str(exc)


def status() -> dict:
    """Where the log is kept, and how many entries the disk refused."""
    with _LOCK:
        return {"path": _PATH, "unsaved": _UNSAVED, "disk_error": _DISK_ERROR}


def recent(limit: int = 200) -> list[dict]:
    """Newest first."""
    with _LOCK:
        return list(reversed(_ENTRIES[-max(1, int(limit)):]))


def entries() -> list[dict]:
    """The in-memory list itself, oldest first.  ``server.AUDIT`` is this list."""
    return _ENTRIES


def csv_cell(value) -> str:
    """One quoted CSV cell, with csv.js's formula rule."""
    text = "" if value is None else str(value)
    if _FORMULA.match(text) and not _NUMBER.match(text):
        text = "'" + text
    return '"' + text.replace('"', '""') + '"'


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple)):
        return " ".join(_text(v) for v in value)
    if isinstance(value, dict):
        return json.dumps(value, default=str)
    return str(value)


def _stamp(entry: dict) -> float:
    for key in ("timestamp", "time"):
        value = entry.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
    return 0.0


def _row(entry: dict) -> list[str]:
    stamp = entry.get("timestamp")
    if not isinstance(stamp, (int, float)):
        stamp = entry.get("time") if isinstance(entry.get("time"), (int, float)) else None
    row = {key: _text(entry.get(key)) for key in CSV_FIELDS}
    if stamp:
        local = time.localtime(stamp)
        row["date"] = time.strftime("%Y-%m-%d", local)
        row["time"] = time.strftime("%H:%M:%S", local)
    row["action"] = _text(entry.get("action") or entry.get("type"))
    if not row["outcome"]:
        # Modbus and setting entries carry no outcome: a failure has an error.
        ok = entry.get("ok")
        row["outcome"] = "failed" if entry.get("error") or ok is False else "ok"
    return [row[key] for key in CSV_FIELDS]


def export_csv() -> str:
    """The whole log on disk, and the entries the disk refused, as CSV,
    oldest first."""
    rows: list[dict] = []
    with _LOCK:
        if _PATH:
            rows = _read(_PATH + ".1") + _read(_PATH)
            refused = [e for e in _ENTRIES if e.get("saved") is False]
            if rows and refused:
                rows = sorted(rows + refused, key=_stamp)
        if not rows:
            rows = list(_ENTRIES)
    out = io.StringIO()
    out.write("﻿")
    for cells in [CSV_FIELDS] + [_row(entry) for entry in rows]:
        out.write(",".join(csv_cell(c) for c in cells) + "\r\n")
    return out.getvalue()
