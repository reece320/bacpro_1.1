"""Inventory saves never clash, and a failed save is retried (vigilant
da67320, "Inventory saves serialised; failed saves retried").

inventory.save() took its snapshot under the lock, then wrote it outside
the lock through one shared "<file>.tmp".  Two saves at once -- a scan
finishing while a recheck completes -- both opened the same temporary file
for writing, so their text could interleave and os.replace() put the mix
over the saved inventory, or the second replace found no temporary file.
Either way the error was swallowed.  A save that failed also left the
registry marked clean, so its changes were not written until something
else changed.
"""
import json
import os
import threading

import pytest

import inventory as inv


@pytest.fixture
def store(tmp_path, monkeypatch):
    path = str(tmp_path / "inventory.json")
    saved = dict(inv.IDENTITY)
    monkeypatch.setattr(inv, "_STORE_PATH", path)
    inv.IDENTITY.clear()
    yield path
    inv.IDENTITY.clear()
    inv.IDENTITY.update(saved)


def test_two_saves_at_once_leave_a_valid_complete_file(store, monkeypatch):
    for n in range(40):
        inv.observe(1000 + n, "10.0.0.%d" % n, 47808, "ip")
    first_half_written = threading.Event()
    both_writing = threading.Barrier(2, timeout=2)

    def interleaving_dump(obj, handle, **kw):
        text = json.dumps(obj, **kw)
        half = len(text) // 2
        handle.write(text[:half])
        handle.flush()
        first_half_written.set()
        try:
            both_writing.wait()     # the other save is mid-file too, if it can be
        except threading.BrokenBarrierError:
            pass
        handle.write(text[half:])

    monkeypatch.setattr(inv.json, "dump", interleaving_dump)
    errors = []

    def save():
        try:
            inv.save(force=True)
        except Exception as exc:    # noqa: BLE001
            errors.append(exc)

    first = threading.Thread(target=save)
    first.start()
    assert first_half_written.wait(2)
    # A scan learns more devices while the first save is still writing; the
    # second save's snapshot is longer than the first's.
    for n in range(40, 60):
        inv.observe(1000 + n, "10.0.0.%d" % n, 47808, "ip")
    second = threading.Thread(target=save)
    second.start()
    first.join(5)
    second.join(5)
    assert not errors, errors
    with open(store, encoding="utf-8") as handle:
        data = json.load(handle)          # raises on an interleaved file
    assert len(data["devices"]) == 60, len(data["devices"])
    assert not os.path.exists(store + ".tmp")


def test_a_failed_save_is_tried_again(store, monkeypatch):
    inv.observe(2001, "10.0.0.1", 47808, "ip")
    real_replace = os.replace
    calls = {"n": 0}

    def failing_once(src, dst):
        calls["n"] += 1
        if calls["n"] == 1:
            raise PermissionError("sharing violation")   # what Windows reports
        return real_replace(src, dst)

    monkeypatch.setattr(inv.os, "replace", failing_once)
    inv.save(force=True)
    assert not os.path.exists(store)
    # Nothing new happened, but the change is still unsaved: the next
    # ordinary save must write it.
    monkeypatch.setattr(inv, "_LAST_SAVE", 0.0)
    inv.save()
    with open(store, encoding="utf-8") as handle:
        assert [d["instance"] for d in json.load(handle)["devices"]] == [2001]
