"""The command log outlives the session (vigilant 1.8.8, audit_log.py).

It is the site record of what bacpro changed: every write, relinquish,
Modbus write and configuration change.  Main kept it in memory only, so
closing bacpro, or a crash, lost the record of what had been written to the
plant.  Each entry is now appended to ``audit.jsonl`` in the data folder
the moment it happens, the latest entries are loaded back at start-up, and
the whole log downloads as CSV.

The CSV follows the same rules as every other export (N5, static/csv.js):
UTF-8 byte-order mark, every cell quoted, CRLF, and an apostrophe before a
cell that would start a formula -- point and device names come from the
device, so ``=HYPERLINK(...)`` must stay text.  Vigilant's export had none
of this; the cell rule here is checked against csv.js itself.

The restart test is a real one: the app runs as its own process (with the
network guard), is stopped and started again on the same data folder.
"""
import csv
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

import pytest

import testenv

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def _post(base, path, body):
    req = urllib.request.Request(base + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as res:
            return res.status, json.loads(res.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def _get(base, path):
    with urllib.request.urlopen(base + path, timeout=20) as res:
        return json.loads(res.read())


def test_a_write_is_still_listed_after_a_restart():
    from conftest import free_port, start_guarded_app, stop_guarded_app
    from bacnet.simulator import BacnetSimulator
    sim = BacnetSimulator(port=free_port())
    sim.start()
    data = tempfile.mkdtemp(prefix="bacpro-log-")
    guard = os.path.join(data, "guard.log")
    body = {"address": f"127.0.0.1:{sim.port}", "object_type": 2, "instance": 101,
            "value": 21.5, "priority": 8, "device_instance": 1001,
            "point_name": "Static Pressure Setpoint", "device_name": "AHU-1"}
    try:
        proc, base = start_guarded_app(data, guard)
        try:
            status, reply = _post(base, "/api/write", body)
            assert status == 200, reply
            status, reply = _post(base, "/api/write", dict(body, relinquish=True,
                                                           value=None))
            assert status == 200, reply
        finally:
            stop_guarded_app(proc, guard)
        path = os.path.join(data, "audit.jsonl")
        assert os.path.getsize(path) > 0, "nothing was written to disk"

        proc, base = start_guarded_app(data, guard)            # the restart
        try:
            entries = _get(base, "/api/audit")["entries"]
            mine = [e for e in entries if e.get("point") == "Static Pressure Setpoint"]
            assert [e["action"] for e in mine] == ["relinquish", "write"], entries
            assert mine[1]["value"] == 21.5 and mine[1]["priority"] == 8
            assert mine[1]["outcome"] == "ok"
            with urllib.request.urlopen(base + "/api/audit/export", timeout=20) as res:
                disposition = res.headers.get("Content-Disposition", "")
                text = res.read().decode("utf-8")
            assert "attachment" in disposition and ".csv" in disposition, disposition
            assert "Static Pressure Setpoint" in text and "21.5" in text, text[:300]
        finally:
            stop_guarded_app(proc, guard)
    finally:
        sim.stop()
        shutil.rmtree(data, ignore_errors=True)


@pytest.fixture
def log(tmp_path, server):
    import audit_log
    path = str(tmp_path / "audit.jsonl")
    audit_log.configure(path)
    yield path
    audit_log.configure(os.path.join(server._data_dir(), "audit.jsonl"))


def _rows(text):
    assert text.startswith("﻿"), "no byte-order mark: Excel misreads the file"
    body = text[1:]
    assert "\r\n" in body and "\n" not in body.replace("\r\n", ""), "rows must end CRLF"
    return list(csv.DictReader(io.StringIO(body)))


def test_export_cannot_carry_a_formula(server, api, log):
    server.audit({"timestamp": time.time(), "time": "10:00:00", "action": "write",
                  "outcome": "ok", "device": "+cmd|' /C calc'!A0",
                  "address": "127.0.0.1:47808", "object": "AV 1",
                  "point": '=HYPERLINK("http://x","click")', "value": -5,
                  "priority": 8, "elapsed_ms": 12, "error": None})
    res = api.get("/api/audit/export")
    assert res.status_code == 200
    assert "attachment" in res.headers.get("Content-Disposition", "")
    text = res.get_data(as_text=True)
    assert all(line.startswith('"') for line in text[1:].split("\r\n") if line), \
        "every cell is quoted"
    row = _rows(text)[-1]
    assert row["point"] == '\'=HYPERLINK("http://x","click")', row
    assert row["device"].startswith("'+"), row
    assert row["value"] == "-5", "a negative number stays a number"
    assert row["action"] == "write" and row["priority"] == "8"
    assert row["date"] == time.strftime("%Y-%m-%d")


def test_the_cell_rule_is_the_one_csv_js_uses():
    import audit_log
    node = shutil.which("node")
    if node is None:
        testenv.pytest_skip("node is needed to run static/csv.js")
    samples = ["plain", "=1+1", "+cmd", "-5", "-x", "@SUM(A1)", "\tTab", "\rCR",
               "＝full", "＋full", "－full", "＠full", '"quoted"',
               "1e5", "+.5", "", "°C"]
    script = ("const csv = require(process.argv[1]);"
              "process.stdout.write(JSON.stringify(JSON.parse(process.argv[2]).map(csv.cell)));")
    out = subprocess.run([node, "-e", script, os.path.join(ROOT, "static", "csv.js"),
                          json.dumps(samples)], capture_output=True, text=True,
                         encoding="utf-8", errors="replace", check=True)
    assert [audit_log.csv_cell(s) for s in samples] == json.loads(out.stdout)


def test_a_modbus_write_exports_its_unit_and_values(server, api, log):
    server.audit({"type": "modbus-write", "target": "127.0.0.1:5020", "kind": "holding",
                  "address": 40001, "values": [100, 200], "unit": 7,
                  "time": time.time()})
    row = _rows(api.get("/api/audit/export").get_data(as_text=True))[-1]
    assert row["action"] == "modbus-write", row
    assert row["unit"] == "7" and row["values"] == "100 200" and row["address"] == "40001", row
    assert row["outcome"] == "ok"


def test_a_torn_last_line_is_skipped(server, log):
    import audit_log
    with open(log, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"action": "write", "point": "kept", "timestamp": 1.0}) + "\n")
        fh.write('{"action": "write", "point": "tor')            # power lost mid-line
    audit_log.configure(log)
    assert [e["point"] for e in audit_log.recent()] == ["kept"]
    server.audit({"action": "write", "point": "after", "timestamp": 2.0})
    audit_log.configure(log)
    assert [e["point"] for e in audit_log.recent()] == ["after", "kept"]


