"""N4: a device is not trusted to supply HTML.

Every string a controller hands back -- names, descriptions, vendor, model,
firmware, location, state texts, Active_Text / Inactive_Text, Modbus FC43
identification -- ends up on screen.  So do numeric properties, and a
controller is free to answer Max_APDU_Length_Accepted, Protocol_Version or
Database_Revision with a CharacterString instead of an Unsigned.  Version 1.9.0
put ``device.max_apdu`` into the summary table without escaping it.

This test stands up a hostile BACnet/IP device (a subclass of the built-in
simulator whose every string, and several numeric properties, are script
payloads) and a hostile Modbus TCP server (pymodbus, an independent stack,
with payloads in its FC43 identification objects).  Headless Chromium then
walks every screen that shows device data and checks that no payload ran and
no injected element exists.  Loopback only.
"""
import asyncio
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from bacnet import simulator as simmod  # noqa: E402
import testenv  # noqa: E402

# Each payload marks any element it manages to create (data-xss) and counts
# any script it manages to run (window.__xss).  Three shapes: a bare tag, one
# that breaks out of a double-quoted attribute, one for a single-quoted one.
TAG = '<img src=x data-xss=1 onerror="window.__xss=(window.__xss||0)+1">'
DQ = '"><img src=x data-xss=1 onerror="window.__xss=(window.__xss||0)+1">'
SQ = "'><svg data-xss=1 onload=\"window.__xss=(window.__xss||0)+1\">"


def payload(label: str) -> str:
    return f"{label}{TAG}{DQ}{SQ}"


HOSTILE_INSTANCE = 4242


def _hostile_device() -> dict:
    P = simmod._point
    points = [
        P(0, 1, payload("AI name"), payload("AI desc"), 21.5, 62, flags=[1, 0, 0, 0]),
        P(2, 1, payload("AV name"), payload("AV desc"), 12.5, 62),
        P(2, 2, payload("AV string pv"), payload("desc"), 0.0, 62),
        P(2, 3, payload("AV string units"), payload("desc"), 3.0, 62),
        P(5, 1, payload("BV name"), payload("BV desc"), 1,
          texts=(payload("on"), payload("off")), flags=[1, 0, 0, 0]),
        P(19, 1, payload("MSV name"), payload("MSV desc"), 2,
          states=[payload("s1"), payload("s2"), payload("s3")]),
    ]
    return {
        "instance": HOSTILE_INSTANCE,
        "name": payload("Device"),
        "model": payload("Model"),
        "firmware": payload("FW"),
        "software": payload("SW"),
        "location": payload("Loc"),
        "vendor_id": 4242,
        "vendor_name": payload("Vendor"),
        "points": points,
    }


class HostileSimulator(simmod.BacnetSimulator):
    """One controller that answers every string, and the numeric Device
    properties below, with script payloads.  Built on bacpro's simulator only
    for its UDP plumbing: the payloads are what is under test, not the codec."""

    STRING_DEVICE_PROPS = {
        simmod.P_MAX_APDU: "max_apdu",
        simmod.P_PROTOCOL_VERSION: "protocol_version",
        simmod.P_PROTOCOL_REVISION: "protocol_revision",
        simmod.P_DATABASE_REVISION: "database_revision",
        simmod.P_SEGMENTATION: "segmentation",
        simmod.P_SYSTEM_STATUS: "system_status",
    }

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.devices = {HOSTILE_INSTANCE: _hostile_device()}

    def _device_property(self, device, prop, index):
        if prop in self.STRING_DEVICE_PROPS:
            return payload(self.STRING_DEVICE_PROPS[prop]), "string"
        return super()._device_property(device, prop, index)

    def _point_property(self, point, prop, index):
        if point["type"] == 2 and point["instance"] == 2 and prop == simmod.P_PRESENT_VALUE:
            return payload("pv"), "string"
        if point["type"] == 2 and point["instance"] == 3 and prop == simmod.P_UNITS:
            return payload("units"), "string"
        return super()._point_property(point, prop, index)


