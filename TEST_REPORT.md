# bacpro: end-to-end audit test report

* **Scope:** bacpro v1.8.1 (`3c747f7`) audited as a commissioning tool: BACnet/IP, MS/TP, BBMD/FDR, Modbus TCP/RTU, the web console and the HTTP API.
* **Method:** Loopback only. No live network or real controller was touched. The test inputs were:
  * reference stacks: bacpro's own simulators, bacpypes3 (0.1.1 in round 1, 0.2.0 in round 2) and pymodbus 3.16.3
  * the ASHRAE 135 Annex G MS/TP test vector
  * scripted misbehaving Modbus slaves
  * headless Chromium for the UI
* **Rounds:**
  * **Round 1 (D-01 to D-19)** audited write safety.
  * **Round 2 (D-20 to D-42)** audited protocol conformance layer by layer against ASHRAE 135-2020 (clause 20 encoding, the transaction layer, clause 9 MS/TP) and Modbus MB-AP v1.1b3, MB-TCP and MB-SL. It finished with a screen-by-screen UI walkthrough.
* **Companion documents:**
  * [TEST_PLAN.md](TEST_PLAN.md): every case with its standard clause and safety impact
  * [DEFECTS.md](DEFECTS.md): each defect with repro, root cause and fix
  * [PHASE0_INVENTORY.md](PHASE0_INVENTORY.md): feature inventory

Run everything with one command:

```bash
pip install -r requirements.txt   # includes pytest, bacpypes3, pymodbus (test-only)
python run_tests.py               # legacy self-checks + pytest suite (~3 min)
python run_tests.py --quick       # pytest suite only
```

`run_tests.py` exits non-zero on any failure. The UI cases need Node and Playwright with Chromium. If they are missing, those cases are **skipped and reported as skipped**, never as passed.

---

## 1. Safety findings (read first)

Ten **Critical-Safety** defects were found, eight in round 1 and two in round 2. All are fixed, each with a regression test that failed before the fix.

| ID | What could happen on site | Fix |
|---|---|---|
| **D-20** | A write to a device discovered through a BBMD was first sent **to the BBMD itself**. A BBMD that is also a controller wrote its **own** AV 101, and bacpro reported success. | A relayed device is addressed at its own B/IP address (Annex J.4.5), or only with DNET/DADR if it is behind a router. |
| **D-21** | When a device on a non-standard port answered slowly, the write was re-sent to **host:47808, a different BACnet node**. A slow device's write landed on both. A lost write reply was re-sent. | Every retry reaches the same device. A write goes out **once**, on a route proven by a ReadProperty first. An unanswered probe means nothing is written. |
| **D-18** | A write meant for a controller behind a router (e.g. VAV 7002) could, if the downstream link was slow, be **written to the router's own object** with the same id, and be reported as success. Later reads of "7002" then showed the router's data. | Routed devices are addressed only with DNET/DADR; there is no bare-unicast fallback. |
| **D-01** | "Relinquish" at P8 also released **P1 life-safety and P5 critical-equipment commands**. If the priority array could not be read, it wrote NULL to **all 16 slots**. The feature was on by default. | Only slots at or below the selected priority are released. An unreadable array releases one slot. Off by default. |
| **D-02** | Priority 1–2 writes needed no extra step. Settings allowed **default priority 1**, which would make every manual command a life-safety override. | The server refuses P1/P2 unless a second explicit acknowledgement is given. The default priority is limited to 3–16. |
| **D-03** | The write confirmation could be **switched off**. When on, it never said **which controller** would be written, so a wrong-device write looked correct. | The confirmation is mandatory and names the device, instance, address, object, value and priority. Double-submit is guarded. |
| **D-09** | Modbus writes went out with **no confirmation**. A double-click wrote **twice**. The help text gave the wrong 40001 offset (off by 100). | A mandatory confirm names host, unit, 0-based address plus Modicon reference, and value. One write per click. Help text corrected. |
| **D-04** | Unit 300 was silently sent to **unit 44**. Unit 0 (broadcast, every slave on the bus) was accepted and sent twice. | Unit 1–247 only; 0 is refused with an explanation. |
| **D-05** | Address 70000 was written to **register 4464**, and -1 to 65535. | 0–65535 and block-fit checked. Never masked. |
| **D-06** | u16 value 70000 was written as **4464**, and -1 as **65535**. | Every value is range-checked for its type. Never wrapped. |

Rule 3 checks of unsafe defaults (after the fixes):