def test_the_file_is_rotated_and_both_parts_export(server, api, log, monkeypatch):
    import audit_log
    monkeypatch.setattr(audit_log, "MAX_BYTES", 2000)
    for i in range(60):
        server.audit({"action": "write", "point": f"P{i}", "value": i,
                      "timestamp": 1000.0 + i})
    assert os.path.exists(log + ".1"), "the log was not rotated"
    assert os.path.getsize(log) <= 2000 + 400 and os.path.getsize(log + ".1") <= 2000 + 400
    points = [r["point"] for r in _rows(api.get("/api/audit/export").get_data(as_text=True))]
    newest = [f"P{i}" for i in range(60)][-len(points):]
    assert points == newest, "export is oldest first and spans both files"
    assert len(points) > 20


def test_a_disk_problem_never_blocks_the_write(server, tmp_path):
    import audit_log
    blocker = tmp_path / "not-a-folder"
    blocker.write_text("x")
    try:
        audit_log.configure(str(blocker / "audit.jsonl"))       # cannot be created
        server.audit({"action": "write", "point": "still listed", "timestamp": 3.0})
        assert audit_log.recent()[0]["point"] == "still listed"
    finally:
        audit_log.configure(os.path.join(server._data_dir(), "audit.jsonl"))


def test_the_log_lives_in_the_data_folder(server):
    import audit_log
    assert audit_log.path() == os.path.join(server._data_dir(), "audit.jsonl")
    assert os.environ.get("BACPRO_DATA_DIR"), "tests must not touch real data"
    assert audit_log.path().startswith(os.environ["BACPRO_DATA_DIR"])


def _refuse_appends(monkeypatch, audit_log):
    """The disk refuses to append to the log (full, unplugged, read-only)."""
    import builtins
    import errno
    real_open = builtins.open

    def full(path, mode="r", *args, **kwargs):
        if "a" in mode:
            raise OSError(errno.ENOSPC, "No space left on device", path)
        return real_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(audit_log, "open", full, raising=False)


def test_an_entry_the_disk_refused_is_still_exported(server, api, log, monkeypatch):
    """The export read the file and fell back to memory only when the file was
    empty, so a write logged while the disk refused it was missing from the
    CSV -- the site record -- with nothing to say so."""
    import audit_log
    server.audit({"action": "write", "point": "before", "timestamp": 10.0})
    with monkeypatch.context() as patch:
        _refuse_appends(patch, audit_log)
        server.audit({"action": "write", "point": "while full", "timestamp": 11.0})
    server.audit({"action": "write", "point": "after", "timestamp": 12.0})
    points = [r["point"] for r in _rows(api.get("/api/audit/export").get_data(as_text=True))]
    assert points == ["before", "while full", "after"], points


def test_the_command_log_says_when_entries_were_not_saved(server, api, log, monkeypatch):
    """The view showed the entry as if it were on record; it now says how many
    entries are in memory only, and why, until bacpro is restarted."""
    import audit_log
    assert api.get("/api/audit").get_json().get("unsaved") == 0
    with monkeypatch.context() as patch:
        _refuse_appends(patch, audit_log)
        server.audit({"action": "write", "point": "while full", "timestamp": 11.0})
        server.audit({"action": "write", "point": "still full", "timestamp": 12.0})
    server.audit({"action": "write", "point": "after", "timestamp": 13.0})
    body = api.get("/api/audit").get_json()
    assert body["unsaved"] == 2, body
    assert "No space left on device" in body["disk_error"], body
    assert body["path"] == log
    marked = {e["point"]: e.get("saved") for e in body["entries"]}
    assert marked == {"while full": False, "still full": False, "after": None}, marked
    audit_log.configure(log)                    # a restart: only the file is left
    assert api.get("/api/audit").get_json()["unsaved"] == 0


def test_a_settings_reset_is_logged_once(server, api, log):
    """The reset handler answered through the settings handler, still inside
    the POST, so it ran an empty update and logged a second entry -- a
    "settings" change with nothing changed -- after the reset."""
    import audit_log
    res = api.post("/api/settings/reset", json={})
    assert res.status_code == 200
    actions = [e.get("action") for e in audit_log.recent(5)]
    assert actions == ["settings-reset"], actions
    assert res.get_json()["poll_ms"] == res.get_json()["defaults"]["poll_ms"]
