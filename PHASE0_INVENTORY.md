# bacpro 1.8.1: Phase 0 audit (architecture and feature inventory)

Date: 2026-12-14 · Commit audited: `3c747f7` · Environment: Linux, Python 3.13, Node 22. All testing used loopback and the built-in simulators only.

## 1. Architecture

| Layer | Files | Notes |
|---|---|---|
| Launcher | `run.py` | Starts Flask on `127.0.0.1:5001` (`--port`, `--headless`, `--keep-alive`, `--idle-timeout`, `--verbose`). Single instance. Opens a Chromium/Edge app window. Rotating log in the per-user data folder. |
| HTTP API | `server.py` (3.5k LOC), `modbus/api.py` | Flask. A `before_request` guard allows only a loopback `Host` and refuses cross-site `Origin`/`Sec-Fetch-Site`. `server.py __main__` binds `0.0.0.0` (the launcher does not). |
| BACnet stack | `bacnet/encoding.py`, `client.py`, `constants.py`, `units.py`, `netinfo.py`, `firewall.py` | Pure Python with no BACnet library. Covers BVLC/NPDU/APDU, Who-Is/I-Am, RP, RPM, WP, segmented-ACK receive, BBMD/FD client and a route ladder (DNET/DADR, BBMD next hop, per-adapter senders). |
| MS/TP | `bacnet/mstp.py`, `mstp_sim.py` | Frame codec, CRC-8/CRC-16, master node state machine, serial transport and a loopback slave. |
| BACnet simulator | `bacnet/simulator.py` | Demo devices AHU-1/VAV-2-14/CH-1 on UDP 47809. Priority arrays, BBMD role, routed networks. |
| Modbus | `modbus/codec.py`, `master.py`, `slave.py` | Pure Python. TCP (MBAP) and RTU transports, FC 01/02/03/04/05/06/15/16/43-14, unit sweep, slave simulator (TCP and in-memory RTU pair). |
| Persistence | `inventory.py`, `settings.py` | `inventory.json` (device registry keyed by instance), `settings.json`, per-device point cache. `BACPRO_DATA_DIR` overrides the location. |
| Front end | `static/index.html`, `app.js` (4.5k LOC vanilla JS), `styles.css` | Single-page console. Polls the API. |
| Build | `bacpro.spec`, `build_*.sh/.bat`, `installer/bacpro.iss`, `.github/workflows/build-windows.yml` | PyInstaller one-file build. CI runs all 10 test files. |
| Dead code | `client.py` (repo root) | A stale older copy of `bacnet/client.py` that nothing imported. Since removed. |

Runtime dependencies: flask, pyserial, psutil. Test-time dependencies: bacpypes3 and pymodbus (used as independent reference stacks).

## 2. Feature inventory

### BACnet: discovery and network
| # | Feature | UI / API | Implemented |
|---|---|---|---|
| B1 | Global Who-Is (limited and directed broadcast per adapter) | Scan button · `POST /api/scan/start`, `GET /api/discover` | Yes |
| B2 | Ranged Who-Is (`1001`, `1001-1050`, lists) | Device ID field | Yes |
| B3 | Directed/unicast Who-Is by IP, range, CIDR or `host:port` | Device IP field | Yes (capped at 1,024 hosts) |
| B4 | Remote-network Who-Is (DNET list) | Settings → networks | Yes |
| B5 | Adapter (NIC) selection | Network adapter select · `/api/interfaces` | Yes (send side only; the receive socket binds `0.0.0.0:47808`) |
| B6 | Two-phase scan job with progress, cancel and streaming rows | `/api/scan/status`, `/api/scan/cancel` | Yes |
| B7 | Device registry: moved, conflict (duplicate instance) and silent detection | `/api/inventory` | Yes |
| B8 | Who-Has / I-Have | none | **No** |
| B9 | BBMD: register as foreign device with TTL and auto re-register | Routing panel · `/api/bbmd/register`, `/unregister` | Yes (renews every TTL/2) |
| B10 | Read BDT / FDT, delete FDT entry | `/api/bbmd/bdt`, `/fdt`, `/delete` | Yes |
| B11 | Configurable UDP port | none | **Partial**: client is fixed at 47808, demo at 47809, `host:port` only for targets |
| B12 | Route diagnosis ladder | Diagnose button · `/api/diagnose` | Yes |
| B13 | MS/TP over RS-485 (port, baud, MAC, max-master) | MS/TP tab · `/api/mstp/*` | Yes (parity and stop bits fixed at 8N1, which is correct for MS/TP) |
| B14 | Windows firewall rule helper | `/api/status` | Yes (Windows only) |

