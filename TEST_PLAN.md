# bacpro: end-to-end test plan (BACnet, Modbus, UI, robustness)

Scope: bacpro 1.8.1 (`3c747f7`). The feature inventory and architecture are in [PHASE0_INVENTORY.md](PHASE0_INVENTORY.md).

## Ground rules

* **Loopback only.** Tests use three kinds of simulator:
  - bacpro's own simulators: the BACnet demo/router/BBMD, the MS/TP loopback slave and the Modbus TCP/RTU slave
  - **bacpypes3** as an independent BACnet stack
  - **pymodbus** as an independent Modbus stack

  Nothing is sent to a live network.
* **One command:** `python run_tests.py` runs the legacy script suites and then the pytest audit suite in `tests/`. Use `python run_tests.py --quick` for the pytest suite only.
* **Status values:**
  - **auto**: automated test, named in the last column
  - **legacy**: covered by the existing `test_*.py` scripts
  - **N/S**: not supported by bacpro, so the test checks that the feature is absent and safe
  - **manual**: needs hardware

Safety impact column: **S** = the test guards a write path or something that changes the device state; **–** = read-only.

Standard references:
- **135**: ANSI/ASHRAE 135-2020
- **J**: 135 Annex J (BACnet/IP)
- **MB-AP**: Modbus Application Protocol v1.1b3
- **MB-SL**: Modbus over Serial Line v1.02
- **MB-TCP**: Modbus Messaging on TCP/IP Implementation Guide v1.0b

---

## A. BACnet: discovery and networking

| ID | Feature | Clause | Steps | Expected | Safety | Status / test |
|---|---|---|---|---|---|---|
| BN-01 | Global Who-Is / I-Am | 135 16.10 | Start the simulator and scan | All 3 demo devices are listed with instance, vendor, max-APDU and segmentation decoded | – | legacy `test_protocol`, `test_discovery` |
| BN-02 | Ranged Who-Is encoding | 135 16.10.1 | Ask for `who_is(ranges=[(1000,2500)])` and capture the APDU | `10 08 09 .. 19 ..` with context tags 0 and 1; only devices inside the range answer | – | auto `test_bacnet_audit::test_ranged_who_is_wire_and_filter` |
| BN-03 | Instance limits 0–4194302 | 135 12.11.1, 15.5.1.1.1 | `parse_instance_ranges("0-4194303, 99999999, -5")` | Values clamp into 0–4194302; 4194303 (wildcard) is never sent as a real instance | – | auto `test_instance_range_limits` |
| BN-04 | The API refuses instance 4194303 or more as a device argument | 135 12.11.1 | `_device_arg("4194303")`, `_device_arg("4194304")` | 4194303 is treated as wildcard/None and never used as a write target | S | auto `test_device_arg_bounds` |
| BN-05 | Duplicate device ID detection | 135 12.11.1 (instance unique per internetwork) | Two simulators with the same instance on different ports, then scan | Row status is `conflict`, with both addresses kept | – | legacy `test_inventory` (conflict status) |
| BN-06 | UDP 47808 default, demo 47809, `host:port` targets | J.1 | `parse_targets("10.0.0.5:47809")`; client port | Default port is 0xBAC0; non-standard port is honoured for targets | – | legacy `test_discovery` |
| BN-07 | Configurable client UDP port | J.1 | Look for a setting or flag | 47808 by default; the "BACnet/IP UDP port" setting (1024-65535) moves the receiver, the Who-Is broadcasts and the default for addresses typed without a port (v1.10). | – | auto `test_client_port_defaults_to_bac0`, `tests/test_bacnet_port.py` |
| BN-08 | BBMD foreign-device registration and TTL re-register | J.5.2.1, J.5.2.3 | Register against the simulator BBMD with ttl=20 and wait for the renewal | Registered; FDT entry present; renewed at least every TTL/2 (inside the 30 s grace) | – | legacy `test_bbmd` + auto `test_fd_reregisters_before_expiry` |
| BN-09 | BBMD TTL validation | J.5.2.1 (TTL is Unsigned16) | POST `/api/bbmd/register` with ttl `abc`, 0, 70000 | 400 with a plain message, no 500 or struct error | – | auto `test_bbmd_ttl_validation` |
| BN-10 | Read BDT/FDT, delete FDT entry | J.2.2–J.2.9 | Against the simulator BBMD | Tables decoded; delete returns a result code | S (changes the BBMD) | legacy `test_bbmd` |
| BN-11 | Routed devices (DNET/DADR) | 135 6.2.2 | Router simulator with a downstream net; read and write a routed device | Requests carry DNET/DADR; a write reaches only the named device | S | legacy `test_routing` |
| BN-11b | Routed write never falls back to the router itself | 135 6.2.2 | Router that also has its own AO 1; drop routed traffic; write AO 1 on routed device 7002 | Write fails; the router's own AO 1 is unchanged; no bare-unicast route is pinned (D-18) | S | `test_routed_write_never_falls_back_to_router` |
| BN-11c | Write to a shared router address must name the device | 135 6.2.2 | `/api/write` with only the router's IP while 6 devices share it | 400 asking for `device_instance`; nothing sent (D-19) | S | `test_write_to_shared_router_address_needs_device` |
| BN-12 | Multiple NICs and interface choice | J.1, J.4.5 | `/api/interfaces`; scan with `iface=` | Send socket pinned to the chosen IP; directed broadcast computed | – | legacy `test_discovery` |
| BN-13 | Binding scope | – | Inspect bound sockets after start | HTTP on loopback only. BACnet is `0.0.0.0:47808`, which is required to hear broadcasts. **The demo simulator must not bind all NICs.** | S | auto `test_demo_simulator_loopback_only` |
| BN-14 | Who-Has / I-Have | 135 16.9 | – | **N/S** | – | N/S |

