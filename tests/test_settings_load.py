"""An unreadable settings file is kept, and bacpro says it is on the defaults.

settings.load() swallowed every error ("a corrupt file must never stop
startup"), so a settings.json cut short by a crash or edited by hand started
bacpro on the defaults without a word -- the default BACnet/IP UDP port
instead of the site's, every object type back on -- and the first save then
wrote over the file, so the site's settings were lost for good.

Start-up still never stops for it.  The file is now moved aside as
settings.json.unreadable (the newest one kept), the reason is logged, and
/api/settings carries load_error until a save succeeds, so the console can
say so.
"""
import glob
import json
import os

import pytest


@pytest.fixture
def folder(tmp_path, server):
    import settings
    before = settings.snapshot()
    yield tmp_path
    settings.configure(os.path.join(server._data_dir(), "settings.json"))
    settings.update(**before)


def _start(folder, text):
    import settings
    path = folder / "settings.json"
    path.write_text(text, encoding="utf-8")
    settings.configure(str(path))
    return str(path)


@pytest.mark.parametrize("text", ['{"bacnet_port": 47809, "poll_ms": 40',   # cut short
                                  "[1, 2, 3]",                              # not an object
                                  "\ufffe\x00garbage"])
def test_an_unreadable_file_is_kept_and_reported(api, folder, text):
    import settings
    path = _start(folder, text)
    assert settings.snapshot()["bacnet_port"] == settings.DEFAULT_BACNET_PORT
    kept = glob.glob(path + ".unreadable")
    assert kept, os.listdir(folder)
    with open(kept[0], encoding="utf-8", errors="replace") as fh:
        assert fh.read() == text, "the site's file is kept as it was"
    assert not os.path.exists(path), "the next save must not write over it"
    body = api.get("/api/settings").get_json()
    problem = body.get("load_error") or ""
    assert "could not be read" in problem and "defaults" in problem, body
    assert "settings.json.unreadable" in problem, problem


def test_a_good_file_carries_no_load_error(api, folder):
    _start(folder, json.dumps({"version": 3, "poll_ms": 6000}))
    body = api.get("/api/settings").get_json()
    assert body["poll_ms"] == 6000
    assert body.get("load_error") is None, body


def test_a_save_clears_the_load_error(api, folder):
    _start(folder, "{broken")
    assert api.get("/api/settings").get_json().get("load_error")
    body = api.post("/api/settings", json={"poll_ms": 6000}).get_json()
    assert body.get("load_error") is None, body
    assert os.path.exists(folder / "settings.json")


def test_only_the_newest_unreadable_file_is_kept(api, folder):
    path = _start(folder, "{first")
    _start(folder, "{second")
    with open(path + ".unreadable", encoding="utf-8") as fh:
        assert fh.read() == "{second"
    assert len(glob.glob(path + ".unreadable*")) == 1