### BACnet: services and data
| # | Feature | Implemented |
|---|---|---|
| S1 | ReadProperty (with array index) · `POST /api/read` | Yes |
| S2 | ReadPropertyMultiple, adaptive batch size, fallback to RP when RPM is rejected or unsupported | Yes |
| S3 | WriteProperty with priority (1–16) · `POST /api/write` | Yes |
| S4 | Relinquish (NULL), single slot or "all occupied slots" | Yes |
| S5 | Priority array view with active slot | Yes · `GET /api/priority` |
| S6 | WritePropertyMultiple | **No** |
| S7 | SubscribeCOV / COV notifications | **No** (polling only) |
| S8 | ReadRange / trend log data | **No** |
| S9 | TimeSynchronization / UTC | **No** |
| S10 | DeviceCommunicationControl / ReinitializeDevice | **No** (not present, so no hazard) |
| S11 | Segmented ComplexACK reception | Yes (receive only; window 1) |
| S12 | Error / Reject / Abort decoding | Partial: the error-code table has 9 entries (no `unknown-object` 31) |
| S13 | Object types AI/AO/AV/BI/BO/BV/MSI/MSO/MSV plus Device, Schedule, Calendar, TrendLog, Notification Class and others in the list | Yes (values only for value types) |
| S14 | Units enumeration (full table from bacpypes3), Status_Flags, Reliability, Out_Of_Service, MSV state text | Yes |
| S15 | Device cache with TTL, adaptive per-device timeout, circuit breaker | Yes |

### Modbus
| # | Feature | Implemented |
|---|---|---|
| M1 | TCP connect (host, port, unit, timeout) · `/api/modbus/connect` | Yes |
| M2 | RTU connect (port, baud, parity, stop bits, data bits) | Yes |
| M3 | Read FC01/02/03/04 (quantity limits enforced on read) | Yes |
| M4 | Write FC05/06/15/16 | Yes |
| M5 | FC23 Read/Write Multiple, FC43/14 Device ID | FC23 **no** · FC43 yes (in the sweep) |
| M6 | Data formats: u16, i16, u32, i32, f32 in ABCD and CDAB, hex, bin | Partial: **no BADC/DCBA, FLOAT64, INT64, scaling or bit extraction** |
| M7 | Unit sweep (1–247, 32-way pipelined) · `/api/modbus/scan` | Yes |
| M8 | Raw traffic log · `/api/modbus/traffic` | Yes |
| M9 | Slave simulator (TCP) · `/api/modbus/sim/*` | Yes |
| M10 | Exception decode (01–0B) | Yes |
| M11 | Auto-poll of the register view | Yes (UI) |

### UI / app
| # | Feature |
|---|---|
| U1 | Discovered-devices summary (architecture tree and inventory table), filter box |
| U2 | Device view: virtualised point table, type tabs, sort, Refresh, density |
| U3 | Point drawer: properties, priority array, command panel (write / relinquish), "holding your value" |
| U4 | Command (audit) log · `/api/audit` |
| U5 | Settings (poll, discovery, writes, display, routing, adapters, cache, export) · `/api/settings`, `/reset`, `/api/cache/clear` |
| U6 | Exports: point list CSV/JSON, inventory CSV |
| U7 | Demo network start/stop |
| U8 | Sidebar customiser, small-screen layout |

