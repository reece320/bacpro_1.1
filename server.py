"""bacpro — local API + console for BACnet/IP and MS/TP commissioning."""
from __future__ import annotations

import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Optional

from flask import Flask, jsonify, request, send_from_directory

from bacnet import BacnetClient, BacnetSimulator, MstpClient, MstpTransport
from bacnet import firewall, netinfo
from bacnet.client import DEMO_PORT, BacnetTimeout
from bacnet.constants import (
    OBJECT_SHORT, OBJECT_TYPES, PROPERTIES, SEGMENTATION, SYSTEM_STATUS, UNITS,
    VENDORS,
)

APP_NAME = "bacpro"
APP_VERSION = "1.2.3"


def _static_dir() -> str:
    """Locate the bundled static assets both from source and from a PyInstaller exe."""
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        candidate = os.path.join(bundle, "static")
        if os.path.isdir(candidate):
            return candidate
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")


STATIC_DIR = _static_dir()

app = Flask(__name__, static_folder=STATIC_DIR, static_url_path="")


@app.after_request
def add_no_cache_headers(response):
    if request.path == "/" or request.path.endswith((".js", ".css", ".svg", ".html")):
        response.headers["Cache-Control"] = "no-store, max-age=0"
    return response


# ---------------------------------------------------------------------------
# Desktop launcher heartbeat
#
# run.py polls this to know whether a browser page is still showing the app.
# It is only a fallback: when bacpro launched its own Chromium app window it
# watches that process instead.
# ---------------------------------------------------------------------------
LAST_SEEN = {"time": 0.0}


def last_seen() -> float:
    """Timestamp of the last heartbeat from a browser page (0.0 = never)."""
    return LAST_SEEN["time"]


@app.route("/api/ping", methods=["GET", "POST"])
def api_ping():
    LAST_SEEN["time"] = time.time()
    return jsonify({"ok": True, "app": APP_NAME, "version": APP_VERSION})


simulator = BacnetSimulator(DEMO_PORT)
# The demo network is NOT started automatically.  It used to be, and because
# the client also targeted 127.0.0.1 unconditionally, every scan on a real site
# came back with three simulated devices mixed in with the real controllers.
# A commissioning tool must never invent a device.  The demo starts only when
# the operator asks for it, and the client only targets loopback while it runs.
ip_client = BacnetClient(demo_target=False, timeout=3.0)
CACHE: dict[str, dict] = {}
EXECUTOR = ThreadPoolExecutor(max_workers=12)
AUDIT: list[dict] = []

MSTP = {
    "transport": None,
    "client": None,
    "port": None,
    "baud": None,
    "mac": None,
    "max_master": None,
    "connected": False,
    "error": None,
}


# ---------------------------------------------------------------------------
# Transport abstraction: an address is either (host, port) or an MS/TP MAC int
# ---------------------------------------------------------------------------
def mstp_connected() -> bool:
    return bool(MSTP["connected"] and MSTP["transport"])


def resolve_address(value) -> tuple:
    """Return (kind, address) where kind is 'ip' or 'mstp'."""
    if isinstance(value, int):
        return "mstp", value
    if isinstance(value, (tuple, list)) and len(value) == 2:
        return "ip", (str(value[0]), int(value[1]))
    text = str(value or "").strip()
    if text.lower().startswith("mstp:"):
        return "mstp", int(text.split(":", 1)[1])
    if text.isdigit() and mstp_connected():
        return "mstp", int(text)
    return "ip", parse_address(text)


def parse_address(value: str) -> tuple[str, int]:
    value = (value or "").strip()
    if not value:
        raise ValueError("address is required")
    if ":" in value:
        host, port = value.rsplit(":", 1)
        return host, int(port)
    return value, 47808


MAX_DEVICE_INSTANCE = 4194302