def _free_tcp() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _need_browser():
    if not shutil.which("node"):
        testenv.skip("node not installed (Needs a browser)")
    try:
        subprocess.run(["node", "-e", "require('playwright')"], check=True,
                       capture_output=True, timeout=20, cwd=ROOT)
    except Exception:
        testenv.skip("playwright (node) not available (Needs a browser)")


@pytest.fixture(scope="module")
def hostile_bacnet():
    sim = HostileSimulator(port=0)
    sim.start()
    yield sim
    sim.stop()


@pytest.fixture(scope="module")
def hostile_modbus():
    """A pymodbus TCP server whose FC43 identification is all payloads."""
    from pymodbus.datastore import (ModbusDeviceContext, ModbusSequentialDataBlock,
                                    ModbusServerContext)
    from pymodbus.pdu.device import ModbusDeviceIdentification
    from pymodbus.server import ModbusTcpServer

    port = _free_tcp()
    block = ModbusSequentialDataBlock(1, [7] * 100)
    context = ModbusServerContext(devices=ModbusDeviceContext(
        di=block, co=block, hr=block, ir=block), single=True)
    identity = ModbusDeviceIdentification(info_name={
        "VendorName": payload("MbVendor"),
        "ProductCode": payload("MbCode"),
        "MajorMinorRevision": payload("MbRev"),
        "ProductName": payload("MbProduct"),
        "ModelName": payload("MbModel"),
    })
    loop = asyncio.new_event_loop()
    holder = {}

    async def serve():
        server = ModbusTcpServer(context, identity=identity, address=("127.0.0.1", port))
        holder["server"] = server
        await server.serve_forever()

    def run():
        asyncio.set_event_loop(loop)
        loop.run_until_complete(serve())

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.05)
    yield port
    if "server" in holder:
        asyncio.run_coroutine_threadsafe(holder["server"].shutdown(), loop).result(5)
    thread.join(5)


@pytest.fixture(scope="module")
def app_base():
    _need_browser()
    port = _free_tcp()
    data = tempfile.mkdtemp(prefix="bacpro-hostile-")
    env = dict(os.environ, BACPRO_DATA_DIR=data)
    proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "run.py"), "--headless",
                             "--keep-alive", "--port", str(port)], cwd=ROOT, env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            urllib.request.urlopen(base + "/api/status", timeout=0.5)
            break
        except Exception:
            time.sleep(0.2)
    yield base
    proc.terminate()
    try:
        proc.wait(5)
    except subprocess.TimeoutExpired:
        proc.kill()
    shutil.rmtree(data, ignore_errors=True)


@pytest.fixture(scope="module")
def results(app_base, hostile_bacnet, hostile_modbus):
    out = subprocess.run(
        ["node", os.path.join(ROOT, "tests/e2e/hostile_ui.js"), app_base,
         f"127.0.0.1:{hostile_bacnet.port}", str(HOSTILE_INSTANCE), str(hostile_modbus)],
        capture_output=True, text=True, timeout=240, cwd=ROOT)
    rows = [json.loads(line) for line in out.stdout.splitlines() if line.startswith("{")]
    assert rows, (out.stdout[-2000:], out.stderr[-2000:])
    return rows


SCREENS = [
    "first screen", "summary table present", "summary table", "points table",
    "drawer AV", "drawer string present value", "drawer string units", "drawer BV",
    "drawer MSV", "write confirm card", "device info", "alarms view",
    "commissioning view", "modbus scan list", "no page errors",
]


@pytest.mark.parametrize("screen", SCREENS)
def test_device_strings_never_become_markup(results, screen):
    row = next((r for r in results if r["id"] == screen), None)
    assert row is not None, [r for r in results if not r["ok"]]
    assert row["ok"], row


def test_payloads_were_actually_shown(results):
    """The check above is empty if the hostile text never reached the page:
    the payload text itself must be visible, as text."""
    for name in ("payload text visible", "modbus identification shown"):
        row = next((r for r in results if r["id"] == name), None)
        assert row is not None, [r for r in results if not r["ok"]]
        assert row["ok"], row
