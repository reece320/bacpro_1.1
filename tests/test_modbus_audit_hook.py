"""A Modbus command-log entry the log could not take is not lost in silence.

modbus/api.py hands each entry to the shared command log through a hook and
swallowed anything the hook raised, so a fault there (a bug, a bad value
in an entry) left a Modbus write out of the site record without a trace.
The write is still never blocked by it; the failure and the entry are now
logged.
"""
import logging

import modbus.api as mapi


def test_a_failing_audit_hook_is_logged_with_the_entry(monkeypatch, caplog):
    def broken(entry):
        raise RuntimeError("log is broken")

    monkeypatch.setattr(mapi, "_AUDIT_FN", broken)
    with caplog.at_level(logging.ERROR, logger="modbus.api"):
        mapi._audit({"type": "modbus-write", "target": "127.0.0.1:5020", "address": 40001,
                     "values": [7], "unit": 1, "outcome": "ok"})
    messages = [r.getMessage() for r in caplog.records]
    assert any("command log" in m and "modbus-write" in m and "40001" in m for m in messages), messages


def test_a_working_hook_logs_nothing(monkeypatch, caplog):
    seen = []
    monkeypatch.setattr(mapi, "_AUDIT_FN", seen.append)
    with caplog.at_level(logging.ERROR, logger="modbus.api"):
        mapi._audit({"type": "modbus-connect"})
    assert seen and not caplog.records
