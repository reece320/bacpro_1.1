# bacpro v1.10 audit: progress log

Resume from here. Branch `audit/v1.10`, started from `main` at `c0991fa` (1.9.0).

## How to run anything safely

All tests and app runs go inside a network namespace with no route off the
machine. Outside this repo (not committed, recreate as needed):

```bash
# /home/user/bin/isolated : unshare --net, lo up, veth v0 10.99.0.1/24 <-> v1
# (no address on v1), default route via v0.  A Who-Is broadcast leaves v0
# and is dropped at v1.  curl to github.com fails inside it.
/home/user/bin/isolated python run_tests.py
```

Python deps live in `/home/user/venv` (flask, pyserial, psutil, pytest,
bacpypes3 0.2.0, pymodbus 3.16.3, pyflakes). System pip cannot install Flask
(Debian-owned blinker), so use the venv.

Reference stacks built outside the repo:
* `/home/user/ext/bacnet-stack` (GitHub `bacnet-stack/bacnet-stack` at `d079897`, 15 Dec 2026), B/IP build: `bin/bacserv`, `bacrp`, `bacrpm`, `bacwi`.
* `/home/user/ext/bacnet-stack-mstp`, `make BACDL=mstp server`: `bin/bacserv` for MS/TP.

Branch worktrees for side-by-side runs: `/home/user/wt/{main,vigilant-pasteur-20dy6u,friendly-bohr-lfjsoj,safety-review-v1.9}`.

## Baseline (main c0991fa, isolated namespace)

| Suite | Checks | Pass | Fail | Skip | Time |
|---|---|---|---|---|---|
| Legacy scripts (10) | 733 | 733 | 0 | 0 | ~107 s |
| pytest `tests/` | 271 | 271 | 0 | 0 | 114 s |
| **Total** | **1004** | **1004** | **0** | **0** | 3 min 40 s wall |

Per script: protocol 1.8 s, mstp 2.6, bbmd 4.2, modbus 5.6, modbus_api 0.5,
discovery 56.7, inventory 1.3, routing 20.3, points 13.0, ui 0.3.

The first run failed one check (`broadcast I-Am can be sent`) only because
the namespace had no default route, so 255.255.255.255 was unreachable. A
site laptop always has one; the namespace now does too (dead-end veth).

## Remote branches vs main (git fetch, 16 Dec 2026)

main has not moved: still `c0991fa`. Section 3 of the brief stands as written.

| Branch | Ahead | Behind | Note |
|---|---|---|---|
| claude/vigilant-pasteur-20dy6u | 14 | 40 | 1.8.2–1.8.8 field fixes, forked at e7562cf |
| claude/friendly-bohr-lfjsoj | 12 | 34 | RS-485 / MS/TP rewrite, forked at 3c747f7 (1.8.1) |
| claude/safety-review-v1.9 | 1 | 34 | one commit, forked at 3c747f7 |
| claude/awesome-johnson-xma2nl | 1 | 2 | removes root client.py |
| claude/elegant-hypatia-kv9swm | 0 | 1 | merged (1.9.0) |
| claude/gifted-pascal-i7jv0n | 0 | 35 | merged |
| claude/jolly-pasteur-i9adjn | 0 | 11 | merged |

## MS/TP state machine contest (3a)

Harness: friendly-bohr's `tools/rs485_hub.py` + `tools/interop_mstp.py`
against 4 bacnet-stack `bacserv` MS/TP controllers (MACs 2, 3, 7, 12).
A neutral copy of the harness (fixed baud/MAC when the API has no auto
modes) is used for main.

* Frame codec vs Annex G token vector: main OK, friendly-bohr OK,
  **safety-review WRONG** (`55 ff 00 10 05 00 02 73 00 00`: the D-28 bug).
* Round 1, no latency, no echo, 4 devices:

| Impl | 9600 | 38400 | 76800 | 115200 |
|---|---|---|---|---|
| friendly-bohr (auto baud, auto MAC) | PASS, load 2.4–2.9 s/dev, discover 3.8 s | PASS 0.32 s, 4.2 s | PASS 0.24 s, 3.2 s | PASS 0.15 s, 2.2 s |
| main (MAC 13 fixed) | PASS, load 8.0–10.4 s/dev, discover 10.3 s | PASS 0.30 s, 9.7 s | PASS 0.22 s, 9.5 s | PASS 0.19 s, 9.4 s |

(The single collision at 9600 is mac2 over mac3, two bacnet-stack nodes.)

* Round 2, simulated FTDI 16 ms latency timer:
  * 9600: **both fail** with 1-2 collisions involving bacpro, on fixed MAC
    and on auto MAC. bacnet-stack retries the token after its usage timeout
    because latency plus frame time exceed it. This is a converter latency
    limit; friendly-bohr mitigates it on hardware by lowering the FTDI
    latency timer (Needs hardware to prove).
    *Corrected 21 Dec:* these collisions came from the rig, not the
    latency. A pseudo-terminal's drain returns at once, so bacnet-stack
    started its usage timer when it wrote a frame rather than when the
    frame left the line (fixed in 61ce6fc, see Phase 6 below). With that
    fixed, six runs at 9600 baud with 16 ms latency had no collision. The
    latency still puts bacpro's first octet about 20.6 ms after a token,
    past the 15 ms Tusage_delay, so CONFORMANCE MSTP-13 stays Needs
    hardware.
  * 38400 and 115200: both pass.
* Round 3, echoing adapter: 38400 main loads 2.6-5.3 s per device,
  friendly-bohr 0.85 s; both pass at 115200.
* **Decision:** friendly-bohr's MS/TP stack becomes the base. It has to pass
  main's `test_mstp_conformance.py` and `test_mstp.py` unchanged; main's
  FakeSerial/make_bus/make_trunk/MstpSlaveSim harness is kept with a shim
  for the Frame API.

## Done

* Baseline recorded.
* `078d4ed` test network guard (friendly-bohr testenv): no test packet may
  leave the machine; pytest and legacy scripts fail on a blocked unicast.
* `050d93f` dead root client.py removed (awesome-johnson 74c206c, cherry-picked).
* `574642a` NaN, infinity, state 0 and binary typos refused before writing
  (safety-review).
