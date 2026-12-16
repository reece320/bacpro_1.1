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

### Windows and Linux CI on audit/v1.10

| Run | Commit | Result |
|---|---|---|
| Linux 49786811888 | 892b81d | pass (legacy 11 scripts, pytest, e2e, oracles required) |
| Windows 49786394139 | b28459e | suite pass (429 + 1 skip), exe and installer built and started; failed at "uninstall left bacpro.exe behind" |
| Windows main 49784921640 | c0991fa | "success", but test_points 165/3 failed inside it (N6 masking, reproduced) |

## Findings not yet fixed

* Modbus TCP scan keeps only the first FC43 chunk when the slave sets More
  Follows (read_device_identification itself follows it). Accuracy gap, not
  a wrong value; fix with the sweep rework.
* Modbus sweep: main opens 20 connections and sends 72 requests where
  safety-review expects 2 and 18. Redesign planned (few persistent lanes,
  pace-driven width, pipelined burst only for native TCP).
* Pre-existing lint (Phase 7): client.py unused `os`, errors re-exports,
  server.py unused `started`, test_points lines 10/499, test_robustness
  unused `struct`, constants.py re-exports; 24 ESLint unused-var warnings.
* test_points takes 24.9 s, was 15.4 s: check that the new tests account
  for all of it (Phase 4 baseline).
* bacpypes3 on Windows uses the Proactor loop (WSASendTo), which the socket
  guard cannot see. Its sockets are bound to loopback in the tests, so the
  risk is low; noted for SITE_TEST / CI.

## In progress

* Phase 1a: branch reconciliation (vigilant, friendly-bohr items below).

## Next

* vigilant: 041569a port holder (test_port.py), 12ef110 devices that ignore
  RPM, da67320 CSP/command log/keyboard rows/firewall rule, 4d66549
  CHANGELOG/VERSION/README images, Modbus field quirks.
* safety-review: Modbus sweep with the pace setting; MS/TP items checked
  against the adopted stack; UI copy (Phase 5).
* friendly-bohr: MS/TP stack, RS-485 adapters, line finder, BBMD
  unregister/auto-register, clean shutdown, tools.
* 3c open risks: Modbus gateway sweep, RTU echo, Binary Input state texts,
  Integer / Positive Integer / Large Analog commanding.
* BRANCH_RECONCILIATION.md.

## Decisions

* Work happens in a network namespace; see top.
* Relinquish: never release a slot bacpro did not write. This overrides
  main's D-01 expectation (release every slot), because safety ranks first.
* Request limits live in the BACnet client (every caller passes through
  `_transact`), not in server.py as safety-review had them. Router limit is
  vigilant's 2 (an ALC router has two buffers), not safety-review's 4.
* A request is never sent past its limit (vigilant sent it anyway after
  15 s); after 120 s queued it is refused with nothing sent.
* A controller with no I-Am is identified by reading its own Device object
  before anything else is sent to it (stricter than vigilant, which only
  checked at addresses already known to be routers).