## 3. Build and run

* `pip install -r requirements.txt` worked in a clean venv. A system-wide pip install failed on a Debian-owned `blinker`; this is an environment issue, not a project defect.
* Existing suite: **729 / 729 checks pass** across 10 files in about 2 minutes. `test_discovery` takes 57 s.
* The headless launch `run.py --headless` started cleanly. The demo network, discovery (3 devices), object-list load, writes, priority array and relinquish all worked over loopback.
* Sockets bound at runtime: HTTP `127.0.0.1:5055` (good). BACnet `0.0.0.0:47808` (all NICs). **Demo simulator `0.0.0.0:47809` (all NICs)**.

## 4. Safety-relevant observations already reproduced (no code changed)

These were seen against the simulators during the Phase 0 smoke run. They become test cases in Phase 1 and defects in DEFECTS.md.

| Prov. ID | Proposed severity | Observation |
|---|---|---|
| P-01 | Critical-Safety | **Relinquish clears every occupied priority, including P1/P2 held by others.** This is the default (`write_relinquish_all: true`). Reproduced: AO 101 held at P1=10 and P8=20. A relinquish at P8 cleared `[1, 8]`. If the priority-array read fails, it writes NULL to **all 16** slots. |
| P-02 | Critical-Safety | **Modbus writes have no confirmation at all** in the UI (`modWrite`). No target, value or unit is shown, the button is not disabled during the write, and a double-click sends two writes. |
| P-03 | Critical-Safety | **Modbus unit id is silently truncated** (`unit & 0xFF`). A write with `unit: 300` reported "unit 300 OK" and actually wrote **unit 44**. Unit 0 (broadcast) is accepted per request with no warning, and a timed-out broadcast is retried. |
| P-04 | Critical-Safety | **Modbus register value is silently wrapped.** u16 `70000` was written as `4464`, and `-1` as `65535`. Write addresses are not range-checked (`address & 0xFFFF`): `70000` becomes register 4464 and `-1` becomes 65535. |
| P-05 | Critical-Safety | **The BACnet write confirmation can be switched off** in Settings ("Ask before writing"). When it is on, it does not name the target device or instance, only the point name, value and priority. |
| P-06 | High | **A WriteProperty can be sent more than once.** `_transact` walks the route ladder on timeout *and* on a plain Error PDU, so one write can go out on several rungs (direct, 47808, each adapter). The same happens with Modbus `retries=1` on writes. |
| P-07 | High | **Modbus TCP does not check the MBAP transaction id** in `exchange()`, and the socket is not reset after a timeout. A late reply can be returned as the answer to the next request (stale or wrong data). It is also unclear whether it reconnects after a drop. Phase 3 will test this. |
| P-08 | Medium | The demo BACnet simulator binds `0.0.0.0:47809`, so fake devices (and a fake BBMD) are reachable from the site LAN. |
| P-09 | Medium | The API accepts writes with no priority (device default, usually 16) and at P1/P2 with no server-side guard. The Settings default priority can be set to 1 or 2 without a warning. |
| P-10 | Medium | The Modbus simulator help text says "40001/2 (address 100)". That is wrong by Modicon convention: address 100 is 40101. The UI never says whether its addresses are 0-based PDU addresses. |
| P-11 | Medium | Error decoding: `unknown-object` (31) and most other codes show as "code N". Error class is not named. |
| P-12 | Low | The BBMD register TTL is not validated (`int()` gives a 500 error; TTL above 65535 fails in `struct`). |
| P-13 | Low | Dead `client.py` at the repo root duplicates `bacnet/client.py`. |

Not implemented, and in scope of the brief: Who-Has, WPM, COV, ReadRange, TimeSync, DCC/Reinit, FC23, BADC/DCBA/FLOAT64, scaling, bit extraction, XLSX export. These will be recorded as "not supported" (N/A) rather than as failures, unless you want them built.
