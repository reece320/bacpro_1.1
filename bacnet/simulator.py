"""A small BACnet/IP device simulator.

Listens on UDP 47809 and answers Who-Is and ReadProperty for three virtual
devices.  This makes the discovery tool demonstrable on a laptop with no
building network attached, and is handy for testing clients.
"""
from __future__ import annotations

import heapq
import math
import random
import socket
import struct
import threading
import time
from typing import Optional

from . import encoding as enc
from .client import (
    BVLC_TYPE, BVLC_UNICAST, BVLC_BROADCAST, BVLC_RESULT, BVLC_READ_BDT,
    BVLC_READ_BDT_ACK, BVLC_FORWARDED_NPDU, BVLC_REGISTER_FOREIGN_DEVICE,
    BVLC_READ_FDT, BVLC_READ_FDT_ACK, BVLC_DELETE_FDT,
    BVLC_DISTRIBUTE_BROADCAST, DEMO_PORT,
)

# Property IDs
P_OBJECT_IDENTIFIER = 75
P_OBJECT_NAME = 77
P_OBJECT_TYPE = 79
P_PRESENT_VALUE = 85
P_DESCRIPTION = 28
P_UNITS = 117
P_STATUS_FLAGS = 111
P_EVENT_STATE = 36
P_RELIABILITY = 103
P_OUT_OF_SERVICE = 81
P_COV_INCREMENT = 22
P_VENDOR_NAME = 121
P_VENDOR_IDENTIFIER = 120
P_MODEL_NAME = 70
P_FIRMWARE_REVISION = 44
P_APPLICATION_SOFTWARE_VERSION = 12
P_PROTOCOL_VERSION = 98
P_PROTOCOL_REVISION = 139
P_SYSTEM_STATUS = 112
P_LOCATION = 58
P_OBJECT_LIST = 76
P_MAX_APDU = 62
P_SEGMENTATION = 107
P_NUMBER_OF_STATES = 74
P_ACTIVE_TEXT = 4
P_INACTIVE_TEXT = 46
P_STATE_TEXT = 110
P_POLARITY = 84
P_DATABASE_REVISION = 155
P_PRIORITY_ARRAY = 87
P_RELINQUISH_DEFAULT = 104


COMMANDABLE = (1, 2, 4, 5, 14, 19)   # AO, AV, BO, BV, MO, MSV

from .constants import ANALOG_TYPES, VALUE_TYPES  # noqa: F401  (re-exported)



def _scalar_kind(obj_type: int) -> str:
    """The application datatype of an object's Present_Value: REAL for analog,
    ENUMERATED for binary (BACnetBinaryPV), Unsigned for multi-state."""
    if obj_type in (0, 1, 2):
        return "real"
    if obj_type in (13, 14, 19):
        return "unsigned"
    return "enum"


def _point(obj_type: int, instance: int, name: str, description: str,
           pv, units: Optional[int] = None, jitter: float = 0.0,
           states: Optional[list] = None, flags: Optional[list] = None,
           texts: Optional[tuple] = None) -> dict:
    """``texts`` is a binary object's (Active_Text, Inactive_Text)."""
    return {
        "texts": texts,
        "type": obj_type,
        "instance": instance,
        "name": name,
        "description": description,
        "pv": pv,
        "units": units,
        "jitter": jitter,
        "states": states,
        "flags": flags,
        "prio": [None] * 16,
        "phase": random.uniform(0, math.tau),
    }


def _build_site_device() -> dict:
    """A controller shaped like the one on the operator's site.

    AI 3, AO 2, AV 30, BI 9, BV 90, Calendar 5, File 64, MSV 1, Program 14,
    Trend Log 79.  Only 135 of the 297 objects are points; the other 162 are
    Files, Trend Logs, Programs and Calendars, which have no present-value at
    all.  This is the profile that made a load take over a minute: the walk was
    asking every one of those 162 objects for present-value and status-flags,
    and on a controller that does not answer an inapplicable property each of
    those requests sat out a full timeout.
    """
    points = []
    for i in range(1, 4):
        points.append(_point(0, i, f"Zone Temp {i}", "Zone temperature", 21.0 + i, 62, 0.3))
    for i in range(1, 3):
        points.append(_point(1, i, f"Valve {i}", "Valve command", 40.0 + i, 98, 1.0))
    for i in range(1, 31):
        points.append(_point(2, i, f"Setpoint {i}", "Configured setpoint", 18.0 + i * 0.5, 62))
    for i in range(1, 10):
        points.append(_point(3, i, f"Status Input {i}", "Binary status input", i % 2))
    for i in range(1, 91):
        points.append(_point(5, i, f"Software Flag {i}", "Binary software flag", i % 2))
    points.append(_point(19, 1, "Occupancy Mode", "Scheduler occupancy state", 1,
                         states=["Unoccupied", "Occupied", "Bypass", "Standby"]))
    for i in range(1, 6):
        points.append(_point(6, i, f"Calendar {i}", "Holiday calendar", None))
    for i in range(1, 65):
        points.append(_point(10, i, f"File {i}", "Controller data file", None))
    for i in range(1, 15):
        points.append(_point(16, i, f"Program {i}", "Control program", None))
    for i in range(1, 80):
        points.append(_point(20, i, f"Trend Log {i}", "Trend log buffer", None))
    return {
        "instance": 5005,
        "name": "SITE-5005",
        "model": "BAC-SITE-5005",
        "firmware": "3.2.1",
        "software": "bacpro Sim 1.0",
        "location": "Site / Plantroom",
        "description": "Site controller",
        "vendor_id": 999,
        "vendor_name": "bacpro",
        "points": points,
    }


