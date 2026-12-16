"""Start bacpro (run.py) with the test network guard installed in it.

The browser tests run the console in its own process and press Scan, which
broadcasts Who-Is on every adapter.  testenv's guard only covers the process
that imports it, so this launcher imports it first, then runs run.py exactly
as the command line would.  Set BACPRO_GUARD_LOG to a file and the guard
writes each packet it drops there (testenv.read_guard_log reads it back).
Set BACPRO_TEST_BROWSER_LOG to a file and webbrowser.open() writes the URL
there instead of opening the machine's default browser.  Set
BACPRO_TEST_BROWSER_ROOT to a folder and the Windows browser lookup searches
only there (ProgramFiles, ProgramFiles(x86) and LOCALAPPDATA all point to it).

The caller's BACPRO_DATA_DIR is kept: testenv would otherwise swap in a
folder of its own that the test cannot inspect.
"""
import os
import runpy
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

_data = os.environ.get("BACPRO_DATA_DIR")
import testenv  # noqa: E402  (installs the loopback guard)

assert testenv.BLOCKED is not None

if _data:
    os.environ["BACPRO_DATA_DIR"] = _data

if not getattr(__import__("socket").socket, "_bacpro_guarded", False):
    raise SystemExit("network guard not installed; refusing to start bacpro")

_browser_root = os.environ.get("BACPRO_TEST_BROWSER_ROOT")
if _browser_root:
    # The folders run.find_chromium searches on Windows, set here inside the
    # launched process.  Passed in the environment block they never arrived:
    # Windows re-sets ProgramFiles for each new 64-bit process, so the
    # runner's real Chrome was started as the app window and its page kept
    # the idle-timeout launch alive (CI run 49925020369).
    for _name in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        os.environ[_name] = _browser_root

_browser_log = os.environ.get("BACPRO_TEST_BROWSER_LOG")
if _browser_log:
    # The default browser is a recorder: it notes the URL and opens nothing.
    # Without it, a launch that finds no Chromium hands the console URL to
    # the machine's real default browser (on Windows webbrowser always falls
    # back to os.startfile), whose page then keeps the launch alive.
    import webbrowser

    def _record(url, *args, **kwargs):
        with open(_browser_log, "a", encoding="utf-8") as fh:
            fh.write(url + "\n")
        return True

    webbrowser.open = _record
    webbrowser.open_new = webbrowser.open_new_tab = _record

sys.argv = [os.path.join(ROOT, "run.py")] + sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
