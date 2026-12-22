"""A first read with gaps is read again, and never passed off as checked.

A lost batch left points out of the list, or gave them bacpro's placeholder
name ("AI-1005"), and the list was still marked "checked" and saved to disk.
"""
import os

import pytest

from bacnet.simulator import BacnetSimulator

DEVICE, POINTS = 4004, 300


@pytest.fixture
def walk(server, bsim_factory, monkeypatch):
    sim = bsim_factory(cls=BacnetSimulator, large_points=POINTS, refuse_whole_array=True)
    address = f"127.0.0.1:{sim.port}"
    checks = []
    monkeypatch.setattr(server, "_start_list_check", lambda key, *a: checks.append(key))
    return address, lambda: server.load_device(address, DEVICE)


def lose(monkeypatch, server, name, times, hit):
    """Drop what *hit* picks from the answers of server.<name>, *times* times."""
    real, left = getattr(server, name), {"n": times}

    def lossy(*args, **kwargs):
        got = real(*args, **kwargs)
        doomed = [k for k in got if hit(k)]
        if doomed and left["n"]:
            left["n"] -= 1
            for k in doomed:
                del got[k]
        return got
    monkeypatch.setattr(server, name, lossy)


def names(result):
    return {o["instance"]: o["name"] for o in result["objects"] if o["type"] == 0}


@pytest.mark.parametrize("name,hit", [
    ("_read_indexed_parallel", lambda k: isinstance(k, int) and 40 <= k < 72),
    ("_parallel_read_many", lambda k: k[0] == 0 and 1100 <= k[1] < 1130)])
def test_a_gap_is_read_again(server, walk, monkeypatch, name, hit):
    address, load = walk
    lose(monkeypatch, server, name, 1, hit)
    result = load()
    assert names(result) == {1000 + i: f"Bulk Sensor {i}" for i in range(POINTS)}
    assert result["stats"]["list_state"] == "checked"
    assert result["stats"]["incomplete"] is False


@pytest.mark.parametrize("name,hit", [
    ("_read_indexed_parallel", lambda k: isinstance(k, int) and 40 <= k < 72),
    ("_parallel_read_many", lambda k: k[0] == 0 and 1100 <= k[1] < 1130)])
def test_a_gap_that_stays_is_said_and_not_saved(server, walk, monkeypatch, name, hit):
    address, load = walk
    lose(monkeypatch, server, name, 99, hit)
    stats = load()["stats"]
    assert stats["list_state"] == "unchecked" and stats["incomplete"] is True
    key = f"ip:{server.parse_address(address)}/{DEVICE}"
    assert not os.path.exists(server._device_cache_path(key))


def test_the_background_check_completes_the_list(server, walk, monkeypatch):
    address, load = walk
    with monkeypatch.context() as patch:
        lose(patch, server, "_parallel_read_many", 99,
             lambda k: k[0] == 0 and 1100 <= k[1] < 1130)
        load()
        key = f"ip:{server.parse_address(address)}/{DEVICE}"
        meta = server.CACHE[key]
        kind, addr = server.resolve_address(address)
        with pytest.raises(RuntimeError):        # still lossy: it stays unchecked
            server._check_saved_list(key, address, kind, addr, DEVICE, meta)
        assert server.CACHE[key]["list_state"] == "unchecked"
    server._check_saved_list(key, address, kind, addr, DEVICE, meta)
    done = server.CACHE[key]
    assert done["list_state"] == "checked" and not done["incomplete"]
    assert names(done)[1105] == "Bulk Sensor 105"