| Unsafe default checked | Result |
|---|---|
| Writes at priority 1 or 2 by default | **No.** Default P8; settings allow 3–16 only. |
| Writes without relinquish ability | **No.** Relinquish is available per slot and confirmed. |
| Broadcast writes | **No.** BACnet writes are unicast or routed to one device. Modbus unit 0 is refused. |
| Unthrottled polling | **No.** Auto-poll is at least 1 s with an in-flight guard. BACnet refresh is serialised. The Modbus sweep is a residual risk (§4). |
| Auto-write on start-up | **No.** `test_no_write_on_startup`: starting, scanning and loading a device leaves the simulator's write log empty. A code review found no start-up Modbus write path. |
| Network listeners exposed | The web API, demo simulator and Modbus sim are on loopback only (D-12, D-13). The BACnet client socket stays on 0.0.0.0 because it must receive broadcasts (§4). |

Rule 4 check: no fix relaxed protocol behaviour. Each fix either refuses more, confirms more or addresses more precisely. One existing legacy assertion encoded the unsafe D-18 fallback. It was **inverted**, not deleted.

## 2. Results

| Suite | Checks | Pass | Fail | Skip |
|---|---|---|---|---|
| Legacy self-checks (10 scripts: protocol, mstp, bbmd, modbus, modbus_api, discovery, inventory, routing, points, ui) | 733 | 733 | 0 | 0 |
| pytest audit suite (`tests/`, including 36 headless-Chromium UI checks) | 271 | 271 | 0 | 0 |
| **Total** | **1004** | **1004** | **0** | **0** |

Final run: `python run_tests.py` on the v1.9.0 release commit. Legacy scripts take about 107 s and pytest about 112 s. `test_protocol` has two port-ownership checks that run only when UDP 47808 is free. With another BACnet program holding the port it reports 31 checks instead of 32, and both outcomes are a pass.

How the new suites fared on the code before their fixes:
* Round 1 audit suite: **75 of 141** cases failed on the v1.8.1 baseline. The legacy self-checks passed 729/729, which is why these defects had gone unnoticed.
* Round 2 suites:
  * `test_conformance_audit` (BACnet): **24 of 43** failed.
  * `test_mstp_conformance`: **17 of 22** link-layer tests failed.
  * `test_modbus_conformance`: **24 of 27** failed.
  * `ui_polish.js`: P1–P3 failed and then the harness aborted.
* Legacy assertions that encoded non-standard behaviour were corrected, not deleted:
  * the MS/TP header-CRC vector, now Annex G `55 FF 00 10 05 00 00 8C`
  * the I-Am `max_apdu == 5` check, now 1476
  * the fake routers' missing SNET/SADR

### Coverage against the plan

| Section | Cases | Automated | N/S (absence and safety checked) | Notes |
|---|---|---|---|---|
| A. Discovery / networking (BN) | 16 | 14 | 2 (BN-07 fixed port, BN-14 Who-Has) | Ranged Who-Is wire format and filtering, instance limits, BBMD/FDR TTL and re-registration, routed DNET/DADR (incl. D-18/19) |
| B. Services (BS) | 15 | 15 | 5 (WPM, COV, ReadRange, TimeSync, DCC/Reinit) | A byte scan shows no hidden write or control services (only RP/RPM/WP + Who-Is) |
| C. Commandable objects / writes (BC) | 13 | 13 | 0 | Priority array, relinquish, life-safety, multistate 1-based, audit trail, no resend after Error |
| D. Data and error decoding (BD) | 9 | 9 | 0 | Error class and code, reject and abort reasons, and units cross-checked against bacpypes3 |
| E. Modbus (MB) | 24 | 21 | 3 (FC23, BADC/DCBA/FLOAT64, scaling) | FC limits, exceptions 01–0B, MBAP matching, reconnect, CRC vector, t3.5, unit/address/value validation |
| F. UI / UX (UI) | 13 | 12 | 1 (XLSX) | 18 headless-Chromium assertions: confirm contents, cancel sends nothing, double-click = one write, CSV export, no page errors |
| G. Robustness / security (RS) | 11 | 11 | 0 | 25k BACnet fuzz frames, decoder and Modbus fuzz, 500 devices, 10k points, loopback binds, no secrets in logs, no hard-coded credentials |
| H. Manual | – | – | – | Real RS-485 turnaround and biasing need hardware |

### Round 2: conformance coverage by standard