* `3702516` priority 6 refused (safety-review).
* `e81137d` relinquish releases only priorities bacpro wrote (safety-review,
  combined with main's D-01).
* `8b3f480` API refuses any peer but loopback.
* `258efea` **new safety defect S1**: an unscanned routed controller's write
  landed on the router's own device. Identity read plus targeted Who-Is
  before any request; error replies never create routes; simulator no
  longer lets a local request reach a routed controller.
* `059b340` invoke IDs reserved; late replies accepted; a write sent on one
  rung.
* `6677ec6` vigilant routed-device port (3c settled): own adapter socket
  first, per-router/per-device limits with a suspect lane, 2.5 s routed
  floor, one routed rung. test_routing_field.py (35 checks) added to the
  runner.

Suite after 6677ec6: legacy 775/775 (11 scripts), pytest 332/332, no skips.
test_routing.py 20.3 s -> 26.3 s (silent routed devices now get the 2.5 s
floor); counted against Phase 4.

* `f502261` Modbus unit 0 (broadcast) refused in the master itself.
* `1a5d2d5` network load setting (gentle / balanced / fast) for every
  BACnet/IP request (safety-review, built on the per-device limits).
* `e0dd53f` polling never keeps a slow device more than ~20% busy (sweep_ms).
* `95dcaf9` one Who-Is broadcast per adapter, not four.
* `9be8083` **N5** CSV: BOM, CRLF, every cell quoted, formula guard (csv.js).
* `575a04e` **N2** RPM reject over MS/TP is a BacnetError, not a NameError.
* `1c7f162` **N3** "Scan again" works; ESLint no-undef test over app.js.
* `5617b90` **N4** device text never becomes markup. Hostile BACnet device
  (every string plus Max_APDU and other numeric properties as payloads) and
  hostile pymodbus FC43 strings, walked through every screen in Chromium.
  Before: the summary table ran the Max APDU payload. All 101 innerHTML
  sinks audited; 8 more sites escaped; esc() now escapes single quotes.
* `d1c6e1e` **N1** CharacterString decoded in its own character set (UTF-8,
  DBCS with code page, JIS X 0208, UCS-4, UCS-2, ISO 8859-1); never raises.
  Evidence: bacpypes3 encodings, tshark decodes, Python codecs.
* `b898d4b` **N7** vendor names from the ASHRAE list (1708 IDs, via
  Wireshark's auto-updated copy; bacnet.org unreachable here). Checked
  against tshark's own older snapshot.
* `286920b` the guard also covers the app the browser tests start
  (tests/guarded_run.py + BACPRO_GUARD_LOG). Before this the e2e app
  broadcast unguarded; only the namespace kept it in.
* `7740f3a` testenv.pytest_skip: pytest tests skip cleanly when a tool is
  missing, and fail under BACPRO_REQUIRE_ORACLES=1.
* `be8fa2d` **N6** Windows: full suite on every PR as one command, then exe
  and installer built and both started; no PowerShell step can hide a
  failure. Dispatched on audit/v1.10: see Findings for the result.

* `7d4ef41` port holder (vigilant 041569a): the program holding UDP 47808
  is named in a banner and left running; bacpro reclaims the port when it
  frees. Rejected: vigilant's auto-close of processes named "bacpro*".
* `b74b23f` a BBMD-relayed request goes out on the socket that reaches the
  BBMD (Windows CI: the guard caught a send to 10.9.9.9 from the loopback
  socket path).
* `5fe33e9` a rung that cannot be sent never hides a timeout or a reply.
  Windows CI found it: a LAN socket cannot send to 127.0.0.1 there, the
  "Send failed" error looked like an answer, and an offline controller cost
  10-60 s and ~1,000 requests (test_points failed 3 checks on main c0991fa
  on Windows, in two runs, while the job reported success: N6).
* `b28459e` tests decode tool output as UTF-8 (cp1252 on Windows).
* `892b81d` e2e waits for the Modbus link itself; the Linux-only failure
  was the script clicking Write on a view whose link was still opening.

* `403b1c5` a request never takes longer than the timeout its caller gave
  (a pinned route's floor no longer stretches it).
* `b43c372` devices that ignore RPM are read one property at a time, and
  an offline controller is given up on sooner (vigilant 12ef110, d702117).
* `ec735e0`, `d6b0985` Windows smoke test: stop the whole one-file process
  tree before uninstalling; the step ends with its own result, not netsh's.
* `5579bd4` the port-holder test runs on Windows too and fails, not skips.
* `e78e967`, `393ec89` controllers that missed the scan are re-read without
  a new scan, from the API and the UI; a BMS server sharing the port is
  named (vigilant 12256f8, 12ef110).
* `b43e212` Modbus/TCP gateway field quirks and probe timeout tests
  (vigilant 6adc050).
* `7702296` constructed values nested in constructed values decode
  correctly. `8ee4554` a value cut short or of the wrong width is refused
  (ValueError), never misread; decoder fuzz found a struct.error in
  parse_rpm_ack. Vectors checked against bacpypes3.
* `3af803c` Content-Security-Policy and framing, sniffing and referrer
  headers; every e2e script fails on a CSP violation (vigilant da67320).
* `584ea97` a Device property of the wrong type shows "—", not the payload
  (vigilant da67320; tests/test_security.py).
* `fd18536` the Windows firewall rule names bacpro.exe (program=), not every
  program; installer and CI check it (vigilant da67320).
* `55011ca` the command log is saved to the data folder, survives a
  restart, rotates at 5 MB and exports as CSV (vigilant da67320).
* `d5da691` documented API routes with no UI caller still work.
* `92a9746` one VERSION file, one data-folder function that keeps
  BACPRO_DATA_DIR (vigilant's dropped it); exe and installer versions are
  checked against it in CI (vigilant 4d66549, in part).
* `6fb3103` the launcher checks who holds its port: another program -> next
  free port; another bacpro version -> warn and open it, never close it.
* `ddef355` point rows work from the keyboard (Tab, Enter/Space, arrows,
  focus kept across repaint) (vigilant da67320).
* `3bb90ae` a controller that stops answering RPM mid-session still shows
  live values: before, 0 of 23 points had a value (found by running
  vigilant's test_points on this branch).
* `1b5b88c` **M1** BBMD registration, table reads and Distribute-Broadcast
  leave from bacpro's own adapter socket; on a BMS host the replies to the
  shared 47808 receiver went to the BMS server (vigilant d702117).
* `dc28988` a Modbus sweep sends the probe read before FC 43: behind a
  serial gateway a slave silent to FC 43 hid a unit that answers FC 3.
  Also cured an intermittent failure (Windows run 49799800619; 7/40 on
  Linux).

* `9fd6854` an Error-PDU answering RPM is an answer, not a refusal of RPM
  (vigilant 89af500).
* `ee40793` device instance 0 is a real device; an unnamed request never
  goes to it (vigilant 66ae41c L4). **Correction to its message:** it says
  "Before the fix 4 of 5 fail"; in fact 3 of the 4 route/API tests failed
  before the fix and the diagnose test passed by coincidence.
* `f8fe645` inventory saves are serialised and a failed save is retried
  (vigilant da67320).
* `256cb26` the Modbus simulator listens on loopback unless told otherwise
  (vigilant da67320).
* `9b712f1` an offline controller is polled one batch at a time, not every
  batch at once (Linux CI 49807362368 found the burst).
* `1c77e48` BRANCH_RECONCILIATION.md started (vigilant, awesome-johnson,
  safety-review); .gitignore.
* `2aa0cfa` the offline-poll test prints a timeline of every request (time,
  kind, source port) so the Windows count (31, against 15 on Linux) can be
  read from the CI log. Limit unchanged.
* `f70dbb0` **friendly-bohr's MS/TP data link adopted** (bacnet/mstp.py,
  mstp_sim.py, rs485.py, adapters.py, adapter_check.py, server MS/TP API),
  with main's rules kept on top of it:
  * a frame over 501 octets is refused at build time (MstpFrameTooLong);
  * a write is sent once; once its frame has left, a lost reply is
    MstpReplyLost and the user is told the device may have applied it and
    to read back before writing again; a write never sent says "Nothing was
    sent, so nothing was written";
  * confirmed requests use the shared confirmed_header / encode_rpm, so no
    hidden service can be built;
  * Max Master below bacpro's own MAC is refused by the API.
  Evidence: main's test_mstp_conformance.py rewritten to the new Frame API
  with bacpypes3 decoding the ranged Who-Is; friendly-bohr's test_mstp.py
  (145) and test_adapters.py (85); tests/test_mstp_write_once.py (new).
* `3197e35` a too-long MS/TP frame is skipped whole (SKIP_DATA state, as
  bacnet-stack's src/bacnet/datalink/mstp.c does for FrameTooLong); before,
  the receiver searched inside it and found a token hidden in the payload.
  Three tests, all failed before the fix.
* `4d16950` the foreign-device renewal test waits for the renewal (flaked
  once under load with a 0.6 s margin); asserts the renewal is not early.
* `5d0304c` MS/TP sidebar from friendly-bohr: port list with refresh and
  hints, auto baud, auto MAC, direction, Test adapter report, link health in
  the status line and Diagnostics. 16 browser checks (hostile adapter
  strings included) fail on the old UI and pass now.
* `c662a49` safety-review's far-successor checks (successor at MAC 60, no
  extra Poll-For-Master between tokens) run on the adopted stack: pass with
  no code change.

* `f6fe15b` friendly-bohr Modbus RTU through USB converters: echo
  cancellation, link-lost and reopen after unplug, the line finder,
  /api/modbus/detect, the traffic-log lock; `5b10a8a` its sidebar
  (converter names, direction, Find line settings).
* `1f79e22` foreign-device registration: unregister sends
  Delete-Foreign-Device-Table-Entry, renewal failures are reported with the
  time left, close() stops the renewal thread, a BBMD change leaves the old
  FDT (bb27292). `9811ed1` a failed inventory save is logged (bb27292).
* `8438ac6` bacpro.exe carries a Windows version resource read from VERSION;
  the CI smoke step checks it. `dbeb03a` the console rail shows the
  service's version.
* `40c1f7f` the BBMD card browser test waits for the refreshed status (it
  raced in 1 of 5 runs).
* `ecab65d` a terminate request (SIGTERM, Ctrl+Break) shuts down like
  Ctrl+C: unregister from the BBMD, leave the MS/TP ring, close Modbus,
  close the app window, exit 0; an unbindable port is logged with a --port
  hint (6741c55, 248c89b). tests/test_launcher_shutdown.py.
* `bdc4fb7` a Device ID filter a scan cannot use is refused naming the part;
  `94f0b23` "Register as a foreign device automatically" registers before a
  broadcast scan (not before a Device IP scan); `45c4e9d` /api/diagnose
  gives no "unreachable" detail for a working device; `0b07522` CSV / JSON
  export is the filtered, sorted table on screen; `990c8b9` the status bar
  shows the poll interval in use. `0a2b5c3` corrects the branch commit
  named in three of these (see BRANCH_RECONCILIATION).
* `d6bb791` the simulator answers a large controller in linear time
  (20,000-point fixture 36 s to 0.2 s). `75bd27e` simulators on an
  OS-chosen port never share it: with SO_REUSEADDR set on a port-0 bind,
  Linux handed two simulators the same port (5, 7 and 4 pairs in three
  runs of 600); test_scale found 246-249 of 250 devices because of it.
  bacpro's own client never sets SO_REUSEADDR (client.py), so the product
  is not affected.
* `9dd94dc` test_scale.py and `9d5cdcc` test_browser.py (tests/e2e/
  ui_flow.js, with main's write confirmations) run with the suite;
  `6e871a4` test_discovery's fleets bind OS-chosen ports.
* `5a7a171` the live poll is re-armed when another controller is opened:
  after a 5,000-object controller the poll kept its long interval, so a
  small controller opened next showed "Updated" 12 s after it went quiet.
* `3849df1` the launcher idle-timeout test opened the machine's real
  default browser on Windows (webbrowser keeps os.startfile after $BROWSER)
  and hung CI for 40 s; guarded_run.py now swaps in a recorder. New check:
  a page that keeps sending heartbeats keeps a windowless launch alive.
* `f39db4c` a controller that crosses the silence line during a read's
  first attempt is not sent the retry (one datagram per source socket).
  With two adapters an offline poll drops from 21 datagrams to 16 and ends
  in 2.5 s instead of 3.3 s. The offline-poll limit now counts rounds per
  source socket, because the total scales with the PC's adapters.
* `2893111` a unit sweep through a TCP gateway reads 0x0B as absent, 0x0A as
  a gateway fault, 0x06 as busy (raw MBAP gateway in the test; 248c89b).
* `ef87a75` tools/smoke_exe.py: CI runs a demo scan, load, write, readback
  and relinquish on the built exe; tests/test_smoke_tool.py runs it on the
  source.
* test_api.py (friendly-bohr's API suite, adapted to main's write rules):
  111/111.
* BRANCH_RECONCILIATION.md: friendly-bohr complete.

### Phase 1c and fixes found on the way (17 Dec 2026)

* `4dfb8a0` **new safety/accuracy defect**: an AV, BV or MSV without a
  priority array (optional on value objects) was written "at P8" and the
  console then claimed to hold slot 8 and offered relinquish.  Such a
  device ignores the priority and replaces the value.  Now bacpro checks
  for the array first; the write needs `confirm_no_priority_array`, the
  confirmation says "direct write, cannot be relinquished", and relinquish
  is refused with nothing sent.  bacpypes3 device in the tests.
* `cb4fc4c` a device opened while the scan was still reading it kept the
  placeholder "Device-<instance>" in the header and in every write
  confirmation; it now takes the name the controller gives itself.
* `82abab7` **simulator encoding** (found by the interop suite): RP-ACK
  scalars had no [3] wrapper, list kinds put a stray [3] inside the RPM
  [4], MSI/MSO present value was ENUMERATED, binary priority slots were
  Unsigned.  bacpro's lenient decoder hid all four.  BACnet interop suite
  (bacpypes3 both ways, 26 tests) committed with it.
* `325dd34` Modbus interop suite (pymodbus both ways, TCP and RTU; RTU on
  a pty and on socket://, so it runs on Windows with no skip), 14 tests.
* `7c3aa63` pcap replay: BACnet/IP, MS/TP, Modbus TCP and RTU exchanges
  recorded on loopback and dissected by tshark (7 tests).  The BACnet/IP
  simulator test fails on the pre-82abab7 simulator.
* `7ce7e1f`, `8d944e0` test_browser races (rail version read before the
  status reply; a point row clicked before the rows were drawn).
* `15a39bf`, `5e4094c` launcher tests on Windows: the runner's installed
  Chrome was found because Windows re-sets ProgramFiles for each 64-bit
  process; guarded_run.py now points the browser search at an empty folder
  in-process, and any app window started is closed.
* `d5e3b45` **accuracy defect**: a poll in which one RPM
  batch is lost while the others are answered left that batch's rows
  showing the previous poll's values as live (device not flagged, rows not
  marked).  Found by Windows CI at 5e4094c (test_slow_controller: 48 of
  300 rows old, `stale` false).  Each row now carries `stale`; the row
  shows the last value in italics with a "last" tag and a title, the
  drawer says so, the status bar counts "N points not read", and trend
  history skips such rows.

### Phase 2: conformance evidence (17 Dec 2026)

* `c1122e6` MS/TP timing measured on the paced trunk at all six bauds:
  turnaround >= 40 bit times, every write one frame, Tusage_delay.
* `2fb9542` Modbus framing (split and merged TCP segments, t1.5/t3.5 on the
  RTU slave) and data types / CRC against pymodbus.
* `f029128` tshark on bacpro's BVLC foreign-device frames and on routed
  NPDUs (DNET/DADR/hop count, SNET on the answers).
* `2cb52b6` bacnet-stack bacserv MS/TP interop in the suite at every baud
  (Linux CI builds bacserv from a pinned commit; not collected on Windows).
* `1685a4f` comment fix: Tusage_timeout is capped at 35 ms, not 100 ms.
* `31e950d` **MS/TP conformance defect**: an unanswered request was given
  up after 301-304 ms on the wire (Treply_timeout must not exceed 300 ms).
  Timer now 270 ms + adapter latency, at most 290 ms: 271-274 ms measured.
* `5712ced` the Modbus pcap tests read an FC 6 value from either
  Wireshark's 4.2 or 4.6 field (CI moved to tshark 4.6.4).
* `ee4a252` CONFORMANCE.md (80 rows: 48 Pass, 17 Not tested, 8 Not
  supported, 4 Deviation, 3 Needs hardware, no Fail) with a draft PICS;
  tests/test_conformance_doc.py checks the table.

### Phase 3: accuracy (17 Dec 2026)

Evidence is a bacpypes3 controller (independent stack) read through the
API (tests/test_point_accuracy.py, tests/test_write_readback.py) and the
real console in Chromium (tests/test_accuracy_ui.py, test_stale_rows_ui.py).

* `bd5adfe` NaN/Inf readings put a bare NaN token in /api/device (the
  browser's JSON.parse refuses it: the page failed to load); 0.004 shown
  as "0.00"; "nan"/"inf" labels; a multi-state input without State_Text
  showed nothing.  Strict JSON provider, NaN/+Inf/-Inf named, two
  significant digits for tiny values, the number when a state text is
  missing.  7 of 17 checks failed before.
* `afff081` Windows CI 49966632879 (Python 3.11): an offline poll sent its
  groups in parallel because time.time() moves in ~15.6 ms steps there and
  "heard after the mark" compared timestamps.  Replies are now counted.
  Reproduced locally with a 1/64 s clock (28 datagrams, 4 groups at once).
* `b0e3ab2` Decimal places reached only the value shown after a write (the
  table showed 21.46, then 21.5 after a write, then 21.46); a written MSO
  showed its number; the drawer's big value was the commanded slot, not
  Present_Value (a fan in hand showed "Stopped" while running).  All 8
  browser checks failed before.
* `42a4c45` the write answer carries priority_array and active_priority
  (same RPM, one round trip); the toast says "but P5 is in control: the
  present value is 30.0" when a higher slot holds the point, and who took
  over after a relinquish.
* `98c602c` search, sort, type filter, chips and the Live pill redrew the
  table from the point list captured when the device was opened: the first
  values came back (and "last" marks vanished) until the next poll, for
  good while paused.
* `6556c2c` CSV/JSON exports carry the "last value" mark (`value_note`,
  `stale`, `device_answering`), as the screen does.
* `906a2bf` every default point type (AI AO AV BI BO BV MSI MSO MSV) read
  from bacpypes3: value, display, units, status; binary texts as the
  drawer reads them.

Phase 3 closed: full local run at 906a2bf (oracles and e2e required,
bacserv MS/TP interop included) ALL PASSED: every legacy script, pytest
889 passed.  CI at 42a4c45: Linux 49977046758 and Windows 49977044107
both pass.

Display decisions: the table follows the Decimal places setting (default
1, as before for the value after a write); the server's
present_value_display keeps two places for API users.  The binary table
still shows On/Off rather than the device's active/inactive texts (the
drawer shows the texts): proposed for the Phase 5 list. Built after the
owner's approval in cd5c42f.

### 3c decisions

* **`_send_plan` on a PC that also runs a BMS server.** Decided: while
  another program is bound to bacpro's BACnet port, no request leaves from
  bacpro's 47808 receiver (`ba46e72`). Its replies go to the program bound
  to <IP>:47808, which may match bacpro's invoke ID to a request of its
  own. Requests lead with bacpro's own per-adapter socket (main, 23361b3);
  where bacpro holds 47808 alone the receiver rung stays.
* **The 250 ms adaptive-timeout floor.** Kept for speed on healthy
  controllers, but it exposed an accuracy defect: a controller trained to
  the floor that slowed down was shown as not answering for ever, because
  no wait was ever as long as its reply. Fixed by backing the timeout off
  on each timeout, up to the unknown-device 1.5 s (`e6a5682`). Measured
  with the simulator (300 points, trained to the floor, then slowed):
  overlapping latency 0.05-0.4 s read fresh at once; 0.8 s was stale for
  ever before, fresh on the second poll after. A busy controller (0.2 s
  per RPM, one at a time) recovers after about 18 s (never before): the
  remaining cost is the source ladder re-sending each request from every
  socket when the pinned rung times out, which adds load to a controller
  that is already slow. The pinned-rung-then-ladder rule is deliberate
  (tests/test_pinned_route_timeout.py: a stale pin must still find another
  route within the caller's timeout), so this is left for the Phase 4
  load work rather than changed here.
* **TEST_REPORT section 4.** 1 (Modbus sweep through a gateway): exception
  classification now covered end to end (`2893111`); the concurrency part
  is the sweep rework. 10 (RTU echo): fixed with the friendly-bohr RTU port
  (`f6fe15b`, tests/test_modbus_rtu_echo.py, including "an echoed write is
  never taken for the reply"). 12 (Binary Input state texts): fixed, the
  drawer shows "Active (Proven)" from the controller's Active_Text
  (/api/binary_texts; browser test). 13 (Integer / Positive Integer / Large
  Analog commanding): section 5 feature.
* **The 10,000-object load (15.9 s in TEST_REPORT).** Measured again on
  loopback: first load 0.89 s (590 RPMs, the same count), second 0.40 s,
  poll 0.37 s (209 RPMs), all 10,000 values. The 15.9 s was the simulator
  answering each RPM in 29 ms by searching its point list, fixed in
  `d6bb791`. On site the controller's own RPM time decides; Phase 4 runs
  the load at 40 and 200 ms of latency.

### MS/TP interop on audit/v1.10 (bacnet-stack bacserv x4, rs485_hub)

| Variant | 9600 | 19200 | 38400 | 57600 | 76800 | 115200 |
|---|---|---|---|---|---|---|
| plain | PASS | PASS | PASS | PASS | PASS | PASS |
| 16 ms adapter latency | FAIL (1 collision with bacpro) | - | PASS | - | - | PASS |
| echoing adapter | - | - | PASS | - | - | PASS |

The 9600 / 16 ms failure is the converter-latency limit recorded in the
contest above: a Reply To Poll For Master leaves 16 ms + 4.2 ms turnaround
after the poll, past bacnet-stack's 35 ms DEFAULT_Tusage_timeout
(src/bacnet/datalink/mstpdef.h:164) once frame time is added. Phase 2
timing item. Collisions in the plain runs were between bacnet-stack nodes.

### Windows and Linux CI on audit/v1.10

| Run | Commit | Result |
|---|---|---|
| Linux 49786811888 | 892b81d | pass (legacy 11 scripts, pytest, e2e, oracles required) |
| Windows 49786394139 | b28459e | suite pass (429 + 1 skip), exe and installer built and started; failed at "uninstall left bacpro.exe behind" |
| Windows main 49784921640 | c0991fa | "success", but test_points 165/3 failed inside it (N6 masking, reproduced) |
| Linux 49797933609, 49799804365 | fd18536, d6b0985 | pass |
| Windows 49797929887 | fd18536 | every firewall check passed; failed on netsh's exit code (fixed d6b0985) |
| Windows 49799800619 | d6b0985 | test_modbus 60/1: the probe-order race (fixed dc28988) |
| Windows 49807358125 | dc28988 | pass |
| Linux 49807362368 | dc28988 | test_offline_poll_load: burst of batches (fixed 9b712f1) |
| Linux 49847780495 | 9b712f1 | pass |
| Windows 49847774066 | 9b712f1 | test_offline_poll_load: 31 requests (rp 2, rpm 29), limit 20; timeline added in 2aa0cfa |
| Linux 49863405369, Windows 49863400308 | 5b10a8a | pass |
| Linux 49910091843 | 6e871a4 | test_offline_poll_load: 21 requests from 4 source sockets (fixed f39db4c: per-socket limit, no retry once silent) |
| Windows 49910088653 | 6e871a4 | test_launcher_shutdown idle timeout hung 40 s: the runner's own browser was opened (fixed 3849df1) |
| Linux 49918762978 | b6518cf | pass |
| Windows 49925020369 | 15a39bf | pytest 689/2: launcher idle and heartbeat tests found the runner's Chrome (fixed 5e4094c); every legacy script passed, test_browser 47/0 |
| Linux 49928824080 | 5e4094c | pytest 714/0; test_browser stopped: a point row clicked before it was drawn (fixed 8d944e0) |
| Windows 49928819645 | 5e4094c | launcher tests pass; test_slow_controller found the partial-poll accuracy defect (48 of 300 rows old, not marked) |
| Linux 49961571460, Windows 49961568859 | 8e30ef9 | cancelled by later dispatches |
| Linux 49963372828 | f029128 | every legacy script passed (test_discovery 180); pytest 815/3: the three Modbus pcap tests, tshark 4.6.4 shows FC 6 values in another field (fixed 5712ced) |
| Windows 49963370251 | f029128 | the same two Modbus pcap tests (RTU socket, TCP); 811 passed, 2 skipped; every legacy script passed |
| Linux 49966635338 | 5712ced | pass |
| Windows 49966632879 | 5712ced | 824 passed, 2 skipped, 1 failed: test_offline_poll_load, 19 requests from 2 sockets, four groups at once (coarse Windows clock; fixed afff081) |
| Linux 49977046758, Windows 49977044107 | 42a4c45 | pass |
| Linux 50012795673 | 7334503 | pass |
| Windows 50012799885 | 7334503 | pytest 1030/1, 2 skipped: the port test's 127.0.0.1 probe (Windows allows a specific bind under a wildcard; fixed 77247e6); every legacy script passed |

### Section 5 builds and fixes found on the way (17 Dec 2026, later)

* `b6ae903` an adapter switch while registered with a BBMD left the BBMD's
  Foreign Device Table pointing at the closed sender port until the next
  renewal (half a TTL: 150 s at the default), so relayed broadcasts were
  lost. The entry is now deleted before the sockets close and bacpro
  registers again from the new socket.
* `03c58ca` **resource leak**: a reader thread whose socket a re-bind had
  closed never ended (it retried the closed socket every 20 ms for the life
  of the process), and the re-bind waited a full second for each one. Six
  adapter switches: 21 reader threads for 3 sockets and 20 s; now 3 threads
  and under a second.
* `7e5de89` stopping the demo network could kill its reader thread with an
  AttributeError (stop() set the socket to None between the loop's check
  and its read). Deterministic test.
* `1fb3558` **Section 5: the BACnet/IP UDP port is a setting** (Settings ->
  Adapters, 1024-65535, default 47808). The receiver re-binds at once, Who-Is
  broadcasts go to the port, and an address typed without a port means it;
  a typed port is kept. Devices already found keep the address and port they
  answered from, so a write goes where it went before the change (test). A
  bad port refuses the whole form (400, nothing saved, never clamped); the
  demo network's port is refused while the demo runs (409), and the demo
  says why it cannot start on the BACnet port. The Windows firewall check
  and its warning follow the port; the rule keeps 47808 beside it.
  BacnetClient now separates the receiver's bind port (`port`) from the
  network's port (`bacnet_port`), because tests bind private receivers.
  CONFORMANCE BIP-8: Deviation -> Pass (bacpypes3 device on another port,
  addressed without a port). Browser test: refusal shown, receiver moves,
  status bar and Network view show the port.
* `37922dd` test fix: test_adapters' "line released between frames" read
  the RTS level once while the MS/TP ring was still passing the token, so
  it failed when the sample landed inside one of bacpro's own frames (once
  in a full run on a loaded machine). It now checks the recorded order of
  RTS changes and writes: a release between every two frames. Stricter:
  with the release removed it fails at the first frame.

### Section 5 value editors, and safety fixes found on the way (17 Dec 2026, later)

* `13bb4e2` **safety**: Integer, Large Analog and Positive Integer Values
  without a priority array were written "at P8" and recorded as held; such
  a write replaces the value for good. They now need the direct-write
  confirmation, as AV/BV/MSV do, and relinquish is refused.
* `bf743d1` **safety/accuracy**: Integer and Positive Integer Value writes
  are exact (never parsed through a float) and limited to 32 bits.
  bacpypes3 0.2.0 encodes an Integer outside signed 32 bits wrongly (2**40
  goes out as 0), so a controller may not hold a wider value as sent.
* `334c237` **Section 5: editors for types 45, 46, 48**: walked by default
  (SETTINGS_VERSION 3 migration: the old default list gains them, any other
  list is left alone; Positive Integer Value could not be enabled at all
  before), exact display, whole-number editors, refusals before the
  confirmation, own badges (IV, LAV, PIV), Large Analog Value under the
  Analog chip, Settings labels. bacpypes3 device: the console's writes
  arrive exactly. CONFORMANCE OBJ-6 Pass.
* `2ae7874` **safety**: a failed Modbus write now says whether the device
  may have applied it (sent and not confirmed, or exception 4, 5, 11 or an
  unknown code) or that nothing was written (never reached the wire, or
  exception 1, 2, 3, 6, 10), and every failed write is in the command log.
  pymodbus behind a reply-dropping proxy holds the value after the "may
  have applied" message. CONFORMANCE MB-19.
* `a36a9be` **security**: the Modbus simulator only listens on loopback;
  the API took any bind address (0.0.0.0 really listened everywhere).
* `d1d3b7a` the MS/TP transport refuses a Max_Master below its MAC or above
  127 instead of silently changing which stations it polls.
* `5f7279d` a JSON body that is not an object is refused with 400 on every
  /api/ route (it crashed many handlers with a 500, and handlers that never
  read their body acted on it).
* `b4892e2` **safety**: an MS/TP address outside 0-254 is refused at every
  layer. build_frame masked the destination: a write to "mstp:258" changed
  the controller at MAC 2 (60.15 -> 77.0) and reported "No reply from MAC
  258". A typed IP port outside 1-65535 is refused too.
* `77247e6` test fix: the port test probed 127.0.0.1 while the receiver
  binds the wildcard; Windows allows that more specific bind, so the test
  said "nothing holds the port" on Windows CI (run 50012799885).

### Phase 7: swallowed errors, lint, docs, and fixes found on the way (18-21 Dec 2026)

Every handler in the product code that drops an exception (Python) and
every catch that never uses its error (JavaScript) was read; the list and
the reason for each is docs/audit/EXCEPTS.md, kept honest by
tests/test_excepts_documented.py. The ones that hid a failure:

* `20ff736` a command log entry the disk refused (full disk, read-only
  folder) was dropped from the file and the CSV with no word. It is kept,
  exported, and the Command log says how many could not be saved.
* `383bb16` settings the disk refused were reported as saved; now "applied
  for this session only".
* `a2d39e2` an unreadable settings.json was overwritten by the next save; it
  is kept as settings.json.unreadable and bacpro says it is on the defaults.
* `39458d3` an unreadable inventory.json was overwritten by an empty list;
  it is kept as inventory.json.unreadable and logged.
* `8fd8bb3` a Modbus entry the command log could not take is logged with
  its full text.
* `d22e280` **accuracy**: a priority array bacpro had not read (still
  reading, or no answer) was drawn as 16 NULL slots, so a point another
  system holds looked free, and the relinquish and write confirmations
  said nothing. The slots now show as unknown, with the reason and a Retry,
  and both confirmations say the array was not read.
* `a2798a8` **accuracy**: a priority array that arrived after the operator
  had opened another point was drawn on that point (its relinquish listed
  the first point's P8 as "left in place"). Only the latest answer for the
  point on screen is drawn.
* `7eb8bde` the Settings view asked for the settings in a tight loop
  (2156 requests in 3 s) while bacpro was not answering; it now says the
  settings could not be read, with a Retry.
* `6046d0c` the Command log said "No commands issued yet" when it could not
  read the log; it now says the log could not be read.
* `b4ad634` **accuracy**: an RTU sweep counted a unit that answered with a
  garbled frame (bad CRC, cut short, another unit's frame) as silent, and
  with nothing else heard the list said "nothing answered". Such a unit is
  asked once more; a good second reply lists it (marked retried), a second
  garbled reply lists it as garbled with a hint to check baud, parity and
  wiring. A silent unit is still asked once, so a quiet line's sweep takes
  no longer (the test checks that).
* `5fb1281` **conformance**: Modbus RTU accepted 7 data bits (transport and
  connect API), which drop the top bit of every byte of a frame. Only 8 is
  accepted now, refused before the port opens. The UI never offered 7.

Also:

* `eaf6fa9` every Command log entry says what was done (settings, cache
  clear, BBMD, MS/TP and Modbus connects, not only writes), with the
  outcome the CSV gives it.
* `5a3477e` a settings reset was logged twice (as "settings" and
  "settings-reset").
* `91bfc00` README: every API route documented, checked against the app's
  routes by tests/test_api_reference.py.
* `a81eb71` docs/audit/LICENSES.md: the repo has no LICENSE (not chosen for
  you), and what the Windows build bundles, with each licence.
* `fcea14c` test fix: the MS/TP interop test crashed on a folder while
  collecting the logs of a failure (Linux CI run 50051559605), hiding the
  real error.
* `213fbf1`, `13d191d` lint: `flake8 --select F` (the pyflakes checks,
  honouring the existing noqa marks) and ESLint are both clean. The ESLint
  config is now in the repo (eslint.config.mjs) and lists the globals each
  part may use.

* `3364d89` EXCEPTS.md: the front end's catch blocks (the four fixed
  above, and why the other 23 are safe).
* `25c69b1` test fix: the 16 `pytest.importorskip` calls skipped instead of
  failing under BACPRO_REQUIRE_ORACLES; they go through
  testenv.pytest_importorskip, which fails when the run says the tool is
  required (tests/test_testenv_importorskip.py).
* `c2f3f42`, `d0588ce` clause citations: ten in product code and the
  carried-in ones in twelve test files are marked "clause not verified"
  (none was checked; the standards are not available here). Check names
  are unchanged because CONFORMANCE.md and TEST_REPORT.md use them.
  `4b4266f` corrects CONFORMANCE MB-15 for the data bits fix.
* `9b69b27` dead code: the FC 43 exception branch in the Modbus TCP probe
  could not run (the parser refuses an exception PDU first). Removed; a
  socket-stub test pins the behaviour it did not change (an FC 43
  exception alone is not presence, because gateways answer it for every
  unit id).
* `94b09c1` README is a user guide (1739 to 1015 lines); the notes for
  1.2.3 to 1.9.0 move word for word to docs/HISTORY.md. Adds the Command
  log section, the enforced safety rules with the exact relinquish rule,
  the unread priority array, the UDP port setting, the RTU sweep, the
  current MS/TP settings, troubleshooting, and the missing LICENSE.
* `e58c349` SITE_TEST.md: read-only steps first (15), then writes only to
  a spare point the user names in writing before the visit.
* `f58e679`, `42e7583` CHANGELOG.md for 1.10.

CI on 7b7d47d: Windows passed; Linux had 1 failure of 1157, the MS/TP
interop test at 9600 baud, whose real error was hidden by the test bug
fixed in fcea14c.

Full run on f58e679 (21 Dec, isolated, oracles and e2e required, nothing
else running): EXIT 0. All 16 legacy scripts passed (test_rs485_pty
64/64, test_discovery 177, test_browser 48) and pytest 1235 passed, none
skipped.

### Phase 6: test rig, skips and CI (21 Dec 2026)

* `789c5ba` When the Modbus section cannot load, the reason goes to
  bacpro.log. It was a print(), which the windowed exe has nowhere to
  show (tests/test_modbus_section_load_logged.py failed before).
* `c34af0c` The disk-refusal UI tests expected Linux's wording ("Is a
  directory"); Windows says "Permission denied". They now take the
  reason the OS gives and still require it on screen. The product was
  right on both.
* `d283925` The priority-switch UI test failed once on Linux CI (run
  50779371490) with only "Timeout 8000ms exceeded". It passes here, also
  on one CPU shared with three busy loops (8 of 8), and passed on the
  next CI run. It now reports what the drawer showed when the wait
  ends, so a recurrence can be read. Cause still unknown.
* `76313a5`, `6d063e9` test_discovery's three bacpypes3 checks and
  test_ui's Node check printed SKIP and passed when the tool was
  missing; they now fail under BACPRO_REQUIRE_ORACLES=1, like the other
  scripts (each test failed before).
* `b1c8e07` The receive-buffer check no longer skips where the OS caps
  the buffer: it expects twice the cap there. With the product's
  enlargement disabled it fails (212992 against 1 MiB). The capped
  branch itself could not be produced here (rmem_max cannot be set from
  a network namespace) and the CI runners do not cap it.
* test_discovery had 177 checks here and 180 on CI (178 here now, with
  the receive-socket check): three checks run per network adapter, and
  this namespace has one adapter where a runner has two. Not a skip.
* `61ce6fc` MS/TP interop at 9600 baud failed about 1 run in 6
  ("mac2 talked over bacpro"). Instrumented runs showed bacpro reading
  the token 0.25 ms after it left the line and writing 0.1 ms later. The
  passer, bacnet-stack, starts its usage timer after draining the frame
  it sent (ports/linux/rs485.c), and a pseudo-terminal's drain returns
  at once, so its 35 ms began about 31 ms early, before bacpro could
  even hear the token. tools/uart_drain_shim.c, preloaded into the
  bacnet-stack stations, makes the drain take the line time
  (tests/test_uart_drain_shim.py failed before). Six runs at 9600 then
  had no collision at all, where every run had had at least one (some
  between the two bacnet-stack stations), and bacpro's token-to-first-
  octet time was at most 7.1 ms on the wire, of which 4.17 ms is
  Tturnaround. The verdict rule is unchanged.
* CI on c34af0c: Linux (50783511743) 1269 passed, nothing skipped;
  Windows (50783515375) 1258 passed, 2 skipped (platform), exe and
  installer built and smoke-tested. Full run here on d283925: one
  failure, the 9600 interop test above, before 61ce6fc.

### Phase 2 follow-up, Phase 4 bench and CI (21 Dec 2026, later)

* `bbd9461` Seven CONFORMANCE rows raised from Not tested to Pass with
  independent tests: ENC-6 and ENC-7 (bacpypes3's encoder and decoder),
  APDU-2 and APDU-7 (bacpypes3's APDU decoder; 400 reads against a
  bacpypes3 device with three slow reads in flight), MB-8 and MB-17 (a
  pymodbus server: its own 0x0B, its ExceptionResponse 0x0A, its count
  of writes received). OBJ-4 already had bacpypes3 evidence in
  tests/test_interop_bacnet.py; the row now names it. Each new test was
  also run with the behaviour it covers broken (nine changes, one at a
  time, bytecode caching off): every one failed. 11 rows are still Not
  tested.
* `557cac5` Accuracy, found by the MB-8 test: a unit a gateway reported
  as 0x0B on every read was listed online with data when the gateway
  answered Read Device Identification itself (pymodbus does, with no
  objects; a gateway that names itself would have put its own name on
  the unit). Failing tests first, on the raw gateway.
* `54db1bc` tests/test_mstp_conformance.py's header test checked nothing:
  its stand-in transport had no route_for, every call failed before
  sending, and the loop over the sent APDUs was empty. It now uses a real
  transport and fails when the MS/TP rewrite advertises 1476 octets. A
  first check of it was misread: an edit of the same size, undone in the
  same second, left a stale .pyc in place; the mutation checks since run
  with bytecode caching off.
* `66c470a` Accuracy, found by ENC-7: every date read "None:None"
  (format_value took any dict for an object identifier). Date Value can
  be switched on in Settings. Dates and times now read as bacpypes3
  prints them; the test compares with bacpypes3's text (all eight value
  checks failed before).
* `8d0b51b` Speed: the adaptive timeout learned bacpro's own waits (an
  in-flight slot, a lost reply) as the device's round trip, so each lost
  datagram raised it. load_3000 at 40 ms with 2 % loss: 5.6 s, now 2.4 s
  (v1.9 1.5 s). Found by the head bench, reproduced on a quiet machine,
  traced by logging every request of one load. Failing test first
  (tests/test_rtt_learning.py).
* `7c544d7` The Windows CI run on 7e97544 (50829053395) stopped at
  collection: tests/test_uart_drain_shim.py imported pty, which needs
  termios. The module now imports no POSIX module at the top and is
  skipped off Linux by name.
* `0cb225c` BIP-5 and BIP-6 raised to Pass against bacpypes3's own BBMD
  and a bacpypes3 foreign device (tests/test_conformance_independent_bbmd.py).
  bacpypes3's BBMD keeps an entry for TTL + 5 s, so the renewal test is
  stricter than the 30 s grace the row quotes. BIP-6's wording ("replies go
  back through the BBMD") described the route before D-20; it now says what
  bacpro does. Three deliberate breaks (late renewal, origin dropped, relayed
  device addressed at the BBMD) each fail a test. 9 rows are still Not
  tested.
* `e5c9dbb` NPDU-5 raised to Pass through a real bacpypes3 router (IP
  network 1 to virtual networks 100 and 200) with bacpypes3 devices behind
  it. Two devices answer bacpro's invoke ID first (wrong MAC, wrong
  network); bacpro waits for the one asked. Three deliberate breaks each
  fail a test.
* `14de508` APDU-4 raised to Pass: a relay swaps two segments of a
  bacpypes3 device's segmented Object_List; bacpro's negative ACK names
  the last segment in order and bacpypes3 resends; with a proposed window
  of 4 bacpro ACKs at 0, 4 and the last. Found: after a reordered window
  each later window draws a negative ACK and is sent twice, as bacpypes3's
  own client also does; recorded, not changed. 7 rows are still Not
  tested: BIP-7 (needs a broadcast domain), MSTP-8, MSTP-9 and MSTP-11
  (bacnet-stack cannot be made to send those frames; CI's bacnet-stack
  source could certify MSTP-8's CRCs, a small gain), MB-18 (no
  independent party), R24-1 and R24-3 (the standard's text).
* `06a7ec7` Accuracy, found while writing BIP-6: a failed read on a
  BBMD-relayed device said "Replies must go back through the BBMD", but
  since D-20 requests go to the device's own address. The message now names
  that address and what to check. Failing test first.
* Bench on the quiet machine: base (c0991fa) 604 s, head (bbd9461) 839 s.
  Head meets every target the base meets except load_3000 at 40 ms and
  above (in-flight limit, decision A). sweep_247 misses 3 s on both
  (3.25-3.63 s; decision B).
* `bb695fb` Speed: start was 0.239 s against v1.9's 0.161 s. The MS/TP
  module built a 256 x 256 header CRC table at import (31 ms); it now
  builds 256 entries, checked against the step for all 65,536 pairs.
  Start 0.158 s (7 runs). Over 15 starts the medians are 0.191 s (head)
  and 0.169 s (v1.9); head has a longer tail, so a 3-run median can read
  0.24 s.
* Bench rerun on bb695fb (docs/audit/bench_head.json; bench_base.json is
  v1.9 measured the same day with the same bench.py). Every cell slower
  than v1.9 is a load at the in-flight limit, apart from start's noise.
  An experiment with Balanced at 8 in flight (bench_balanced8.json)
  matches v1.9 in every load_200 and load_3000 cell and meets the
  3,000-point target at 40 ms: decision A is the whole remaining gap.
  BENCH.md rewritten with these figures.

* Windows CI on ece31d9 (50854332918): passed.
* MSTP-8, MSTP-9 and MSTP-11 raised to Pass against bacnet-stack's own
  MS/TP code. tests/mstp_frame_oracle.c is compiled against the bacnet-stack
  tree bacserv is built from (its libbacnet.a) and drives its frame encoder
  and Receive Frame state machine on virtual time
  (tests/test_conformance_independent_mstp_frames.py, 40 tests):
  * bacpro's frames equal bacnet-stack's for every type, 0 to 501 octets;
  * past 501, bacnet-stack switches to the extended type and bacpro refuses;
  * a standard frame of 502 to 1,000 octets whose CRCs bacnet-stack's
    receiver accepts is refused by bacpro, which reads the next frame;
  * a 20 ms or 150 ms silence at five places in a frame gives the same
    frames in both;
  * a station built from bacnet-stack frames (and bacpypes3 APDUs)
    answers Reply Postponed, then sends an answer forged from station 3
    and its own: bacpro takes its own.

  Seven deliberate breaks each fail a test: no 501 limit in the receiver,
  none in build_frame, no abort in the data, no abort at all, replies
  matched by invoke ID alone, Reply Postponed taken as a failure, and the
  header CRC not complemented. Five runs with test_mstp_conformance: 72
  passed each time. Left out on Windows, like the bacserv interop test.
  4 rows are still Not tested: BIP-7, MB-18, R24-1 and R24-3.

* `17563b1` Accuracy: a Modbus TCP sweep named a unit from its first Read
  Device Identification reply only. A pymodbus server whose basic objects
  need two replies (More Follows) was listed with VendorName and without
  ProductCode or MajorMinorRevision. The probe now reads the rest. Failing
  test first, against pymodbus; MB-3's pymodbus evidence had never made
  pymodbus split a reply, and now does.
* Linux CI on ece31d9 (50854329110) failed: test_priority_switch_ui, 4
  checks from one script, 1,316 other tests passed. It is the second CI
  failure of this test, and never on Windows or here. The diagnostic from
  d283925 shows the drawer stayed on AV 101 for 8 s after a click on Spare
  AV 3. Reading app.js finds no path that puts AV 101 back once AV 103 is
  open, so the click seems never to have reached the row handler. Not
  reproduced in 6 runs with four busy loops, nor 4 with the browser
  throttled 8x. The script now also records every click the page gets
  and every change of the drawer heading, with times, so the next failure
  shows which it is. Cause still unknown; not marked flaky or skipped.
* CI on 08a44bd: Linux 50880560107 and Windows 50880563965 passed. Full
  local run on 08a44bd: every legacy script and 1,368 pytest tests passed,
  no skips.
* **The owner's decisions (21 Dec):** A, keep 4 requests in flight per
  controller at Balanced (no change); B, pace-driven connections for the
  Modbus sweep. Phase 5 is still waiting for approval.
* `8fc55c4` Decision B built. The Modbus TCP sweep runs on 1, 4 or 8
  connections by Network load (Gentle, Balanced, Fast); the first is the
  master's own, so Gentle opens no other. Each connection asks one unit at
  a time with the pipelined burst. A connection the device refuses stops
  and gives its unit to the others. Found while building it:
  * lanes keep their connection, so a gateway working through each
    connection's requests in order would make the next unit wait behind a
    silent one's and read absent. exchange_many now drops a connection
    whose requests are not all answered, as exchange() did on a timeout;
  * the reconnect after that drop can meet a device that has not freed the
    old connection yet (seen with bacpro's own slave on loopback: a test
    failed 2 runs in 6 before the fix). A refusal soon after our own drop
    is asked again after 0.25 s, in the lanes and in the final pass.

  tests/test_modbus_sweep_pace.py, 16 tests; 9 fail on the old sweep.
  Nine mutations each fail tests. Measured through the API on loopback,
  247 ids with 3 present and the console's 0.3 s: Gentle 73.6 s, Balanced
  18.4 s, Fast 9.4 s (0.4 s: 98.0, 24.5, 12.5 s). test_scale's sweep mark
  and test_simulator_takes_a_burst_of_connections changed, with the
  reasons in the commit. BRANCH_RECONCILIATION row 150 is Superseded and
  row 65 (vigilant: leave unanswered probes out of the Traffic panel)
  Rejected.
* Full local run on 2cb6aef: every legacy script and 1,384 pytest tests
  passed, no skips. Pushed 24d7024.
* Head bench rerun on 2cb6aef (docs/audit/bench_head.json): sweep_247 is
  24.5–24.7 s at Balanced with the API's 0.4 s, finding units 1-3 of 247
  in every run; every other cell within noise of the bb695fb run. The
  bench gate fails on the decision-A cells and sweep_247, both the
  owner's choices.
* **Phase 5 approved (21 Dec) and built.** test_ui_sizes failed 49 of 98
  checks before (contrast, the resize handle, list markup, target size at
  the console's zoom, a toast measured mid-fade); 98 pass after 8e89817.
  Item 7 (cd5c42f): Active_Text/Inactive_Text in their own pass of the
  walk, one request per batch of binary points, skipped without RPM; ten
  server mutations caught. Item 8 (8f6558b): 5 of 8 checks failed on the
  native dialog. All UI tests: 372 passed on 585a85b.
* Full run on 34979ca: test_points (legacy) failed on the approved item 7
  display, fixed in 6389c7e; test_rtt_learning's setup missed its floor
  once (above, under Findings). Full run on 6389c7e: every legacy script
  and 1,502 pytest tests passed but one MS/TP timing check (above). Pushed
  eda08a9.
* Head bench rerun on eda08a9 (docs/audit/bench_head.json): within noise
  of 2cb6aef in every cell but three faster ones. load_3000 at 0/2 now
  crosses the slower-than-base line (0.546 s against 0.458 s); a side by
  side run of 2cb6aef and eda08a9 shows the same times for both, and the
  8-in-flight experiment gives 0.43 s, so it is decision A's limit.
* CI on eda08a9 failed on Linux and Windows: 9 full rows at 1280x720 in
  the runners' fonts (the layout was tuned in Inter). Fixed in fbb330a
  (the toolbar keeps one row in DejaVu Sans, Liberation Sans, Segoe UI and
  Arial; test_ui_sizes checks each installed one). Head bench rerun on
  fbb330a: within noise of eda08a9.

## Findings not yet fixed

* ~~Every attempt of a read walks the source ladder, one datagram per adapter.~~
  Fixed 22 Dec: adapters that cannot reach the controller are left out.
* The Modbus RTU sweep costs about 0.35 s per absent unit (247 units: 86 s);
  Phase 4 sweep target is 3 s for TCP.
* The RTU line finder's pymodbus check is limited to what pymodbus's serial
  server supports; it probes some bauds a real line may not use (note for
  SITE_TEST).
* test_adapters prints a bare SKIP on Windows (platform), not through
  testenv.skip(required=False).
* ~~resetSettings uses a native window.confirm (Phase 5).~~ Fixed in
  8f6558b.

* ~~Modbus TCP scan keeps only the first FC43 chunk when the slave sets More
  Follows.~~ Fixed in 17563b1.
* Modbus sweep: main opens 20 connections and sends 72 requests where
  safety-review expects 2 and 18. Redesign planned (few persistent lanes,
  pace-driven width, pipelined burst only for native TCP).
* test_points takes 24.9 s, was 15.4 s: check that the new tests account
  for all of it (Phase 4 baseline).
* Tests that call /api/status on Windows add a real firewall rule for the
  test machine's python.exe.
* ~~POST /api/bbmd/register accepts a TTL from 1 s.~~ Fixed 22 Dec: 30 s, as
  Settings has it.
* A context-tagged primitive inside a constructed value comes back as raw
  octets (its type is not known without the property's definition).
* BacnetClient(port=0) records port 0 for its receiver in `socks` and
  `local_ports` (the bound port is right); only tests use port 0.
* bacpypes3 on Windows uses the Proactor loop (WSASendTo), which the socket
  guard cannot see. Its sockets are bound to loopback in the tests, so the
  risk is low; noted for SITE_TEST / CI.

* test_mstp_rpm_reject cites 135 clause 20.1.6 for the reject frame; that
  number is probably wrong (marked "clause not verified" in d0588ce, like
  every other citation that was not checked).
* README "how a read finds its route" (the ladder) says "direct on 47808";
  with a port set in Settings that rung uses the set port. Phase 7 rewrite.
* TEST_REPORT.md still records BN-07 as a fixed port: it is the v1.9
  baseline report and is left as it was.
* ~~The "other" object badge (#6b7d8f) is 4.24:1 against its white 10 px
  text, under WCAG AA's 4.5:1 (Phase 5).~~ Fixed in 8e89817 (#5a6b7d);
  test_ui_sizes checks every badge colour.
* SO_EXCLUSIVEADDRUSE on Windows: **decided against**, 22 Dec. The owner
  approved it on a description ("stop another program sharing the port")
  that left out the cost: with bacpro holding 0.0.0.0:47808 exclusively, a
  BMS server on the same PC that starts or restarts later cannot open its
  own BACnet port. Sharing is already handled: the port watch sees the other
  program and no request leaves from the shared socket
  (tests/test_shared_receiver.py).
* The command log shows a write that may have applied as "failed" (BACnet
  and Modbus alike; the error text says it may have applied). An
  "unconfirmed" outcome would be more exact (Phase 5 proposal).
* ~~tests/test_interop_mstp_stack.py at 9600 baud fails now and then.~~
  Fixed 21 Dec in the rig (61ce6fc); see Phase 6 below. It failed 1 run
  in 6 on a quiet machine; the cause was the pseudo-terminal drain, not
  bacpro.
* README links two images that are not on this branch:
  docs/screenshot-summary.png (top of the README) and
  docs/screenshot-obscure.png (1.7.1 notes, now docs/HISTORY.md). They are
  on the friendly-bohr and vigilant branches (248c89b, 4d66549), whose
  README text was ported in 3a, but they show those branches' interface,
  so they were not copied. docs/screenshot-summary.png is now taken from
  this branch with the other README shots (tools/screenshots.py).
  docs/screenshot-obscure.png belongs to the 1.7.1 notes in
  docs/HISTORY.md and stays missing: it would show an interface that no
  longer exists.
* The Modbus RTU sweep asks a silent unit once (a retry doubled a quiet
  247-unit sweep). With the 0.2 s probe window test_rs485_pty uses, a busy
  machine missed unit 1's reply once in a full run (21 Dec, while browser
  tests ran alongside): the sweep reported it silent. It passed 3 of 3
  alone. A garbled reply is now asked twice (b4ad634), but a reply that
  never arrives still counts as silent after one ask. README and
  SITE_TEST (A12) say to sweep twice before deciding a unit is not there.
  A second pass over silent units would double a quiet sweep: left as is
  unless you want it.

* tests/test_rtt_learning.py's setup needs the simulator's loopback round
  trip under about 83 ms at its 95th percentile (timeout at the 0.25 s
  floor). On a loaded machine it can miss: the full run on 34979ca learned
  0.283 s (one error at setup), as Windows CI did once on 5e4094c. It
  passes 5 of 5 alone, and the device it walks has no binary objects, so
  Phase 5 item 7 is not involved. Its own assertions (a learned round trip
  under 0.1 s) are load-sensitive in the same way. Not changed or skipped;
  rerun under load if it fails again.

* tests/test_mstp_timing.py's Tusage_timeout check (every give-up of an
  unanswered token or poll within 20-35 ms) failed once in the full run on
  6389c7e: one of 7 give-ups at 76800 baud took 42.4 ms, the others
  28.2 ms and up. Alone it passed 6 runs of 6 baud rates (36 of 36, every
  give-up 26.1-30.2 ms). No MS/TP code changed since it last passed. The
  check takes every gap, where the Tusage_delay check beside it takes the
  p95 because a scheduler stall can delay one thread; it was not changed.
  A real trunk is not put at risk by a late give-up of this size (other
  masters wait Tno_token before claiming the token; clause not verified),
  but it is outside the 20-35 ms the test asks for.

## In progress

* **Phase 5: approved by the owner on 21 Dec ("Approve Phase 5") and
  built.** Items 1-6 and the WCAG fixes (8e89817), item 7, binary state
  texts in the table and CSV (cd5c42f), item 8, Reset to defaults in the
  inline card (8f6558b), the Discovery copy and unused CSS (585a85b), and
  the screenshots (README and docs/audit/phase5/*_after_*, taken from the
  built code by tools/screenshots.py). tests/test_ui_sizes.py (98 checks)
  is the browser gate at every size. BRANCH_RECONCILIATION has no Deferred
  row left.
* Phase 4: the full matrix ran (docs/audit/BENCH.md). Fixed: the RPM probe
  reads the object count (bf55455); bench.py times load and write the way
  the console does them (2149768). The 4-hour soak (tools/soak.py) started
  17 Dec 07:34 UTC was killed when the cloud container was restarted, and
  wrote no result.
* 21 Dec: before restarting it, a two-minute soak failed with every
  BACnet request timing out. Cause: since 7e5de89 the simulator's loop
  ends when its socket is swapped, which is how bench.py's rig added loss
  and latency, so bench and soak measured a simulator that had stopped
  reading. BENCH.md predates 7e5de89 and stands; the product is not
  affected. Fixed in the rig (cefd489, tests/test_bench_rig.py). The soak
  now keeps an interim result every 10 minutes (357ffae). The 4-hour soak
  restarted 21 Dec 10:34 UTC from a detached worktree at 357ffae
  (docs/audit/soak_head.json when it ends). One spot run after the fix:
  load_3000 at 40 ms and 2 % loss took 5.64 s, against a 2 s target that
  BENCH.md did not measure at that condition; part of the matrix rerun.
  Cause found and fixed in 8d0b51b (2.4 s now; see the later 21 Dec
  entry).
* 21 Dec 10:50 UTC: the 4-hour soak was stopped at the owner's request
  ("Skip the soak"), 16 minutes in. It has no 4-hour result. The last
  interim result (10 minutes, docs/audit/soak_interim_10min.json) passed:
  no failed requests, every large poll returned 3,000 points, 43 threads
  and 10 file descriptors throughout. Its first-hour-against-last-hour
  checks compare one sample with itself, so it says nothing about leaks
  or slowdown over hours. The 4-hour soak goes in AUDIT_REPORT.md as not
  done.
* Section 5 Modbus types are done: BADC/DCBA, 64-bit types, scaling, bit
  extraction, and a write confirmation showing the registers
  (ad726ee..ae6f198).
* Section 5 builds are all done: Modbus types (ad726ee..ae6f198), the
  BACnet UDP port (1fb3558), the value editors (13bb4e2..334c237).
* Phase 6 is under way: the safety, security and robustness findings above
  are fixed (2ae7874..77247e6). The exe and installer are built and
  smoke-tested in CI (Windows run 50051563303: exe demo scan, load, write
  and relinquish; installer install, start and uninstall). Still open: the
  Windows firewall test rule, SO_EXCLUSIVEADDRUSE, named skips.
* Phase 7 is nearly done: swallowed errors, lint, dead code, README as a
  user guide, CHANGELOG, clause citations and SITE_TEST.md are done
  (above). The README screenshots are retaken. Still open: the release
  gate (check_release.py, the reviewer, AUDIT_REPORT.md).

## Next

* Phase 2 follow-ups: done (bbd9461, 0cb225c, e5c9dbb, 14de508, and the
  MS/TP frame tests). The 4 rows still Not tested have no independent
  party here; CONFORMANCE.md gives each reason.
* AUDIT_REPORT.md is drafted, with decisions A and B recorded. It is
  brought up to date, with check_release.py's full output, now that Phase 5
  is built.
* Phase 4: done but for the soak, which the owner stopped. Head's bench
  was run again on 2cb6aef for decision B and on eda08a9 after Phase 5
  (BENCH.md).
* The Windows CI skips are all named now (run 50783515375): two
  launcher tests whose stand-in browser is a POSIX shell script, the
  Linux sysfs adapter check (needs symlinks), and test_rs485_pty
  (pseudo-terminals). All four are platform skips; on Linux nothing is
  skipped. Since 7c544d7 test_uart_drain_shim's four tests are a fifth
  platform skip (an LD_PRELOAD library for bacnet-stack's Linux port). Whether the launcher tests can get a Windows stand-in is open
  (Phase 6).

## Decisions

* Work happens in a network namespace; see top.
* Relinquish releases the slot the operator chose and confirmed and, with
  "relinquish all", only the lower slots bacpro itself wrote this session:
  never another system's command at any other slot, never a higher slot,
  never NULL to all 16. This overrides main's D-01 expectation (release
  every slot), because safety ranks first. (Wording made exact on 21 Dec:
  it used to read "never release a slot bacpro did not write", which the
  chosen slot is not held to.)
* Request limits live in the BACnet client (every caller passes through
  `_transact`), not in server.py as safety-review had them. Router limit is
  vigilant's 2 (an ALC router has two buffers), not safety-review's 4.
* A request is never sent past its limit (vigilant sent it anyway after
  15 s); after 120 s queued it is refused with nothing sent.
* A controller with no I-Am is identified by reading its own Device object
  before anything else is sent to it (stricter than vigilant, which only
  checked at addresses already known to be routers).
* Full suite, Windows CI (with exe and installer) and Linux CI pass on
  acc40b5 (runs 50954683580 and 50954686923), 22 Dec. Bench rerun on it
  (BENCH.md). The owner is taking this build to a site test, read-only.
* **COV, 22 Dec** (owner: "Do 1,2,3,4"): offered as "instead of polling";
  built off by default and on top of a slower poll. A subscription uses the
  controller's own table, which the site's front end needs, and a controller
  does not report changes under the COV increment or its own silence.
  12 mutations, all caught. Not over MS/TP.
* **Decision A replaced, 22 Dec** ("Do 1,2,3,4 & code signing"): Balanced
  starts at 4 in flight per controller and rises by one per clean round to
  8. It returns to 4 for 30 s on an unanswered request, on an abort for
  buffers or resources, and when replies slow down as the limit rises.
  Gentle, Fast and routers are unchanged. load_3000 at 40 ms: 2.17 s before,
  1.31 s now (v1.9 1.20 s); at 200 ms 9.84 s, now 5.77 s (v1.9 5.36 s). With
  2 % loss it stays at 4 and gains nothing (2.41 s; v1.9 1.60 s): loss is
  the signal to back off. 8 mutations of the window, all caught.
* The owner's decision A (21 Dec): Balanced keeps 4 requests in flight per
  controller. The 3,000-point target at 40 ms stays missed.
* The owner's decision B (21 Dec): the Modbus TCP sweep holds 1, 4 or 8
  connections by Network load (8fc55c4). The 3 s sweep target stays
  missed. The Traffic panel keeps every probe frame, answered or not
  (vigilant's change to drop unanswered ones is Rejected).
