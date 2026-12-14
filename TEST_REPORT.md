# bacpro: end-to-end audit test report

* **Scope:** bacpro v1.8.1 (`3c747f7`) audited as a commissioning tool: BACnet/IP, MS/TP, BBMD/FDR, Modbus TCP/RTU, the web console and the HTTP API.
* **Method:** Loopback only. bacpro's own simulators, bacpypes3 0.1.1 and pymodbus 3.16.3 were used as reference stacks, plus scripted misbehaving Modbus slaves and headless Chromium for the UI. No live network or real controller was touched.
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

Eight **Critical-Safety** defects were found. All are fixed, with a regression test that failed before the fix.

| ID | What could happen on site | Fix |
|---|---|---|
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
| Legacy self-checks (10 scripts: protocol, mstp, bbmd, modbus, modbus_api, discovery, inventory, routing, points, ui) | 729 | 729 | 0 | 0 |
| pytest audit suite (`tests/`) | 143 | 143 | 0 | 0 |
| **Total** | **872** | **872** | **0** | **0** |

Before the fixes, the new audit suite failed **75 of 141** cases on the v1.8.1 baseline. The legacy self-checks passed 729/729, which is why these defects had gone unnoticed.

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

### Measurements (loopback, container)

| Measurement | Result |
|---|---|
| Modbus sweep, units 1–247 | 2.05 s. Found [1, 5, 200]. 988 PDUs, about 483 req/s offered, at most 32 units in flight. |
| 200 sequential 125-register reads | 0.02 s, one request in flight |
| 10,000-point BACnet device | Object list and values loaded well inside the 60 s limit |
| 500 discovered devices | Inventory and summary stay correct |
| BACnet fuzz (20k direct + 5k UDP datagrams) | Receive loop survived, memory growth under 5 MB, a normal ReadProperty worked afterwards |

## 3. Non-safety defects fixed

| Severity | IDs |
|---|---|
| High | D-07 (stale MBAP reply returned as the current value, no reconnect), D-08 (writes retried, echo not checked), D-10 (BACnet error codes mislabelled: a write-access-denied was shown as invalid-data-type), D-19 (unnamed write on a shared router address) |
| Medium | D-11 (simulator error PDUs non-standard), D-12 / D-13 (listeners on 0.0.0.0), D-14 (HTTP 500 on bad input) |
| Low | D-15 (wildcard instance 4194303 as target), D-16 (RTU t3.5 floor), D-17 (simulator EBADF on stop) |

## 4. Open risks

These were not changed, either deliberately or because they need a decision or hardware.

1. **Modbus "Scan units" sweep concurrency.** It runs 32 units in flight at about 480 req/s offered. A small TCP→RTU gateway on a 9600-baud bus will queue or drop requests, and may raise false "no response" results or upset other masters. Recommend serialising per gateway, or throttling for gateways. Not changed because it is a design choice.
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
8. **A dead duplicate `client.py` sits at the repo root.** It is unused and not imported. Remove it to avoid confusion.
9. **Real RS-485 timing** (turnaround, biasing, echo) is untested without hardware. Only the frame-gap arithmetic and CRC are automated.
10. **Simulator invalid-priority error** still uses the old code. This only affects the simulator; the client decodes either code correctly.