## B. BACnet: services

| ID | Feature | Clause | Steps | Expected | Safety | Status / test |
|---|---|---|---|---|---|---|
| BS-01 | ReadProperty | 135 15.5 | Read PV, name and units of AI/AO/AV/BI/BO/BV/MSI/MSO/MSV | Correct values and datatypes | – | legacy `test_points` |
| BS-02 | ReadPropertyMultiple and fallback | 135 15.7 | Simulator `refuse_rpm=True` | Falls back to RP; all points still have name, value and units | – | legacy `test_points` |
| BS-03 | RP against an independent stack | 135 15.5/15.7 | bacpypes3 device | Discovery and RPM work against a stack that is not bacpro's | – | legacy `test_discovery` |
| BS-04 | WriteProperty with priority | 135 15.9 | Write AV at P8 | SimpleACK; priority array slot 8 set; PV follows | S | legacy + auto `test_write_reaches_slot` |
| BS-05 | WriteProperty wire encoding | 135 15.9.1, 20.2 | Compare `encode_write_value` with the bacpypes3 encoding for REAL, ENUM, UNSIGNED and NULL | Byte-identical | S | legacy `test_protocol` |
| BS-06 | WritePropertyMultiple | 135 15.10 | – | **N/S**: absent, so no hidden multi-write path | S | auto `test_no_hidden_write_services` |
| BS-07 | SubscribeCOV (lifetime, renewal, cleanup) | 135 13.14 | – | **N/S**: polling only. No subscriptions are left behind on a device. | – | auto `test_no_hidden_write_services` |
| BS-08 | ReadRange / trend logs | 135 15.8 | – | **N/S**: TrendLog objects are listed but no buffer is read | – | N/S |
| BS-09 | TimeSynchronization | 135 16.7/16.8 | – | **N/S** | S | auto `test_no_hidden_write_services` |
| BS-10 | DeviceCommunicationControl / ReinitializeDevice behind password | 135 16.1/16.4 | – | **N/S**: no code path sends service 17 or 20 | S | auto `test_no_hidden_write_services` |
| BS-11 | Invoke ID wraparound | 135 20.1.2.3 | Call `_next_invoke` 600 times with some IDs pending | IDs stay in 1–255, skip pending IDs and never collide | – | auto `test_invoke_id_wraps_without_collision` |
| BS-12 | Segmented ComplexACK reception | 135 5.2, 20.1.5 | Large object list (3,000 objects) | Reassembled; Segment-ACK sent per segment | – | legacy `test_points`/`test_bbmd` |
| BS-13 | Max_APDU respected | 135 20.1.2.5 | Device advertising 480 | RPM batch shrinks to fit (`_apdu_batch_size`) | – | legacy `test_points` |
| BS-14 | APDU timeout and retry | 135 5.4 | Silent target | One timeout per device; circuit breaker after 3 failures | – | legacy `test_routing` |
| BS-15 | A write must not be sent on extra routes after a definitive Error | 135 5.4.5 (one transaction per request) | Count WriteProperty APDUs received when the device answers with an Error PDU | Exactly one WriteProperty reaches the device | S | auto `test_write_error_not_resent` |

## C. BACnet: commandable objects and writes

