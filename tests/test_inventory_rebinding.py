"""A controller that moves back to an old address is known at that address.

The last binding is read as the current one everywhere, but a return to an
address already in the list left it where it was: false "moved" badges, and
re-checks sent to the address the controller had left.
"""
import json

import inventory as inv
import pytest

DEVICE = 4190001


@pytest.fixture(autouse=True)
def clean():
    inv.forget(DEVICE)
    yield
    inv.forget(DEVICE)


def addresses():
    return [b["address"] for b in inv.describe(DEVICE)["bindings"]]


def test_a_return_makes_the_old_address_current():
    for address in ("10.0.0.5", "10.0.0.6", "10.0.0.5"):
        inv.observe(DEVICE, address, 47808, "ip")
    assert addresses() == ["10.0.0.6", "10.0.0.5"]
    assert ("10.0.0.5", 47808) in inv.known_targets()
    assert ("10.0.0.6", 47808) not in inv.known_targets()


def test_a_file_saved_in_the_old_order_is_put_right(tmp_path, monkeypatch):
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps({"devices": [{"instance": DEVICE, "bindings": [
        {"address": "10.0.0.5", "port": 47808, "transport": "ip", "last_seen": 300},
        {"address": "10.0.0.6", "port": 47808, "transport": "ip", "last_seen": 200},
    ]}]}), encoding="utf-8")
    monkeypatch.setattr(inv, "_STORE_PATH", str(path))
    inv.load()
    assert addresses() == ["10.0.0.6", "10.0.0.5"]


def test_damaged_bindings_do_not_stop_the_start(tmp_path, monkeypatch):
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps({"devices": [{"instance": DEVICE, "bindings": [
        None, {"address": "10.0.0.5", "port": 47808, "transport": "ip", "last_seen": "x"},
    ]}, {"instance": DEVICE + 1, "bindings": "gone"}]}), encoding="utf-8")
    monkeypatch.setattr(inv, "_STORE_PATH", str(path))
    try:
        inv.load()
        assert addresses() == ["10.0.0.5"]
        assert inv.describe(DEVICE + 1)["bindings"] == []
    finally:
        inv.forget(DEVICE + 1)