def parse_instance_ranges(raw: str) -> list[tuple[int, int]]:
    """Parse a device-instance selector into inclusive (low, high) ranges.

    Accepts a single id ("1001"), a range ("1001-1050", "1001..1050" or
    "1001:1050") and any comma/semicolon separated mixture of the two.
    Order is normalised, values are clamped to the BACnet instance space and
    overlapping ranges are merged so one Who-Is per range is enough.
    """
    ranges: list[tuple[int, int]] = []
    for chunk in (raw or "").replace(";", ",").split(","):
        chunk = chunk.strip().replace("..", "-")
        if not chunk:
            continue
        if ":" in chunk:
            chunk = chunk.replace(":", "-")
        if "-" in chunk:
            low_text, _, high_text = chunk.partition("-")
            if not low_text.strip() or not high_text.strip():
                # A lone "-5" is a single (invalid, clamped) id, not a range.
                try:
                    low = high = int(chunk)
                except ValueError:
                    continue
            else:
                try:
                    low, high = int(low_text.strip()), int(high_text.strip())
                except ValueError:
                    continue
        else:
            try:
                low = high = int(chunk)
            except ValueError:
                continue
        low = max(0, min(low, MAX_DEVICE_INSTANCE))
        high = max(0, min(high, MAX_DEVICE_INSTANCE))
        if high < low:
            low, high = high, low
        ranges.append((low, high))
    if not ranges:
        return []
    ranges.sort()
    merged = [list(ranges[0])]
    for low, high in ranges[1:]:
        if low <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], high)
        else:
            merged.append([low, high])
    return [(low, high) for low, high in merged]


def instance_in_ranges(instance, ranges) -> bool:
    if not ranges:
        return True
    try:
        value = int(instance)
    except (TypeError, ValueError):
        return False
    return any(low <= value <= high for low, high in ranges)


def parse_targets(raw: str) -> list[tuple[str, int]]:
    targets = []
    for chunk in (raw or "").replace(";", ",").split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        try:
            targets.append(parse_address(chunk))
        except ValueError:
            continue
    return targets


RPM_UNSUPPORTED: set = set()      # devices that answered "no such service"


def link_rpm(address, specs, timeout=4.0):
    kind, addr = resolve_address(address)
    if kind == "mstp":
        if not mstp_connected():
            raise RuntimeError("MS/TP is not connected")
        return MSTP["client"].read_property_multiple(addr, specs, timeout=timeout)
    return ip_client.read_property_multiple(addr, specs, timeout=timeout)


def read_props(address, obj_type, obj_instance, props, timeout=3.0) -> dict:
    """Read several properties of one object, RPM first and ReadProperty second.

    ReadPropertyMultiple is the difference between a 3,000-point controller
    taking minutes and taking seconds: one request instead of three per point.
    It is not mandatory for B-ASC devices, though, so a Reject/Abort from a
    given device permanently demotes that device to single reads.  A timeout is
    not treated as "unsupported" -- it is far more often congestion or a lost
    datagram, and demoting on it would slow every later read.
    """
    key = f"{resolve_address(address)[0]}:{resolve_address(address)[1]}"
    wanted = [p if isinstance(p, (tuple, list)) else (p, None) for p in props]

    if key not in RPM_UNSUPPORTED:
        try:
            result = link_rpm(address, [(obj_type, obj_instance, wanted)], timeout=timeout)
            entry = result.get((obj_type, obj_instance))
            if entry is not None:
                values = {}
                for prop_id, index in wanted:
                    prop_key = prop_id if index is None else (prop_id, index)
                    values[prop_key] = entry["properties"].get(prop_key)
                return values
        except BacnetTimeout:
            pass                      # fall through to single reads, keep RPM on
        except Exception:             # noqa: BLE001 - Reject/Abort/Error
            RPM_UNSUPPORTED.add(key)

    return {
        prop_key: safe_read(address, obj_type, obj_instance, prop_key[0], prop_key[1])
        for prop_key in wanted
    }


def link_read(address, obj_type, instance, prop, index=None, timeout=2.0):
    kind, addr = resolve_address(address)
    if kind == "mstp":
        if not mstp_connected():
            raise RuntimeError("MS/TP is not connected")
        return MSTP["client"].read_property(addr, obj_type, instance, prop,
                                            array_index=index, timeout=timeout)
    return ip_client.read_property(addr, obj_type, instance, prop,
                                   array_index=index, timeout=timeout)


def link_write(address, obj_type, instance, prop, value, priority=None,
               index=None, timeout=4.0):
    kind, addr = resolve_address(address)
    if kind == "mstp":
        if not mstp_connected():
            raise RuntimeError("MS/TP is not connected")
        return MSTP["client"].write_property(addr, obj_type, instance, prop,
                                             value, priority=priority,
                                             array_index=index, timeout=timeout)
    return ip_client.write_property(addr, obj_type, instance, prop, value,
                                    priority=priority, array_index=index,
                                    timeout=timeout)


def json_safe(value):
    if isinstance(value, bytes):
        return value.hex()
    if isinstance(value, list):
        return [json_safe(item) for item in value]
    if isinstance(value, dict):
        return {key: json_safe(item) for key, item in value.items()}
    return value