| ID | Feature | Clause | Steps | Expected | Safety | Status / test |
|---|---|---|---|---|---|---|
| BC-01 | Priority array 1–16 read | 135 19.2.2, 12.x Priority_Array | `/api/priority` | 16 entries; NULL becomes null | – | legacy |
| BC-02 | Active priority displayed | 135 19.2.2 | Write P8 and P16 | UI note "Currently driven from priority 8" | – | legacy `test_points` |
| BC-03 | Relinquish writes NULL | 135 19.2.3 | Relinquish P8 | Slot 8 is NULL; PV falls to the next slot or Relinquish_Default | S | legacy |
| BC-04 | **Relinquish-all must not clear higher-priority slots** | 135 19.2.1, Table 19-1 | Hold P1 (life safety) and P8; relinquish at P8 with relinquish_all | P1 **survives**; only slots ≥ the selected priority are cleared | **S** | auto `test_relinquish_all_spares_higher_priorities` |
| BC-05 | **Relinquish-all must not blind-write 16 NULLs** | 135 19.2.3 | Priority array unreadable (simulator refuses property 87) | Only the selected slot is relinquished | **S** | auto `test_relinquish_all_without_array_is_single_slot` |
| BC-06 | Relinquish-all default is off | – | `settings.defaults()` | `write_relinquish_all` is False | **S** | auto `test_relinquish_all_default_off` |
| BC-07 | Default write priority is sensible | 135 Table 19-1 | Settings default; try to set 1 or 2 | Default 8; the setting refuses or clamps 1 and 2 | **S** | auto `test_default_priority_never_life_safety` |
| BC-08 | **Priority 1–2 write needs an explicit acknowledgement** | 135 Table 19-1 | POST `/api/write` priority=1 without `confirm_life_safety` | 400 refused; with the flag it is accepted and audited | **S** | auto `test_life_safety_priority_needs_ack` |
| BC-09 | Priority out of range | 135 15.9.1.1.5 | Priority 0 and 17 | 400 | S | auto `test_priority_out_of_range` |
| BC-10 | Write to AI/BI/MSI refused | 135 12.2 | Write AI PV | Device error is shown as **write-access-denied** (code 40) | S | auto `test_error_codes_plain_language` |
| BC-11 | Relinquish_Default shown | 135 12.x Relinquish_Default | Drawer properties | Value is listed | – | legacy `test_points` |
| BC-12 | MSV/MSO state index is 1-based | 135 12.18–12.20 | Write state 0 and state > Number_Of_States | Refused (device `value-out-of-range`; the simulator conforms); 1..N accepted; State_Text[0] is state 1 | S | auto `test_multistate_one_based` |
| BC-13 | Write audit trail | – | Write, then GET `/api/audit` | Entry has time, device, object, value, priority and outcome | S | legacy + auto |

## D. BACnet: data and error decoding

| ID | Feature | Clause | Steps | Expected | Safety | Status / test |
|---|---|---|---|---|---|---|
| BD-01 | Object types AI…MSV, Device, Schedule, Calendar, TrendLog | 135 12 | Load the simulator site profile | Types labelled; value-less types not polled for PV | – | legacy `test_points` |
| BD-02 | Engineering units enumeration | 135 21 BACnetEngineeringUnits | `unit_label(53/95/98/62)` | Pa, none, %, °C … matching bacpypes3 | – | legacy + auto `test_units_match_bacpypes3` |
| BD-03 | Status_Flags, Reliability, Out_Of_Service | 135 12.x | Simulator point in alarm, fault, OOS | Status string correct | – | legacy `test_points` |
| BD-04 | **Error codes decoded in plain language, per standard** | 135 18, 21 BACnetErrorCode | Decode an Error PDU for codes 31, 32, 37, 40, 9, 42, 45 | Labels match the ASHRAE/bacpypes3 enumeration (40 = write-access-denied, 9 = invalid-data-type, 31 = unknown-object) | **S** (a wrong diagnosis leads to a wrong action) | auto `test_error_code_table_matches_standard` |
| BD-05 | Error class named | 135 18 BACnetErrorClass | Decode class 1 and 2 | "object" and "property" appear in the message | – | auto same |
| BD-06 | Reject reasons per standard | 135 18.8 | Reject reasons 0–10 | Labels match BACnetRejectReason | – | auto `test_reject_and_abort_reasons` |
| BD-07 | Abort reason decoded | 135 18.9, 20.1.9 | Abort with reason 4 | "segmentation-not-supported" is shown | – | auto same |
| BD-08 | MS/TP errors decoded the same way | 135 9 + 18 | MS/TP write to an AI | Plain "write-access-denied", not "APDU 0x50" | – | auto `test_mstp_error_plain_language` |
| BD-09 | Unknown object vs unknown property | 135 15.5.1.3.1 | RP on a missing object and on a missing property | `unknown-object` vs `unknown-property` | – | auto `test_unknown_object_vs_property` |

## E. Modbus