| Standard | What was checked | Oracle | Result |
|---|---|---|---|
| 135 20.2 (tags and primitives) | BOOLEAN, extended tags, minimum-octet Unsigned/Signed up to 64 bits, unspecified DATE/TIME, truncated headers | bacpypes3 encodes and decodes the same values | Fixed D-22, D-25, D-26 |
| 135 5.4 / 20.1 (transactions) | SA bit, max-segments/max-APDU, segment windows, NAK and wrap, reply matching on peer+route+service+invoke, Error ends the transaction | bacpypes3 serving a 3,003-object list and wide RPMs | Fixed D-23, D-24 |
| 135 6.2 / Annex J (routing, BBMD) | DNET/DADR only for routed devices, no write via the BBMD, no port redirection, write once on a proven route | Fake routers and BBMDs that are also controllers | Fixed D-20, D-21 |
| 135 Clause 9 (MS/TP) | Frame format and CRCs, Tframe_abort, master FSM (token, PFM, NO_TOKEN, Reply Postponed, sole master, echo), NPDU expecting-reply, 480-octet APDU, ranged Who-Is | Annex G vector; a shared simulated trunk with several masters and slaves | Fixed D-28 to D-32 |
| 135 Clause 21 / Clause 12 (objects) | Object type names 0–64, which objects have Present_Value, write datatype per value object, Active/Inactive_Text | bacpypes3 object type and datatype tables | Fixed D-39, D-40 |
| MB-AP v1.1b3 | FC 1–6, 15, 16, 43/14; exception order (03 before 02); byte-count checks; More Follows | pymodbus server and client in both directions: 23/23 checks pass | Fixed D-36, D-37, D-38 |
| MB-TCP | MBAP protocol id 0, length 2–254, transaction pairing, unit 0xFF, slow and connection-limited gateways | Scripted gateways (400 ms latency, socket limit) | Fixed D-33, D-34, D-37, D-38 |
| MB-SL | Units 1–247, broadcast unit 0 never answered, 8N2 for no parity, RTU connect, RTU FC 43, probe timing | Loopback serial pair | Fixed D-35, D-36, D-38 |
| UI | Every view at 1500×940 and 1024×700, drawer, command panel, confirm, alarms, settings, MS/TP panel, keyboard | Headless Chromium, no console errors, no HTTP 5xx | Fixed D-40, D-42 and polish |

One interop check could not run: pymodbus' client will not send a 126-register read, because 125 is the MB-AP limit. bacpro's slave answering that request with exception 03 is covered by `test_slave_exception_rules[qty-126]` instead, which sends the raw PDU.

### Measurements (loopback, container)

| Measurement | Result |
|---|---|
| Modbus sweep, units 1–247 | 2.05 s. Found [1, 5, 200]. 988 PDUs, about 483 req/s offered, at most 32 units in flight. |
| 200 sequential 125-register reads | 0.02 s, one request in flight |
| 10,000-point BACnet device | Object list and values loaded well inside the 60 s limit |
| 500 discovered devices | Inventory and summary stay correct |
| BACnet fuzz (20k direct + 5k UDP datagrams) | Receive loop survived, memory growth under 5 MB, a normal ReadProperty worked afterwards |
| Modbus scan, gateway with 400 ms latency, 2 s timeout | Before: 0 units found in 0.25 s. After: [1, 5] found. |
| Modbus scan, 32-wide, against the slave simulator | Before: 23 of 25 units found (dropped SYNs). After: 25 of 25. |
| Modbus RTU connect through the API | Before: HTTP 502, port left open. After: 200, `/dev/ttyUSB0 @ 19200 8E1`. |
| MS/TP read, RPM and write through the API | Before: TypeError on every call (values blank). After: values returned; write confirmed on the simulated trunk. |
| 10,000-object BACnet controller | First load about 15.9 s (591 RPMs), second load 6.2 s from the object-list cache. The simulator takes 29 ms per RPM, so the load is bound by the device, not by bacpro. |
| 297-object site profile, 3-device demo | About 0.02 s to load. |

## 3. Non-safety defects fixed