def _build_routed_devices(net: int) -> dict[int, dict]:
    """Controllers on a downstream ARCNET segment behind a BACnet router.

    An ARCNET device is not reachable by IP at all: it sits on its own LAN
    behind a router, has a one-octet MAC address, and only ever hears a Who-Is
    that the router forwarded -- which means a destination specifier of either
    DNET 0xFFFF (global broadcast) or its own network number.  A plain local
    Who-Is stops at the router, and a confirmed request that does not carry
    DNET/SADR is dropped by the router without an error.

    Modelling that here is the only way to prove that discovery and reads work
    against the ARCNET controllers on site, because the failure mode is silence
    rather than an error.
    """
    devices: dict[int, dict] = {}
    profiles = [
        (7001, "ARCNET-AHU-1", b"\x05", "AHU-1 controller on ARCNET"),
        (7002, "ARCNET-AHU-2", b"\x11", "AHU-2 controller on ARCNET"),
        (7003, "ARCNET-VAV-7", b"\x2A", "VAV-7 controller on ARCNET"),
    ]
    for instance, name, mac, description in profiles:
        points = [
            _point(0, 1, "Space Temperature", "Zone temperature sensor", 21.5, 62, 0.3),
            _point(0, 2, "Duct Temperature", "Discharge air temperature", 14.2, 62, 0.2),
            _point(0, 3, "Static Pressure", "Duct static pressure", 312.0, 53, 4.0),
            _point(1, 1, "Damper Position", "Damper command", 45.0, 98, 1.5),
            _point(2, 1, "Cooling Setpoint", "Occupied cooling setpoint", 23.0, 62),
            _point(3, 1, "Fan Status", "Supply fan proof", 1,
                   texts=("Proven", "No Flow")),
            _point(4, 1, "Fan Command", "Supply fan command", 1,
                   texts=("Start", "Stop")),
            _point(5, 1, "Occupied", "Occupancy flag", 1,
                   texts=("Occupied", "Unoccupied")),
            _point(19, 1, "Operating Mode", "Unit operating mode", 1,
                   states=["Off", "Fan Only", "Cooling", "Heating"]),
        ]
        devices[instance] = {
            "instance": instance,
            "name": name,
            "model": f"ARC-{instance}",
            "firmware": "2.4.0",
            "software": "bacpro Sim 1.0",
            "location": f"ARCNET net {net}",
            "description": description,
            "vendor_id": 999,
            "vendor_name": "bacpro",
            "points": points,
            "net": net,
            "mac": mac,
        }
    return devices


def _build_devices(large_points: int = 0, site_device: bool = False) -> dict[int, dict]:
    ahu_points = [
        _point(0, 1, "Space Temperature", "Zone temperature sensor", 22.4, 62, 0.35),
        _point(0, 2, "Supply Air Temperature", "Discharge air temperature", 13.8, 62, 0.25),
        _point(0, 3, "Return Air Temperature", "Return air temperature", 24.1, 62, 0.2),
        _point(0, 4, "CO2 Level", "Zone carbon dioxide", 612.0, 96, 18.0),
        _point(0, 5, "Supply Air Humidity", "Discharge humidity", 47.5, 98, 1.2),
        _point(0, 6, "Mixed Air Temperature", "Mixed air temperature", 18.6, 62, 0.3),
        _point(1, 1, "Cooling Valve Position", "Chilled water valve", 62.0, 98, 2.0),
        _point(1, 2, "Heating Valve Position", "Hot water valve", 0.0, 98, 0.5),
        _point(1, 3, "Supply Fan Speed", "VFD speed command", 78.0, 98, 1.5),
        _point(1, 4, "Damper Position", "Outside air damper", 35.0, 98, 1.0),
        _point(2, 1, "Static Pressure Setpoint", "Duct static pressure setpoint", 1.8, 58),
        # Two objects that mimic what a third-party controller really hands
        # back: a live value with a cryptic name and no description at all.
        _point(2, 2, "AV_17_XDCR", "", 0.0, 95),
        _point(2, 3, "Spare AV 3", "", 12.5, 62),
        _point(3, 1, "Supply Fan Status", "Fan proof switch", 1),
        _point(3, 2, "Filter Alarm", "Dirty filter switch", 1, flags=[1, 0, 0, 0]),
        _point(3, 3, "Freeze Stat", "Low limit freeze protection", 0),
        _point(4, 1, "Supply Fan Command", "Fan start/stop command", 1,
               texts=("Start", "Stop")),
        _point(4, 2, "Alarm Horn", "Alarm output", 0),
        _point(5, 1, "Fan Enable Flag", "Software enable flag", 1),
        _point(5, 2, "Night Setback Flag", "Unoccupied setback active", 0,
               texts=("Setback", "Normal")),
        _point(13, 1, "Fan Speed Stage", "Physical fan speed input", 2,
               states=["Off", "Low", "Medium", "High"]),
        _point(14, 1, "Damper Mode", "Damper position command", 2,
               states=["Closed", "Minimum", "Economy", "Open"]),
        _point(19, 1, "Occupancy Mode", "Scheduler occupancy state", 1,
               states=["Unoccupied", "Occupied", "Bypass", "Standby"]),
    ]

    vav_points = [
        _point(0, 1, "Zone Temperature", "VAV zone temperature", 21.8, 62, 0.3),
        _point(0, 2, "Airflow", "Measured primary airflow", 320.0, 84, 12.0),
        _point(0, 3, "Discharge Air Temperature", "VAV discharge temperature", 14.2, 62, 0.2),
        _point(1, 1, "Damper Position", "VAV damper command", 45.0, 98, 2.5),
        _point(1, 2, "Reheat Valve Position", "Hot water reheat valve", 12.0, 98, 1.0),
        _point(2, 1, "Flow Setpoint", "Airflow setpoint", 350.0, 84),
        _point(3, 1, "Occupancy Sensor", "Zone occupancy", 1),
        _point(4, 1, "Box Enable", "VAV enable command", 1),
        _point(19, 1, "Occupancy Mode", "Zone occupancy mode", 1,
               states=["Unoccupied", "Occupied", "Bypass", "Standby"]),
    ]

    chiller_points = [
        _point(0, 1, "Chilled Water Supply Temp", "CHWS temperature", 6.8, 62, 0.15),
        _point(0, 2, "Chilled Water Return Temp", "CHWR temperature", 12.3, 62, 0.2),
        _point(0, 3, "Condenser Water Temp", "Condenser water temperature", 29.5, 62, 0.3),
        _point(0, 4, "Evaporator Pressure", "Evaporator refrigerant pressure", 410.0, 28, 4.0),
        _point(1, 1, "Load Limit", "Chiller load limit", 85.0, 98, 1.0),
        _point(1, 2, "CHW Valve Position", "Chilled water isolation valve", 100.0, 98),
        _point(2, 1, "CHWS Setpoint", "Chilled water supply setpoint", 6.7, 62),
        _point(3, 1, "Chiller Status", "Chiller running proof", 1),
        _point(3, 2, "Chiller Alarm", "Chiller alarm contact", 0),
        _point(4, 1, "Chiller Enable", "Chiller enable command", 1),
        _point(19, 1, "Chiller Mode", "Operating mode", 2,
               states=["Off", "Startup", "Running", "Fault"]),
    ]

    # All three virtual devices share one UDP socket, so give their points
    # globally unique instance numbers (real devices each have their own
    # address and namespace).
    for base, points in ((100, ahu_points), (200, vav_points), (300, chiller_points)):
        for point in points:
            point["instance"] += base

    devices = {
        1001: {
            "instance": 1001,
            "name": "AHU-1",
            "model": "BAC-AHU-1001",
            "firmware": "1.4.2",
            "software": "bacpro Sim 1.0",
            "location": "Building A / Roof",
            "vendor_id": 999,
            "vendor_name": "bacpro",
            "points": ahu_points,
        },
        2002: {
            "instance": 2002,
            "name": "VAV-2-14",
            "model": "BAC-VAV-2002",
            "firmware": "1.4.2",
            "software": "bacpro Sim 1.0",
            "location": "Building A / Level 2",
            "vendor_id": 999,
            "vendor_name": "bacpro",
            "points": vav_points,
        },
        3003: {
            "instance": 3003,
            "name": "CH-1",
            "model": "BAC-CH-3003",
            "firmware": "2.0.1",
            "software": "bacpro Sim 1.0",
            "location": "Building A / Mechanical",
            "vendor_id": 999,
            "vendor_name": "bacpro",
            "points": chiller_points,
        },
    }

    if large_points:
        # A synthetic "large" controller: proves the object-list loader no
        # longer stops at 250 objects.
        bulk = [
            _point(0, 1000 + i, f"Bulk Sensor {i}", "Synthetic point", 20.0 + i * 0.01, 62)
            for i in range(large_points)
        ]
        devices[4004] = {
            "instance": 4004,
            "name": "LARGE-4",
            "model": "BAC-LARGE-4004",
            "firmware": "1.0.0",
            "software": "bacpro Sim 1.0",
            "location": "Building A / Lab",
            "vendor_id": 999,
            "vendor_name": "bacpro",
            "points": bulk,
        }
    if site_device:
        devices[5005] = _build_site_device()
    return devices


