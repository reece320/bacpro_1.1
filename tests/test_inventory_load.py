"""An unreadable device inventory is kept aside and logged, not overwritten.

inventory.load() swallowed every error, so an inventory.json cut short by a
crash was ignored without a word and the next save wrote over it: every
device's learned addresses and routes were lost, with nothing in the log to
say why the next scan had to find them all again.  Start-up still never
stops for it; the file is now kept as inventory.json.unreadable and the
reason is logged.
"""
from __future__ import annotations

import logging
import os

import pytest

import inventory as inv


@pytest.mark.parametrize("text", ['{"devices": [{"instance": 1', "[]", "\x00\xff junk"])
def test_an_unreadable_inventory_is_kept_and_logged(tmp_path, monkeypatch, caplog, text):
    path = tmp_path / "inventory.json"
    path.write_text(text, encoding="utf-8", errors="surrogateescape")
    monkeypatch.setattr(inv, "_STORE_PATH", str(path))
    with caplog.at_level(logging.WARNING, logger="inventory"):
        inv.load()
    kept = str(path) + ".unreadable"
    assert os.path.exists(kept), os.listdir(tmp_path)
    assert not os.path.exists(path), "the next save must not write over it"
    assert any("could not be read" in r.getMessage() and "inventory.json.unreadable"
               in r.getMessage() for r in caplog.records), [r.getMessage() for r in caplog.records]


def test_a_good_inventory_is_loaded_and_left_alone(tmp_path, monkeypatch):
    path = tmp_path / "inventory.json"
    path.write_text('{"devices": [{"instance": 4194301, "bindings": []}]}', encoding="utf-8")
    monkeypatch.setattr(inv, "_STORE_PATH", str(path))
    monkeypatch.setattr(inv, "IDENTITY", {})
    inv.load()
    assert 4194301 in inv.IDENTITY
    assert os.path.exists(path) and not os.path.exists(str(path) + ".unreadable")