| ID | Feature | Clause | Steps | Expected | Safety | Status / test |
|---|---|---|---|---|---|---|
| MB-01 | FC01/02/03/04 against pymodbus | MB-AP 6.1–6.4 | Known image | Values match | – | legacy `test_modbus` |
| MB-02 | FC05/06/15/16 | MB-AP 6.5, 6.6, 6.11, 6.12 | Write and read back from pymodbus and the internal slave | Echo validated; image updated | S | legacy + auto |
| MB-03 | FC23 | MB-AP 6.17 | – | **N/S** | S | N/S |
| MB-04 | Read quantity limits 2000/125 | MB-AP 6.1, 6.3 | count 2001, 126, 0 | 400 before anything is sent on the wire | – | auto `test_read_quantity_limits` |
| MB-05 | Write quantity limits 1968/123 | MB-AP 6.11, 6.12 | 1969 coils, 124 registers | 400 before anything is sent | S | auto `test_write_quantity_limits` |
| MB-06 | **Write address range** | MB-AP 4.4 | address -1, 65536, 70000; start+qty-1 > 65535 | 400, never masked to a different register | **S** | auto `test_write_address_not_masked` |
| MB-07 | **Unit id 1–247; 0 broadcast refused; 248–255 reserved** | MB-SL 2.2; MB-TCP 4.4.2 | Write with unit 0, 248, 300 | 400 with a plain message. Never masked (300 must not become 44). | **S** | auto `test_unit_id_validation` |
| MB-08 | **Register value range per data type** | MB-AP 6.6 | u16 70000, -1; i16 40000; u32 2^32 | 400, never wrapped | **S** | auto `test_register_value_range` |
| MB-09 | 0-based PDU vs 4xxxx convention is clear | MB-AP 4.4 | UI labels and help text | Address fields say "0-based"; help text maps 40001 to address 0 | S | auto `test_modbus_address_convention_text` |
| MB-10 | Data types INT16/UINT16/INT32/UINT32/FLOAT32 known vectors | – | `format_registers`/`encode_registers` with IEEE754 vectors | Exact | – | auto `test_known_vectors_*` |
| MB-11 | Byte orders ABCD, CDAB, BADC, DCBA | – | – | ABCD and CDAB pass; **BADC/DCBA, FLOAT64 and INT64 N/S** (recorded as a gap) | – | auto + N/S |
| MB-12 | Scaling and bit-in-register | – | – | **N/S** | – | N/S |
| MB-13 | Exception codes 01, 02, 03, 04, 06, 0A, 0B | MB-AP 7 | Slave returns each code | Plain-language message with the code; no crash | – | auto `test_exception_codes_decoded` |
| MB-14 | **MBAP transaction ID matching** | MB-TCP 3.1.3 | Slave answers late (after the timeout), then the next request | The late reply is discarded; the second read returns its own data | **S** (wrong data) | auto `test_stale_reply_discarded` |
| MB-15 | Reconnect after drop | MB-TCP 4.3 | Slave closes the socket after one reply | The next request reconnects and succeeds | – | auto `test_reconnect_after_drop` |
| MB-16 | Response unit/function must match the request | MB-AP 6 | Slave replies with another unit or function | Rejected as a protocol error | S | auto `test_mismatched_response_rejected` |
| MB-17 | **Writes are not retried** | MB-AP 6 (non-idempotent with respect to side effects) | Slave drops the first write and answers the second | Exactly one write frame on the wire | **S** | auto `test_write_not_retried` |
| MB-18 | RTU CRC validation and corrupt-frame rejection | MB-SL 2.5.1.2 | Corrupt one byte | Error raised, value not used | S | auto `test_rtu_crc_rejects_corrupt` |
| MB-19 | RTU 3.5-char gap | MB-SL 2.5.1.1 | `_frame_gap` at 9600/19200/115200 | ≥ 3.5 × 11 bits per baud, floored at 1.75 ms above 19200 | – | auto `test_rtu_frame_gap` |
| MB-20 | RTU baud/parity/stop | MB-SL 2.5.1 | Connect with E/O/N and 1/2 stop bits via `FakeSerial` | Passed through | – | auto `test_rtu_serial_params` |
| MB-21 | RS-485 turnaround delay | MB-SL 2.5.1.1 | – | Covered by the frame gap; no separate setting (gap noted) | – | auto (`_frame_gap`) |
| MB-22 | Unit sweep throttled | – | Sweep 1–247 | Bounded concurrency (32); no endless retry | – | legacy `test_modbus` |
| MB-23 | Requests per second / poll limiter | – | Auto-poll interval minimum | UI auto-poll has a minimum interval of 1 s or more | – | auto `test_modbus_autopoll_floor` |
| MB-24 | Port 502 default, configurable | MB-TCP 4.1 | Connect body without a port | 502 | – | auto `test_default_port_502` |

## F. UI / UX

