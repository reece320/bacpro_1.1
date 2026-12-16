"""One version, one data folder (vigilant 4d66549, adapted).

The version was set in two places (server.APP_VERSION and the installer's
AppVersion) and the data-folder logic was copied in run.py and server.py.
A release that bumped one and not the other shipped an installer and an
API that disagreed about what was installed, and a change to one data-folder
copy (BACPRO_DATA_DIR, which keeps the tests off real data) could miss the
other.  Now:

* the VERSION file is the only place the version is written: the service
  reads it, PyInstaller bundles it, the installer reads it at build time;
* paths.data_dir() is the one data-folder function, and it keeps
  BACPRO_DATA_DIR (vigilant's paths.py dropped it).
"""
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _version():
    with open(os.path.join(ROOT, "VERSION"), encoding="utf-8") as fh:
        return fh.read().strip()


def test_the_version_file_is_the_one_source(server, api):
    version = _version()
    assert re.fullmatch(r"\d+\.\d+\.\d+([.-][0-9A-Za-z.-]+)?", version), version
    assert server.APP_VERSION == version
    assert api.get("/api/ping").get_json()["version"] == version
    assert api.get("/api/status").get_json()["version"] == version


def test_nothing_else_writes_a_version():
    iss = open(os.path.join(ROOT, "installer", "bacpro.iss"), encoding="utf-8").read()
    assert not re.search(r'#define\s+AppVersion\s+"', iss), "the installer hard-codes a version"
    assert "VERSION" in iss
    spec = open(os.path.join(ROOT, "bacpro.spec"), encoding="utf-8").read()
    assert re.search(r'"VERSION"\)\s*,\s*"\."', spec), "the build does not bundle VERSION"
    src = open(os.path.join(ROOT, "server.py"), encoding="utf-8").read()
    assert not re.search(r'APP_VERSION\s*=\s*"', src), "server.py hard-codes a version"


def test_the_console_rail_takes_the_version_from_the_service():
    """The rail under the navigation said "v1.9.0" in index.html: a copy
    that a release bumping VERSION would leave behind (friendly-bohr
    248c89b test_versions checked the copy against APP_VERSION; here the
    copy is removed instead).  app.js fills it from /api/status."""
    html = open(os.path.join(ROOT, "static", "index.html"), encoding="utf-8").read()
    rail = re.search(r'<div class="rail-foot"[^>]*>(.*?)</div>', html, re.S)
    assert rail, "the rail footer is missing"
    assert not re.search(r"\d+\.\d+\.\d+", rail.group(1)), rail.group(0)
    js = open(os.path.join(ROOT, "static", "app.js"), encoding="utf-8").read()
    assert re.search(r'\.rail-foot"\)[\s\S]{0,200}data\.version', js), \
        "app.js does not show the service's version in the rail"


def test_one_data_folder_that_honours_the_test_override(server, monkeypatch, tmp_path):
    import paths
    import run
    assert os.environ.get("BACPRO_DATA_DIR"), "the suite must run on a throwaway folder"
    assert paths.data_dir() == os.environ["BACPRO_DATA_DIR"]
    assert run.app_data_dir() == server._data_dir() == paths.data_dir()
    other = str(tmp_path / "elsewhere")
    monkeypatch.setenv("BACPRO_DATA_DIR", other)
    assert paths.data_dir() == other and os.path.isdir(other)
    assert run.app_data_dir() == other and server._data_dir() == other
