"""When the Modbus section cannot load, the reason reaches the log file.

server.py loads the Modbus routes in a try block at the end of the module.
It reported a failure with print().  The Windows exe is built windowed
(bacpro.spec console=False), so it has no console and the print went
nowhere: the Modbus tab was missing and bacpro.log said nothing about why.
run.py sets up the log file before it imports server, so a warning on the
server's logger is kept.
"""
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CHILD = r"""
import json, logging, sys, types
sys.path.insert(0, ROOT)
import testenv  # noqa: F401  (private BACPRO_DATA_DIR)

records = []

class Keep(logging.Handler):
    def emit(self, record):
        records.append({"name": record.name, "level": record.levelname,
                        "message": record.getMessage()})

logging.getLogger().addHandler(Keep())
logging.getLogger().setLevel(logging.INFO)

import modbus
broken = types.ModuleType("modbus.api")   # no register(): the import fails
sys.modules["modbus.api"] = broken
modbus.api = broken

import server  # noqa: F401
sys.stdout.write("\nRECORDS " + json.dumps(records) + "\n")
"""


def _run():
    proc = subprocess.run(
        [sys.executable, "-c", CHILD.replace("ROOT", repr(ROOT), 1)],
        cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr[-2000:]
    line = [ln for ln in proc.stdout.splitlines() if ln.startswith("RECORDS ")]
    assert line, proc.stdout[-2000:]
    return json.loads(line[-1][len("RECORDS "):])


def test_modbus_load_failure_is_logged_with_its_reason():
    records = _run()
    hits = [r for r in records
            if "Modbus section unavailable" in r["message"]]
    assert hits, "no log record for the Modbus load failure: %r" % records
    hit = hits[0]
    assert hit["name"].startswith("bacpro"), hit
    assert hit["level"] in ("WARNING", "ERROR"), hit
    # The reason is in the message, so the log says why the tab is missing.
    assert "register" in hit["message"], hit
