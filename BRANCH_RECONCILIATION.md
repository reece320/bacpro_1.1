# Branch reconciliation (audit/v1.10)

Baseline: `main` at `c0991fa` (1.9.0). No branch was merged. Behaviour was
ported onto `audit/v1.10` one fix per commit, each with a test that fails
first, using the branch's own tests as the specification. No branch has been
deleted.

Status values:

* **Already in main**: main had the behaviour (or a stricter form) before the audit.
* **Ported**: brought over, with the audit commit(s) that did it.
* **Rejected**: not taken, with the reason.
* **Superseded**: the branch's later commits, or main, replaced it.
* **Deferred**: belongs to a later phase; the phase is named.
* **Pending**: not yet decided (work in progress).

When main and a branch solved the same problem, the version kept is the one
that passes both sets of tests; the reason is given.

## How the branch tests were used

Vigilant's test scripts were run against this branch's code in a scratch
copy (`vigilant` `test_*.py` over `audit/v1.10`). Two harness differences
had to be relaxed in that copy only, because they were tests of vigilant's
older wire format and not of behaviour:

* vigilant's fake routers require PDU octet 0 to be `0x00`; main sends
  `0x02` (segmented-response-accepted), which is valid (clause not
  verified);
* vigilant's routed-write test warmed up with a read that only worked on
  the old simulator, in which routed objects answered local requests.

Results: protocol 32/32, inventory 64/64, modbus 61/61, routing all pass
with the relaxed fakes, points and discovery pass except the checks listed
as Rejected below. The one real failure found that way (a device that stops
answering RPM, test_points) was fixed in `3bb90ae`.

## claude/vigilant-pasteur-20dy6u (14 commits, 1.8.2 to 1.8.8)

