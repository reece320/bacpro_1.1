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
| 6adc050 | Unanswered sweep probes not logged frame by frame | Rejected | the Traffic panel shows the bytes that went out and what came back; leaving out requests nobody answered would show less traffic than the site saw. The panel keeps the newest 200 frames, so a sweep cannot grow it, and the scan list says which units answered. Looked at again after the sweep rework (`8fc55c4`) |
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
| 66ae41c | L3 delete root build-windows.yml | Ported | `1d1291f` (it was a stale copy GitHub never runs) |
| 66ae41c | L4 device instance 0 is a real device | Ported | `ee40793` (S2: an unnamed request at a router went to device 0) |
| 66ae41c | L5 probe() applies its timeout | Already in main | test_modbus section 8 |
| 66ae41c | L6 toast styles for "ok" and "warn" | Ported | `42a4c45` added the amber `.toast.warn`; an "ok" toast keeps the base rule's green border, so it needs no rule of its own |
| 66ae41c | L7 tests | Ported | recheck, explanation and probe-timeout tests are in the ported suites |
| 4d66549 | server.py standalone binds 127.0.0.1 | Already in main | `app.run(host="127.0.0.1")` |
| 4d66549 | paths.py, one VERSION | Ported | `92a9746` (keeps BACPRO_DATA_DIR, which vigilant dropped) |
| 4d66549 | Unused imports, dead locals, logging | Ported | `213fbf1` (flake8 --select F clean). Server messages use logging; the last print, when the Modbus section cannot load at start-up, became a log warning in `789c5ba` (the windowed exe has no console, so the print was lost) |
| 4d66549 | Unused CSS, `.dirty` style | Ported | `.dirty` was already in main; the unused `.mod-bar`, `.poll-row` and `.type-id` rules removed in the Phase 5 settings-copy commit |
| 4d66549 | requirements-dev.txt | Superseded | main's requirements.txt carries the test-only section |
| 4d66549 | CHANGELOG.md, README, BUILD.md, GITHUB.md | Ported | CHANGELOG `f58e679`, `42e7583`; README `94b09c1` (version notes in docs/HISTORY.md); BUILD.md and GITHUB.md `93c4072` |
| 4d66549 | Screenshots retaken | Ported | taken again from this branch's interface by tools/screenshots.py: the README shots (summary, points, command, traffic) and docs/audit/phase5/*_after_* |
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
| da67320 | portwatch.py extracted | Rejected | Structure only: moving the code changes no behaviour and adds review risk for no fix (the launcher's port handling is covered by vigilant's port tests, ported with adaptations as tests/test_launcher_port.py) |
| da67320 | Optional code signing | Rejected | Signing needs the owner's certificate and a decision on where it is kept (repository secrets) and which timestamp server to trust; that is the owner's call, not an audit fix. Noted for the owner in AUDIT_REPORT.md |
| da67320 | WCAG AA contrast, axe-core | Ported | `8e89817`: tests/test_ui_sizes.py runs axe-core 4.14.1 (WCAG 2.2 AA rules) on every view at 1280x720, 1366x768, 1920x1080, 125 % and 150 % |
| da67320 | README API table | Ported | `91bfc00` (every route, checked by tests/test_api_reference.py) |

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
| Modbus sweep: one probe per unit on a few persistent connections | Superseded | `8fc55c4`: the owner chose pace-driven connections over safety-review's two (decision B, docs/audit/PHASE5_PROPOSAL.md item B): 1, 4 or 8 persistent connections by Network load, one unit at a time on each, with the pipelined burst |
| server.py binds loopback; non-loopback peers refused | Ported | `8b3f480` |
| CSV formula guard | Ported | `9be8083` (N5) |
| MS/TP: listen before joining, duplicate MAC, token rules, Reply-Postponed, one Poll-For-Master per pass, echo | Superseded | by friendly-bohr's stack (`f70dbb0`), which has each rule: main's tests/test_mstp_conformance.py (token never generated on a busy trunk, lost-token regeneration, reply-timeout release, Reply Postponed, echo) and friendly-bohr's test_mstp.py (MAC clash, listen before joining) pass on it; safety-review's far-successor and one-poll-per-pass checks ported as tests/test_mstp_far_successor.py and pass. safety-review's own frame codec was not taken: its length field counts the data CRC ("length = data + 2") and it sends a data CRC on a zero-length frame, so its Token from 5 to 0x10 is `55 FF 00 10 05 00 02 73 00 00` where bacnet-stack's unit test (test/bacnet/datalink/crc: header 00 10 05 00 00, CRC 0x8C) and main's test give `55 FF 00 10 05 00 00 8C` |
| MS/TP Who-Is range encoding | Already in main / checked | `f70dbb0`: test_ranged_who_is_uses_unsigned_limits decodes the limits with bacpypes3 (1000-2000) |
| Server MS/TP read/write device kwarg | Already in main | |
| Settings copy | Ported | Phase 5 settings-copy commit: the Discovery labels and hints. "Routed networks" keeps its name (the connection panel and the help use it). The branch's Polling note was already in; its Routing and Writes copy is not taken: the audit's wording is newer and exact (auto BBMD before each broadcast scan; relinquish releases only lower slots bacpro wrote) |

