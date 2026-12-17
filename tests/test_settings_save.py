"""Settings the disk will not take are applied, and the reply says they were
not saved.

settings.save() swallowed every error ("never let a disk problem break the
app"), so a full disk or a read-only data folder still answered "Settings
saved": the new values worked until bacpro was closed, then quietly went
back -- the enabled point types, the BACnet/IP UDP port, the poll interval.
The change still applies (a disk problem must not break the app), but the
reply now carries save_error, and the Settings view says the values are for
this session only.
"""
import errno
import os

import pytest


@pytest.fixture
def store(tmp_path, server):
    import settings
    before = settings.snapshot()
    settings.configure(str(tmp_path / "settings.json"))
    yield str(tmp_path / "settings.json")
    settings.configure(os.path.join(server._data_dir(), "settings.json"))
    settings.update(**before)


def _refuse_writes(monkeypatch, settings):
    import builtins
    real_open = builtins.open

    def full(path, mode="r", *args, **kwargs):
        if "w" in mode:
            raise OSError(errno.ENOSPC, "No space left on device", path)
        return real_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(settings, "open", full, raising=False)


def _other_poll(api):
    return 6000 if api.get("/api/settings").get_json()["poll_ms"] == 5000 else 5000


def test_a_change_the_disk_refused_says_it_was_not_saved(api, store, monkeypatch):
    import settings
    poll = _other_poll(api)
    with monkeypatch.context() as patch:
        _refuse_writes(patch, settings)
        res = api.post("/api/settings", json={"poll_ms": poll})
    body = res.get_json()
    assert res.status_code == 200, body
    assert "No space left on device" in (body.get("save_error") or ""), body
    assert body["poll_ms"] == poll, "the change still applies for this session"
    assert not os.path.exists(store), "nothing reached the disk"


def test_a_saved_change_carries_no_save_error(api, store):
    poll = _other_poll(api)
    body = api.post("/api/settings", json={"poll_ms": poll}).get_json()
    assert body.get("save_error") is None, body
    assert os.path.exists(store)


def test_a_reset_the_disk_refused_says_it_was_not_saved(api, store, monkeypatch):
    import settings
    with monkeypatch.context() as patch:
        _refuse_writes(patch, settings)
        body = api.post("/api/settings/reset", json={}).get_json()
    assert "No space left on device" in (body.get("save_error") or ""), body


def test_the_next_good_save_clears_the_error(api, store, monkeypatch):
    import settings
    with monkeypatch.context() as patch:
        _refuse_writes(patch, settings)
        api.post("/api/settings", json={"poll_ms": _other_poll(api)})
    body = api.post("/api/settings", json={"poll_ms": _other_poll(api)}).get_json()
    assert body.get("save_error") is None, body
