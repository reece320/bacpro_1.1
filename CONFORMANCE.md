# bacpro protocol conformance record (audit/v1.10)

This file records, rule by rule, what bacpro does on the wire and the evidence.
It is a self-assessment by the audit. It is **not** a certification, a BTL
listing or a claim of full conformance to any standard.

## How to read the tables

Every rule is one row:

| Column | Meaning |
|---|---|
| ID | Stable identifier, used by `check_release.py` and AUDIT_REPORT.md |
| Requirement | The rule, in plain words |
| Result | **Pass**, **Fail**, **Deviation** (bacpro does something else on purpose; the row says what and why), **Not supported** (bacpro does not implement it), **Needs hardware** (can only be shown on a real line or adapter) or **Not tested** (bacpro has its own tests but no independent evidence) |
| Evidence | Test node IDs. Each carries a tag naming the independent party: **[bacpypes3]** (bacpypes3 0.2.0 as peer or encoder), **[pymodbus]** (pymodbus 3.16.3), **[tshark]** (Wireshark's dissectors, 4.2.2 locally and 4.6.4 in CI), **[bacnet-stack]** (bacnet-stack's `bacserv` at commit d079897 as peer), **[vector]** (byte vectors from a published source), **[measured]** (timing measured off the simulated wire against a limit from a named source). **[own]** marks a test that uses only bacpro's own code; it is listed for context and never counts as evidence. |
| Source | Where the rule comes from. "clause not verified" means the audit could not read the standard's text and does not cite a clause number. |

A **Pass** names at least one independent test. Every listed test is part of
`python run_tests.py`, which CI runs on Linux and Windows. One exception:
`tests/test_interop_mstp_stack.py` runs on Linux only. bacserv's MS/TP port and
the virtual RS-485 hub need POSIX ptys.

## Sources available to the audit

* **bacnet-stack**, commit d079897df44b75c0ebaf34a74ef4604547be3902 (15 Dec 2026).
  Its comments quote parts of the standard's text, for example the MS/TP
  timing parameters in `src/bacnet/datalink/mstp.h` and `mstpdef.h`, and the
  relinquish rule in `src/bacnet/wp.c`.
* **bacpypes3** 0.2.0 and **pymodbus** 3.16.3: their source and behaviour.
* **Wireshark/tshark** 4.2.2 and 4.6.4 dissectors.
* **Not available:** the text of ANSI/ASHRAE 135 (any edition), the BTL Test
  Package, the Modbus Application Protocol, Messaging on TCP/IP and Serial Line
  specifications. Clause numbers in bacpro's code and older documents were
  never checked against those texts. Here they are reported as "clause not
  verified".

## 1. BACnet/IP and the BVLL

| ID | Requirement | Result | Evidence | Source |
|---|---|---|---|---|
| BIP-1 | Every datagram bacpro sends has a valid BVLC header (type 0x81, function, length = datagram length) | Pass | tests/test_pcap_tshark.py::test_bacpro_to_a_bacpypes3_device_dissects_cleanly [tshark]; tests/test_pcap_tshark.py::test_routed_requests_carry_dnet_and_dadr [tshark]; tests/test_pcap_tshark.py::test_bvlc_foreign_device_frames_dissect_cleanly [tshark] | Wireshark BVLC dissector; clause not verified |
| BIP-2 | Unicast requests use Original-Unicast-NPDU (0x0A) and a bacpypes3 device answers them | Pass | tests/test_interop_bacnet.py::test_the_point_list_matches_what_the_bacpypes3_device_holds [bacpypes3]; tests/test_pcap_tshark.py::test_bacpro_to_a_bacpypes3_device_dissects_cleanly [tshark] | clause not verified |
| BIP-3 | Register-Foreign-Device carries the Time-to-Live; Read-BDT, Read-FDT, Delete-FDT-Entry and Distribute-Broadcast-To-Network frames are well formed | Pass | tests/test_pcap_tshark.py::test_bvlc_foreign_device_frames_dissect_cleanly [tshark] | Wireshark BVLC dissector; clause not verified |
| BIP-4 | Read-BDT-Ack and Read-FDT-Ack entries are read as the octets say (address, port, TTL, time remaining) | Pass | tests/test_pcap_tshark.py::test_bvlc_foreign_device_frames_dissect_cleanly [tshark] (bacpro's parsed entries equal tshark's) | clause not verified |
| BIP-5 | A foreign device re-registers before its TTL plus the BBMD's 30 s grace period runs out | Pass | tests/test_conformance_independent_bbmd.py::test_the_bacpypes3_bbmd_never_drops_bacpro_between_renewals [bacpypes3] (TTL 20 s: bacpypes3's table entry is renewed and never dropped); tests/test_bacnet_audit.py::test_fd_reregisters_before_expiry [own]; tests/test_foreign_registration.py::test_renewal_is_reported_and_a_failing_renewal_says_so [own] | grace period quoted in bacnet-stack src/bacnet/datalink/bvlc.c. bacpypes3's BBMD gives only 5 s, so the test is stricter than the requirement. bacpro renews every TTL/2, at least 10 s apart: with a TTL under 10 s, which only the API accepts (the console and Settings start at 30 s), a BBMD with a 5 s grace could drop the entry before the renewal. clause not verified |
| BIP-6 | A Forwarded-NPDU's originating address is kept: the device is addressed there, never at the BBMD (a device behind a router only with DNET/DADR) | Pass | tests/test_conformance_independent_bbmd.py::test_a_device_bacpypes3_relays_is_written_at_its_own_address_not_the_bbmd [bacpypes3] (bacpypes3's BBMD relays a bacpypes3 foreign device's I-Am; the write lands on that device, not on the BBMD's own analog-value,1); tests/test_conformance_audit.py::test_bbmd_relayed_write_never_lands_on_the_bbmd [own]; tests/test_conformance_audit.py::test_bbmd_relayed_routed_device_never_bare_unicast [own] | The row used to say replies "go back through the BBMD": that was the route before D-20, which wrote the BBMD's own object. The routed case has bacpro's own test only. clause not verified |
| BIP-7 | Broadcast Who-Is goes out as Original-Broadcast-NPDU on each adapter | Not tested | test_discovery.py (legacy script) [own] | clause not verified. An independent capture needs a broadcast domain, which the isolated test namespace does not have. SITE_TEST.md has the read-only check. |
| BIP-8 | The UDP port is 47808 (0xBAC0) unless configured | Pass | tests/test_bacnet_port.py::test_a_bacpypes3_device_on_another_port_is_found_and_read_without_typing_it [bacpypes3]; tests/test_bacnet_port.py::test_the_receiver_moves_to_the_new_port_and_lets_47808_go [own]; tests/test_bacnet_port.py::test_the_who_is_broadcast_goes_to_the_configured_port [own]; tests/test_bacnet_audit.py::test_client_port_defaults_to_bac0 [own] | Settings: "BACnet/IP UDP port", 1024-65535, default 47808. The independent test is the unicast path (a bacpypes3 device on another port, addressed without a port). The broadcast's destination port is checked at the socket call, not by a receiver: the isolated namespace has no broadcast domain (as BIP-7). Clause not verified. |
| BIP-9 | BACnet Secure Connect (Annex AB) and BACnet/IPv6 (Annex U) | Not supported | none | Proposed in BACKLOG.md |

