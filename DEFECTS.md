# bacpro: defect log (end-to-end audit, December 2026)

Baseline: `3c747f7` (v1.8.1). Every defect below was reproduced against the loopback simulators only. Each one has an automated test that failed before its fix and passes after it. Severity scale: **Critical-Safety** (the tool can change the wrong plant, the wrong slot or the wrong value, or bypass a guard), **High**, **Medium**, **Low**.

Summary: **19 defects**. 8 Critical-Safety, 4 High, 4 Medium, 3 Low. **All 19 are fixed** on branch `test/e2e-audit`, one commit per fix (D-04/05/06 and D-07/08 share a commit because each set has one root cause). Open risks that were not changed are in [TEST_REPORT.md](TEST_REPORT.md#4-open-risks).

| ID | Severity | Title | Status / commit |
|---|---|---|---|
| D-18 | **Critical-Safety** | A write to a routed device could land on the router's own object | Fixed `5e3baff` |
| D-01 | **Critical-Safety** | Relinquish released higher-priority (incl. life-safety) slots; blind NULL ×16 | Fixed `892066e` |
| D-03 | **Critical-Safety** | BACnet write confirmation could be switched off and did not name the target | Fixed `124c956` |
| D-09 | **Critical-Safety** | Modbus writes had no confirmation; a double-click wrote twice | Fixed `5a08500` |
| D-04 | **Critical-Safety** | Modbus unit id masked to 8 bits (unit 300 → unit 44); broadcast unit 0 accepted | Fixed `cfe49cf` |
| D-05 | **Critical-Safety** | Modbus write address masked to 16 bits (70000 → register 4464) | Fixed `cfe49cf` |
| D-06 | **Critical-Safety** | Modbus register value wrapped (u16 70000 → 4464, -1 → 65535) | Fixed `cfe49cf` |
| D-02 | **Critical-Safety** | Priority 1–2 (life safety) written with no extra guard; default priority could be 1 | Fixed `87e5fbd` |
| D-07 | High | Modbus TCP ignored the MBAP transaction id; a late reply became the next read's value; no reconnect | Fixed `49991ea` |
| D-08 | High | Modbus writes retried after a timeout; write echo and reply unit/function not checked | Fixed `49991ea` |
| D-10 | High | BACnet error codes mislabelled against ASHRAE 135 (9 and 40 swapped, among others); aborts not decoded; MS/TP errors opaque | Fixed `b2234d5` |
| D-19 | High | `/api/write` without a device instance on a shared router address went to "whichever answered last" | Fixed `fb5f16c` |
| D-11 | Medium | Demo simulator (the test oracle) sent non-standard error codes and accepted invalid multistate values | Fixed `359d29d` |
| D-12 | Medium | Demo simulator (fake devices and a fake BBMD) bound to all NICs | Fixed `eea77a7` |
| D-13 | Medium | `python server.py` served the unauthenticated write API on 0.0.0.0 | Fixed `3a1ae61` |
| D-14 | Medium | Malformed API input (TTL, ports, baud, MAC, timeout, units) caused HTTP 500 | Fixed `21dfe93` |
| D-15 | Low | Wildcard instance 4194303 accepted as a target device | Fixed `c1f13d1` |
| D-16 | Low | RTU t3.5 gap below the 1.75 ms floor above 19200 baud | Fixed `0106147` |
| D-17 | Low | Modbus TCP simulator thread raised EBADF when stopped mid-accept | Fixed `d17c239` |

---

## Critical-Safety

### D-18: A write to a routed device could land on the router's own object
* **Standard:** ASHRAE 135 clause 6.2.2. A message for a remote network must carry DNET/DADR.
* **Steps:**
  1. Set up a BACnet router that is also a controller, with its own AO 1 and devices 7001–7003 on network 100 behind it.
  2. Write AO 1 PV on device 7002 while the downstream segment is slow or silent.
* **Observed:** The routed rung timed out. `_transact` then walked the route ladder to a **plain unicast to the router's IP**. The router answered as itself and wrote **its own AO 1 = 77.0** (simulator log: device 1001 "ROUTER LOCAL AO 1"). The API reported **success**. The bad rung was pinned as the route for 7002, so later reads of "7002" returned the router's data.
* **Root cause:** `BacnetClient._send_plan` always appended bare-unicast rungs after the routed ones, and pinned any rung that answered.
* **Fix:** A device learned behind a router (`snet`/`sadr`, not BBMD-relayed) is only addressed with DNET/DADR. A non-routed winner is never pinned for it. A legacy check in `test_routing.py` asserted the unsafe fallback; it has been inverted.
* **Test:** `tests/test_bacnet_audit.py::test_routed_write_never_falls_back_to_router`

### D-01: Relinquish released higher-priority slots
* **Standard:** 135 clause 19.2 and Table 19-1. P1/P2 are life safety, P5 critical equipment, P6 minimum on/off.
* **Steps:**
  1. Hold AO 101 at P1=10, P5=55, P8=20 and P16=30.
  2. Press Relinquish at P8 with the default settings.
* **Observed:** Cleared `[1, 8]` (later `[1, 5, 8, 16]`). The life-safety command was released. When the priority array could not be read, NULL was written to **all 16 slots**. `write_relinquish_all` defaulted to on.
* **Root cause:** `api_write` collected every occupied slot with no lower bound, and used `range(1, 17)` as the fallback.
* **Fix:** Only release occupied slots **≥ the selected priority**. If the array is unreadable, release only the selected slot. The option defaults to off.
* **Tests:** `test_relinquish_all_spares_higher_priorities`, `test_relinquish_all_without_array_is_single_slot`, `test_relinquish_all_default_off`

### D-02: Life-safety priorities unguarded
* **Standard:** 135 Table 19-1.
* **Steps:** POST `/api/write` with `priority: 1`, or set Settings → Default priority = 1.
* **Observed:** Accepted like any other priority. Every manual command could become a life-safety override.
* **Fix:** The server refuses priority 1–2 (write or relinquish) unless `confirm_life_safety: true` is sent. The console asks a second, explicit question first. The default-priority setting is limited to 3–16.
* **Tests:** `test_life_safety_priority_needs_ack`, `test_default_priority_never_life_safety`

### D-03: BACnet write confirmation bypassable and incomplete
* **Steps:**
  1. Settings → Writes → turn off "Ask before writing".
  2. Write a value.
* **Observed:** The write was sent with no dialog (e2e: audit 1 → 2 entries). With the dialog on, it named only the point, value and priority. It did not name the controller, instance or address, so a wrong-target write looked identical to a correct one.
* **Fix:** The confirmation is mandatory. The toggle is removed, and `write_confirm` is pinned to true in settings. The dialog names the controller, device instance, address, object, point, value and priority. A relinquish lists the exact slots. An in-flight guard prevents duplicate submits.
* **Tests:** `tests/test_ui_audit.py::test_ui_e2e[UI-01…, UI-02…, UI-03…, UI-05…]` (headless Chromium)

### D-09: Modbus writes had no confirmation
* **Steps:**
  1. Modbus → connect → Write register 12 = 4321.
  2. Double-click Write.
* **Observed:** Written immediately (184 → 4321) with no dialog. A double-click produced **2** writes.
* **Fix:**
  - A mandatory dialog names the host:port or serial port, the unit, the 0-based address with its Modicon reference, the value and the format.
  - An in-flight guard and a disabled button allow one write per click.
  - Address fields are labelled "0-based".
  - The help text said 40001 was address 100; it is address 0. This is corrected.
* **Standard:** MB-AP 4.4, the data model and addressing.
* **Tests:** `test_ui_e2e[UI-04…, UI-05 Modbus…]`, `test_modbus_address_convention_text`

### D-04: Modbus unit id masked; broadcast accepted
* **Standard:** MB-SL clause 2.2. 0 is broadcast, 1–247 are slaves, 248–255 are reserved.
* **Steps:** `POST /api/modbus/write {"unit":300,"address":5,"value":111}`
* **Observed:** `{"ok":true,"unit":300}`, but the write went to **unit 44** (`300 & 0xFF`). Unit 0 was accepted, timed out, and was retried, so the broadcast was sent twice.
* **Root cause:** `ModbusMaster._exchange_pdu` and the codec masked with `& 0xFF`. The API did not validate the per-request unit.
* **Fix:** The API accepts 1–247 only and refuses 0 with a broadcast explanation. The codec raises on anything outside 0–255 instead of masking it.
* **Tests:** `test_unit_id_validation[*]`, `test_unit_300_never_reaches_unit_44`

### D-05: Modbus write address masked
* **Standard:** MB-AP 4.4 and 6.x. The address is 0x0000–0xFFFF.
* **Observed:** Address `70000` was sent as register **4464**, and `-1` as **65535**. Only the bounds check in the simulator stopped it; a real device would have been written.
* **Fix:** The API validates 0–65535 and checks that address + quantity − 1 ≤ 65535. `codec._check_span` raises.
* **Tests:** `test_write_address_not_masked[*]`, `test_write_block_must_fit_address_space`

### D-06: Modbus register value wrapped
* **Observed:** u16 `70000` was written as `4464` and `-1` as `65535`. i16 `40000` gave a raw struct error (500). `1.5` was silently truncated.
* **Fix:** `codec.parse_value` range-checks every value against its data type (u16/i16/u32/i32/f32, hex, bin). The API returns a 400 naming the problem. Multi-register 32-bit formats now encode every value given.
* **Tests:** `test_register_value_range[*]`, `test_multi_register_value_range[*]`, `test_valid_writes_still_work`

## High

### D-07: MBAP transaction id ignored; no reconnect
* **Standard:** MB-TCP clause 3.1.3 (transaction identifier) and clause 4.3 (connection management).
* **Steps:**
  1. Slave answers request 1 after the timeout.
  2. Issue request 2.
* **Observed:** Request 2 returned **1111** (request 1's late reply) instead of 2222. After the slave closed the socket, every request failed until the operator reconnected by hand.
* **Fix:** `TcpTransport.exchange` discards frames whose transaction id does not match the request. Any failure closes the socket, and the next call reconnects.
* **Tests:** `test_stale_reply_discarded`, `test_reconnect_after_drop`

### D-08: Writes retried; replies not checked
* **Standard:** MB-AP clauses 6.5, 6.6, 6.11 and 6.12 (echo formats).
* **Observed:**
  - A write whose reply was lost was sent **twice** (`retries=1`).
  - A reply from another unit or function was accepted.
  - A corrupted write echo was accepted.
  - A short read was silently truncated.
* **Fix:** Writes are sent once. The echo is compared with the request. Reply unit and function must match. Reads must return the requested quantity.
* **Tests:** `test_write_not_retried`, `test_write_echo_verified`, `test_mismatched_response_rejected[*]`

### D-10: BACnet error decoding wrong against the standard
* **Standard:**
  - 135 clause 21: BACnetErrorClass, BACnetErrorCode, BACnetRejectReason, BACnetAbortReason
  - 135 clauses 20.1.7–20.1.9 (Error, Reject and Abort PDUs)
* **Observed:**
  - `ERROR_CODES[9]` = "write access denied" (it is invalid-data-type)
  - `[40]` = "invalid data type" (it is write-access-denied)
  - `[42]` = "invalid configuration data" (it is invalid-array-index)
  - `[45]` = "invalid priority" (it is optional-functionality-not-supported)
  - `[51]` = "invalid array index" (it is abort-buffer-overflow)
  - Reject codes 10–25 were not reject reasons.
  - Abort reasons were not decoded.
  - The error class was shown as a number.
  - MS/TP showed "write rejected (APDU 0x50)".
  - A real controller's write-access-denied appeared as a data-type error.
* **Fix:** `bacnet/errors.py` holds the full enumerations, generated from bacpypes3. Messages read like "write-access-denied (class property, code 40)" on IP and MS/TP.
* **Tests:** `test_error_code_table_matches_standard[*]`, `test_error_codes_against_bacpypes3`, `test_reject_and_abort_reasons`, `test_mstp_error_plain_language`

### D-19: Unnamed write on a shared router address
* **Observed:** With a router and 6 devices answering from one IP:port, `/api/write` without `device_instance` returned 200 and wrote to whichever device had answered last.
* **Fix:** The write is refused with a 400 asking for `device_instance` when more than one device shares the address.
* **Test:** `test_write_to_shared_router_address_needs_device`

## Medium

### D-11: Simulator answered errors non-standardly
* **Observed:**
  - write-access-denied was sent as code 9.
  - A missing object returned unknown-property.
  - The Error-PDU had an object id and property before BACnet-Error.
  - RPM access errors used context tags.
  - MSO/MSV writes of 0 or above Number_Of_States were accepted.
* **Impact:** The oracle agreed with D-10, so the suite could not catch it.
* **Fix:** The simulator now follows 135 clauses 15.5.1.3.1, 20.1.7 and 12.18–12.20.
* **Tests:** `test_unknown_object_vs_property`, `test_multistate_one_based`, `test_error_codes_plain_language`

### D-12: Demo simulator bound to all NICs
* **Observed:** `0.0.0.0:47809`. Fake AHU/VAV/chiller devices and a fake BBMD were reachable from the site LAN during a demo.
* **Fix:** Binds `127.0.0.1` by default (`host=` is kept for lab use).
* **Test:** `test_demo_simulator_loopback_only`

### D-13: `server.py` direct run on 0.0.0.0
* **Fix:** It now binds `127.0.0.1`, matching `run.py`.
* **Test:** `test_server_main_binds_loopback`

### D-14: HTTP 500 on malformed input
* **Observed:** `ttl:"x"`, `ttl:70000`, `port:"x"`, `baud:"fast"`, `mac:"x"`, `timeout:"slow"` and `units:"a,b"` each produced an unhandled ValueError (500).
* **Fix:** Range-checked fields return a 400 with a message: TTL 1–65535 (J.5.2.1), MS/TP max-master 1–127, parity N/E/O, and so on.
* **Tests:** `test_bbmd_ttl_validation`, `test_api_bad_input_never_500`

## Low

### D-15: Wildcard instance 4194303 accepted as a target device
* **Standard:** 135 clause 12.11.1.
* **Fix:** `_device_arg` caps at 4194302.
* **Test:** `test_device_arg_bounds`

### D-16: RTU t3.5 below the 1.75 ms floor above 19200 baud
* **Standard:** MB-SL clause 2.5.1.1.
* **Fix:** `RtuTransport._gap_for` uses 1.75 ms above 19200 baud.
* **Test:** `test_rtu_frame_gap[*]`

### D-17: Simulator worker raised EBADF on stop
* **Fix:** `settimeout` moved inside the try.
* **Seen as:** pytest thread warnings.