class BacnetSimulator:
    # Class-level defaults: MstpSlaveSim subclasses this and deliberately does
    # not call __init__ (it has no UDP socket), so these must resolve even when
    # the constructor never ran.
    refuse_whole_array = False
    refuse_rpm = False
    max_props_per_object = 0
    silent_unknown_property = False
    latency = 0.0
    max_apdu = 1476                 # 480 on MS/TP

    def __init__(self, port: int = DEMO_PORT, large_points: int = 0,
                 refuse_whole_array: bool = False,
                 refuse_rpm: bool = False,
                 max_props_per_object: int = 0,
                 site_device: bool = False,
                 latency: float = 0.0,
                 silent_unknown_property: bool = False,
                 router_net: int = 0,
                 host: str = "127.0.0.1"):
        self.port = port
        # Loopback by default: the demo controllers (and the simulator's BBMD
        # role) must never be visible to a site network the laptop is on.
        self.host = host
        self.devices = _build_devices(large_points, site_device)
        # Router role.  When ``router_net`` is set the simulator also stands in
        # for a BACnet router with a downstream ARCNET segment carrying three
        # controllers.  Those devices are only reachable through a forwarded
        # broadcast and only answer a request that carries DNET/SADR, which is
        # exactly how a real ARCNET segment behaves.
        self.router_net = int(router_net or 0)
        if self.router_net:
            for inst, device in _build_routed_devices(self.router_net).items():
                self.devices[inst] = device
        # A real controller is not instantaneous.  A routed MS/TP device or a
        # busy plant controller answers in tens of milliseconds; modelling that
        # is the only way to measure a load honestly.
        self.latency = latency
        # A controller that does not answer an inapplicable property at all
        # (rather than returning an error) is the worst case: every such
        # request costs a full timeout.  Flip this on to reproduce it.
        self.silent_unknown_property = silent_unknown_property
        # Some controllers answer object-list index 0 but refuse a whole-array
        # read (no segment support).  Flip this on to exercise the indexed path.
        self.refuse_whole_array = refuse_whole_array
        # A B-ASC box is allowed to not implement ReadPropertyMultiple at all.
        self.refuse_rpm = refuse_rpm
        # ...and plenty of devices implement RPM but reject a request that asks
        # for "too many" properties per object.  This is the failure mode that
        # made a merged metadata+live request come back empty on a real site.
        self.max_props_per_object = max_props_per_object
        self.sock: Optional[socket.socket] = None
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self.requests = 0
        self.write_log: list[dict] = []
        # BBMD role: a broadcast distribution table and a foreign device table
        self.bbmd_address = ("127.0.0.1", port)
        self.bdt: list[dict] = [{"address": "127.0.0.1", "port": port}]
        self.fdt: dict[tuple, dict] = {}
        self._forward_to = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    def start(self):
        if self._running:
            return
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        if self.port:
            # A fixed port keeps SO_REUSEADDR, as before.  Port 0 must not:
            # on UDP the flag lets the OS choose a port another SO_REUSEADDR
            # socket already holds, and each unicast then reaches only one
            # of the two (tests/test_simulator_ports.py).
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        self.sock.bind((self.host, self.port))
        self.port = self.sock.getsockname()[1]
        self.sock.settimeout(0.25)
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock = None

    @property
    def running(self) -> bool:
        return self._running

    def summary(self) -> list[dict]:
        return [
            {"instance": d["instance"], "name": d["name"], "model": d["model"],
             "location": d["location"], "points": len(d["points"])}
            for d in self.devices.values()
        ]

    # ------------------------------------------------------------------
    def _loop(self):
        """Receive, delay, answer.

        A real controller answers several requests at once: the wire latency
        and the device's own processing overlap.  Sleeping inside the receive
        loop modelled latency as *serialisation* instead, so a client that
        fired 32 requests in parallel saw them answered one after another and
        a benchmark measured the simulator rather than the console.  Latency is
        now a dispatch delay: datagrams are parked in a small due-time queue
        and answered in arrival order once their delay has elapsed, so the
        handler stays single-threaded (no races on the point tables) while the
        delays overlap.
        """
        pending: list = []
        seq = 0
        # This thread's own socket.  stop() sets self.sock to None from
        # another thread; reading self.sock between the check and the call
        # killed the thread with an AttributeError instead of ending it.
        sock = self.sock
        while self._running and sock is not None and self.sock is sock:
            now = time.monotonic()
            while pending and pending[0][0] <= now:
                _, _, data, addr = heapq.heappop(pending)
                try:
                    self._handle(data, addr)
                except Exception:  # noqa: BLE001 - one bad frame must not stop the loop
                    continue
            wait = 0.25
            if pending:
                wait = max(0.001, min(0.25, pending[0][0] - time.monotonic()))
            try:
                sock.settimeout(wait)
                data, addr = sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            if self.latency:
                seq += 1
                heapq.heappush(pending, (time.monotonic() + self.latency, seq,
                                         data, addr))
                continue
            try:
                self._handle(data, addr)
            except Exception:  # noqa: BLE001
                continue

    # ------------------------------------------------------------------
    # BBMD / foreign device support
    # ------------------------------------------------------------------
    def _send_bvlc(self, addr, function: int, payload: bytes):
        frame = bytes([BVLC_TYPE, function]) + struct.pack(">H", len(payload) + 4) + payload
        try:
            self.sock.sendto(frame, addr)
        except OSError:
            pass

    def _send_bvlc_result(self, addr, code: int):
        self._send_bvlc(addr, BVLC_RESULT, struct.pack(">H", code))

    def _expire_fdt(self):
        now = time.time()
        with self._lock:
            for key in [k for k, v in self.fdt.items() if v["expires"] <= now]:
                del self.fdt[key]

    def bdt_entries(self) -> list:
        return [dict(entry) for entry in self.bdt]

    def fdt_entries(self) -> list:
        self._expire_fdt()
        now = time.time()
        with self._lock:
            return [
                {"address": key[0], "port": key[1], "ttl": val["ttl"],
                 "remaining": int(max(0, val["expires"] - now))}
                for key, val in self.fdt.items()
            ]

    def _handle(self, data: bytes, addr):
        if len(data) < 4 or data[0] != BVLC_TYPE:
            return
        function = data[1]
        length = struct.unpack(">H", data[2:4])[0]
        payload = data[4:4 + max(0, length - 4)]
        self._forward_to = None

        if function == BVLC_REGISTER_FOREIGN_DEVICE:
            if len(payload) < 2:
                self._send_bvlc_result(addr, 0x0030)
                return
            ttl = struct.unpack(">H", payload[:2])[0]
            with self._lock:
                self.fdt[addr] = {"ttl": ttl, "expires": time.time() + max(1, ttl)}
            self._send_bvlc_result(addr, 0x0000)
            return

        if function == BVLC_READ_BDT:
            body = b"".join(
                socket.inet_aton(e["address"]) + struct.pack(">H", e["port"])
                for e in self.bdt
            )
            self._send_bvlc(addr, BVLC_READ_BDT_ACK, body)
            return

        if function == BVLC_READ_FDT:
            self._expire_fdt()
            body = b""
            now = time.time()
            with self._lock:
                for (ip, port), val in self.fdt.items():
                    body += (socket.inet_aton(ip) + struct.pack(">H", port)
                             + struct.pack(">H", val["ttl"])
                             + struct.pack(">H", int(max(0, val["expires"] - now))))
            self._send_bvlc(addr, BVLC_READ_FDT_ACK, body)
            return

        if function == BVLC_DELETE_FDT:
            if len(payload) >= 6:
                key = (socket.inet_ntoa(payload[:4]), struct.unpack(">H", payload[4:6])[0])
                with self._lock:
                    self.fdt.pop(key, None)
            self._send_bvlc_result(addr, 0x0000)
            return

        if function == BVLC_FORWARDED_NPDU:
            if len(payload) < 6:
                return
            origin = (socket.inet_ntoa(payload[:4]),
                      struct.unpack(">H", payload[4:6])[0])
            # Reply through the same foreign device that relayed the request.
            self._forward_to = addr
            self._dispatch_npdu(payload[6:], origin)
            return

        if function == BVLC_DISTRIBUTE_BROADCAST:
            self._dispatch_npdu(payload, addr)
            # Relay the broadcast to every other registered foreign device.
            self._expire_fdt()
            with self._lock:
                members = [key for key in self.fdt if key != addr]
            for member in members:
                relay = (socket.inet_aton(addr[0]) + struct.pack(">H", addr[1]) + payload)
                self._send_bvlc(member, BVLC_FORWARDED_NPDU, relay)
            return

        if function in (BVLC_UNICAST, BVLC_BROADCAST):
            self._dispatch_npdu(payload, addr)

    def _dispatch_npdu(self, npdu: bytes, addr):
        if len(npdu) < 2 or npdu[0] != 0x01:
            return
        offset = 1
        control = npdu[offset]
        offset += 1
        route = {"dnet": None, "dadr": None}
        if control & 0x20:
            if offset + 3 > len(npdu):
                return
            route["dnet"] = struct.unpack(">H", npdu[offset:offset + 2])[0]
            dlen = npdu[offset + 2]
            offset += 3
            route["dadr"] = npdu[offset:offset + dlen]
            offset += dlen + 1
        if control & 0x08:
            if offset + 3 > len(npdu):
                return
            offset += 3 + npdu[offset + 2]
        if control & 0x80 or offset >= len(npdu):
            return
        apdu = npdu[offset:]
        pdu_type = apdu[0] & 0xF0

        if pdu_type == 0x10 and len(apdu) >= 2 and apdu[1] == 0x08:
            self._handle_who_is(apdu, addr, route)
        elif pdu_type == 0x00 and len(apdu) >= 4 and apdu[3] == 0x0C:
            self.requests += 1
            self._handle_read_property(apdu, addr, route)
        elif pdu_type == 0x00 and len(apdu) >= 4 and apdu[3] == 0x0F:
            self.requests += 1
            self._handle_write_property(apdu, addr, route)
        elif pdu_type == 0x00 and len(apdu) >= 4 and apdu[3] == 0x0E:
            self.requests += 1
            self._handle_rpm(apdu, addr, route)

    def _routed(self, route) -> bool:
        """Was this request addressed through a router (a DNET was present)?"""
        return bool(route) and route.get("dnet") is not None

    def _owns(self, device: dict, route) -> bool:
        """Does this device sit on the network the request was addressed to?

        A router does not deliver a local request downstream, and it does not
        deliver a request for network N to a device on network M.  Getting this
        wrong is what makes a routed scan look like it works while every read
        then times out.
        """
        net = int(device.get("net") or 0)
        dnet = route.get("dnet") if route else None
        dadr = route.get("dadr") if route else None
        if dnet is None:
            return net == 0
        if dnet == 0xFFFF:              # global broadcast: reaches everything
            return True
        if net == 0 or dnet != net:
            return False
        if dadr is None or len(dadr) == 0:
            return True                 # remote broadcast onto that network
        return bytes(dadr) == bytes(device.get("mac") or b"")

    def _handle_who_is(self, apdu: bytes, addr, route=None):
        # Optional device-instance-range: [0] low limit, [1] high limit, both
        # context-tagged UNSIGNED with the minimum number of octets (clause
        # 16.10.1, not verified). Absent parameters mean "every device".
        low = high = None
        offset = 2
        try:
            while offset < len(apdu):
                tag, context, length, offset = enc.read_tag(apdu, offset)
                if not context:
                    break
                value = int.from_bytes(apdu[offset:offset + length], "big")
                offset += length
                if tag == 0:
                    low = value
                elif tag == 1:
                    high = value
        except Exception:
            low = high = None

        for device in self.devices.values():
            inst = device["instance"]
            if low is not None and high is not None and not (low <= inst <= high):
                continue
            if not self._owns(device, route):
                continue
            # Standard I-Am (ASHRAE 135 clause 16.9.2 / 21).  I-Am-Request is a  [clause not verified]
            # SEQUENCE of untagged fields, so every one is *application*
            # tagged: ObjectIdentifier, Unsigned max-APDU in octets (1476, not
            # the 4-bit size code 5), ENUMERATED segmentation and Unsigned
            # vendor.  This used to send ``11 05`` (an application BOOLEAN and
            # a stray octet), ``21 03`` (Unsigned) and ``32`` (Signed), which
            # only decoded because the BOOLEAN decoder was wrong as well.
            apdu_out = (
                bytes([0x10, 0x00])                       # unconfirmed I-Am
                + enc.enc_objid(8, inst)                  # C4 + object identifier
                + enc.enc_unsigned(self.max_apdu)         # 22 05 C4
                + enc.enc_enum(3)                         # 91 03  no-segmentation (135 21)
                + enc.enc_unsigned(device["vendor_id"])   # 22 03 E7
            )
            self._send(apdu_out, addr, device)

    def _handle_read_property(self, apdu: bytes, addr, route=None):
        invoke = apdu[2]
        offset = 4
        try:
            tag, ctx, length, offset = enc.read_tag(apdu, offset)
            raw = struct.unpack(">I", apdu[offset:offset + 4])[0]
            offset += 4
            obj_type = raw >> 22
            obj_instance = raw & 0x3FFFFF

            tag, ctx, length, offset = enc.read_tag(apdu, offset)
            prop_id = int.from_bytes(apdu[offset:offset + length], "big")
            offset += length

            index = None
            if offset < len(apdu):
                tag, ctx, length, offset = enc.read_tag(apdu, offset)
                if ctx and tag == enc.CTX_ARRAY_INDEX:
                    index = int.from_bytes(apdu[offset:offset + length], "big")
        except Exception:
            return

        owner = self._target_device(route)
        if owner is None and self._routed(route):
            # A routed request that names no reachable device is dropped, just
            # as a real router would.  A local request is unscoped (owner None).
            return
        value, kind = self._lookup(obj_type, obj_instance, prop_id, index, owner)
        if value is None and kind is None:
            error_class, code = self._missing(obj_type, obj_instance, owner)
            self._send_error(invoke, obj_type, obj_instance, prop_id, addr,
                             error_class=error_class, code=code)
            return

        # ReadProperty-ACK: propertyValue [3] is constructed, so every value,
        # a single REAL as much as a list, sits between opening and closing
        # tag 3.  The simulator used to wrap only lists; bacpypes3 refused
        # every scalar reply (invalid-tag) while bacpro's own lenient decoder
        # accepted it, so bacpro-vs-simulator tests never noticed.
        body = self._encode_value(value, kind)
        out = (
            bytes([0x30, invoke, 0x0C])
            + enc.ctx_objid(0, obj_type, obj_instance)
            + enc.ctx_uint(1, prop_id)
        )
        if index is not None:
            out += enc.ctx_uint(2, index)
        out += enc.ctx_opening(3) + body + enc.ctx_closing(3)
        self._send(out, addr, owner)

    def _target_device(self, route):
        """The device a request was addressed to, or None if nothing is there.

        A confirmed request must name exactly one device.  A global broadcast
        (DNET 0xFFFF) or a remote broadcast (DLEN 0) is not a valid destination
        for one, so it is dropped -- which is what a real router does.
        """
        dnet = route.get("dnet") if route else None
        dadr = route.get("dadr") if route else None
        if dnet is None:
            # A plain local request names no device in the NPCI.  Several local
            # devices share one IP, so there is nothing to pin here -- leave the
            # lookup unscoped and let the object identifier select the device.
            return None
        if dnet == 0xFFFF or dadr is None or len(dadr) == 0:
            return None
        for device in self.devices.values():
            if self._owns(device, route):
                if bytes(dadr) == bytes(device.get("mac") or b""):
                    return device
        return None

    def _local_devices(self) -> list:
        """The devices a request without DNET/DADR can reach.

        A router does not deliver a local request onto its downstream
        networks, so a plain unicast never sees a routed controller's objects
        -- only the devices at this IP itself.  (This model used to search
        every device, so a request aimed at a routed controller without its
        route was answered from that controller, and the danger of the real
        thing -- the router's own device answering instead -- was invisible.)
        """
        return [d for d in self.devices.values() if not d.get("net")]

    def _point_index(self, points: list) -> dict:
        """(type, instance) -> point for one device's point list
        (friendly-bohr 248c89b).

        A linear scan per property made reading a 20,000-point controller
        quadratic: the time went into the simulator, not bacpro.  Point
        lists are only appended to or replaced whole, so the index is
        rebuilt when the list object or its length changes.  The first of
        two points with one identifier wins, as with the scan.
        """
        cache = self.__dict__.setdefault("_indexes", {})
        entry = cache.get(id(points))
        if entry is None or entry[1] is not points or entry[0] != len(points):
            index = {}
            for point in points:
                index.setdefault((point["type"], point["instance"]), point)
            entry = cache[id(points)] = (len(points), points, index)
        return entry[2]

    def _find_point(self, devices, obj_type: int, obj_instance: int):
        """(point, device) for the first device holding the object, else (None, None)."""
        for candidate_device in devices:
            point = self._point_index(candidate_device["points"]).get((obj_type, obj_instance))
            if point is not None:
                return point, candidate_device
        return None, None

    def _object_list(self, device: dict) -> list:
        """The Device's Object_List, built once per point list: reading a
        20,000-entry list element by element rebuilt it 20,000 times."""
        points = device["points"]
        inst = device["instance"]
        cache = self.__dict__.setdefault("_object_lists", {})
        entry = cache.get((id(points), inst))
        if entry is None or entry[1] is not points or entry[0] != len(points):
            items = [(8, inst)] + [(p["type"], p["instance"]) for p in points]
            entry = cache[(id(points), inst)] = (len(points), points, items)
        return entry[2]

    def _lookup(self, obj_type: int, obj_instance: int, prop_id: int, index,
                device=None):
        """Resolve one property to ``(value, kind)``; ``(None, None)`` if unknown."""
        if obj_type != 8:
            candidates = ([device] if device is not None else self._local_devices())
            point, _ = self._find_point(candidates, obj_type, obj_instance)
            if point is not None:
                return self._point_property(point, prop_id, index)
            return None, None
        if device is not None:
            found = device if device["instance"] == obj_instance else None
        else:
            found = self.devices.get(obj_instance)
            if found is not None and found.get("net"):
                found = None
        if found is None:
            return None, None
        return self._device_property(found, prop_id, index)

    def _object_exists(self, obj_type: int, obj_instance: int, device=None) -> bool:
        if obj_type == 8:
            if device is not None:
                return device["instance"] == obj_instance
            return any(d["instance"] == obj_instance for d in self._local_devices())
        candidates = [device] if device is not None else self._local_devices()
        return self._find_point(candidates, obj_type, obj_instance)[0] is not None

    def _missing(self, obj_type: int, obj_instance: int, device=None) -> tuple:
        """(error-class, error-code) for a failed lookup, per 135 15.5.1.3.1 (clause not verified):
        object/unknown-object when the object is absent, else
        property/unknown-property."""
        if self._object_exists(obj_type, obj_instance, device):
            return 2, 32
        return 1, 31

    def _handle_rpm(self, apdu: bytes, addr, route=None):
        """ReadPropertyMultiple: answer every requested property in one ACK."""
        invoke = apdu[2]
        pos = 4
        specs = []
        try:
            # The standard request body has no outer opening tag; tolerate one
            # if a client still sends it.
            tag, ctx, length, pos = enc.read_tag(apdu, pos)
            wrapped = bool(ctx and length == 6)
            if not wrapped:
                pos = 4
            while pos < len(apdu):
                tag, ctx, length, pos = enc.read_tag(apdu, pos)
                if ctx and length == 7:                          # closing tag 0
                    break
                raw = struct.unpack(">I", apdu[pos:pos + 4])[0]
                pos += 4
                otype, oinst = raw >> 22, raw & 0x3FFFFF
                tag, ctx, length, pos = enc.read_tag(apdu, pos)  # opening tag 1
                props = []
                while pos < len(apdu):
                    tag, ctx, length, pos = enc.read_tag(apdu, pos)
                    if ctx and length == 7:                      # closing tag 1
                        break
                    pid = int.from_bytes(apdu[pos:pos + length], "big")
                    pos += length
                    index = None
                    save = pos
                    tag, ctx, length, pos = enc.read_tag(apdu, pos)
                    if ctx and tag == 1 and length != 7:
                        index = int.from_bytes(apdu[pos:pos + length], "big")
                        pos += length
                    else:
                        pos = save
                    props.append((pid, index))
                specs.append((otype, oinst, props))
        except Exception:
            return

        # A Reject-PDU is what a device that cannot serve this request sends.
        # bacpro has to degrade to metadata-only and then to single reads
        # rather than reporting every point as nameless.
        owner = self._target_device(route)
        if owner is None and self._routed(route):
            # A routed request that names no reachable device is dropped, just
            # as a real router would.  A local request is unscoped (owner None).
            return
        if getattr(self, "drop_rpm", False):
            # Some devices (Carel pCOWeb) neither answer nor reject RPM.
            return
        if getattr(self, "rpm_error_if_missing", False):
            # A device may answer a whole RPM with an Error-PDU when an object
            # in it does not exist, instead of an access error for that object
            # inside the ACK.  (Off by default; tests turn it on.)
            for otype, oinst, _props in specs:
                if not self._object_exists(otype, oinst, owner):
                    self._send_error(invoke, otype, oinst, 0, addr,
                                     error_class=1, code=31, service=0x0E)  # object, unknown-object
                    return
        if self.refuse_rpm:
            self._send_reject(invoke, 0x0E, addr, reason=9,   # unrecognized-service
                              device=owner)
            return
        if self.max_props_per_object and any(
                len(props) > self.max_props_per_object for _t, _i, props in specs):
            self._send_reject(invoke, 0x0E, addr, reason=0,   # other
                              device=owner)
            return
        if self.silent_unknown_property:
            # Some controllers drop a request that names a property they do not
            # have instead of answering unknown-property.  That turns every
            # inapplicable property into a full timeout, which is the worst
            # real-world case and the one worth benchmarking.
            for otype, oinst, props in specs:
                for pid, index in props:
                    value, kind = self._lookup(otype, oinst, pid, index, owner)
                    if value is None and kind is None:
                        return

        # Standard ReadPropertyMultiple-ACK: the service body starts directly
        # at the first object identifier (no outer opening tag), and each
        # ReadResult is an untagged SEQUENCE led by [2] propertyIdentifier.
        # An earlier build wrapped everything in opening tags and used tag 0
        # for the property id, which only our own parser understood.
        out = bytes([0x30, invoke, 0x0E])
        for otype, oinst, props in specs:
            out += enc.ctx_objid(0, otype, oinst) + enc.ctx_opening(1)
            for pid, index in props:
                value, kind = self._lookup(otype, oinst, pid, index, owner)
                out += enc.ctx_uint(2, pid)
                if index is not None:
                    out += enc.ctx_uint(3, index)
                if value is None and kind is None:
                    # propertyAccessError [5] Error: error-class and error-code
                    # as application-tagged ENUMERATED (135 21, BACnet-Error).
                    error_class, code = self._missing(otype, oinst, owner)
                    out += (enc.ctx_opening(5) + enc.enc_enum(error_class)
                            + enc.enc_enum(code) + enc.ctx_closing(5))
                else:
                    out += (enc.ctx_opening(4) + self._encode_value(value, kind)
                            + enc.ctx_closing(4))
            out += enc.ctx_closing(1)
        self._send(out, addr, owner)

    # ------------------------------------------------------------------
    def _device_property(self, device: dict, prop: int, index):
        inst = device["instance"]
        if prop == P_OBJECT_IDENTIFIER:
            return (8, inst), "objid"
        if prop == P_OBJECT_NAME:
            return device["name"], "string"
        if prop == P_OBJECT_TYPE:
            return 8, "enum"
        if prop == P_VENDOR_NAME:
            return device["vendor_name"], "string"
        if prop == P_VENDOR_IDENTIFIER:
            return device["vendor_id"], "unsigned"
        if prop == P_MODEL_NAME:
            return device["model"], "string"
        if prop == P_FIRMWARE_REVISION:
            return device["firmware"], "string"
        if prop == P_APPLICATION_SOFTWARE_VERSION:
            return device["software"], "string"
        if prop == P_PROTOCOL_VERSION:
            return 1, "unsigned"
        if prop == P_PROTOCOL_REVISION:
            return 24, "unsigned"
        if prop == P_SYSTEM_STATUS:
            return 0, "enum"
        if prop == P_LOCATION:
            return device["location"], "string"
        if prop == P_MAX_APDU:
            # The same value the I-Am announces: a device whose Device object
            # contradicts its own I-Am is not one bacpro should be tested on.
            return self.max_apdu, "unsigned"
        if prop == P_SEGMENTATION:
            return 3, "enum"
        if prop == P_DATABASE_REVISION:
            return device.get("database_revision", 1), "unsigned"
        if prop == P_OBJECT_LIST:
            items = self._object_list(device)
            if index is None:
                if self.refuse_whole_array:
                    return None, None
                return items, "objid_list"
            if index == 0:
                return len(items), "unsigned"
            if 1 <= index <= len(items):
                return items[index - 1], "objid"
            return None, None
        return None, None

    def _point_property(self, point: dict, prop: int, index):
        obj_type = point["type"]
        # Types with no present-value must answer "unknown property" for it,
        # exactly like a real controller.  Answering a made-up value would hide
        # the very waste this profile exists to measure.
        if obj_type not in VALUE_TYPES and prop in (
                P_PRESENT_VALUE, P_STATUS_FLAGS, P_UNITS):
            return None, None
        if prop == P_OBJECT_IDENTIFIER:
            return (obj_type, point["instance"]), "objid"
        if prop == P_OBJECT_NAME:
            return point["name"], "string"
        if prop == P_OBJECT_TYPE:
            return obj_type, "enum"
        if prop == P_DESCRIPTION:
            return point["description"], "string"
        if prop == P_UNITS:
            if point["units"] is None:
                return None, None
            return point["units"], "enum"
        if prop == P_STATUS_FLAGS:
            return list(point.get("flags") or [0, 0, 0, 0]), "bits"
        if prop == P_EVENT_STATE:
            return 0, "enum"
        if prop == P_RELIABILITY:
            return 0, "enum"
        if prop == P_OUT_OF_SERVICE:
            return False, "bool"
        if prop == P_COV_INCREMENT:
            return 0.1, "real"
        if prop == P_POLARITY:
            return 0, "enum"
        if prop == P_PRESENT_VALUE:
            prio = point.get("prio") or [None] * 16
            active = next((v for v in prio if v is not None), None)
            if active is not None:
                if obj_type in (0, 1, 2):
                    return round(float(active), 2), "real"
                return int(active), _scalar_kind(obj_type)
            if obj_type in (0, 1, 2):
                base = float(point["pv"])
                jitter = float(point["jitter"])
                value = base + math.sin(time.time() / 7.0 + point["phase"]) * jitter
                value += random.uniform(-jitter * 0.15, jitter * 0.15)
                if point.get("units") == 98:  # percent: keep within 0-100
                    value = max(0.0, min(100.0, value))
                return round(value, 2), "real"
            return int(point["pv"]), _scalar_kind(obj_type)
        if prop == P_PRIORITY_ARRAY and obj_type in COMMANDABLE:
            prio = point.get("prio") or [None] * 16
            if index is None:
                return list(prio), "prio_list:" + _scalar_kind(obj_type)
            if index == 0:
                return len(prio), "unsigned"
            if 1 <= index <= len(prio):
                return prio[index - 1], "prio_value:" + _scalar_kind(obj_type)
            return None, None
        if prop in (P_ACTIVE_TEXT, P_INACTIVE_TEXT) and point.get("texts"):
            return point["texts"][0 if prop == P_ACTIVE_TEXT else 1], "string"
        if prop == P_NUMBER_OF_STATES and point["states"]:
            return len(point["states"]), "unsigned"
        if prop == P_STATE_TEXT and point["states"]:
            if index is None:
                return point["states"], "string_list"
            if index == 0:
                return len(point["states"]), "unsigned"
            if 1 <= index <= len(point["states"]):
                return point["states"][index - 1], "string"
            return None, None
        return None, None

    # ------------------------------------------------------------------
    @staticmethod
    def _encode_value(value, kind: str) -> bytes:
        """The bare application-tagged value(s).  The caller wraps them:
        [3] in a ReadProperty-ACK, [4] in a ReadPropertyMultiple-ACK result."""
        if kind == "string":
            return enc.enc_string(value)
        if kind == "real":
            return enc.enc_real(float(value))
        if kind == "unsigned":
            return enc.enc_unsigned(int(value))
        if kind == "enum":
            return enc.enc_enum(int(value))
        if kind == "bool":
            return enc.enc_bool(bool(value))
        if kind == "objid":
            return enc.enc_objid(value[0], value[1])
        if kind == "bits":
            return enc.enc_bitstring(value)
        if kind == "objid_list":
            return b"".join(enc.enc_objid(item[0], item[1]) for item in value)
        if kind.startswith("prio_list:"):
            # Each slot in the datatype of the object's Present_Value.
            scalar = kind.split(":", 1)[1]
            return b"".join(enc.enc_null() if item is None
                            else BacnetSimulator._encode_value(item, scalar)
                            for item in value)
        if kind.startswith("prio_value:"):
            if value is None:
                return enc.enc_null()
            return BacnetSimulator._encode_value(value, kind.split(":", 1)[1])
        if kind == "string_list":
            return b"".join(enc.enc_string(item) for item in value)
        return enc.enc_null()

    def _send(self, apdu: bytes, addr, device=None):
        # A reply for a device on a downstream network must carry the source
        # specifier, otherwise the router has no idea which segment to put it
        # back on and drops it silently.
        net = int((device or {}).get("net") or 0)
        mac = (device or {}).get("mac")
        if net and mac:
            npdu = bytes([0x01, 0x08]) + struct.pack(">HB", net, len(mac)) + bytes(mac) + apdu
        else:
            npdu = bytes([0x01, 0x00]) + apdu
        if self._forward_to is not None:
            # The request arrived through a foreign device, so the reply must
            # go back the same way, wrapped in a Forwarded-NPDU whose origin
            # is this device's own address.
            origin = self.bbmd_address
            payload = (socket.inet_aton(origin[0]) + struct.pack(">H", origin[1]) + npdu)
            self._send_bvlc(self._forward_to, BVLC_FORWARDED_NPDU, payload)
            return
        frame = bytes([BVLC_TYPE, BVLC_UNICAST]) + struct.pack(">H", len(npdu) + 4) + npdu
        try:
            self.sock.sendto(frame, addr)
        except OSError:
            pass

    def _send_reject(self, invoke: int, service: int, addr, reason: int = 0,
                     device=None):
        """Reject-PDU (clause 20.1.5): pdu type 6, original invoke id, reason.  [clause not verified]

        There is no service octet in a Reject (``service`` is accepted only so
        existing callers keep working).  A routed device's reply carries its
        source specifier like any other answer.
        """
        self._send(bytes([0x60, invoke, reason & 0xFF]), addr, device)

    def _send_error(self, invoke: int, obj_type: int, obj_instance: int,
                    prop: int, addr, error_class: int = 2, code: int = 32,
                    service: int = 0x0C):
        # 135 20.1.7 / 21 (clauses not verified): an Error-PDU for ReadProperty or WriteProperty
        # carries just BACnet-Error -- error-class and error-code, both
        # application-tagged ENUMERATED.
        apdu = (
            bytes([0x50, invoke, service])
            + enc.enc_enum(error_class)
            + enc.enc_enum(code)
        )
        self._send(apdu, addr)

    # ------------------------------------------------------------------
    # WriteProperty
    # ------------------------------------------------------------------
    def _handle_write_property(self, apdu: bytes, addr, route=None):
        invoke = apdu[2]
        offset = 4
        try:
            tag, ctx, length, offset = enc.read_tag(apdu, offset)
            raw = struct.unpack(">I", apdu[offset:offset + 4])[0]
            offset += 4
            obj_type = raw >> 22
            obj_instance = raw & 0x3FFFFF

            tag, ctx, length, offset = enc.read_tag(apdu, offset)
            prop_id = int.from_bytes(apdu[offset:offset + length], "big")
            offset += length

            tag, ctx, length, off2 = enc.read_tag(apdu, offset)
            if ctx and tag == enc.CTX_ARRAY_INDEX:      # array index
                offset = off2 + length

            value, offset = enc.decode_write_value(apdu, offset, obj_type)

            priority = None
            if offset < len(apdu):
                ptag, pctx, plen, poff = enc.read_tag(apdu, offset)
                if pctx and ptag == 4:
                    priority = int.from_bytes(apdu[poff:poff + plen], "big")
        except Exception:
            return

        point = None
        device = self._target_device(route)
        if device is None and not self._routed(route):
            # Local write: the object identifier selects the device.
            point, device = self._find_point(self._local_devices(), obj_type, obj_instance)
        elif device is not None:
            point, _ = self._find_point([device], obj_type, obj_instance)

        if point is None or device is None:
            # object / unknown-object
            self._send_error(invoke, obj_type, obj_instance, prop_id, addr,
                             error_class=1, code=31, service=0x0F)
            return

        if prop_id != P_PRESENT_VALUE or obj_type not in COMMANDABLE:
            # property / write-access-denied (ASHRAE 135 code 40)
            self._send_error(invoke, obj_type, obj_instance, prop_id, addr,
                             error_class=2, code=40, service=0x0F)
            self._log_write(device, point, value, priority, "denied")
            return

        if priority is None:
            priority = 16
        if not 1 <= priority <= 16:
            self._send_error(invoke, obj_type, obj_instance, prop_id, addr,
                             error_class=2, code=37, service=0x0F)  # value out of range
            return

        if (value is not None and obj_type in (13, 14, 19) and point.get("states")
                and not 1 <= int(value) <= len(point["states"])):
            # Multi-state values are 1..Number_Of_States (135 12.18-12.20, clauses not
            # verified).
            self._send_error(invoke, obj_type, obj_instance, prop_id, addr,
                             error_class=2, code=37, service=0x0F)
            self._log_write(device, point, value, priority, "denied")
            return

        if value is None:
            point["prio"][priority - 1] = None
            outcome = "relinquished"
        else:
            if obj_type in (0, 1, 2):
                value = float(value)
                if point.get("units") == 98:
                    value = max(0.0, min(100.0, value))
            else:
                value = int(value)
            point["prio"][priority - 1] = value
            outcome = "written"

        flags = point.get("flags") or [0, 0, 0, 0]
        flags = list(flags)
        flags[2] = 1 if any(v is not None for v in point["prio"]) else 0
        point["flags"] = flags

        self._log_write(device, point, value, priority, outcome)
        self._send(bytes([0x20, invoke, 0x0F]), addr, device)

    def _log_write(self, device, point, value, priority, outcome):
        entry = {
            "time": time.strftime("%H:%M:%S"),
            "device": device["instance"],
            "device_name": device["name"],
            "object": f"{point['type']}:{point['instance']}",
            "point": point["name"],
            "value": value,
            "priority": priority,
            "outcome": outcome,
        }
        self.write_log.append(entry)
        del self.write_log[:-200]