## claude/friendly-bohr-lfjsoj (12 commits)

Commit numbers in parentheses after an audit commit's title name the branch
commit it came from.  Three were named wrongly when committed: `bdc4fb7`
and `94f0b23` say 248c89b but came from 6741c55, and `dbeb03a`'s version
check came from bb27292, not 248c89b.  `0a2b5c3` corrects the references in
code and tests; pushed history was not rewritten.

| Commit | Item | Status | Where / reason |
|---|---|---|---|
| 7626353, 3a7cc85, 399ee38 | MS/TP data link, listen before joining, MAC clash, Auto MAC, auto baud | Ported | `f70dbb0` (stack and server), `5d0304c` (console); chosen over main's by the RS-485 hub / bacnet-stack run (numbers in the commit); main's MS/TP tests pass on it, rewritten only where they used removed internals. Kept from main: one send per write and "may have applied" wording, the shared confirmed-request header, MstpError for an oversize frame. Fixed on top: a too-long frame is skipped whole (`3197e35`) |
| 4133f04, 5d09943 | RS-485 converter identification (NOVUS USB-i485, Carrier/ALC USB Link), Test adapter, RTS, drivers | Ported | `f70dbb0`, `5d0304c` (MS/TP side; test_adapters.py 85/85); `f6fe15b`, `5b10a8a` (Modbus RTU side) |
| 3a7cc85 | Routed MS/TP devices; interop harness | Ported | routed MS/TP and tools/rs485_hub.py, tools/interop_mstp.py in `f70dbb0`; test_mstp.py's routed section passes |
| 3a7cc85, 5d09943 | Modbus RTU: echo cancellation, reconnect after unplug, Find line settings, converter names, direction control | Ported | `f6fe15b` (transport, line finder, detect API), `5b10a8a` (sidebar) |
| 3a7cc85 | Modbus RTU broadcast (unit 0) | Rejected | main refuses unit 0 (`f502261`, safety-review): a broadcast write is executed by every slave on the line and none answers, so it cannot be confirmed or read back |
| bbe4b0e | Error-code names to ASHRAE numbering | Already in main | names match bacpypes3 (tests/test_bacnet_audit.py) |
| bb27292 | BBMD unregister (Delete-FDT-Entry), renewal failures reported with time left, renewal thread stopped on close, old FDT left on a BBMD change | Ported | `1f79e22`, `4d16950` (test timing) |
| bb27292 | A failed inventory save stays dirty and is logged | Ported | `9811ed1` |
| bb27292 | Exe version resource from the version file; version strings tested | Ported | `8438ac6` (resource, CI check), `dbeb03a` (console rail from the service); main's tests/test_version_source.py already covered the version strings |
| bb27292 | Scan again called an undefined startScan() | Already in main | N3 `1c7f162`; ESLint no-undef in tests/test_js_lint.py |
| bb27292 | Routed SegmentACK on the request's socket with DNET/DADR | Already in main | D-23, `_send_segment_ack` |
| bb27292 | requirements-dev.txt, required oracles fail CI | Already in main | requirements-dev.txt, BACPRO_REQUIRE_ORACLES in both workflows |
| bb27292 | "rows start as probing" flake | Already in main | main's check does not race (no failure in any run of this audit) |
| bb27292 | README API table | Ported | `91bfc00` (every route, checked by tests/test_api_reference.py) |
| 248c89b | Test network guard | Ported | `078d4ed`, `286920b` |
| 248c89b | Modbus traffic log lock (32 sweep threads) | Ported | `f6fe15b`; test_modbus.py concurrent-merge check |
| 248c89b | Escape handled twice | Already in main | `onEscape` handles it once |
| 248c89b | CSV / JSON export is the filtered, sorted table | Ported | `0b07522` |
| 248c89b | A foreign program on the HTTP port: say so and exit 1 | Rejected | main moves to the next free port instead and says so (`6fb3103`, vigilant 041569a), covered by tests/test_launcher_port.py |
| 248c89b | Unbindable port reported with the reason and --port N+1 | Ported | `ecab65d` |
| 248c89b | /api/diagnose: no "unreachable" detail for a working device | Ported | `45c4e9d` |
| 248c89b | Simulator indexed point and object-list lookups | Ported | `d6bb791`; and `75bd27e`, found while porting test_scale.py: simulators on port 0 could share a port through SO_REUSEADDR |
| 248c89b | test_scale.py | Ported | `9dd94dc` (simulators on OS-chosen ports) |
| 248c89b | test_browser.py, tools/ui_e2e.js | Ported | `9d5cdcc` as test_browser.py and tests/e2e/ui_flow.js, with the write and relinquish confirmations main requires; porting it found `5a7a171` (poll interval not re-armed on a device switch) |
| 248c89b | test_run.py (launcher) | Ported | `ecab65d` tests/test_launcher_shutdown.py; `3849df1` (the test opened the runner's real default browser on Windows; new heartbeat check) |
| 248c89b, 6741c55 | test_api.py | Ported | as test_api.py, adapted to main's write rules (the commit lists each change); 111/111 |
| 248c89b | test_modbus.py gateway exceptions | Ported | `2893111` tests/test_modbus_gateway_sweep.py, against a raw MBAP gateway written in the test |
| 248c89b | tools/smoke_exe.py; CI smoke-tests the exe | Ported | `ef87a75` (run on the built exe in build-windows.yml; tests/test_smoke_tool.py runs it on the source) |
| 248c89b | CI runs tests under bash so a failing file fails the job | Already in main | build-windows.yml `defaults: run: shell: bash`, one `python run_tests.py` step |
| 248c89b | README counts, screenshots | Superseded | Phase 7 README; screenshots in docs/audit/ (Phase 5) |
| 6741c55 | Device ID filter validation | Ported | `bdc4fb7` |
| 6741c55 | Automatic foreign-device registration | Ported | `94f0b23`; changed: a Device IP scan does not register (it broadcasts nothing that a BBMD would need to forward) |
| 6741c55 | SIGTERM/SIGBREAK shut down like Ctrl+C; unregister, leave the MS/TP ring, close Modbus; close the app window | Ported | `ecab65d` |
| 6741c55 | Status bar shows the real refresh interval | Ported | `990c8b9`, `5a7a171` |
| 6741c55 | Test fleets below 32768 | Superseded | the ported fleets use OS-chosen ports instead (`6e871a4`, `9dd94dc`, `75bd27e`), so nothing can clash |
| 6741c55 | Remove the stale top-level client.py | Already in main | `050d93f` (awesome-johnson) |
| 6741c55 | Remove the stale top-level build-windows.yml | Ported | `1d1291f` (same as vigilant 66ae41c) |
| 3921439 | A send failure no longer hides a timeout (offline polls on Windows) | Already in main | `5fe33e9`, tests/test_send_failures.py |
| 3921439 | A Modbus unit answering in more than 250 ms is found by a sweep | Already in main | main's exchange_many waits to the deadline; the branch's 350 ms check passes on audit/v1.10 (units 1-3 found, 1-5 in the traffic log), and tests/test_modbus_conformance.py's 400 ms gateway covers it |
| 1f5a96c | Temporary Windows diagnostic | Rejected | temporary by its own description |
| e1486b2 | README test counts | Superseded | Phase 7 README |

Checks in the branch's tests that main's safety rules deliberately fail
(main wins): a write at priority 1 without confirm_life_safety; all sixteen
slots written (priority 6 is refused); a plain relinquish clearing every
slot (only bacpro's own, and priority 1-2 needs confirmation); the
command-log count that followed from those.
