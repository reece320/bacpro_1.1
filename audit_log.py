"""The commissioning log: every write, relinquish and configuration change.

It is the record of what was changed on site, so it outlives the session: each
entry is appended as one JSON line to ``audit.jsonl`` in the per-user data
folder the moment it happens (a crash cannot lose it), and the most recent
entries are loaded back at start-up.  The file is rotated once it passes
``MAX_BYTES``, keeping one previous file, so it can never fill a disk.
"""
from __future__ import annotations

import csv
import io
import json
import os
import threading
import time

MEMORY = 500                      # entries kept in memory for the Command view
MAX_BYTES = 5 * 1024 * 1024       # rotate the file past this size

_ENTRIES: list[dict] = []
_LOCK = threading.Lock()
_PATH: str | None = None

CSV_FIELDS = ["date", "time", "action", "outcome", "device", "address", "object",
              "point", "value", "priority", "elapsed_ms", "error", "type",
              "target", "kind", "what"]


def configure(path: str) -> None:
    """Use *path* for the log and load its most recent entries."""
    global _PATH
    _PATH = path
    loaded: list[dict] = []
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue            # a torn last line after a crash
                if isinstance(entry, dict):
                    loaded.append(entry)
    except OSError:
        pass
    with _LOCK:
        _ENTRIES[:] = loaded[-MEMORY:]


def record(entry: dict) -> None:
    """Add one entry: in memory for the UI, and on disk for the record."""
    entry = dict(entry)
    entry.setdefault("timestamp", time.time())
    with _LOCK:
        _ENTRIES.append(entry)
        del _ENTRIES[:-MEMORY]
        if not _PATH:
            return
        try:
            os.makedirs(os.path.dirname(_PATH), exist_ok=True)
            if os.path.exists(_PATH) and os.path.getsize(_PATH) > MAX_BYTES:
                os.replace(_PATH, _PATH + ".1")
            with open(_PATH, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, default=str) + "\n")
        except OSError:
            pass                        # never let a disk problem break a write


def recent(limit: int = 200) -> list[dict]:
    """Newest first."""
    with _LOCK:
        return list(reversed(_ENTRIES[-max(1, int(limit)):]))


def entries() -> list[dict]:
    """Everything in memory, oldest first (a live view of the list)."""
    return _ENTRIES


def export_csv() -> str:
    """The whole log on disk (falling back to memory) as CSV, oldest first."""
    rows: list[dict] = []
    if _PATH:
        for path in (_PATH + ".1", _PATH):
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    for line in fh:
                        try:
                            entry = json.loads(line)
                        except ValueError:
                            continue
                        if isinstance(entry, dict):
                            rows.append(entry)
            except OSError:
                continue
    if not rows:
        with _LOCK:
            rows = list(_ENTRIES)
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=CSV_FIELDS, extrasaction="ignore")
    writer.writeheader()
    for entry in rows:
        stamp = entry.get("timestamp")
        if not isinstance(stamp, (int, float)):
            stamp = entry.get("time") if isinstance(entry.get("time"), (int, float)) else None
        row = {k: entry.get(k) for k in CSV_FIELDS}
        if stamp:
            row["date"] = time.strftime("%Y-%m-%d", time.localtime(stamp))
            row["time"] = time.strftime("%H:%M:%S", time.localtime(stamp))
        row["action"] = entry.get("action") or entry.get("type")
        writer.writerow(row)
    return out.getvalue()