| ID | Feature | Steps | Expected | Safety | Status / test |
|---|---|---|---|---|---|
| UI-01 | **BACnet write confirmation cannot be bypassed** | Settings toggle `write_confirm=false`, then write | The dialog still appears; Cancel sends nothing | **S** | auto e2e `tests/e2e/ui_guards.js` |
| UI-02 | **The confirmation names device, instance, address, object, point, value and priority** | Write from the drawer | Dialog text contains all seven | **S** | auto e2e |
| UI-03 | **Relinquish confirmation lists the slots that will be cleared** | P8 held, relinquish | Dialog names the slot(s) | **S** | auto e2e |
| UI-04 | **Modbus write confirmation** | Modbus write | Dialog names target, unit, address and value; Cancel sends nothing | **S** | auto e2e |
| UI-05 | **Rapid repeated clicks do not duplicate writes** | Double-click Write (BACnet and Modbus) | Exactly one write | **S** | auto e2e |
| UI-06 | Field validation: IP targets | Bad Device IP | Same accept/refuse as the server | – | legacy `test_ui` |
| UI-07 | Field validation: instance, unit id, port, address | Out-of-range values through the API | 400 with a plain message, never 500 | – | auto `test_api_bad_input_never_500` |
| UI-08 | Protocol I/O off the UI thread | Static: all calls are `fetch` (async), no sync XHR | No synchronous XHR | – | auto `test_no_sync_xhr` |
| UI-09 | Scan progress and cancel | `/api/scan/start` then `/api/scan/cancel` | Job ends `cancelled` | – | legacy `test_discovery` + auto `test_scan_cancel` |
| UI-10 | Settings persist | POST settings, re-import | Values survive | – | legacy |
| UI-11 | Export columns | Point CSV header | Matches name, type, instance, value, units and status, and values equal the API values | – | auto e2e (CSV download) |
| UI-12 | Behaviour after a network drop | Stop the simulator mid-poll | Error page, last data kept, no crash | – | legacy `test_points` |
| UI-13 | XLSX export | – | **N/S** (CSV/JSON only) | – | N/S |

## G. Robustness and security

| ID | Feature | Steps | Expected | Safety | Status / test |
|---|---|---|---|---|---|
| RS-01 | Fuzz BACnet frames into the client receive path | 20k random and mutated BVLC/NPDU/APDU frames into `_handle_frame` | No exception escapes; no hang; memory stable | – | auto `test_fuzz_bacnet_frames` |
| RS-02 | Fuzz BACnet decoders (`parse_iam`, `parse_rpm_ack`, `parse_complex_ack`) | Truncated and mutated real frames | Raise `ValueError`-style errors or return None; never hang | – | auto same |
| RS-03 | Fuzz Modbus response parsing | Random PDUs into `parse_response`, `parse_mbap`, `parse_rtu` | Only `ModbusError` is raised | – | auto `test_fuzz_modbus` |
| RS-04 | Fuzz the Modbus slave | Random TCP bytes at `ModbusTcpSlave` | Slave survives and still answers a valid read | – | auto `test_fuzz_modbus_slave` |
| RS-05 | Large site: 500 devices | 500 I-Ams into the registry and scan rows | Rows built in under 5 s; inventory saves | – | auto `test_large_site_500_devices` |
| RS-06 | Large device: 10k points | Simulator with 10k objects | Loads; virtualised table (legacy covers 3k/20k UI) | – | auto `test_ten_thousand_points` |
| RS-07 | No hard-coded credentials | grep for password, secret, token and key patterns | None | – | auto `test_no_hardcoded_credentials` |
| RS-08 | Log contains no secrets | Run with `--verbose`, register a BBMD, write | Log has no Origin/Cookie headers and no password | – | auto `test_log_has_no_secrets` |
| RS-09 | Cross-site / DNS-rebinding guard | Host `evil.com`; `Origin: http://evil` | 403 | **S** | legacy + auto `test_cross_site_write_refused` |
| RS-10 | `server.py` direct run binds 0.0.0.0 | Inspect `__main__` | Must bind 127.0.0.1 | **S** | auto `test_server_main_binds_loopback` |
| RS-11 | No auto-write at start-up | Import the server and start; inspect the simulator write log | Zero writes | **S** | auto `test_no_write_on_startup` |
| RS-12 | Same-site guard (another localhost port) | GET `/api/discover` with `Sec-Fetch-Site: same-site` | 403; no Who-Is sent | **S** | auto `test_ui_audit::test_other_local_port_cannot_start_a_scan` (D-41) |

## H. Out of scope / manual

* Real RS-485 hardware timing (turnaround, biasing) needs a USB-485 adapter and a scope, so it is marked **manual**. The MS/TP master state machine is automated on a simulated shared trunk (section J). For Modbus RTU, the frame-gap arithmetic, CRC and framing are automated.
* Multi-NIC behaviour on Windows (firewall rule creation) is Windows-only and was not run in Linux CI.

