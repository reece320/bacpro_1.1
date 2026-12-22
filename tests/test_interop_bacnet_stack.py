"""bacpro against bacnet-stack over real adapters, broadcasts and routing.

bacpro had met bacnet-stack only on MS/TP.  Its BACnet/IP side was checked on
loopback, where nothing broadcasts and no router or BBMD sits in between.
tools/interop_bacnet_stack.py builds a private network of Linux namespaces and
drives bacpro through its HTTP API against bacnet-stack's device, its BBMD, its
BACnet/IP to MS/TP router and its command-line client; its docstring has the
layout and the scenarios.  Here each scenario must pass every check, and
tshark must find nothing wrong in what was captured.

Linux only.  All but the MS/TP scenario need root: run pytest as root, or set
BACPRO_NETNS_SUDO=1 to let these tests use ``sudo -n`` (CI does).  Nothing is
sent outside the namespaces.  ``$BACPRO_BACNET_STACK_IP`` is the bin folder of
the BACnet/IP build and ``$BACPRO_BACSERV_MSTP`` the MS/TP bacserv
(.github/workflows/tests.yml builds both).
"""
from __future__ import annotations

import json
import os
import pickle
import shutil
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests"))

import pcaprec  # noqa: E402
import testenv  # noqa: E402

TOOL = os.path.join(ROOT, "tools", "interop_bacnet_stack.py")
WHO_IS, WRITE = "8", "15"


class _Captured:
    """A capture file dumpcap wrote, for pcaprec.dissect()."""

    def __init__(self, path):
        self.path = path

    def save(self, path):
        shutil.copyfile(self.path, path)


def _privileged() -> list[str]:
    """The command prefix that may make namespaces, or a skip."""
    prefix = []
    if os.geteuid() != 0:
        if os.environ.get("BACPRO_NETNS_SUDO") != "1":
            testenv.pytest_skip("network namespaces need root: run as root, "
                                "or set BACPRO_NETNS_SUDO=1")
        # sudo drops the environment; setup-python's build needs its own.
        prefix = ["sudo", "-n", "env", "PYTHONDONTWRITEBYTECODE=1", *(
            f"{key}={os.environ[key]}" for key in ("PATH", "LD_LIBRARY_PATH")
            if os.environ.get(key))]
    if not shutil.which("ip"):
        testenv.pytest_skip("iproute2 (ip) is not installed")
    name = f"bpprobe{os.getpid()}"
    probe = subprocess.run([*prefix, "ip", "netns", "add", name], capture_output=True, text=True)
    subprocess.run([*prefix, "ip", "netns", "del", name], capture_output=True)
    if probe.returncode:
        testenv.pytest_skip(f"network namespaces cannot be made here: {probe.stderr.strip()}")
    return prefix


def _run(scenario: str, workdir: str, baud: int = 38400) -> None:
    if not sys.platform.startswith("linux"):
        pytest.skip("Linux network namespaces and ptys")
    ip_bin = os.environ.get("BACPRO_BACNET_STACK_IP", "")
    mstp = os.environ.get("BACPRO_BACSERV_MSTP", "")
    if not pcaprec.tshark_path() or not shutil.which("dumpcap"):
        testenv.pytest_skip("tshark and dumpcap are not installed")
    if scenario != "mstp" and not all(os.access(os.path.join(ip_bin, p), os.X_OK)
                                      for p in ("bacserv", "bacrp", "router-mstp")):
        testenv.pytest_skip("bacnet-stack's BACnet/IP build not found: "
                            "set BACPRO_BACNET_STACK_IP")
    if scenario in ("mstp", "router") and not os.access(mstp, os.X_OK):
        testenv.pytest_skip("bacnet-stack bacserv (MS/TP build) not found: "
                            "set BACPRO_BACSERV_MSTP")
    prefix = [] if scenario == "mstp" else _privileged()
    proc = subprocess.run([*prefix, sys.executable, TOOL, scenario, "--bip", ip_bin,
                           "--mstp", mstp, "--baud", str(baud), "--workdir", workdir],
                          capture_output=True, text=True, timeout=240)
    said = (proc.stdout + proc.stderr)[-6000:]
    path = os.path.join(workdir, "checks.json")
    assert os.path.exists(path), said
    with open(path) as fh:
        checks = json.load(fh)
    assert [c for c in checks if not c["ok"]] == [], said
    assert proc.returncode == 0, said