def safe_read(address, obj_type, instance, prop, index=None):
    try:
        return link_read(address, obj_type, instance, prop, index=index, timeout=2.0)
    except Exception:
        return None


def vendor_label(vendor_id: Optional[int]) -> str:
    if vendor_id is None:
        return "Unknown"
    return VENDORS.get(vendor_id, f"Vendor {vendor_id}")


def status_from_flags(flags) -> str:
    if not isinstance(flags, list) or len(flags) < 4:
        return "Unknown"
    in_alarm, fault, overridden, out_of_service = flags[:4]
    if fault:
        return "Fault"
    if in_alarm:
        return "Alarm"
    if out_of_service:
        return "Out of Service"
    if overridden:
        return "Overridden"
    return "Normal"


def format_value(value, obj_type: int, state_text=None):
    if value is None:
        return "\u2014"
    if obj_type in (3, 4, 5) and isinstance(value, int):
        return "On" if value else "Off"
    if obj_type in (13, 14, 19) and isinstance(value, int):
        if state_text and 1 <= value <= len(state_text):
            return state_text[value - 1]
        return str(value)
    if isinstance(value, float):
        return f"{value:.2f}"
    if isinstance(value, list):
        return ", ".join(str(item) for item in value)
    if isinstance(value, dict):
        return f"{value.get('type')}:{value.get('instance')}"
    return str(value)


def read_device_summary(address, iam: dict) -> dict:
    inst = iam["device_instance"]
    props = {
        "name": PROPERTIES["object-name"],
        "model": PROPERTIES["model-name"],
        "firmware": PROPERTIES["firmware-revision"],
        "software": PROPERTIES["application-software-version"],
        "location": PROPERTIES["location"],
        "vendor_name": PROPERTIES["vendor-name"],
        "vendor_id": PROPERTIES["vendor-identifier"],
        "protocol_version": PROPERTIES["protocol-version"],
        "protocol_revision": PROPERTIES["protocol-revision"],
        "system_status": PROPERTIES["system-status"],
        "max_apdu": PROPERTIES["max-apdu-length-accepted"],
        "segmentation": PROPERTIES["segmentation-supported"],
        "database_revision": PROPERTIES["database-revision"],
    }

    read = read_props(address, 8, inst, list(props.values()), timeout=4.0)
    values = {key: read.get(prop) for key, prop in props.items()}

    vendor_id = values.get("vendor_id")
    if vendor_id is None:
        vendor_id = iam.get("vendor_id")
    vendor_name = values.get("vendor_name") or vendor_label(vendor_id)
    system_status = values.get("system_status")
    segmentation = values.get("segmentation")

    kind, addr = resolve_address(address)
    return {
        "instance": inst,
        "name": values.get("name") or f"Device-{inst}",
        "address": addr[0] if kind == "ip" else f"MS/TP {addr}",
        "port": addr[1] if kind == "ip" else 0,
        "mac": addr if kind == "mstp" else None,
        "transport": kind,
        "vendor": vendor_name,
        "vendor_id": vendor_id,
        "model": values.get("model") or "\u2014",
        "firmware": values.get("firmware") or "\u2014",
        "software": values.get("software") or "\u2014",
        "location": values.get("location") or "\u2014",
        "protocol_version": values.get("protocol_version"),
        "protocol_revision": values.get("protocol_revision"),
        "system_status": SYSTEM_STATUS.get(system_status, "Unknown")
        if isinstance(system_status, int) else "Unknown",
        "max_apdu": values.get("max_apdu"),
        "segmentation": SEGMENTATION.get(segmentation, "Unknown")
        if isinstance(segmentation, int) else "Unknown",
        "database_revision": values.get("database_revision"),
        "max_apdu_from_iam": iam.get("max_apdu"),
    }


def read_object_metadata(address, inst: int, obj_type: int, obj_instance: int) -> dict:
    wanted = [PROPERTIES["object-name"], PROPERTIES["description"]]
    if obj_type == 19:
        wanted.append(PROPERTIES["number-of-states"])
    values = read_props(address, obj_type, obj_instance, wanted)

    name = values.get(PROPERTIES["object-name"])
    description = values.get(PROPERTIES["description"])
    state_text = None
    if obj_type == 19:
        count = values.get(PROPERTIES["number-of-states"])
        if isinstance(count, int) and 0 < count <= 64:
            indices = [(PROPERTIES["state-text"], i) for i in range(1, count + 1)]
            texts = read_props(address, obj_type, obj_instance, indices)
            state_text = [texts.get(item) for item in indices]
    return {
        "type": obj_type,
        "type_name": OBJECT_TYPES.get(obj_type, f"Object {obj_type}"),
        "short": OBJECT_SHORT.get(obj_type, str(obj_type)),
        "instance": obj_instance,
        "name": name or f"{OBJECT_SHORT.get(obj_type, obj_type)}-{obj_instance}",
        "description": description or "",
        "state_text": state_text,
        "commandable": obj_type in (1, 2, 4, 5, 14, 19),
    }