---

# Round 2: protocol conformance (D-20 to D-42)

The same columns and status values as above. Every case cites its clause and names the test that fails on the pre-fix code.

## I. BACnet: encoding and transactions

| ID | Feature | Clause | Steps | Expected | Safety | Status / test |
|---|---|---|---|---|---|---|
| BE-01 | Application BOOLEAN | 135 20.2.3 | Encode and decode TRUE/FALSE; read a BOOLEAN property from bacpypes3 | `0x11` / `0x10`, no contents octet; FALSE reads FALSE | **S** | auto `test_application_boolean_wire_format`, `test_boolean_property_against_bacpypes3`, `test_write_value_boolean_is_not_null` (D-22) |
| BE-02 | Extended tag numbers | 135 20.2.1.2 | Tags 20 and 33, opening and closing; a constructed value with tag 40 inside | Extra-octet form (`FA 14`, `FE 21`, `FF 21`); decodes whole | – | auto `test_extended_tag_numbers` (D-25) |
| BE-03 | Minimum-octet integers to 64 bits | 135 20.2.4–20.2.5 | Unsigned/Signed at every octet boundary, beyond 32 bits | Identical octets to bacpypes3; never wrapped | – | auto `test_unsigned_matches_bacpypes3`, `test_signed_matches_bacpypes3`, `test_signed_beyond_32_bits_not_wrapped` (D-25) |
| BE-04 | Unspecified DATE/TIME | 135 20.2.12–20.2.13 | Decode `X'FF'` octets | "unspecified", never year 2155 | – | auto `test_unspecified_date_and_time` (D-25) |
| BE-05 | Truncated tag header | 135 20.2.1 | Feed headers cut short | `ValueError` | – | auto `test_truncated_tag_header_is_value_error` |
| BE-06 | Property id above 255 | 135 15.5 | RP-ACK for property 300 (`01 2C`) | Decoded as 300 | – | auto `test_read_property_ack_property_over_255` (D-26) |
| BT-01 | Segmented-Response-Accepted | 135 20.1.2, 5.4.4 | Inspect confirmed request header | SA set, 64 segments, 1476 octets | – | auto `test_confirmed_requests_accept_segmented_replies` (D-23) |
| BT-02 | Segmented Object_List and RPM | 135 5.4.4, 20.1.5 | bacpypes3 device with 3,003 objects; wide RPM | One transaction, all objects | – | auto `test_whole_object_list_segmented_from_bacpypes3`, `test_wide_rpm_segmented_from_bacpypes3` (D-23) |
| BT-03 | Segment window, NAK, wrap | 135 5.4.4 | Out-of-order segment; sequence numbers past 255 | Negative SegmentACK; sequence numbers modulo 256; windows up to 16 | – | auto `test_segment_window_and_out_of_order_nak`, `test_segment_sequence_wraps_past_255` (D-23) |
| BT-04 | SegmentACK route | 135 5.4.4, 6.2.2 | Segmented reply through a router | ACKs carry the request's DNET/DADR and socket | – | auto `test_segment_acks_follow_the_request_route` (D-23) |
| BT-05 | Error ends the transaction | 135 5.4 | Write refused with an Error-PDU | Sent once; no further rungs | **S** | auto `test_error_pdu_ends_the_transaction` (D-24) |
| BT-06 | Reply matching | 135 5.4, 6.5 | Late reply from another peer or without the device's SNET | Ignored | **S** | auto `test_late_reply_from_another_peer_is_ignored`, `test_routed_reply_must_carry_the_device_snet` (D-24) |
| BT-07 | No write via the BBMD | J.4.5 | Write to a device learned via Forwarded-NPDU; BBMD is also a controller | The BBMD's own object is untouched | **S** | auto `test_bbmd_relayed_write_never_lands_on_the_bbmd`, `test_bbmd_relayed_routed_device_never_bare_unicast` (D-20) |
| BT-08 | No port redirection | J.1 | Slow device on host:47809 | Nothing is sent to host:47808 | **S** | auto `test_write_never_redirected_to_another_port` (D-21) |
| BT-09 | Write only on a proven route | J.1, 5.4 | Target does not answer the Object_Name probe | Nothing written; clear error | **S** | auto `test_unanswered_probe_means_nothing_written` (D-21) |
| BT-10 | Stale flag on an offline poll | – | Mute a loaded device; poll | `stats.stale` true; last values kept | – | legacy `test_points` "the poll says the values are stale" (D-27) |

## J. MS/TP (135 Clause 9)