def _packets(workdir: str, adapter: str, scratch) -> list[dict]:
    """What crossed ``adapter``, dissected; nothing in it may be wrong."""
    rows = pcaprec.dissect(_Captured(os.path.join(workdir, adapter + ".pcap")), [],
                           str(scratch), name=f"copy-{adapter}.pcap")
    rows = [r for r in rows if "bvlc" in r["protocols"]]
    assert rows, f"no BACnet/IP on {adapter}"
    assert pcaprec.problems(rows) == []
    return rows


def _f(row, name) -> list:
    return row["fields"].get(name) or []


def _broadcasts(rows, source) -> list[tuple]:
    """(destination, port, BVLC function, DNET) of each Who-Is from ``source``."""
    return [(_f(r, "ip.dst")[0], _f(r, "udp.dstport")[0], int(_f(r, "bvlc.function")[0], 0),
             (_f(r, "bacnet.dnet") or [""])[0])
            for r in rows if _f(r, "ip.src") == [source]
            and _f(r, "bacapp.unconfirmed_service") == [WHO_IS]]


def test_devices_on_two_adapters(tmp_path):
    work = str(tmp_path / "work")
    _run("ip", work)
    for adapter, source, broadcast in (("eth0", "10.77.0.10", "10.77.0.255"),
                                       ("eth1", "10.88.0.10", "10.88.0.255")):
        rows = _packets(work, adapter, tmp_path)
        sent = [s for s in _broadcasts(rows, source) if s[0].endswith(".255")]
        # Original-Broadcast-NPDU to the adapter's own subnet, port 47808: one
        # for the local network and one for every network, in equal number.
        assert {s[:3] for s in sent} == {(broadcast, "47808", 0x0B)}, sent
        local, everywhere = ([s for s in sent if s[3] == dnet] for dnet in ("", "65535"))
        assert local and len(local) == len(everywhere), sent


def test_controllers_behind_the_mstp_router(tmp_path):
    work = str(tmp_path / "work")
    _run("router", work)
    rows = _packets(work, "eth0", tmp_path)
    writes = [r for r in rows if _f(r, "ip.src") == ["10.77.0.10"]
              and _f(r, "bacapp.type") == ["0"] and _f(r, "bacapp.confirmed_service") == [WRITE]]
    assert len(writes) == 8     # three points written and released, then one more
    assert {tuple(_f(w, "bacnet.dnet")) for w in writes} == {("2",)}


def test_bbmd_registration_restart_and_pair(tmp_path):
    work = str(tmp_path / "work")
    _run("bbmd", work)
    rows = _packets(work, "eth0", tmp_path)
    sent = {int(_f(r, "bvlc.function")[0], 0) for r in rows if _f(r, "ip.src") == ["10.77.0.10"]}
    # Read-BDT, Register-Foreign-Device, Read-FDT, Delete-FDT-Entry and
    # Distribute-Broadcast-To-Network, all read cleanly by tshark.
    assert {0x02, 0x05, 0x06, 0x08, 0x09} <= sent, sent


def test_a_lost_write_or_reply(tmp_path):
    _run("lost", str(tmp_path / "work"))


def test_bacpro_on_the_trunk_with_a_hung_and_an_unplugged_controller(tmp_path):
    work = str(tmp_path / "work")
    _run("mstp", work)
    with open(os.path.join(work, "trunk.pickle"), "rb") as fh:
        wire = pickle.load(fh)
    with open(os.path.join(work, "calm")) as fh:
        calm = int(fh.read())
    # Every frame bacpro sent before a fault was injected must be sound.
    capture = pcaprec.Pcap(pcaprec.LINKTYPE_MSTP)
    for frame in pcaprec.mstp_frames(b"".join(d for _t, n, d in wire[:calm] if n == "bacpro")):
        capture.add(frame)
    rows = pcaprec.dissect(capture, [], str(tmp_path))
    assert len(rows) > 50
    assert pcaprec.problems(rows) == []
    assert {s for r in rows for s in _f(r, "mstp.checksum.status")} == {"1"}
    writes = [r for r in rows if _f(r, "bacapp.confirmed_service") == [WRITE]]
    assert len(writes) == 7     # three points written and released, one refusal
    assert all("Priority: (Unsigned) 8" in w["texts"] for w in writes)