def read_live(address, obj: dict) -> dict:
    obj_type = obj["type"]
    obj_instance = obj["instance"]
    wanted = [PROPERTIES["present-value"], PROPERTIES["status-flags"]]
    if obj_type in (0, 1, 2):
        wanted.append(PROPERTIES["units"])
    values = read_props(address, obj_type, obj_instance, wanted)

    present = values.get(PROPERTIES["present-value"])
    flags = values.get(PROPERTIES["status-flags"])
    units_id = values.get(PROPERTIES["units"]) if obj_type in (0, 1, 2) else None
    obj = dict(obj)
    obj["present_value"] = json_safe(present)
    obj["present_value_display"] = format_value(present, obj_type, obj.get("state_text"))
    obj["units_id"] = units_id
    obj["units"] = UNITS.get(units_id, f"unit {units_id}") if units_id is not None else ""
    obj["status_flags"] = json_safe(flags)
    obj["status"] = status_from_flags(flags)
    return obj


MAX_OBJECTS = 20000          # sanity guard, not a product limit


def _batches(items, size: int):
    """Yield successive lists of at most *size* items."""
    items = list(items)
    for start in range(0, len(items), size):
        yield items[start:start + size]


def load_device(address, inst: int, refresh: bool = False) -> dict:
    kind, addr = resolve_address(address)
    key = f"{kind}:{addr}/{inst}"
    if not refresh and key in CACHE:
        meta = CACHE[key]
    else:
        count = safe_read(address, 8, inst, PROPERTIES["object-list"], 0)
        if not isinstance(count, int):
            raise RuntimeError(f"Device {inst} did not return an object list")

        # Devices routinely expose several thousand objects.  Read the whole
        # list; the only ceiling is a sanity guard against a corrupt count.
        reported = count
        count = max(0, min(count, MAX_OBJECTS))
        truncated = reported > count

        # The object list is the single biggest cost on a large controller.
        # RPM carries ~32 array indices per request, so 3,000 objects need ~94
        # round trips instead of 3,000.  Devices that reject RPM keep the old
        # parallel single-read path, which is what makes that path tolerable.
        kind_key = f"{kind}:{addr}"
        object_ids = []
        if kind_key not in RPM_UNSUPPORTED:
            for batch in _batches(range(1, count + 1), 32):
                indices = [(PROPERTIES["object-list"], i) for i in batch]
                values = read_props(address, 8, inst, indices, timeout=6.0)
                for item in indices:
                    value = values.get(item)
                    if isinstance(value, dict) and "type" in value:
                        object_ids.append((value["type"], value["instance"]))
        else:
            for batch in _batches(range(1, count + 1), 64):
                futures = {
                    EXECUTOR.submit(safe_read, address, 8, inst,
                                    PROPERTIES["object-list"], i): i
                    for i in batch
                }
                for future in as_completed(futures):
                    value = future.result()
                    if isinstance(value, dict) and "type" in value:
                        object_ids.append((value["type"], value["instance"]))
        object_ids.sort(key=lambda item: (item[0], item[1]))

        objects = []
        for batch in _batches(object_ids, 64):
            meta_futures = {
                EXECUTOR.submit(read_object_metadata, address, inst, otype, oinst): (otype, oinst)
                for otype, oinst in batch
            }
            for future in as_completed(meta_futures):
                try:
                    objects.append(future.result())
                except Exception:
                    continue
        objects.sort(key=lambda item: (item["type"], item["instance"]))

        meta = {
            "objects": objects,
            "loaded_at": time.time(),
            "reported_count": reported,
            "truncated": truncated,
        }
        CACHE[key] = meta

    live_objects = []
    for batch in _batches(meta["objects"], 64):
        futures = {EXECUTOR.submit(read_live, address, obj): obj for obj in batch}
        for future in as_completed(futures):
            try:
                live_objects.append(future.result())
            except Exception:
                live_objects.append(dict(futures[future]))
    live_objects.sort(key=lambda item: (item["type"], item["instance"]))

    points = [o for o in live_objects if o["type"] != 8]
    alarms = sum(1 for o in points if o["status"] == "Alarm")
    faults = sum(1 for o in points if o["status"] == "Fault")
    overrides = sum(1 for o in points if o["status"] == "Overridden")

    return {
        "objects": live_objects,
        "stats": {
            "objects": len(live_objects),
            "points": len(points),
            "alarms": alarms,
            "faults": faults,
            "overrides": overrides,
            "reported_count": meta.get("reported_count", len(live_objects)),
            "truncated": meta.get("truncated", False),
        },
    }


