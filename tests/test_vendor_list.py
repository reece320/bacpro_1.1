"""N7: a vendor ID is named from the official BACnet vendor list.

Version 1.9.0 knew two IDs (ASHRAE and NIST), so almost every controller
whose Vendor_Name could not be read showed as "Vendor N".

The shipped table is generated from the ASHRAE assigned vendor IDs list as
Wireshark copies it (tools/update_vendors.py).  Independent check: the
installed tshark carries its own, older snapshot of the same list.  Every ID
it knows must be in ours, and names may differ only where a vendor has been
renamed since that snapshot.
"""
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from bacnet.constants import VENDORS  # noqa: E402
import server  # noqa: E402
import testenv  # noqa: E402


def test_common_makes_are_named():
    names = {vid: server.vendor_label(vid) for vid in (2, 5, 8, 24, 36, 95, 364)}
    assert not [v for v in names.values() if v.startswith("Vendor ")], names
    assert len(VENDORS) > 1500


def test_unknown_and_missing_ids():
    assert server.vendor_label(None) == "Unknown"
    assert server.vendor_label(65000) == "Vendor 65000"
    # A device may answer Vendor_Identifier with the wrong datatype.
    assert server.vendor_label("x") == "Vendor x"
    assert server.vendor_label([5]) == "Vendor [5]"      # unhashable: no crash
    assert server.vendor_label(True) == "Vendor True"


def test_matches_tsharks_copy_of_the_list():
    if not shutil.which("tshark"):
        testenv.pytest_skip("tshark not installed")
    out = subprocess.run(["tshark", "-G", "values"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                         timeout=120, check=True).stdout
    theirs = {}
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) >= 4 and parts[0] == "V" and parts[1] == "bacapp.vendor_identifier":
            theirs[int(parts[2])] = parts[3]
    assert len(theirs) > 1000, "tshark has no vendor table"
    missing = sorted(set(theirs) - set(VENDORS))
    assert not missing, missing[:20]
    renamed = [vid for vid in theirs if theirs[vid] != VENDORS[vid]]
    # Renames happen (WattMaster is now AAON) but are rare.
    assert len(renamed) <= len(theirs) // 50, [(v, theirs[v], VENDORS[v]) for v in renamed]