| Severity | IDs |
|---|---|
| High | D-07 (stale MBAP reply returned as the current value, no reconnect), D-08 (writes retried, echo not checked), D-10 (BACnet error codes mislabelled: a write-access-denied was shown as invalid-data-type), D-19 (unnamed write on a shared router address) |
| Medium | D-11 (simulator error PDUs non-standard), D-12 / D-13 (listeners on 0.0.0.0), D-14 (HTTP 500 on bad input) |
| Low | D-15 (wildcard instance 4194303 as target), D-16 (RTU t3.5 floor), D-17 (simulator EBADF on stop) |
| High (round 2) | D-22 (BOOLEAN encoding: FALSE read as TRUE), D-23 (segmentation never offered), D-28 (MS/TP frame format), D-29 (MS/TP API calls all failed), D-30 (MS/TP master token discipline), D-34 (Modbus scan misreported units), D-35 (RTU connect always 502) |
| Medium (round 2) | D-24 (Error walked the ladder; loose reply matching), D-25 (tag and integer limits), D-27 (stale values shown as fresh), D-31 (MS/TP headers), D-33 (simulator backlog), D-36 (RTU Device ID), D-37 (malformed Modbus replies trusted), D-39 (object type table), D-41 (same-site guard) |
| Low (round 2) | D-26 (property id over 255), D-32 (MS/TP connect validation), D-38 (unit 255, 8N2, slave rules), D-40 (binary state texts, MSO select), D-42 (Escape left the device) |

## 4. Open risks

These were not changed, either deliberately or because they need a decision or hardware.

1. **Modbus "Scan units" sweep concurrency.** It runs 32 units in flight. Since D-34, the probe waits the whole timeout and units whose connection a gateway refuses are re-asked one at a time, so false "absent" results are gone. A small TCP→RTU gateway on a 9600-baud bus will still queue 32 requests and may upset other masters on that bus. Recommend serialising per gateway, or a gateway mode. Not changed because it is a design choice.
2. **BACnet client socket binds 0.0.0.0:47808.** It needs this to receive broadcast I-Am. The port is fixed (BN-07). It will clash with another BACnet tool or a soft-controller on the same PC.
3. **The HTTP API has no authentication.** It relies on the loopback bind and the Origin/CSRF guard (`test_cross_site_write_refused`). Any local process can still write.
4. **Write with no priority falls through to the device's default (usually P16).** This is allowed by the standard. The console always sends an explicit priority, so only direct API callers hit it.
5. **`ModbusTcpSlave` default host is 0.0.0.0** when used as a library. The API always passes 127.0.0.1.
6. **CI** now runs everything (`.github/workflows/tests.yml`, Ubuntu): the legacy checks plus the pytest suite on every PR and push to `main`, with `BACPRO_REQUIRE_E2E=1` so the browser checks fail rather than skip if Playwright is missing. The Windows build workflow is unchanged and still runs no tests, so Windows-specific behaviour (serial port names, the packaged exe) is not covered by CI.
7. **Not supported** (absence verified; recorded as gaps for a commissioning tool):
   - COV
   - ReadRange / trend logs
   - WPM
   - Who-Has
   - TimeSync
   - DCC / Reinitialize
   - Modbus FC23
   - BADC/DCBA byte orders, FLOAT64 and INT64
   - scaling and bit extraction
   - XLSX export
8. **A dead duplicate `client.py` sits at the repo root.** It is unused and not imported, and it still holds the pre-audit transaction code. Remove it to avoid confusion. It was left in place because deleting files is the owner's call.
9. **Real RS-485 timing** (turnaround, biasing, echo) is untested without hardware.
   * **MS/TP:** the clause 9 state machine is verified on a simulated shared trunk with several masters, adapter echo, Reply Postponed and lost-token recovery. Electrical timing at 76.8k and 115.2k baud still needs a bench test with a real controller.
   * **Modbus RTU:** the frame gap, CRC and framing are automated.
10. **Simulator invalid-priority error** still uses the old code. This only affects the simulator; the client decodes either code correctly.
11. **Modbus RTU has no local-echo suppression.** An RS-485 adapter that echoes its own transmission back would make every reply look malformed. Most USB adapters do not echo; a few half-duplex ones do. The MS/TP master does drop its own echo (D-30).
12. **The BACnet demo simulator never segments and never aborts an oversized reply.** It declares no-segmentation, so the segmentation paths are verified against bacpypes3 instead (D-23).
13. **Binary Input state texts are not shown.** The drawer reads Active_Text and Inactive_Text together with the priority array, which is fetched only for commandable objects. A BI therefore shows On/Off rather than, say, "Alarm/Normal". This is a display gap only.
14. **Integer, Positive Integer, Large Analog Value and Lighting Output objects are not commandable from the UI.** The API encodes their writes correctly (D-39), but the console's commandable set is AO, AV, BO, BV, MSO and MSV. Adding the others needs a value editor for each datatype.