| Commit | Item | Status | Where / reason |
|---|---|---|---|
| 89af500 | No bare unicast to a router for a routed device | Already in main | D-18; one routed rung `6677ec6` |
| 89af500 | Late replies accepted | Ported | `059b340` |
| 89af500 | Routed throttle (1 per device, 2 per router), 2.5 s floor | Ported | `6677ec6` |
| 89af500 | RTT, RPM support and breaker keyed per device | Already in main | `_dev_key` |
| 89af500 | Error-PDUs are not RPM rejects; error-code names | Ported | `9fd6854` (classified by error class, stricter than vigilant's wording-only change); names already match bacpypes3 (tests/test_bacnet_audit.py) |
| 89af500 | Locate a never-scanned instance at a router | Ported | `258efea` (S1: identity read before any request) |
| 89af500 | SegmentACK through the router (DNET/DADR) | Already in main | `_send_segment_ack` |
| 89af500 | Writes and priority-array reads name the controller | Already in main | `device=` on every call |
| 89af500 | Longer summary bound for routed devices; second scan pass | Superseded | main's in-thread 3.5 s budget plus the recheck endpoint and one automatic retry (`e78e967`, `393ec89`); vigilant's own 12256f8 removed the second pass; vigilant's `EXECUTOR.submit().result(timeout)` bound is the pool deadlock main documents |
| adf7a66 | Ignore bytecode caches | Already in main | `.gitignore` |
| 12256f8 | Routed point loads target the right controller | Already in main / Ported | object-list reads name the device; `6677ec6` |
| 12256f8 | Batches sized from each controller's Max-APDU | Already in main | `MAX_APDU` per device |
| 12256f8 | Whole object-list read only when it fits unsegmented | Rejected | main supports segmentation: one round trip instead of ~94 on a device that segments; a non-segmenting device answers with one Abort per walk |
| 12256f8 | Check the device answers before single reads | Ported | `b43c372`, `3bb90ae` |
| 12256f8 | Separate router slot for a VAV that just timed out | Ported | `6677ec6` (suspect lane) |
| 12256f8 | Invoke IDs reserved, never reused while pending | Ported | `059b340` |
| 12256f8 | MS/TP console path (device kwarg) | Ported | task "MS/TP console" commits; see AUDIT_PROGRESS |
| 12256f8 | Modbus TCP reconnect, stale transaction ids, refused-unit retry, FC 43 over RTU | Already in main | D-33..D-38 (`dc6552a`); tests ported `b43e212` |
| 12256f8 | Retry unreadable UI, recheck endpoint | Ported | `e78e967`, `393ec89` |
| 041569a | Name the program holding UDP 47808; reclaim the port | Ported | `7d4ef41` |
| 041569a | Close processes named "bacpro*" automatically | Rejected | a prefix match also hits third-party programs; bacpro never closes another program (tests/test_port_owner.py) |
| 6adc050 | Sweep waits the whole budget; Windows reset = connection failure | Already in main | D-34; test ported `b43e212` |
| 6adc050 | FC 43 "illegal function" counts as online | Rejected | an exception to FC 43 may come from a gateway that does not forward it, which would list phantom units; since `dc28988` the probe read goes first and finds a real unit by its FC 3 reply |
| 6adc050 | Unanswered sweep probes not logged frame by frame | Deferred | Phase 4/5 (sweep rework): hiding unanswered requests from the Traffic panel is an interface trade-off |
| 6adc050 | Windows tests under bash so failures fail the build | Superseded | `be8fa2d` (N6) |
| 23361b3 | Requests leave from the adapter's own socket (BMS host) | Already in main | `_sender_for`; vigilant's BMS-host test passes |
| 12ef110 | Devices that ignore RPM; offline stops early | Ported | `b43c372`, `403b1c5` |
| 12ef110 | Unreadable controllers retried once after a scan | Ported | `393ec89` |
| 12ef110 | tools/ui_check.js full UI walk | Superseded | main's e2e scripts run inside the guarded app (tests/guarded_run.py); the walk is the starting point for the Phase 5 browser check |
| d702117 | C1 own route only; refusal of an unlocated controller | Ported | `258efea`, `6677ec6` |
| d702117 | H1 a second silent RPM before demotion | Ported | `b43c372` |
| d702117 | H2 one socket for routed requests | Ported | `6677ec6` |
| d702117 | M1 BBMD traffic from bacpro's own socket | Ported | `1b5b88c` |
| d702117 | `_sender_for` asks the OS for off-subnet hosts | Already in main | `_os_source_ip` |
| d702117 | M4 Windows CI runs more tests | Superseded | `be8fa2d` runs the full suite |
| d702117 | test_bbmd independent of a saved device cache | Already in main | every test process gets a fresh data folder (`f48ea60`) |
| f69482c | test_points finds the cache through the data folder | Already in main | `paths.data_dir()`, BACPRO_DATA_DIR |
| 25e408f | C1 tests pick a routed route explicitly | Not applicable | fixes vigilant's own C1 tests; main's S1 tests (tests/test_routed_identity.py) select by instance |
| 45f2757 | Fake router frees its buffer before replying | Not applicable | vigilant's harness; main's routing tests pass on Windows CI |
| 66ae41c | M3 silent controller on a BMS host: "offline" first | Already in main | `_unreachable_detail` |
| 66ae41c | M5 ui_check.js safety switches | Superseded | ui_check.js not adopted (see 12ef110) |
| 66ae41c | L1 nested constructed values | Ported | `7702296` (own implementation, checked against bacpypes3) |
| 66ae41c | L2 remove segment reassembly | Rejected | main reassembles segmented replies (verified against bacpypes3, D-23) |
| 66ae41c | L3 delete root client.py | Ported | `050d93f` |
| 66ae41c | L3 delete root build-windows.yml | Deferred | Phase 7 dead-file removal (it is a stale copy GitHub never runs) |
| 66ae41c | L4 device instance 0 is a real device | Ported | `ee40793` (S2: an unnamed request at a router went to device 0) |
| 66ae41c | L5 probe() applies its timeout | Already in main | test_modbus section 8 |
| 66ae41c | L6 toast styles for "ok" and "warn" | Deferred | Phase 5 (approval checkpoint) |
| 66ae41c | L7 tests | Ported | recheck, explanation and probe-timeout tests are in the ported suites |
| 4d66549 | server.py standalone binds 127.0.0.1 | Already in main | `app.run(host="127.0.0.1")` |
| 4d66549 | paths.py, one VERSION | Ported | `92a9746` (keeps BACPRO_DATA_DIR, which vigilant dropped) |
| 4d66549 | Unused imports, dead locals, logging | Deferred | Phase 7 |
| 4d66549 | Unused CSS, `.dirty` style | Deferred | Phase 5 |
| 4d66549 | requirements-dev.txt | Superseded | main's requirements.txt carries the test-only section |
| 4d66549 | CHANGELOG.md, README, BUILD.md, GITHUB.md | Deferred | Phase 7 |
| 4d66549 | Screenshots retaken | Deferred | Phase 5 (docs/audit/) |
| 4d66549 | .gitignore for .venv, build, dist, installer/Output | Ported | with this file's commit (also .pytest_cache) |
| da67320 | DNS rebinding, cross-site requests | Already in main | `refuse_forged_requests`; tests/test_security.py ported |
| da67320 | Typed device-summary fields | Ported | `584ea97` |
| da67320 | CSP and security headers | Ported | `3af803c` |
| da67320 | Simulators default to loopback | Ported | BACnet already; Modbus `256cb26` |
| da67320 | Command log saved and exported | Ported | `55011ca` |
| da67320 | Keyboard point rows | Ported | `ddef355` |
| da67320 | Firewall rule scoped to bacpro.exe | Ported | `fd18536`, `d6b0985` |
| da67320 | Launcher checks its port | Ported | `6fb3103` (never closes another bacpro) |
| da67320 | Tests for undocumented routes | Ported | `d5da691` |
| da67320 | Inventory saves serialised, failed saves retried | Ported | `f8fe645` (snapshot taken inside the lock, which vigilant's is not) |
| da67320 | Decoders raise only ValueError (fuzz) | Ported | `8ee4554` |
| da67320 | portwatch.py extracted | Deferred | Phase 7 (structure only) |
| da67320 | Optional code signing | Deferred | Phase 6 |
| da67320 | WCAG AA contrast, axe-core | Deferred | Phase 5 |
| da67320 | README API table | Deferred | Phase 7 |

Vigilant checks rejected in the spec run (main's version kept):

* test_discovery "RPM header 0x00" and "I-Am max APDU 5": written before
  main's 1.9.0 conformance work; main sends `02 65` and accepts 1476 octets.
* test_mstp "length = data + 2": main's frame length counts data octets
  only, which main's interop run against bacnet-stack confirms.
* test_points relinquish: main releases only priorities bacpro wrote
  (safety-review), stricter than vigilant's "release every slot".
* test_points one-lost-RPM: same behaviour, different internal API; main's
  own test passes.
* test_routing `_send_plan(include_direct=True)`: a Diagnose comparison rung
  to the router itself; D-18 removed bare rungs because the answer is the
  router's, not the device's.
* test_port stale-bacpro auto-close: see 041569a.

## claude/awesome-johnson-xma2nl (1 commit)

| Commit | Item | Status | Where / reason |
|---|---|---|---|
| 74c206c | Remove the dead root client.py | Ported | `050d93f` (cherry-picked) |

## claude/safety-review-v1.9 (1 commit, b9fd19a)

| Item | Status | Where / reason |
|---|---|---|
| Relinquish only priorities bacpro wrote | Ported | `e81137d` |
| Priority 6 refused | Ported | `3702516` |
| P1-5 always confirmed | Already in main (stricter) | every write and relinquish has a mandatory confirmation naming the target; P1-2 a second one and a server-side guard |
| NaN, infinity, invalid binary and multi-state values refused | Ported | `574642a` |
| Network load setting on every BACnet request | Ported | `1a5d2d5` (limits live in the client's `_transact`) |
| One Who-Is per adapter | Ported | `95dcaf9` |
| Routed ladder de-duplicated | Ported | `6677ec6` |
| Polling adapts to sweep time | Ported | `e0dd53f` |
| Modbus TCP transaction-id matching, RTU unit/function check, FC 43 over RTU, writes never retried | Already in main | D-33..D-38; `_write` uses `retries=0` |
| Modbus unit 0 refused | Ported | `f502261` |
| Modbus sweep: one probe per unit on a few persistent connections | Pending | sweep rework (Findings in AUDIT_PROGRESS) |
| server.py binds loopback; non-loopback peers refused | Ported | `8b3f480` |
| CSV formula guard | Ported | `9be8083` (N5) |
| MS/TP: listen before joining, duplicate MAC, token rules, Reply-Postponed, one Poll-For-Master per pass, echo | Superseded | by friendly-bohr's stack (`f70dbb0`), which has each rule: main's tests/test_mstp_conformance.py (token never generated on a busy trunk, lost-token regeneration, reply-timeout release, Reply Postponed, echo) and friendly-bohr's test_mstp.py (MAC clash, listen before joining) pass on it; safety-review's far-successor and one-poll-per-pass checks ported as tests/test_mstp_far_successor.py and pass. safety-review's own frame codec was not taken: its length field counts the data CRC ("length = data + 2") and it sends a data CRC on a zero-length frame, so its Token from 5 to 0x10 is `55 FF 00 10 05 00 02 73 00 00` where bacnet-stack's unit test (test/bacnet/datalink/crc: header 00 10 05 00 00, CRC 0x8C) and main's test give `55 FF 00 10 05 00 00 8C` |
| MS/TP Who-Is range encoding | Already in main / checked | `f70dbb0`: test_ranged_who_is_uses_unsigned_limits decodes the limits with bacpypes3 (1000-2000) |
| Server MS/TP read/write device kwarg | Already in main | |
| Settings copy | Deferred | Phase 5 |

## claude/friendly-bohr-lfjsoj (12 commits)

| Commit | Item | Status | Where / reason |
|---|---|---|---|
| 248c89b | Test network guard | Ported | `078d4ed`, `286920b` |
| 7626353, 3a7cc85, 399ee38 | MS/TP data link, listen before joining, MAC clash, Auto MAC, auto baud | Ported | `f70dbb0` (stack and server), `5d0304c` (console); chosen over main's by the RS-485 hub / bacnet-stack run (numbers in the commit); main's MS/TP tests pass on it, rewritten only where they used removed internals. Kept from main: one send per write and "may have applied" wording, the shared confirmed-request header, MstpError for an oversize frame. Fixed on top: a too-long frame is skipped whole (`3197e35`) |
| 4133f04, 5d09943 | RS-485 converter identification (NOVUS USB-i485, Carrier/ALC USB Link), Test adapter, RTS, drivers | Ported (MS/TP side) | `f70dbb0`, `5d0304c`; test_adapters.py 85/85. The Modbus RTU side comes with the RTU port |
| 3a7cc85 | Routed MS/TP devices; Modbus RTU fixes; interop harness | Ported (MS/TP, harness) / Pending (Modbus RTU) | routed MS/TP and tools/rs485_hub.py, tools/interop_mstp.py in `f70dbb0`; test_mstp.py's routed section passes |
| 5d09943 | Modbus RTU reconnect, Find line settings | Pending | |
| bbe4b0e | Error-code names to ASHRAE numbering | Already in main | names match bacpypes3 (tests/test_bacnet_audit.py) |
| bb27292 | BBMD unregister and renewal reporting, Scan again, routed SegmentACK | Pending (Scan again and SegmentACK already in main: N3 `1c7f162`, `_send_segment_ack`) | |
| 6741c55 | Device ID filter validation, automatic BBMD registration, clean exit | Pending | |
| 3921439 | Offline-device polls on Windows; slow Modbus units in a sweep | Pending (both addressed on main: `5fe33e9`, `dc28988`; to compare) | |
| 1f5a96c | Temporary Windows diagnostic | Rejected | temporary by its own description |
| e1486b2 | README test counts | Superseded | Phase 7 README |
| 248c89b | API, scale, launcher and browser suites | Pending | |