| ID | Feature | Clause | Steps | Expected | Safety | Status / test |
|---|---|---|---|---|---|---|
| MT-01 | Token frame vector | 9.3, Annex G | Build Token 0x05→0x10 | `55 FF 00 10 05 00 00 8C` | – | auto `test_token_frame_matches_standard_vector`; legacy `test_mstp` (D-28) |
| MT-02 | Length and data CRC | 9.3 | Frames with and without data | Length counts data only; CRC-16 LSB first; none when Length is 0 | – | auto `test_length_counts_data_only_and_crc_is_lsb_first`, `test_zero_length_frames_have_no_data_crc` (D-28) |
| MT-03 | Receiver robustness | 9.5.4 | Back-to-back frames, bad header CRC, oversize, half frame | Each parsed independently; resync; skip whole; Tframe_abort discards | – | auto `test_back_to_back_frames_parse_independently`, `test_bad_header_crc_resynchronises`, `test_oversize_frame_skipped_whole`, `test_frame_abort_discards_half_frame` (D-28) |
| MT-04 | 501-octet limit | 9.3 | `build_frame` with 502 octets | Refused | – | auto `test_build_frame_refuses_more_than_501_octets` (D-28) |
| MT-05 | No second token | 9.5.6 | Join a trunk where others pass the token | Never generates a token | **S** | auto `test_never_generates_a_token_while_others_pass_it` (D-30) |
| MT-06 | Lost-token recovery | 9.5.6 NO_TOKEN | Silence the trunk | Token regenerated after Tno_token + Tslot × MAC | – | auto `test_lost_token_is_regenerated_after_silence` (D-30) |
| MT-07 | Reply timeout, Reply Postponed | 9.5.6 WAIT_FOR_REPLY | Slave silent, or answers Reply Postponed | Token released after 300 ms; postponed answer delivered later | – | auto `test_token_released_after_reply_timeout`, `test_reply_postponed_answer_is_delivered` (D-30) |
| MT-08 | Frames for other nodes | 9.5.6 IDLE | Data frames addressed elsewhere | Not answered, not delivered | **S** | auto `test_frames_for_other_nodes_are_not_answered`, `test_reply_must_come_from_the_node_asked` (D-30) |
| MT-09 | PFM, sole master, echo | 9.5.6 | Poll For Master to us; we are alone; adapter echoes | Joins the ring; still sends; echo ignored | – | auto `test_answers_poll_for_master_and_joins_ring`, `test_sole_master_still_sends_requests`, `test_adapter_echo_does_not_confuse_the_master` (D-30) |
| MT-10 | Confirmed request to bacpro | 9.5.6 | A node sends us a confirmed request | Reject at once | – | auto `test_confirmed_request_to_us_is_rejected_at_once` (D-30) |
| MT-11 | NPDU and APDU header on MS/TP | 6.2.2, 20.1.2 | Inspect a ReadProperty | Expecting-reply bit set; max-APDU 480; SA clear | – | auto `test_confirmed_request_npdu_sets_expecting_reply`, `test_mstp_client_header_advertises_480_and_no_segmentation`, `test_i_am_on_mstp_reports_480` (D-31) |
| MT-12 | Ranged Who-Is | 16.10.1 | Who-Is 1000–2000 | Context Unsigned limits | – | auto `test_ranged_who_is_uses_unsigned_limits` (D-31) |
| MT-13 | Server path | – | Discover, load, read, RPM and write through the API | Values returned; write applied | **S** | auto `test_server_reads_writes_and_rpm_over_mstp`, `test_mstp_discover_load_and_write_through_the_api` (D-29) |
| MT-14 | Write timeout wording | – | Write whose reply is lost | Says the write may have applied; "nothing was sent" only if the token never came | **S** | auto `test_mstp_write_timeout_says_it_may_have_applied` (D-31) |
| MT-15 | Connect validation | 9.2 | Baud 4800 or 14400; MAC 128; MAC above Max Master | 400 with a message | – | auto `test_mstp_connect_refuses_nonstandard_settings[*]` (D-32) |

## K. Modbus conformance