## 2. Network layer (NPDU)

| ID | Requirement | Result | Evidence | Source |
|---|---|---|---|---|
| NPDU-1 | NPDU version 1 and a control octet with no reserved bits set | Pass | tests/test_pcap_tshark.py::test_bacpro_to_a_bacpypes3_device_dissects_cleanly [tshark]; tests/test_pcap_tshark.py::test_routed_requests_carry_dnet_and_dadr [tshark] | Wireshark BACnet NPDU dissector; clause not verified |
| NPDU-2 | Confirmed requests set the data-expecting-reply bit | Pass | tests/test_pcap_tshark.py::test_routed_requests_carry_dnet_and_dadr [tshark]; tests/test_mstp_conformance.py::test_confirmed_request_npdu_sets_expecting_reply [own] | clause not verified |
| NPDU-3 | A request to a device behind a router carries DNET, DLEN, DADR and hop count 255 | Pass | tests/test_pcap_tshark.py::test_routed_requests_carry_dnet_and_dadr [tshark] | clause not verified |
| NPDU-4 | Who-Is for a remote device goes to the global network (DNET 65535), limited to that device | Pass | tests/test_pcap_tshark.py::test_routed_requests_carry_dnet_and_dadr [tshark] | clause not verified |
| NPDU-5 | An answer from a routed device carries that device's SNET/SADR. A reply from another source is not taken as the answer | Pass | tests/test_conformance_independent_routed.py::test_bacpypes3_router_stamps_the_routed_device_and_bacpro_reads_it [bacpypes3] (a bacpypes3 router to virtual network 100; bacpro learns 100/05 from its I-Am and reads that device, and the router's own device without DNET); tests/test_conformance_independent_routed.py::test_an_answer_from_another_routed_device_is_not_taken [bacpypes3] (100/06 and 200/05 answer the same invoke ID first, stamped by the router; bacpro waits for 100/05); tests/test_conformance_audit.py::test_routed_reply_must_carry_the_device_snet [own]; tests/test_conformance_audit.py::test_late_reply_from_another_peer_is_ignored [own] | clause not verified |
| NPDU-6 | Network-layer messages (Who-Is-Router-To-Network, I-Am-Router-To-Network, Reject-Message-To-Network and others) | Not supported | bacnet/client.py `_parse_npdu_full` drops them | bacpro learns routes from the SNET/SADR of I-Am answers to a global Who-Is. It never sends network-layer messages. |

## 3. Application layer (APDU)