def audit(entry: dict):
    AUDIT.append(entry)
    del AUDIT[:-500]


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
@app.route("/")
def index():
    return send_from_directory(STATIC_DIR, "index.html")


@app.route("/api/status")
def api_status():
    mstp_status = MSTP["transport"].status() if mstp_connected() else None
    return jsonify({
        "app": APP_NAME,
        "version": APP_VERSION,
        "simulator": {
            "running": simulator.running,
            "port": simulator.port,
            "devices": simulator.summary() if simulator.running else [],
            "requests": simulator.requests,
        },
        "client_port": ip_client.local_port,
        # Owning UDP 47808 is the ideal: it is the only way to hear an I-Am
        # that a device *broadcasts*.  But it is not required to discover, and
        # on a host machine it is usually impossible because the BMS server
        # already holds the port.  In that state bacpro sends the Who-Is from
        # its own ephemeral socket, and a device that answers the request's
        # source address -- which is what ASHRAE 135 requires -- replies
        # straight back to us.  So this is a note, not a failure.
        "firewall": firewall.ensure_rule(),
        "firewall_warning": firewall.warning(),
        "client_port_ok": ip_client.local_port == 47808,
        "client_port_warning": None if ip_client.local_port == 47808 else (
            f"UDP 47808 is held by another BACnet application on this machine "
            f"(normal when bacpro runs on the BMS host), so bacpro is using "
            f"port {ip_client.local_port}. Discovery still works: devices that "
            "reply to the request's source port are found normally, and "
            "Directed targets always work. Only devices that broadcast their "
            "I-Am to 47808 will be missed."
        ),
        "transport": "mstp" if mstp_connected() else "ip",
        "mstp": {
            "connected": MSTP["connected"],
            "port": MSTP["port"],
            "baud": MSTP["baud"],
            "mac": MSTP["mac"],
            "max_master": MSTP["max_master"],
            "error": MSTP["error"],
            "status": mstp_status,
        },
        "bbmd": {
            "foreign": ip_client.foreign_status(),
            "simulator_bdt": simulator.bdt_entries() if simulator.running else [],
            "simulator_fdt": simulator.fdt_entries() if simulator.running else [],
        },
        "server_time": time.strftime("%Y-%m-%d %H:%M:%S"),
    })


@app.route("/api/simulator/start", methods=["POST"])
def api_simulator_start():
    try:
        simulator.start()
        # Only now does a scan include the simulated building.
        ip_client.demo_target = True
        return jsonify({"running": simulator.running, "devices": simulator.summary()})
    except OSError as exc:
        return jsonify({"error": f"Could not start simulator: {exc}"}), 500


@app.route("/api/simulator/stop", methods=["POST"])
def api_simulator_stop():
    simulator.stop()
    ip_client.demo_target = False
    return jsonify({"running": simulator.running})


@app.route("/api/interfaces")
def api_interfaces():
    """The PC's IPv4 adapters, so the operator can pick the BACnet VLAN.

    A commissioning laptop is usually on several networks at once (wired to the
    plant, Wi-Fi to the office, VPN to head office).  The OS sends a limited
    broadcast out of whichever one owns the default route, which is often not
    the BACnet subnet -- so we expose the list and let the operator choose.
    """
    adapters = netinfo.list_adapters()
    return jsonify({
        "adapters": adapters,
        "broadcasts": netinfo.directed_broadcasts(adapters),
        "bound_ip": ip_client.local_ip or "",
        "local_port": ip_client.local_port,
    })