| ID | Feature | Clause | Steps | Expected | Safety | Status / test |
|---|---|---|---|---|---|---|
| MC-01 | Scan waits the whole timeout | MB-TCP 4.3 | Gateway with 400 ms latency, 2 s timeout | Units [1, 5] found | – | auto `test_scan_waits_the_whole_timeout_for_a_slow_gateway` (D-34) |
| MC-02 | Probe register honoured | – | Scan with FC 1 (coils), address 17 | That PDU on the wire | – | auto `test_scan_uses_the_operators_probe_register` (D-34) |
| MC-03 | Connection-limited gateway | MB-TCP 4.3 | Gateway accepting two connections; units 2, 9, 17, 30; scan 1–32 | All four found; refused units re-asked | – | auto `test_scan_retries_units_whose_connection_was_refused` (D-34) |
| MC-04 | Serial scan timing | MB-SL 2.5 | RTU scan of a quiet line | One request per unit with the probe timeout | – | auto `test_rtu_scan_uses_the_probe_timeout_and_asks_once` (D-34) |
| MC-05 | Scan input validation | – | Function 5; count 126; end below start; timeout 9; start `"x"` | 400 with a message | – | auto `test_scan_rejects_bad_probe_settings` (D-34) |
| MC-06 | Simulator connection burst | – | Full 1–247 scan (32 in flight) against 25 live units | All 25 found in under 5 s | – | auto `test_simulator_takes_a_burst_of_connections` (D-33) |
| MC-07 | RTU connect | MB-SL 2.5.1 | POST connect `mode: rtu` | 200; framing in the target string; port closed on failure | – | auto `test_rtu_connect_through_the_api` (D-35) |
| MC-08 | Read Device Identification | MB-AP 6.21 | FC 43/14 over RTU and TCP with More Follows | All objects; stream from the requested id; conformity 0x82 | – | auto `test_rtu_read_device_identification`, `test_device_identification_follows_more_follows`, `test_slave_device_id_stream_starts_at_object_id` (D-36) |
| MC-09 | Byte count check | MB-AP 6.1–6.4 | Reply byte count does not match | Refused, not trimmed | **S** | auto `test_register_byte_count_must_match_the_request` (D-37) |
| MC-10 | MBAP validation | MB-TCP 3.1.3 | Reply with protocol id 7 and length 0xFFF0; request with a non-zero protocol id to the slave | Reply refused and connection dropped; slave ignores the request | – | auto `test_reply_with_bad_mbap_header_drops_the_connection`, `test_slave_ignores_frames_with_another_protocol_id` (D-37, D-38) |
| MC-11 | Unit 255 on TCP | MB-TCP 4.4.1 | Connect TCP with unit 255; RTU with 255 | TCP accepted; RTU refused | **S** | auto `test_tcp_unit_255_is_the_direct_device_address`, `test_rtu_refuses_unit_255` (D-38) |
| MC-12 | Slave exception order | MB-AP 7 | Quantity 0/126/2001, past image, bad coil value, byte counts, truncated, unknown FC | 03 before 02; thread survives | – | auto `test_slave_exception_rules[*]` (D-38) |
| MC-13 | Broadcast | MB-SL 2.1 | RTU request to unit 0 | Slave stays silent | **S** | auto `test_rtu_slave_does_not_answer_broadcast` (D-38) |
| MC-14 | pymodbus interop | MB-AP, MB-TCP | bacpro master → pymodbus server; pymodbus client → bacpro slave | 23/23 checks pass | – | evidence script (round 2 report §2) |

## L. Object model and UI (round 2)

| ID | Feature | Clause | Steps | Expected | Safety | Status / test |
|---|---|---|---|---|---|---|
| OM-01 | Object type names | 135 Clause 21 | Compare types 0–64 with bacpypes3 | Identical names | – | auto `test_object_type_names_match_the_standard` (D-39) |
| OM-02 | Present_Value presence | 135 Clause 12 | VALUE_TYPES against object definitions | No PV read on objects without one | – | auto `test_value_types_follow_the_object_definitions` (D-39) |
| OM-03 | Write datatype per value object | 135 Clause 12 | Encode IV, LAV, PIV, LO, CSV writes | Identical to bacpypes3 | **S** | auto `test_write_encodings_for_value_objects_match_bacpypes3` (D-39) |
| UI-P1 | Binary state texts | 135 Clause 12 | Open BO 101 on AHU-1 | Drawer "Active (Start)"; select "Active — Start / Inactive — Stop" | **S** | auto `test_binary_point_drawer_carries_device_state_texts`, `test_ui_polish[UI-P1 *]` (D-40) |
| UI-P2 | Status column visible | – | Open the drawer at 1500 px | Status header inside the table pane | – | auto `test_ui_polish[UI-P2 *]` |
| UI-P3 | One Escape = one step | – | Escape with the drawer open; Escape in the search box | Drawer closes, still in the device; field Escape stays | – | auto `test_one_escape_handler`, `test_ui_polish[UI-P3 *]` (D-42) |
| UI-P4 | Max APDU agreement | 135 12.11 | Device info vs I-Am | Both 1476 | – | auto `test_ui_polish[UI-P4 *]` |
| UI-P5 | Alarm badge and rows | – | Alarms view with one alarm; click the row | Badge equals count; row opens the point | – | auto `test_ui_polish[UI-P5 *]` |
| UI-P6 | Badge clears on leaving | – | Leave the device | Badge hidden | – | auto `test_ui_polish[UI-P6 *]` |
| UI-P7 | Singular labels | – | Settings with one cached device | "1 device in memory" | – | auto `test_ui_polish[UI-P7 *]` |