| ID | Requirement | Result | Evidence | Source |
|---|---|---|---|---|
| APDU-1 | Confirmed request header: not segmented, segmented-response-accepted, max segments 64, max APDU 1476 (BACnet/IP) | Pass | tests/test_pcap_tshark.py::test_routed_requests_carry_dnet_and_dadr [tshark] | encoding tables in bacnet-stack src/bacnet/bacdcode.c `decode_max_segs` / `decode_max_apdu`; clause not verified |
| APDU-2 | Over MS/TP the header advertises 480 octets and no segmentation | Pass | tests/test_conformance_independent_apdu.py::test_bacpypes3_reads_the_mstp_header_as_480_octets_unsegmented [bacpypes3]; tests/test_mstp_conformance.py::test_mstp_client_header_advertises_480_and_no_segmentation [own] | bacpypes3's APDU decoder turns the max-APDU code into 480 octets itself. The [own] test checked nothing until 54db1bc (its stand-in transport failed before sending). clause not verified |
| APDU-3 | A segmented ComplexACK is reassembled, with Segment-ACKs sent to the replying device's route | Pass | tests/test_conformance_audit.py::test_whole_object_list_segmented_from_bacpypes3 [bacpypes3]; tests/test_conformance_audit.py::test_wide_rpm_segmented_from_bacpypes3 [bacpypes3] | clause not verified |
| APDU-4 | Out-of-order segments get a negative Segment-ACK; sequence numbers wrap past 255; the window is honoured | Pass | tests/test_conformance_independent_segments.py::test_a_segment_out_of_order_gets_a_negative_ack_and_bacpypes3_resends [bacpypes3] (a relay delivers segment 2 before 1 of bacpypes3's segmented Object_List; bacpro's negative ACK names segment 0, bacpypes3 sends 1 again, the list is exact); tests/test_conformance_independent_segments.py::test_acks_come_at_the_end_of_each_window_bacpypes3_proposes [bacpypes3] (bacpypes3 proposes a window of 4; bacpro grants 4 and ACKs segments 0, 4 and the last, as bacpypes3 decodes them); tests/test_conformance_audit.py::test_segment_window_and_out_of_order_nak [own]; tests/test_conformance_audit.py::test_segment_sequence_wraps_past_255 [own]; tests/test_conformance_audit.py::test_segment_acks_follow_the_request_route [own] | The wrap past 255 has bacpro's own test only: bacpro accepts 64 segments, so a device that keeps to that never sends 256. After a reordered window bacpro NAKs bacpypes3's resend of a segment it already has, so each later window is sent twice; bacpypes3's own client does the same (ClientSSM.segmented_confirmation). clause not verified |
| APDU-5 | bacpro sends segmented requests | Not supported | none | bacpro's requests fit in one APDU |
| APDU-6 | Error, Reject and Abort PDUs end the transaction and are reported by class/code or reason | Pass | tests/test_bacnet_audit.py::test_error_codes_against_bacpypes3 [bacpypes3]; tests/test_interop_bacnet.py::test_an_object_the_device_does_not_have_is_named_as_such [bacpypes3] | clause not verified |
| APDU-7 | Invoke IDs wrap at 255 without reusing one still in flight | Pass | tests/test_conformance_independent_apdu.py::test_invoke_ids_wrap_in_flight_and_every_answer_is_the_one_asked [bacpypes3]; tests/test_bacnet_audit.py::test_invoke_id_wraps_without_collision [own] | 400 reads from eight threads while three one-second reads stay in flight in bacpypes3; every answer is the object asked. clause not verified |
| APDU-8 | A device answers Who-Is and ReadProperty for its own Device object | Deviation | bacpro has no Device object. Over BACnet/IP it ignores confirmed requests; over MS/TP it answers them with Reject (unrecognized-service) at once, so no requester waits out Treply_timeout (tests/test_mstp_conformance.py::test_confirmed_request_to_us_is_rejected_at_once [own]) | bacpro is a client-only tool and claims no device profile (see the draft PICS). clause not verified |

## 4. Encoding

| ID | Requirement | Result | Evidence | Source |
|---|---|---|---|---|
| ENC-1 | Unsigned, Signed and Boolean application tags encode as bacpypes3 encodes them | Pass | tests/test_conformance_audit.py::test_unsigned_matches_bacpypes3 [bacpypes3]; tests/test_conformance_audit.py::test_signed_matches_bacpypes3 [bacpypes3]; tests/test_conformance_audit.py::test_application_boolean_wire_format [bacpypes3] | clause not verified |
| ENC-2 | Every value type a bacpypes3 device sends for the point types is decoded to the same value (Real, Unsigned, Enumerated, Boolean, CharacterString, BitString, ObjectIdentifier) | Pass | tests/test_interop_bacnet.py::test_the_point_list_matches_what_the_bacpypes3_device_holds [bacpypes3]; tests/test_conformance_audit.py::test_boolean_property_against_bacpypes3 [bacpypes3] | clause not verified |
| ENC-3 | Constructed and nested values (date-time, time stamps, arrays) decode, and a truncated one is refused, not misread | Pass | tests/test_nested_values.py::test_event_time_stamps_from_bacpypes3 [bacpypes3]; tests/test_nested_values.py::test_a_truncated_constructed_value_is_refused [bacpypes3]; tests/test_truncated_values.py::test_the_vectors_are_what_bacpypes3_encodes [bacpypes3] | clause not verified |
| ENC-4 | CharacterString is decoded in the character set it names (UTF-8, DBCS with code page, JIS X 0208, UCS-4, UCS-2, ISO 8859-1) | Pass | tests/test_charsets.py::test_bacpypes3_strings_decode_exactly [bacpypes3]; tests/test_charsets.py::test_tshark_reads_the_same_text_and_code_page [tshark] | character-set numbers from bacnet-stack and bacpypes3; clause not verified |
| ENC-5 | WriteProperty carries the value in [3] and the priority in context tag [4]; relinquish writes NULL | Pass | tests/test_pcap_tshark.py::test_bacpro_to_a_bacpypes3_device_dissects_cleanly [tshark]; tests/test_pcap_tshark.py::test_routed_requests_carry_dnet_and_dadr [tshark]; tests/test_interop_bacnet.py::test_a_write_lands_in_the_slot_and_the_readback_matches [bacpypes3] | clause not verified |
| ENC-6 | Extended tag numbers and property identifiers above 255 | Pass | tests/test_conformance_independent_enc.py::test_extended_context_tag_from_bacpypes3 [bacpypes3]; tests/test_conformance_independent_enc.py::test_extended_opening_and_closing_tags_from_bacpypes3 [bacpypes3]; tests/test_conformance_independent_enc.py::test_value_holding_an_extended_context_tag_from_bacpypes3 [bacpypes3]; tests/test_conformance_independent_enc.py::test_read_property_ack_from_bacpypes3_keeps_a_wide_property [bacpypes3] (properties 300, 70000, 4194303); tests/test_conformance_independent_enc.py::test_bacpypes3_reads_bacpro_request_for_a_wide_property [bacpypes3]; tests/test_conformance_audit.py::test_extended_tag_numbers [own]; tests/test_conformance_audit.py::test_read_property_ack_property_over_255 [own] | clause not verified |
| ENC-7 | Unspecified date and time octets (0xFF) are shown as unspecified | Pass | tests/test_conformance_independent_enc.py::test_unspecified_date_octets_from_bacpypes3 [bacpypes3]; tests/test_conformance_independent_enc.py::test_unspecified_time_octets_from_bacpypes3 [bacpypes3]; tests/test_date_time_values.py::test_a_date_value_point_reads_as_bacpypes3_prints_it [bacpypes3]; tests/test_date_time_values.py::test_a_time_reads_as_bacpypes3_prints_it [bacpypes3]; tests/test_date_time_values.py::test_a_date_time_reads_as_bacpypes3_prints_it [bacpypes3]; tests/test_conformance_audit.py::test_unspecified_date_and_time [own] | Shown in bacpypes3's notation ("*-5-* *", "12:*:*.*"; odd/even months, last/odd/even days). Until 66c470a the point list showed every date, specified or not, as "None:None". clause not verified |
| ENC-8 | A ReadProperty-ACK must wrap the value in opening/closing tag [3] | Deviation | bacpro's decoder also accepts a value without [3]. bacpro's own simulator sent that until 82abab7 (shown by tests/test_interop_bacnet.py [bacpypes3]). | Lenient on receive only. bacpro never sends it. No accuracy risk found: the value is still read by its own tag. clause not verified |