@app.route("/api/discover")
def api_discover():
    timeout = min(max(float(request.args.get("timeout", 3)), 1.0), 15.0)
    transport = request.args.get("transport", "auto")
    started = time.time()
    raw_ranges = (request.args.get("instances") or "").strip()
    ranges = parse_instance_ranges(raw_ranges)
    if raw_ranges and not ranges:
        # A typo must not silently turn a targeted scan into a full sweep of
        # the network -- on a busy site that is minutes of Who-Is traffic.
        return jsonify({
            "error": f"'{raw_ranges}' is not a device ID or range. "
                     "Use 1001 or 1001-1050."
        }), 400

    if transport == "mstp" or (transport == "auto" and mstp_connected()):
        if not mstp_connected():
            return jsonify({"error": "MS/TP is not connected"}), 400
        try:
            found = MSTP["transport"].who_is(timeout=timeout)
        except Exception as exc:  # noqa: BLE001
            return jsonify({"error": str(exc)}), 502
        # MS/TP Who-Is is a plain broadcast, so a device-instance range is
        # applied to the replies rather than to the request.
        if ranges:
            found = [iam for iam in found
                     if instance_in_ranges(iam.get("device_instance"), ranges)]
        addresses = [iam["mac"] for iam in found]
    else:
        targets = parse_targets(request.args.get("targets", ""))
        iface = request.args.get("iface", "").strip()
        if iface:
            ip_client.set_local_ip(iface)
        extra = [addr for addr in
                 (a.strip() for a in request.args.get("broadcasts", "").split(","))
                 if addr]
        try:
            found = ip_client.who_is(targets=targets, ranges=ranges, timeout=timeout,
                                     broadcasts=extra or None)
            # If an adapter was pinned and it found nothing, the pin is more
            # likely to be wrong than the whole network is empty: the saved
            # address may belong to a previous site, or the adapter may be the
            # management port rather than the BACnet VLAN.  One retry across
            # every adapter costs a couple of seconds and turns a dead scan into
            # a working one far more often than it is wasted time.
            if not found and iface and not targets:
                ip_client.set_local_ip("")
                found = ip_client.who_is(targets=targets, ranges=ranges,
                                         timeout=timeout, broadcasts=extra or None)
        except Exception as exc:  # noqa: BLE001
            return jsonify({"error": str(exc)}), 502
        if ranges:
            found = [iam for iam in found
                     if instance_in_ranges(iam.get("device_instance"), ranges)]
        addresses = [
            (
                iam["address"][0]
                if isinstance(iam.get("address"), (tuple, list))
                else iam.get("address"),
                iam.get("port", 47808),
            )
            for iam in found
        ]

    CACHE.clear()
    devices = []
    futures = {
        EXECUTOR.submit(read_device_summary, addr, iam): iam
        for addr, iam in zip(addresses, found)
    }
    for future in as_completed(futures):
        iam = futures[future]
        try:
            devices.append(future.result())
        except Exception:
            devices.append({
                "instance": iam["device_instance"],
                "name": f"Device-{iam['device_instance']}",
                "address": (iam["address"][0] if isinstance(iam.get("address"), (tuple, list))
                            else iam.get("address", "?")),
                "port": iam.get("port", 0),
                "mac": iam.get("mac"),
                "transport": iam.get("transport", "ip"),
                "vendor": vendor_label(iam.get("vendor_id")),
                "vendor_id": iam.get("vendor_id"),
                "model": "\u2014", "firmware": "\u2014", "software": "\u2014",
                "location": "\u2014", "protocol_version": None,
                "protocol_revision": None, "system_status": "Unknown",
                "max_apdu": None, "segmentation": "Unknown",
                "database_revision": None,
            })

    devices.sort(key=lambda d: d["instance"])
    return jsonify({
        "devices": devices,
        "instances": [[low, high] for low, high in ranges],
        "elapsed_ms": round((time.time() - started) * 1000),
        "transport": "mstp" if (transport == "mstp" or
                                (transport == "auto" and mstp_connected())) else "ip",
        "demo_target": bool(simulator.running and ip_client.demo_target
                                and not mstp_connected()),
    })


@app.route("/api/device")
def api_device():
    raw_address = request.args.get("address", "")
    try:
        kind, address = resolve_address(raw_address)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    try:
        instance = int(request.args.get("instance", ""))
    except ValueError:
        return jsonify({"error": "instance is required"}), 400

    refresh = request.args.get("refresh", "0") in ("1", "true", "yes")
    try:
        payload = load_device(address, instance, refresh=refresh)
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 502

    if request.args.get("live") != "1":
        iam = {"device_instance": instance, "address": address[0] if kind == "ip" else "",
               "port": address[1] if kind == "ip" else 0, "vendor_id": None,
               "mac": address if kind == "mstp" else None}
        payload["device"] = read_device_summary(address, iam)
    payload["loaded_at"] = time.strftime("%H:%M:%S")
    return jsonify(payload)


