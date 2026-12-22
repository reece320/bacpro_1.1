"""A failed inventory save is logged, not only retried (friendly-bohr bb27292).

A read-only or full data folder is otherwise invisible: the registry stays
dirty and every later save fails the same way without a word.
"""
from __future__ import annotations

import logging
import os

import inventory as inv


def test_a_failed_save_is_logged_and_kept_dirty(tmp_path, monkeypatch, caplog):
    blocker = tmp_path / "not-a-folder"
    blocker.write_text("x")
    monkeypatch.setattr(inv, "_STORE_PATH", os.path.join(str(blocker), "inventory.json"))
    monkeypatch.setattr(inv, "_DIRTY", True)
    with caplog.at_level(logging.WARNING, logger="inventory"):
        inv.save(force=True)
    assert inv._DIRTY is True
    assert any("could not save" in r.getMessage() and "inventory.json" in r.getMessage()
               for r in caplog.records), [r.getMessage() for r in caplog.records]