## 5. Services bacpro uses (client side)

| ID | Requirement | Result | Evidence | Source |
|---|---|---|---|---|
| SVC-1 | Who-Is (with and without limits) finds a bacpypes3 device, and I-Am is decoded (instance, max APDU, segmentation, vendor) | Pass | tests/test_interop_bacnet.py::test_a_device_ip_scan_identifies_the_bacpypes3_device [bacpypes3]; tests/test_pcap_tshark.py::test_routed_requests_carry_dnet_and_dadr [tshark] (limits) | clause not verified |
| SVC-2 | ReadProperty | Pass | tests/test_interop_bacnet.py::test_the_point_list_matches_what_the_bacpypes3_device_holds [bacpypes3]; tests/test_interop_mstp_stack.py::test_bacpro_on_a_trunk_with_bacnet_stack_controllers [bacnet-stack] | clause not verified |
| SVC-3 | ReadPropertyMultiple, falling back to ReadProperty when a device rejects it | Pass | tests/test_conformance_audit.py::test_wide_rpm_segmented_from_bacpypes3 [bacpypes3]; tests/test_interop_mstp_stack.py::test_bacpro_on_a_trunk_with_bacnet_stack_controllers [bacnet-stack]; tests/test_mstp_rpm_reject.py::test_rpm_reject_is_a_bacnet_error_naming_the_reason [own] (fallback) | clause not verified |
| SVC-4 | WriteProperty at a chosen priority lands in that slot of the Priority_Array | Pass | tests/test_interop_bacnet.py::test_a_write_lands_in_the_slot_and_the_readback_matches [bacpypes3]; tests/test_interop_mstp_stack.py::test_bacpro_on_a_trunk_with_bacnet_stack_controllers [bacnet-stack] | clause not verified |
| SVC-5 | Relinquish (WriteProperty NULL at the priority) clears that slot only | Pass | tests/test_interop_bacnet.py::test_a_write_lands_in_the_slot_and_the_readback_matches [bacpypes3]; tests/test_interop_mstp_stack.py::test_bacpro_on_a_trunk_with_bacnet_stack_controllers [bacnet-stack] | clause not verified |
| SVC-6 | Each WriteProperty goes out exactly once, on the route a read proved, with one answer | Pass | tests/test_pcap_tshark.py::test_routed_requests_carry_dnet_and_dadr [tshark] (writes counted on the wire); tests/test_mstp_timing.py::test_no_collisions_and_every_write_is_one_frame [measured]; tests/test_conformance_audit.py::test_write_never_redirected_to_another_port [own] | bacpro safety rule (DEFECTS.md) |
| SVC-7 | Value objects without a Priority_Array get a direct write (no priority) after an explicit confirmation, and no relinquish | Pass | tests/test_no_priority_array.py::test_a_confirmed_direct_write_is_sent_without_a_priority_and_recorded_as_direct [bacpypes3]; tests/test_no_priority_array.py::test_a_relinquish_is_refused_before_anything_is_sent [bacpypes3] | Priority_Array is optional on value objects (bacpypes3's have none); clause not verified. See also 135-2024 note R24-2 |
| SVC-8 | DeviceCommunicationControl, ReinitializeDevice | Not supported | tests/test_bacnet_audit.py::test_no_hidden_write_services [own] | Excluded by the brief ("do not build") |
| SVC-9 | SubscribeCOV, ReadRange, WritePropertyMultiple, Who-Has, alarm and event services, TimeSynchronization | Not supported | none | Proposed in BACKLOG.md |

## 6. Objects and properties as bacpro shows them

| ID | Requirement | Result | Evidence | Source |
|---|---|---|---|---|
| OBJ-1 | Analog, Binary and Multi-state Input/Output/Value objects are listed with name, value, units and status | Pass | tests/test_interop_bacnet.py::test_the_point_list_matches_what_the_bacpypes3_device_holds [bacpypes3] | object type numbers checked against bacpypes3's ObjectType |
| OBJ-2 | Engineering units are named as bacpypes3 names them | Pass | tests/test_bacnet_audit.py::test_units_match_bacpypes3 [bacpypes3] | clause not verified |
| OBJ-3 | Binary state texts (Active_Text/Inactive_Text) are the device's own | Pass | tests/test_interop_bacnet.py::test_binary_state_texts_match_the_device [bacpypes3] | clause not verified |
| OBJ-4 | Multi-state values are 1-based and named from State_Text | Pass | tests/test_interop_bacnet.py::test_the_point_list_matches_what_the_bacpypes3_device_holds [bacpypes3] (state 3 of 4 and 2 of 3 named from bacpypes3's State_Text); tests/test_interop_bacnet.py::test_a_write_lands_in_the_slot_and_the_readback_matches [bacpypes3] (multi-state output, state 3); tests/test_bacnet_audit.py::test_multistate_one_based [own] (state 0 refused before sending) | clause not verified |
| OBJ-5 | The 16 Priority_Array slots are read and shown in the present value's datatype | Pass | tests/test_interop_bacnet.py::test_a_write_lands_in_the_slot_and_the_readback_matches [bacpypes3]; tests/test_interop_mstp_stack.py::test_bacpro_on_a_trunk_with_bacnet_stack_controllers [bacnet-stack] (slot 8) | clause not verified |
| OBJ-6 | Integer Value (45), Positive Integer Value (48) and Large Analog Value (46) objects are listed with their exact values, and writes to them are exact, range-checked and confirmed like any other point | Pass | tests/test_value_objects.py::test_the_point_list_shows_the_device_values_exactly [bacpypes3]; tests/test_value_objects.py::test_the_encoding_matches_bacpypes3 [bacpypes3]; tests/test_value_objects.py::test_an_integer_value_write_lands_in_the_slot_and_relinquishes [bacpypes3]; tests/test_value_objects.py::test_a_positive_integer_value_write_is_direct_and_exact [bacpypes3]; tests/test_value_objects.py::test_a_large_analog_value_write_is_a_double [bacpypes3]; tests/test_value_objects_ui.py::test_the_writes_reached_the_device_as_typed [bacpypes3] | object type numbers checked against bacpypes3's ObjectType. Writes are limited to 32 bits (signed for Integer Value, unsigned for Positive Integer Value) because bacpypes3 0.2.0 encodes an Integer outside signed 32 bits wrongly; reads are shown at any width. clause not verified |
| OBJ-7 | Device object properties used for identity (Object_Name, Vendor, Model, Firmware, Protocol_Revision) | Pass | tests/test_interop_bacnet.py::test_a_device_ip_scan_identifies_the_bacpypes3_device [bacpypes3] | clause not verified |
| OBJ-8 | CharacterString Value (40) objects | Not supported | settings.POINT_TYPES does not list 40 | not in the brief's build list |

## 7. MS/TP data link

Timing limits are taken from the standard's text as bacnet-stack quotes it in
`src/bacnet/datalink/mstpdef.h` and `mstp.h`. The clause is not verified. bacpro's
timing is measured on the simulated trunk (`bacnet.mstp_sim.SimBus`), which
paces every octet at the line rate. Frames are cut from the log by
`tests/pcaprec.py`, not by bacpro's receiver.

| ID | Requirement | Result | Evidence | Source |
|---|---|---|---|---|
| MSTP-1 | Frame format, header CRC and data CRC (a Token from 0x05 to 0x10 is `55 FF 00 10 05 00 00 8C`) | Pass | tests/test_mstp_conformance.py::test_token_frame_matches_standard_vector [vector]; tests/test_pcap_tshark.py::test_mstp_exchange_dissects_cleanly [tshark] | vector from bacnet-stack's unit tests and the worked token example; clause not verified |
| MSTP-2 | bacpro interoperates with bacnet-stack controllers on one trunk at 9600, 19200, 38400, 57600, 76800 and 115200 baud: joins the ring, discovers, reads, writes, relinquishes, with no collision involving bacpro | Pass | tests/test_interop_mstp_stack.py::test_bacpro_on_a_trunk_with_bacnet_stack_controllers [bacnet-stack] | |
| MSTP-3 | Tturnaround: at least 40 bit times after another station's last octet | Pass | tests/test_mstp_timing.py::test_turnaround_is_at_least_40_bit_times [measured] | bacnet-stack mstpdef.h quote |
| MSTP-4 | Tusage_delay: first octet within 15 ms of receiving the token or a Poll For Master | Pass | tests/test_mstp_timing.py::test_token_and_poll_for_master_are_used_within_tusage_delay [measured] (asserts the 95th percentile; the maximum is printed) | bacnet-stack mstpdef.h quote |
| MSTP-5 | Tusage_timeout: an unused token or unanswered Poll For Master is given up after 20-35 ms | Pass | tests/test_mstp_timing.py::test_a_token_or_poll_nobody_uses_is_given_up_within_tusage_timeout [measured] | bacnet-stack mstp.h quote |
| MSTP-6 | Treply_timeout: an unanswered request is given up after 255-300 ms | Pass | tests/test_mstp_timing.py::test_a_request_nobody_answers_is_given_up_within_treply_timeout [measured] (failed before 31e950d: 301-304 ms) | bacnet-stack mstp.h quote |
| MSTP-7 | Tframe_gap: no more than 20 bit times idle inside a transmitted frame | Pass | tests/test_mstp_timing.py::test_no_collisions_and_every_write_is_one_frame [measured] (each frame is one write() call) | bacnet-stack mstpdef.h quote. The UART's own gaps need hardware: see MSTP-12 |
| MSTP-8 | Data field at most 501 octets; longer frames are refused even with a good CRC | Not tested | tests/test_mstp_conformance.py::test_standard_frame_longer_than_501_octets_is_refused_even_with_a_good_crc [own]; tests/test_mstp_conformance.py::test_build_frame_refuses_more_than_501_octets [own] | clause not verified |
| MSTP-9 | Tframe_abort: a frame with a silence of more than 60 bit times (at most 100 ms) inside it is discarded | Not tested | tests/test_mstp_conformance.py::test_frame_abort_discards_half_frame [own] | bacnet-stack mstp.h quote |
| MSTP-10 | Never a second token: bacpro does not generate a token while others pass one, and regenerates it only after Tno_token plus its slot | Pass | tests/test_interop_mstp_stack.py::test_bacpro_on_a_trunk_with_bacnet_stack_controllers [bacnet-stack] (no collision involving bacpro); tests/test_mstp_conformance.py::test_never_generates_a_token_while_others_pass_it [own] | bacnet-stack mstpdef.h quote (Tno_token 500 ms, Tslot 10 ms) |
| MSTP-11 | Reply Postponed is handled; a reply must come from the station asked | Not tested | tests/test_mstp_conformance.py::test_reply_postponed_answer_is_delivered [own]; tests/test_mstp_conformance.py::test_reply_must_come_from_the_node_asked [own] | clause not verified |
| MSTP-12 | Electrical timing on a real EIA-485 converter (driver enable and disable, the USB latency timer, inter-octet gaps from the UART) | Needs hardware | SITE_TEST.md | |
| MSTP-13 | With a USB adapter's 16 ms latency timer at 9600 baud, bacpro's first octet after a token or Poll For Master reaches the line about 20.6 ms after it (median of 146 in two runs of tools/interop_mstp.py --latency 0.016; maximum 23.2 ms), past the 15 ms Tusage_delay as bacnet-stack's mstpdef.h quotes it (clause not verified). bacnet-stack's 35 ms Tusage_timeout tolerates that (no collision in six runs); a master at the 20 ms minimum may not. The collision once seen here came from the rig (fixed in 61ce6fc) | Needs hardware | AUDIT_PROGRESS.md ("MS/TP interop on audit/v1.10") | bacpro tells the operator to set the latency timer to 1 ms (bacnet/rs485.py `latency_advice`) |

Measured values (local run, 17 Dec 2026, paced simulated trunk):

| Baud | Tturnaround needed | shortest seen | Tusage_delay median / p95 / max | unused token or poll given up | unanswered request given up |
|---|---|---|---|---|---|
| 9600 | 4.17 ms | 4.36 ms | 4.44 / 4.60 / 4.64 ms | 29.1-29.6 ms | 272.0-274.0 ms |
| 19200 | 2.08 ms | see test output | 2.41 / 2.54 / 3.35 ms | 29.0-29.5 ms | 271.3-272.6 ms |
| 38400 | 1.04 ms | see test output | 1.33 / 1.55 / 1.72 ms | 27.0-29.4 ms | 271.2-273.8 ms |
| 57600 | 0.69 ms | see test output | 0.96 / 1.10 / 2.11 ms | 27.7-28.1 ms | 271.6-272.0 ms |
| 76800 | 0.52 ms | see test output | 0.78 / 0.95 / 0.98 ms | 26.5-28.4 ms | 272.0-273.5 ms |
| 115200 | 0.35 ms | 0.45 ms | 0.62 / 0.80 / 1.56 ms | 28.4-28.7 ms | 272.9-273.1 ms |

## 8. Modbus

| ID | Requirement | Result | Evidence | Source |
|---|---|---|---|---|
| MB-1 | FC 1, 2, 3, 4 read what a pymodbus server holds | Pass | tests/test_interop_modbus.py::test_reads_match_what_the_pymodbus_server_holds [pymodbus]; tests/test_pcap_tshark.py::test_modbus_tcp_exchange_dissects_cleanly [tshark] | Modbus spec not available; clause not verified |
| MB-2 | FC 5, 6, 15, 16 land in a pymodbus server | Pass | tests/test_interop_modbus.py::test_each_write_function_lands_in_the_server [pymodbus]; tests/test_pcap_tshark.py::test_modbus_tcp_exchange_dissects_cleanly [tshark] | clause not verified |
| MB-3 | FC 43/14 Read Device Identification, following More Follows | Pass | tests/test_interop_modbus.py::test_device_identification_matches_the_server [pymodbus]; tests/test_interop_modbus.py::test_pymodbus_reads_the_slaves_device_identification [pymodbus] | clause not verified |
| MB-4 | Exception responses are reported with their code, and bacpro's slave sends the right ones | Pass | tests/test_interop_modbus.py::test_an_exception_response_is_reported_with_its_code [pymodbus]; tests/test_interop_modbus.py::test_pymodbus_sees_the_slaves_exception_code [pymodbus] | clause not verified |
| MB-5 | MBAP header: transaction ID echoed, protocol ID 0, length right, unit ID carried | Pass | tests/test_pcap_tshark.py::test_modbus_tcp_exchange_dissects_cleanly [tshark]; tests/test_interop_modbus.py::test_unit_ids_route_on_one_connection [pymodbus] | clause not verified |
| MB-6 | A TCP reply split across segments, or two requests merged in one, is framed by the MBAP length | Pass | tests/test_modbus_framing.py::test_master_assembles_a_reply_split_across_segments [pymodbus]; tests/test_modbus_framing.py::test_slave_answers_two_requests_in_one_segment_in_order [pymodbus]; tests/test_modbus_framing.py::test_slave_answers_a_request_sent_one_octet_at_a_time [pymodbus] | clause not verified |
| MB-7 | Unit IDs through a gateway: each unit is addressed by its own ID on one connection; unit 0 is never sent as a read or write | Pass | tests/test_interop_modbus.py::test_unit_ids_route_on_one_connection [pymodbus]; tests/test_interop_modbus.py::test_a_unit_the_slave_does_not_own_gets_no_answer [pymodbus]; tests/test_modbus_master_safety.py::test_unit_0_is_refused_before_anything_is_sent [own] | clause not verified |
| MB-8 | Gateway exceptions 10 and 11 are shown as gateway faults, not as an absent unit's data | Pass | tests/test_conformance_independent_modbus.py::test_pymodbus_0x0b_for_a_missing_unit_reads_as_absent [pymodbus]; tests/test_conformance_independent_modbus.py::test_pymodbus_0x0a_reads_as_a_gateway_fault_not_a_unit [pymodbus]; tests/test_conformance_independent_modbus.py::test_a_write_answered_0x0a_did_not_reach_the_device_but_0x0b_may_have [pymodbus]; tests/test_modbus_gateway_sweep.py::test_gateway_path_unavailable_is_shown_as_a_gateway_fault [own]; tests/test_modbus_gateway_sweep.py::test_gateway_target_failed_to_respond_means_absent [own]; tests/test_modbus_gateway_sweep.py::test_the_gateways_own_identification_does_not_bring_an_absent_unit_online [own] | 0x0B is pymodbus' own answer for a unit it does not hold; 0x0A is pymodbus' ExceptionResponse put in by its trace hook. Until 557cac5 a unit answered 0x0B was shown online when the gateway answered FC 43 itself, as pymodbus does. clause not verified |
| MB-9 | RTU CRC-16 (polynomial 0xA001, low byte first) | Pass | tests/test_modbus_vectors.py::test_crc_vector_agrees_with_pymodbus [vector][pymodbus]; tests/test_modbus_vectors.py::test_crc_agrees_with_pymodbus_on_random_frames [pymodbus]; tests/test_modbus_vectors.py::test_a_frame_pymodbus_signs_is_accepted_and_a_flipped_bit_is_not [pymodbus] | clause not verified |
| MB-10 | RTU master against a pymodbus RTU server, and pymodbus RTU client against bacpro's RTU slave, on virtual serial lines | Pass | tests/test_interop_modbus.py::test_bacpro_rtu_master_against_a_pymodbus_rtu_server [pymodbus]; tests/test_interop_modbus.py::test_a_pymodbus_rtu_client_against_bacpros_rtu_slave [pymodbus]; tests/test_pcap_tshark.py::test_modbus_rtu_exchange_dissects_cleanly [tshark] | clause not verified |
| MB-11 | RTU slave: a silence longer than t3.5 inside a request ends the frame; octets closer than t1.5 belong to one frame | Pass | tests/test_modbus_framing.py::test_rtu_slave_drops_a_request_with_a_silence_inside_and_keeps_in_step [pymodbus]; tests/test_modbus_framing.py::test_rtu_slave_answers_a_request_whose_octets_come_close_together [pymodbus] | t3.5 = 3.5 character times, 1.75 ms above 19200 baud (as bacpro's code states it; clause not verified) |
| MB-12 | RTU master: frames a reply by its length and CRC rather than by t1.5/t3.5 silences | Deviation | tests/test_modbus_framing.py::test_rtu_master_assembles_a_reply_handed_over_in_pieces [pymodbus] | USB converters deliver octets in bursts, so silences seen at the PC do not match the wire. pymodbus's FramerRTU does the same ("timing cannot be guaranteed", pymodbus/framer/rtu.py). A reply with a gap inside is still taken if its length and CRC are right. |
| MB-13 | 16- and 32-bit register types (u16, i16, u32, i32, f32, each word order) decode as pymodbus decodes them | Pass | tests/test_modbus_vectors.py::test_register_types_agree_with_pymodbus [pymodbus] | |
| MB-14 | 64-bit register types (u64, i64, f64) in natural and word-swapped order decode and encode as pymodbus does | Pass | tests/test_modbus_types.py::test_natural_and_word_swapped_orders_agree_with_pymodbus [pymodbus]; tests/test_modbus_types.py::test_a_64_bit_float_reads_and_writes_through_the_api [own] | No Modbus document defines types wider than one register; the orders are vendor conventions |
| MB-15 | Parity, stop bits and data bits on the wire (8N1 default; N/E/O, 1 or 2 stop bits; 8 data bits only) | Needs hardware | SITE_TEST.md | The serial-line spec text is not available, so its default-parity rule is not verified. A pty does not enforce parity. 7 data bits cannot carry RTU frames (the top bit of every byte is lost) and is refused before the port opens: tests/test_modbus_rtu_data_bits.py::test_the_api_refuses_7_data_bits_and_opens_nothing [own] |
| MB-16 | FC 7, 8, 11, 12, 17, 20, 21, 22, 23, 24 | Not supported | the master never sends them; modbus/slave.py answers any function it does not implement with exception 1 (illegal function) | FC 23 proposed in BACKLOG.md |
| MB-18 | Byte-swapped orders (BADC and DCBA for 32-bit; BADCFEHG and HGFEDCBA for 64-bit) | Not tested | tests/test_modbus_types.py::test_every_byte_order_matches_the_hand_worked_vector [own] | pymodbus and Wireshark's dissector offer no byte-swapped order, so there is no independent party; the vectors are worked by hand from the order names |
| MB-17 | Each write goes out once; an unanswered write is not retried; a late reply is never taken as the answer to the next request | Pass | tests/test_conformance_independent_modbus.py::test_an_unanswered_write_reaches_pymodbus_once_and_may_have_applied [pymodbus] (retries=2; pymodbus counts one write and holds the value); tests/test_conformance_independent_modbus.py::test_a_late_pymodbus_reply_never_answers_the_next_request [pymodbus]; tests/test_modbus_master_safety.py::test_an_unanswered_write_is_sent_once [own]; tests/test_modbus_master_safety.py::test_a_late_reply_never_answers_the_next_request [own]; tests/test_modbus_rtu_echo.py::test_echo_of_a_write_is_never_taken_for_the_reply_when_nothing_answers [own] | bacpro safety rule (DEFECTS.md). The independent tests are over TCP; the RTU echo case has bacpro's own test only |
| MB-19 | A write whose reply is lost is sent once and reported as possibly applied; a write refused before the wire says nothing was written; an exception reply says whether the device may have acted (codes 1, 2, 3, 6, 10 not acted; others may have) | Pass | tests/test_modbus_write_outcome.py::test_a_write_whose_reply_is_lost_says_it_may_have_applied [pymodbus] (the server holds the value, one write forwarded); tests/test_modbus_write_outcome.py::test_a_write_pymodbus_refuses_says_nothing_was_written [pymodbus] (exception 2); tests/test_modbus_write_outcome.py::test_an_exception_reply_says_whether_the_write_may_have_applied [own] (the other codes, frames built in the test) | bacpro safety rule (DEFECTS.md); exception code meanings from the Modbus Application Protocol's exception table, clause not verified |

Scaling (raw × scale + offset) and picking one bit of a register are display
arithmetic, not protocol rules, so they have no row here. Their tests are in
tests/test_modbus_scaling.py.

## 9. Changes in ANSI/ASHRAE 135-2024 since 135-2020

The audit could not read 135-2024 or its addenda. It cannot list what changed.
It found these items through bacnet-stack, which cites them:

| ID | Item | Result | Evidence | Source |
|---|---|---|---|---|
| R24-1 | Protocol revision 29 corresponds to 135-2024 (adds Authentication and Authorization, 135-2020cp) | Not tested | bacpro shows the device's Protocol_Revision as read; it does not interpret it | bacnet-stack src/bacnet/bacdef.h (revision table); not verified against the standard |
| R24-2 | Relinquishing a property that is not commandable: the write "shall be considered successful" and nothing changes. An April 2025 interpretation limits this to Present_Value of objects that may have a Priority_Array but do not | Pass | tests/test_no_priority_array.py::test_a_relinquish_is_refused_before_anything_is_sent [bacpypes3] | bacnet-stack src/bacnet/wp.c quotes the text and cites "135-2024-19.2.1.1"; not verified against the standard. Under this rule a device can answer a relinquish with success and keep the value, so bacpro never sends one to such a point. If it did, it would report a relinquish that changed nothing. |
| R24-3 | Anything else changed in 135-2024 (new objects, properties, services, BACnet/SC changes, errata) | Not tested | none | Text not available. To be checked against the standard by someone who has it. |

## 10. Draft PICS (Protocol Implementation Conformance Statement)

Draft for discussion. It describes bacpro as built on audit/v1.10. It is not a
BTL-format PICS and makes no listing claim.

| Item | Value |
|---|---|
| Vendor | not set (no BACnet vendor ID is assigned to bacpro) |
| Product | bacpro commissioning tool, version from the `VERSION` file (1.9.0 at the start of this audit) |
| Product description | A Windows/Linux desktop tool for commissioning: it discovers BACnet/IP, BACnet MS/TP and Modbus TCP/RTU devices, reads points and writes them with confirmation |
| BACnet standardized device profile | None claimed. bacpro is a client and has no Device object (APDU-8) |
| BIBBs (as a client; no claim of conformance; names as bacnet-stack's source uses them) | DS-RP-A, DS-RPM-A, DS-WP-A, DM-DDB-A (Who-Is / I-Am). Not supported: DS-WPM-A, DS-WG-A, DM-DOB-A (Who-Has), DM-TS-A, DM-UTC-A, DM-RD-A, AE-N-A, AE-LS-A, and COV, scheduling and trending |
| Services initiated | Who-Is, ReadProperty, ReadPropertyMultiple, WriteProperty, SegmentACK |
| Services executed | I-Am (received); over MS/TP, any confirmed request is answered with Reject (unrecognized-service) |
| Segmentation | Receives segmented responses (window up to 16, 64 segments advertised on BACnet/IP); never sends a segmented request. Over MS/TP: no segmentation, 480 octets |
| Standard object types supported | None as a server. As a client it shows Analog/Binary/Multi-state Input/Output/Value, Integer Value, Positive Integer Value, Large Analog Value and the Device object; Calendar, Event Enrollment, File, Notification Class, Program, Schedule, Trend Log, Event Log, Trend Log Multiple and Date Value can be listed optionally (settings.EXTRA_TYPES; names from bacpypes3's ObjectType) |
| Data link layers | BACnet/IP (Annex J, UDP 47808, as foreign device or directly); MS/TP master at 9600, 19200, 38400, 57600, 76800, 115200 baud, MAC 0-127 |
| Device address binding | Dynamic, from I-Am; routed devices from the SNET/SADR of I-Am |
| Network options | Foreign device registration with a BBMD; reads BBMD tables (BDT, FDT); not a router, not a BBMD |
| Character sets | Decodes UTF-8, IBM/Microsoft DBCS, JIS X 0208, UCS-4, UCS-2, ISO 8859-1; any string bacpro writes is UTF-8 |
| Write safety (bacpro rules, not BACnet rules) | Confirmation naming the target; priorities 1-2 need an extra acknowledgement; relinquish limited to the slots bacpro wrote; writes sent once on a proven route and never redirected |