@app.route("/api/read", methods=["POST"])
def api_read():
    body = request.get_json(silent=True) or {}
    try:
        address = body.get("address", "")
        obj_type = int(body["object_type"])
        instance = int(body["instance"])
        prop = int(body.get("property", PROPERTIES["present-value"]))
    except (ValueError, KeyError, TypeError) as exc:
        return jsonify({"error": f"bad request: {exc}"}), 400
    try:
        value = link_read(address, obj_type, instance, prop,
                          index=body.get("array_index"))
        return jsonify({"value": json_safe(value)})
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 502


@app.route("/api/priority")
def api_priority():
    try:
        address = request.args.get("address", "")
        obj_type = int(request.args["object_type"])
        instance = int(request.args["instance"])
    except (ValueError, KeyError, TypeError) as exc:
        return jsonify({"error": f"bad request: {exc}"}), 400
    try:
        values = link_read(address, obj_type, instance,
                           PROPERTIES["priority-array"], timeout=4.0)
        if not isinstance(values, list):
            values = []
        values = (values + [None] * 16)[:16]
        return jsonify({"priority_array": json_safe(values)})
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 502


@app.route("/api/write", methods=["POST"])
def api_write():
    body = request.get_json(silent=True) or {}
    try:
        address = body.get("address", "")
        obj_type = int(body["object_type"])
        instance = int(body["instance"])
        prop = int(body.get("property", PROPERTIES["present-value"]))
        priority = body.get("priority")
        priority = int(priority) if priority not in (None, "", "auto") else None
        relinquish = bool(body.get("relinquish"))
        value = None if relinquish else body.get("value")
        point_name = body.get("point_name", "")
        device_name = body.get("device_name", "")
    except (ValueError, KeyError, TypeError) as exc:
        return jsonify({"error": f"bad request: {exc}"}), 400

    if priority is not None and not 1 <= priority <= 16:
        return jsonify({"error": "priority must be 1-16"}), 400
    if not relinquish and value in (None, ""):
        return jsonify({"error": "value is required"}), 400

    started = time.time()
    entry = {
        "time": time.strftime("%H:%M:%S"),
        "timestamp": time.time(),
        "device": device_name,
        "address": str(address),
        "object": f"{OBJECT_SHORT.get(obj_type, obj_type)} {instance}",
        "point": point_name,
        "value": value,
        "priority": priority,
        "action": "relinquish" if relinquish else "write",
        "outcome": "pending",
        "elapsed_ms": None,
        "error": None,
    }
    try:
        link_write(address, obj_type, instance, prop, value, priority=priority)
        entry["outcome"] = "ok"
    except Exception as exc:  # noqa: BLE001
        entry["outcome"] = "failed"
        entry["error"] = str(exc)
        entry["elapsed_ms"] = round((time.time() - started) * 1000)
        audit(entry)
        return jsonify({"error": str(exc), "audit": entry}), 502

    entry["elapsed_ms"] = round((time.time() - started) * 1000)
    audit(entry)

    # Return the new value so the UI can update without waiting for a poll.
    try:
        new_value = link_read(address, obj_type, instance,
                              PROPERTIES["present-value"], timeout=3.0)
        flags = link_read(address, obj_type, instance,
                          PROPERTIES["status-flags"], timeout=3.0)
    except Exception:
        new_value, flags = None, None

    return jsonify({
        "ok": True,
        "audit": entry,
        "present_value": json_safe(new_value),
        "status_flags": json_safe(flags),
        "status": status_from_flags(flags),
    })


@app.route("/api/audit")
def api_audit():
    return jsonify({"entries": list(reversed(AUDIT[-200:]))})


# ---------------------------------------------------------------------------
# MS/TP
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# BBMD / foreign device
# ---------------------------------------------------------------------------
def _bbmd_target(raw: str):
    host, port = parse_address(raw)
    return (host, port)


@app.route("/api/bbmd/status")
def api_bbmd_status():
    return jsonify({
        "foreign": ip_client.foreign_status(),
        "simulator": {
            "running": simulator.running,
            "port": simulator.port,
            "bdt": simulator.bdt_entries() if simulator.running else [],
            "fdt": simulator.fdt_entries() if simulator.running else [],
        },
    })


