# bacpro: defect log (end-to-end audit, December 2026)

Baseline: `3c747f7` (v1.8.1). Every defect below was reproduced against the loopback simulators only. Each one has an automated test that failed before its fix and passes after it. Severity scale: **Critical-Safety** (the tool can change the wrong plant, the wrong slot or the wrong value, or bypass a guard), **High**, **Medium**, **Low**.

Summary: **42 defects**. 10 Critical-Safety, 11 High, 13 Medium, 8 Low. **All 42 are fixed.** Open risks that were not changed are in [TEST_REPORT.md](TEST_REPORT.md#4-open-risks).

* **Round 1 (D-01 to D-19): write safety.** Fixed on branch `test/e2e-audit` with one commit per fix (D-04/05/06 and D-07/08 share a commit because each set has one root cause). Merged.
* **Round 2 (D-20 to D-42): protocol conformance and UI.** BACnet clause 20 encoding, the transaction layer, MS/TP clause 9, Modbus MB-AP / MB-TCP / MB-SL, and a screen-by-screen UI walkthrough. Fixed on branch `claude/elegant-hypatia-kv9swm`, one commit per protocol layer.
  * The commit subjects name the defect IDs.
  * Every fix is checked against an independent stack (bacpypes3 0.2.0, pymodbus 3.16.3) or a published test vector.

| ID | Severity | Title | Status / commit |
|---|---|---|---|
| D-20 | **Critical-Safety** | A write to a device learned through a BBMD was unicast to the BBMD, which wrote its own object | Fixed `f8172e3` |
| D-21 | **Critical-Safety** | A slow device's write was re-sent to host:47808, a different BACnet node | Fixed `f8172e3` |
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
| D-28 | High | MS/TP frames unreadable by any standard device (Length counted the CRC; zero-length frames carried a data CRC) | Fixed `b5533a4` |
| D-29 | High | Every MS/TP read, RPM and write from the app raised TypeError (`device=` refused) | Fixed `b5533a4` |
| D-30 | High | MS/TP master generated a second token on a working trunk, held the token 3 s, answered frames for other nodes | Fixed `b5533a4` |
| D-35 | High | Every Modbus RTU connect returned HTTP 502 and left the serial port open | Fixed `dc6552a` |
| D-34 | High | Modbus unit scan gave up after 250 ms whatever the timeout; serial sweep took ~17 min; refused units reported absent | Fixed `dc6552a` |
| D-22 | High | Application BOOLEAN encoded with a contents octet: FALSE read as TRUE, RPM replies desynchronised | Fixed `792e771` |
| D-23 | High | Segmented-Response-Accepted never set: large object lists and wide RPMs aborted | Fixed `f8172e3` |
| D-11 | Medium | Demo simulator (the test oracle) sent non-standard error codes and accepted invalid multistate values | Fixed `359d29d` |
| D-12 | Medium | Demo simulator (fake devices and a fake BBMD) bound to all NICs | Fixed `eea77a7` |
| D-13 | Medium | `python server.py` served the unauthenticated write API on 0.0.0.0 | Fixed `3a1ae61` |
| D-14 | Medium | Malformed API input (TTL, ports, baud, MAC, timeout, units) caused HTTP 500 | Fixed `21dfe93` |
| D-24 | Medium | An Error-PDU walked the route ladder (refused write re-sent per rung); replies matched on invoke ID only | Fixed `f8172e3` |
| D-25 | Medium | Extended tag numbers unsupported; integers masked to 32 bits; unspecified DATE read as 2155 | Fixed `792e771` |
| D-27 | Medium | An offline device's fast poll reported timed-out values as fresh | Fixed `2f32484` |
| D-31 | Medium | MS/TP ranged Who-Is sent object ids as limits; no expecting-reply bit; 1476-octet APDU advertised on MS/TP | Fixed `b5533a4` |
| D-33 | Medium | Modbus slave simulator backlog of 8 dropped connections during a 32-wide scan | Fixed `dc6552a` |
| D-36 | Medium | Read Device Identification (FC 43/14) always failed over RTU; More Follows ignored | Fixed `dc6552a` |
| D-37 | Medium | Wrong Modbus byte count trimmed and shown; foreign MBAP protocol id or absurd length trusted | Fixed `dc6552a` |
| D-39 | Medium | Object types 34–64 named wrongly or missing; value objects written with a guessed datatype | Fixed `4b00db7` |
| D-41 | Medium | Forged-request guard let `Sec-Fetch-Site: same-site` start a scan from another localhost port | Fixed `4b00db7` |
| D-15 | Low | Wildcard instance 4194303 accepted as a target device | Fixed `c1f13d1` |
| D-16 | Low | RTU t3.5 gap below the 1.75 ms floor above 19200 baud | Fixed `0106147` |
| D-17 | Low | Modbus TCP simulator thread raised EBADF when stopped mid-accept | Fixed `d17c239` |
| D-26 | Low | ReadProperty-ACK decoder read one octet of the property id (ids above 255 mislabelled) | Fixed `f8172e3` |
| D-32 | Low | MS/TP connect accepted non-standard baud rates and a MAC above Max Master; UI status fields blank | Fixed `b5533a4` |
| D-38 | Low | TCP unit 255 refused; no 8N2 framing; slave simulator broke MB-AP exception order and answered broadcasts | Fixed `dc6552a` |
| D-40 | Low | Binary points ignored the device's Active_Text / Inactive_Text; MSO offered a bare number box | Fixed `4b00db7`, `efa36b8` |
| D-42 | Low | One Escape both closed the point drawer and left the controller | Fixed `efa36b8` |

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

---

# Round 2: protocol conformance and UI (D-20 to D-42)

Method: each protocol layer was read against its clause, then driven against an independent stack.
* BACnet encoding: bacpypes3 0.2.0 encodes and decodes the same values.
* Modbus: pymodbus 3.16.3 runs as both server and client.
* MS/TP: the Annex G test vector plus a shared simulated trunk with several masters.
* UI: headless Chromium against the running console.

The new suites are listed below. Each fails on the code before its fix:
* `tests/test_conformance_audit.py`: 24 of 43 cases fail on the old code.
* `tests/test_mstp_conformance.py`: 17 of the 22 link-layer tests fail on the old code.
* `tests/test_modbus_conformance.py`: 24 of 27 fail on the old code.
* `tests/test_server_audit.py`.
* `tests/e2e/ui_polish.js`: P1–P3 fail on the old front end, and then the harness aborts.

## Critical-Safety

### D-20: A write to a device learned through a BBMD landed on the BBMD
* **Standard:** 135 Annex J.4.5. A BBMD relays broadcasts only. A Forwarded-NPDU's originating address is the device's own B/IP address.
* **Steps:** Set up a BBMD that is also a controller with AV 101. Discover a device through it (Forwarded-NPDU). Write AV 101 on that device.
* **Observed:** The first rung unicast the write to the **BBMD's** address. The BBMD wrote **its own AV 101**, and bacpro reported success.
* **Root cause:** The route ladder treated the relaying BBMD as a path to the device.
* **Fix:** A relayed device is reached at its own B/IP address. A relayed device behind a router is reached only with DNET/DADR.
* **Tests:**
  * `test_conformance_audit::test_bbmd_relayed_write_never_lands_on_the_bbmd`
  * `test_conformance_audit::test_bbmd_relayed_routed_device_never_bare_unicast`

### D-21: A slow device's write was re-sent to a different BACnet node
* **Standard:** 135 Annex J.1. A B/IP address is IP **and** port, so host:47809 and host:47808 are different nodes.
* **Steps:** Run a device on host:P (not 47808) that answers slowly. Write to it.
* **Observed:** When the first rung timed out, the ladder re-sent the write to host:47808, a different node. A slow device's write landed on **both**. A lost write reply was re-sent.
* **Fix:**
  * Every rung reaches the same device; only the source socket varies.
  * A write is sent **once**, on a proven route. With no pinned route, a ReadProperty of the target's Object_Name finds one first. If that probe goes unanswered, nothing is written.
  * A lost write reply is never re-sent.
* **Tests:**
  * `test_conformance_audit::test_write_never_redirected_to_another_port`
  * `test_conformance_audit::test_unanswered_probe_means_nothing_written`

## High

### D-22: Application BOOLEAN encoded with a contents octet
* **Standard:** 135 20.2.3. An application-tagged BOOLEAN carries its value in the L/V/T field with no contents octet: TRUE is `0x11` and FALSE is `0x10`.
* **Observed:**
  * bacpro sent `0x11 0x01` and decoded the **next** octet as the value. A real device's `Out_Of_Service = FALSE` therefore read as TRUE.
  * An RPM reply with two booleans desynchronised ("Malformed ComplexACK").
  * The demo simulator's I-Am had the same error. It decoded only because the decoder was wrong in the same way.
* **Fix:** The encoder and decoder follow 20.2.3. The simulator I-Am is the 16.9.2 form. The legacy check that expected `max_apdu == 5` now expects 1476.
* **Tests:**
  * `test_conformance_audit::test_application_boolean_wire_format`
  * `test_conformance_audit::test_boolean_property_against_bacpypes3`
  * `test_conformance_audit::test_write_value_boolean_is_not_null`

### D-23: Segmentation never offered
* **Standard:** 135 5.4.4, 20.1.2 and 20.1.5.
* **Observed:** The Segmented-Response-Accepted bit was never set. Every conformant device therefore aborted a whole Object_List or a wide RPM with *segmentation-not-supported*.
* **Fix:**
  * Requests set SA, 64 segments and 1476 octets.
  * The receiver strips the service-ACK choice from each segment and stops at the segment with MOR clear (more-follows off).
  * The receiver grants windows of up to 16 segments, sends a negative SegmentACK for an out-of-order segment and wraps sequence numbers past 255.
  * SegmentACKs leave from the request's socket with the request's DNET/DADR.
  * A 3,003-object list from bacpypes3 now arrives in one transaction.
* **Tests:**
  * `test_confirmed_requests_accept_segmented_replies`
  * `test_whole_object_list_segmented_from_bacpypes3`
  * `test_wide_rpm_segmented_from_bacpypes3`
  * `test_segment_acks_follow_the_request_route`
  * `test_segment_window_and_out_of_order_nak`
  * `test_segment_sequence_wraps_past_255`

### D-28: MS/TP frames unreadable by any standard device
* **Standard:** 135 9.3 and Annex G.
  * The frame is `55 FF type dest src len_hi len_lo hcrc`, followed by data and a CRC-16 sent LSB first, but only if Length > 0.
  * Length counts **data only**. The maximum is 501 octets.
* **Observed:** Length included the 2-octet data CRC, and every zero-length frame still carried a data CRC. A Token was 10 octets instead of 8, so no standard device could parse a single frame. The legacy test vector asserted the wrong header CRC.
* **Fix:**
  * `build_frame` and `parse_frame` were rewritten. A bad header CRC resynchronises at the next octet, and an oversize frame is skipped whole.
  * Tframe_abort (100 ms) discards half-received frames.
  * The legacy vector is replaced by Annex G's `55 FF 00 10 05 00 00 8C`.
* **Tests:**
  * `test_mstp_conformance::test_token_frame_matches_standard_vector`
  * `test_length_counts_data_only_and_crc_is_lsb_first`
  * `test_zero_length_frames_have_no_data_crc`
  * `test_back_to_back_frames_parse_independently`
  * `test_bad_header_crc_resynchronises`
  * `test_oversize_frame_skipped_whole`
  * `test_build_frame_refuses_more_than_501_octets`
  * `test_frame_abort_discards_half_frame`

### D-29: Every MS/TP read, RPM and write from the app raised TypeError
* **Steps:** Connect MS/TP, then read, RPM or write any point through the API.
* **Observed:** `server.py` passes `device=` to every `MstpClient` call, and `MstpClient` did not accept it. Every link read, RPM and write raised TypeError. `safe_read` hid the error as "no value", so MS/TP points silently showed blanks.
* **Fix:** `MstpClient` methods accept `device`. The server path is covered end to end: discover, load and write over a simulated trunk.
* **Tests:**
  * `test_mstp_conformance::test_server_reads_writes_and_rpm_over_mstp`
  * `test_mstp_conformance::test_mstp_discover_load_and_write_through_the_api`

### D-30: MS/TP master node broke the trunk's token discipline
* **Standard:** 135 9.5.6, the master node state machine.
* **Observed:**
  * bacpro presumed the token lost whenever it had not been passed one for 0.6 s. On a working trunk it therefore **generated a second token**.
  * It held the token for up to 3 s waiting for a reply. Treply_timeout is 300 ms.
  * It acted on frames addressed to other nodes.
  * It had no Reply Postponed handling.
* **Fix:** The master is now the 9.5.6 state machine (IDLE, USE_TOKEN, WAIT_FOR_REPLY, DONE_WITH_TOKEN, PASS_TOKEN, POLL_FOR_MASTER, NO_TOKEN):
  * Lost token is declared only after Tno_token of wire silence plus Tslot × MAC.
  * Treply_timeout is 300 ms. A Tusage_timeout retry precedes the successor search.
  * Poll For Master runs only across the gap between this node and its successor, every Npoll tokens.
  * Sole-master operation works.
  * The node ignores its own adapter echo.
  * A confirmed request addressed to bacpro gets a Reject at once.
* **Tests (`test_mstp_conformance`):**
  * `test_never_generates_a_token_while_others_pass_it`
  * `test_lost_token_is_regenerated_after_silence`
  * `test_token_released_after_reply_timeout`
  * `test_reply_postponed_answer_is_delivered`
  * `test_frames_for_other_nodes_are_not_answered`
  * `test_confirmed_request_to_us_is_rejected_at_once`
  * `test_reply_must_come_from_the_node_asked`
  * `test_answers_poll_for_master_and_joins_ring`
  * `test_adapter_echo_does_not_confuse_the_master`
  * `test_sole_master_still_sends_requests`

### D-34: Modbus unit scan misreported live units
* **Standard:** MB-TCP 4.3 (gateway behaviour); MB-SL 2.5.
* **Observed:**
  * The pipelined TCP probe gave up after 250 ms without a byte, whatever timeout was set. With a 2 s timeout, a gateway answering in 400 ms read as **absent**: 0 units found instead of [1, 5].
  * The serial sweep ignored the probe timeout and retried. A quiet 247-unit line took about **17 minutes**.
  * The probe function and address chosen in the UI were ignored.
  * Units whose connection the gateway refused were reported absent. Many gateways allow only 2–8 sockets.
* **Fix:**
  * The probe waits the whole timeout.
  * Serial probes ask once, with the probe timeout.
  * The operator's probe register is sent.
  * Refused units are re-asked one at a time on the master's own connection.
  * Scan inputs are validated: unit range, function 1–4, address, count, and timeout 0.05–5 s.
* **Tests (`test_modbus_conformance`):**
  * `test_scan_waits_the_whole_timeout_for_a_slow_gateway`
  * `test_scan_uses_the_operators_probe_register`
  * `test_scan_retries_units_whose_connection_was_refused`
  * `test_rtu_scan_uses_the_probe_timeout_and_asks_once`
  * `test_scan_rejects_bad_probe_settings`

### D-35: Every Modbus RTU connect returned HTTP 502
* **Steps:** POST `/api/modbus/connect` with `mode: rtu`.
* **Observed:** HTTP 502 `'RtuTransport' object has no attribute 'parity'`, and the serial port was left open.
* **Fix:** The transport stores its framing (parity, stop bits, data bits) and reports it, for example `/dev/ttyUSB0 @ 19200 8E1`. A failed connect closes the port.
* **Test:** `test_modbus_conformance::test_rtu_connect_through_the_api`

## Medium

### D-24: An Error-PDU walked the route ladder
* **Standard:** 135 Clause 5.4. Any reply (ACK, Error, Reject or Abort) ends the confirmed transaction.
* **Observed:**
  * A refused write was **re-sent once per rung**, and every unknown-property cost one round trip per rung.
  * Replies were matched on invoke ID alone. A late reply for a reused invoke ID could become **another device's value**.
* **Fix:** Any answer ends the transaction. Replies are matched on peer address, routing (SNET/SADR), service and invoke ID. Rungs whose share of the timeout runs out keep listening until the deadline.
* **Tests:**
  * `test_conformance_audit::test_error_pdu_ends_the_transaction`
  * `test_conformance_audit::test_late_reply_from_another_peer_is_ignored`
  * `test_conformance_audit::test_routed_reply_must_carry_the_device_snet`

### D-25: Tag and integer encoding limits
* **Standard:** 135 20.2.1.2 (extended tag numbers), 20.2.4 and 20.2.5 (minimum-octet Unsigned and Signed), 20.2.12 and 20.2.13 (unspecified DATE and TIME octets).
* **Observed:**
  * Tag numbers above 14 could not be encoded or decoded.
  * Integers were masked to 32 bits.
  * A DATE of `X'FF'` decoded as **year 2155**.
* **Fix:**
  * Extended tags work, including on opening and closing tags.
  * Integers use the minimum number of octets, up to 64 bits.
  * A truncated header raises ValueError.
  * `X'FF'` decodes as *unspecified*.
* **Tests:**
  * `test_extended_tag_numbers`
  * `test_truncated_tag_header_is_value_error`
  * `test_unsigned_matches_bacpypes3`
  * `test_signed_matches_bacpypes3`
  * `test_signed_beyond_32_bits_not_wrapped`
  * `test_unspecified_date_and_time`

### D-27: An offline device's fast poll reported timed-out values as fresh
* **Observed:** The "showing last values" flag relied on `device_silent()`, which needs 2 s of silence. Once D-24 made an offline poll give up quickly, the poll finished inside those 2 s and flagged every timed-out value as fresh.
* **Fix:** The flag also asks whether this sweep heard nothing and timed out at least once (`liveness_mark` / `silent_since`).
* **Test:** the legacy `test_points` check "the poll says the values are stale". It failed after D-24 and passes after the fix.

### D-31: MS/TP request headers
* **Standard:**
  * 135 16.10.1: Who-Is limits are context-tagged Unsigned.
  * 6.2.2: confirmed requests set the NPDU expecting-reply bit (0x04).
  * 9.3: the MS/TP maximum is 480 octets per APDU.
* **Observed:**
  * Ranged Who-Is limits were sent as object identifiers, so device 1000 read as 33,555,432.
  * Confirmed requests lacked the expecting-reply bit.
  * The MS/TP client advertised 1476-octet APDUs.
* **Fix:** Limits are sent as Unsigned. Confirmed requests set the expecting-reply bit. Requests advertise max-APDU 480 with segmentation not accepted. MS/TP write timeouts now say the write may have applied, as on BACnet/IP.
* **Tests:**
  * `test_ranged_who_is_uses_unsigned_limits`
  * `test_confirmed_request_npdu_sets_expecting_reply`
  * `test_mstp_client_header_advertises_480_and_no_segmentation`
  * `test_i_am_on_mstp_reports_480`
  * `test_mstp_write_timeout_says_it_may_have_applied`

### D-33: Modbus slave simulator dropped connections
* **Observed:** The simulator listened with a backlog of 8. A 32-wide unit scan overflowed it, the kernel dropped SYNs and live units read as absent: 23 of 25 found. This was also the cause of the fuzz test's intermittent failure.
* **Fix:** The listen backlog is now `SOMAXCONN`. The scan finds 25 of 25.
* **Test:** `test_modbus_conformance::test_simulator_takes_a_burst_of_connections`

### D-36: Read Device Identification failed over RTU
* **Standard:** MB-AP 6.21 (FC 43 / MEI 14). Stream access follows More Follows and Next Object Id.
* **Observed:** The master read a fixed 8-octet reply, and the slave framed the 7-octet request as 8 octets. FC 43 therefore never worked over RTU, and More Follows was ignored on TCP as well.
* **Fix:** The RTU master reads the variable-length reply. Both TCP and RTU follow More Follows, up to 16 requests. The slave streams from the requested object with conformity level 0x82.
* **Tests:**
  * `test_rtu_read_device_identification`
  * `test_device_identification_follows_more_follows`
  * `test_slave_device_id_stream_starts_at_object_id`

### D-37: Malformed Modbus replies trusted
* **Standard:** MB-AP 6.1–6.4 (byte count is ⌈N/8⌉ for bits and 2N for registers); MB-TCP 3.1.3 (protocol id 0, length 2–254).
* **Observed:** A reply whose byte count did not match the request was trimmed and **shown as data**. MBAP replies with a foreign protocol id or an absurd length were parsed.
* **Fix:** Both are refused, and the connection is dropped.
* **Tests:**
  * `test_register_byte_count_must_match_the_request`
  * `test_reply_with_bad_mbap_header_drops_the_connection`

### D-39: Object type table did not match Clause 21
* **Standard:** 135-2020 Clause 21 (BACnetObjectType 0–64); Clause 12 (which objects have Present_Value, and its datatype).
* **Observed:**
  * Types 34–47 were shifted and partly invented. Integer Value showed as "Lift", BitString Value as "Channel" and Access Rights as "Access Zone".
  * Types 48–64 (Network Port, Lighting Output, Channel, Positive Integer Value and others) were missing.
  * The value-object list was built from the wrong table, so bacpro asked Averaging, Structured View and access objects for a Present_Value they do not have.
  * Writes to IV, LAV, PIV and Lighting Output used a guessed Unsigned.
* **Fix:**
  * The type table is corrected to Clause 21.
  * VALUE_TYPES follows Clause 12.
  * Writes use the datatype each object defines: INTEGER for IV, Double for LAV, Unsigned for PIV, REAL for Lighting Output, CharacterString for CSV.
* **Tests (`test_server_audit`):**
  * `test_object_type_names_match_the_standard`
  * `test_value_types_follow_the_object_definitions`
  * `test_write_encodings_for_value_objects_match_bacpypes3`

### D-41: Same-site requests passed the forged-request guard
* **Observed:** A page on another localhost port sends `Sec-Fetch-Site: same-site`, and the guard let it through. An `<img>` GET from that page could start `/api/discover`.
* **Fix:** `cross-site` and `same-site` are both refused. `same-origin`, `none` and requests without the header (curl, scripts) pass, subject to the existing Origin check.
* **Test:** `test_ui_audit::test_other_local_port_cannot_start_a_scan`

## Low

### D-26: ReadProperty-ACK property id read as one octet
* **Observed:** Property identifiers above 255 were mislabelled.
* **Fix:** The decoder reads the full context-tagged Unsigned.
* **Test:** `test_conformance_audit::test_read_property_ack_property_over_255`

### D-32: MS/TP connect validation and status
* **Observed:**
  * `/api/mstp/connect` accepted non-standard baud rates and a MAC address above Max Master.
  * The UI lacked 57600 baud.
  * "Next station" always showed a dash.
  * The baud rate was missing from the connect summary.
* **Fix:**
  * The baud rate must be one of the standard MS/TP rates (135 clause 9.2): 9600, 19200, 38400, 57600, 76800 or 115200. The MAC must be at most Max Master.
  * The UI gains 57600 and shows the next station, the token state, the port and the baud rate.
* **Test:** `test_mstp_conformance::test_mstp_connect_refuses_nonstandard_settings[*]`

### D-38: Modbus addressing and slave rules
* **Standard:**
  * MB-TCP 4.4.1: unit 0xFF addresses a device reached by IP alone.
  * MB-SL 2.5.1: no parity requires 2 stop bits (8N2).
  * MB-AP 7: exception 03 (quantity) is checked before exception 02 (address).
  * MB-SL 2.1: a slave never answers broadcast unit 0.
* **Observed:**
  * TCP unit 255 was refused.
  * The UI offered no 8N2 framing.
  * The slave simulator checked the address before the quantity and crashed on malformed PDUs.
  * It answered non-Modbus MBAP frames and RTU broadcasts.
* **Fix:**
  * TCP accepts unit 255; RTU still refuses it, as a reserved address.
  * The UI framing select offers 8N1, 8E1, 8O1 and 8N2.
  * The slave follows the exception order, answers malformed PDUs with 03, ignores protocol ids other than 0 and stays silent on broadcasts.
* **Tests:**
  * `test_tcp_unit_255_is_the_direct_device_address`
  * `test_rtu_refuses_unit_255`
  * `test_slave_exception_rules[*]`
  * `test_slave_ignores_frames_with_another_protocol_id`
  * `test_rtu_slave_does_not_answer_broadcast`

### D-40: Binary state labels and the MSO command select
* **Standard:** 135 Clause 12, binary object definitions: Active_Text (property 4) and Inactive_Text (property 46), both optional.
* **Observed:**
  * The point drawer labelled every binary state "Active / Inactive" or "On / Off". "Start / Stop" from AHU-1 BO 101 was never shown.
  * Once the texts were read, the live poll replaced the row object every few seconds and the labels fell back.
  * A Multi-state Output offered a bare number box instead of its state list.
* **Fix:**
  * `/api/priority` reads both texts once per opened point, with a short budget, and caches them.
  * The console keeps the texts by point, so the drawer shows "Active (Start)" and the select shows "Active — Start / Inactive — Stop".
  * An MSO gets the state select.
* **Tests:**
  * `test_server_audit::test_binary_point_drawer_carries_device_state_texts`
  * `test_ui_audit::test_ui_polish[UI-P1 *]`

### D-42: One Escape closed the drawer and left the controller
* **Steps:** Open a device, open a point, press Escape.
* **Observed:** Two document-level Escape handlers ran on one key press. The first closed the drawer. The second then saw no drawer and called `backToSummary()`, so the operator was thrown out of the controller.
* **Fix:** One `onEscape` handler takes exactly one step back: the sidebar sheet, else the drawer, else leave the device. It ignores Escape typed into a field.
* **Tests:**
  * `test_ui_audit::test_one_escape_handler`
  * `test_ui_audit::test_ui_polish[UI-P3 *]`

### Walkthrough polish (no defect id; fixed in `efa36b8`, covered by `test_ui_polish`)
* The points table hides the Trend sparkline when the drawer is open or the pane is under 1180 px. Before this, the Status column was pushed out of view (`thRight 1178` vs `wrapRight 1067`).
* The Alarms rail badge kept the previous controller's count after leaving it. It now refreshes on every render.
* Alarm rows show the object badge and a coloured status badge, and clicking one opens the point.
* Count labels are singular for one ("1 device in memory").
* The write confirm shows the raw value after a middle dot. It used to read "Inactive (Stop) (false)".
* The simulator's Max_APDU_Length_Accepted reported 1024 while its I-Am said 1476. Both now say 1476.