@app.route("/api/bbmd/register", methods=["POST"])
def api_bbmd_register():
    body = request.get_json(force=True, silent=True) or {}
    raw = str(body.get("bbmd", "")).strip()
    if not raw:
        return jsonify({"error": "A BBMD address is required"}), 400
    ttl = int(body.get("ttl") or 300)
    try:
        target = _bbmd_target(raw)
        result = ip_client.start_foreign_registration(target, ttl)
        audit({"time": time.time(), "action": "bbmd-register",
               "target": raw, "ttl": ttl, "ok": result.get("ok")})
        return jsonify(result)
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 502


@app.route("/api/bbmd/unregister", methods=["POST"])
def api_bbmd_unregister():
    ip_client.stop_foreign_registration()
    return jsonify({"ok": True, "foreign": None})


@app.route("/api/bbmd/bdt")
def api_bbmd_bdt():
    raw = str(request.args.get("bbmd", "")).strip()
    if not raw:
        return jsonify({"error": "A BBMD address is required"}), 400
    try:
        return jsonify({"entries": ip_client.read_bdt(_bbmd_target(raw))})
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 502


@app.route("/api/bbmd/fdt")
def api_bbmd_fdt():
    raw = str(request.args.get("bbmd", "")).strip()
    if not raw:
        return jsonify({"error": "A BBMD address is required"}), 400
    try:
        return jsonify({"entries": ip_client.read_fdt(_bbmd_target(raw))})
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 502


@app.route("/api/bbmd/delete", methods=["POST"])
def api_bbmd_delete():
    body = request.get_json(force=True, silent=True) or {}
    raw = str(body.get("bbmd", "")).strip()
    address = str(body.get("address", "")).strip()
    port = int(body.get("port") or 47808)
    if not raw or not address:
        return jsonify({"error": "bbmd and address are required"}), 400
    try:
        result = ip_client.delete_fdt_entry(_bbmd_target(raw), address, port)
        return jsonify(result)
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 502


@app.route("/api/mstp/ports")
def api_mstp_ports():
    try:
        from serial.tools import list_ports
    except ImportError:
        return jsonify({"ports": [], "error": "pyserial not installed"})
    ports = []
    for info in list_ports.comports():
        ports.append({
            "device": info.device,
            "description": info.description or "",
            "hwid": info.hwid or "",
        })
    return jsonify({"ports": ports})


@app.route("/api/mstp/connect", methods=["POST"])
def api_mstp_connect():
    body = request.get_json(silent=True) or {}
    port = str(body.get("port", "")).strip()
    baud = int(body.get("baud", 38400))
    mac = int(body.get("mac", 1))
    max_master = int(body.get("max_master", 127))

    if not port:
        return jsonify({"error": "serial port is required"}), 400
    if not 0 <= mac <= 127:
        return jsonify({"error": "MAC address must be 0-127"}), 400

    disconnect_mstp()
    try:
        import serial
        serial_port = serial.Serial(port=port, baudrate=baud, bytesize=8,
                                    parity="N", stopbits=1, timeout=0.05,
                                    write_timeout=1.0)
    except Exception as exc:  # noqa: BLE001
        MSTP["error"] = f"Could not open {port}: {exc}"
        return jsonify({"error": MSTP["error"]}), 502

    transport = MstpTransport(serial_port, mac=mac, max_master=max_master)
    transport.start()
    MSTP.update({
        "transport": transport,
        "client": MstpClient(transport),
        "port": port,
        "baud": baud,
        "mac": mac,
        "max_master": max_master,
        "connected": True,
        "error": None,
    })
    time.sleep(0.8)  # let the token state machine settle
    return jsonify({"connected": True, "status": transport.status()})


@app.route("/api/mstp/disconnect", methods=["POST"])
def api_mstp_disconnect():
    disconnect_mstp()
    return jsonify({"connected": False})


def disconnect_mstp():
    transport = MSTP.get("transport")
    if transport:
        try:
            transport.stop()
        except Exception:
            pass
    MSTP.update({"transport": None, "client": None, "connected": False})


@app.route("/api/mstp/status")
def api_mstp_status():
    if not mstp_connected():
        return jsonify({"connected": False, "error": MSTP.get("error")})
    return jsonify({"connected": True, "port": MSTP["port"], "baud": MSTP["baud"],
                    "status": MSTP["transport"].status()})


# ---------------------------------------------------------------------------
# Modbus master section (routes live in modbus/api.py)
# ---------------------------------------------------------------------------
try:
    from modbus.api import register as register_modbus_api
    register_modbus_api(app, audit)
except Exception as exc:  # noqa: BLE001
    print(f"[bacpro] Modbus section unavailable: {exc}")


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5001, threaded=True, use_reloader=False)
