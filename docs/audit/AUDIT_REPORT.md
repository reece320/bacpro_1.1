# bacpro v1.10 audit report

**Status: the definition of done (brief section 7) is not met.** The
owner stopped the full release gate (section 5), and the bench gate
fails on the speeds the owner traded for site load (decisions A and B,
section 3). On 624aeba the full suite passes, and Windows CI built the
exe and installer and passed their smoke tests. The owner approved
Phase 5 on 21 Dec 2026. Each figure names the commit it was
measured on.

Branch audit/v1.10, against main at c0991fa (v1.9.0). Nothing is merged,
tagged or released. VERSION reads 1.10.0 (set for the build; nothing is tagged).

The order follows the brief: safety, then accuracy, then speed, then
everything not done. CHANGELOG.md lists each change with its commit.
AUDIT_PROGRESS.md has the detail, including test counts before and after
each fix. CONFORMANCE.md is the rule-by-rule record.

All testing was on loopback, inside a network namespace with no route
out. The test parties were:

* bacpro's own simulators;
* bacpypes3 0.2.0 (devices, a BBMD, a foreign device and a router);
* pymodbus 3.16.3 (TCP and RTU, server and client);
* bacnet-stack at a pinned commit: bacserv on MS/TP through virtual serial
  pairs, and its MS/TP frame encoder and receive state machine, compiled
  into a test harness;
* tshark, to dissect recorded exchanges.

Nothing here has been tried on a real site. SITE_TEST.md is the plan for
that: read-only steps first, then writes only to a spare point you name.

This is not a claim of compliance or certification. CONFORMANCE.md shows
which rules have an independent test, which were not tested, and why.

## 1. Safety

### Kept from v1.9

Every safety fix in DEFECTS.md is still in place, and each has a test in
the suite:

* every write and relinquish needs a confirmation naming the controller,
  its address, the object, the point, the value and the priority;
* priorities 1 and 2 need a second, explicit step, and the server refuses
  them without it;
* relinquish is limited: the slot you choose and, with "relinquish all",
  only the lower slots bacpro itself wrote this session (the Decisions
  section of AUDIT_PROGRESS.md explains why this overrides D-01);
* a write is sent once, on a proven route, and is never redirected;
* Modbus unit, address and value are refused when out of range, never
  masked;
* the MS/TP token rules (the adopted MS/TP stack keeps main's rules; the
  token contest is in AUDIT_PROGRESS.md, section 3a).

### Defects found in this audit and fixed

Each began with a test that failed on the code before the fix.

| Commit | What could go wrong before |
|---|---|
| 258efea | A write to a routed controller that had not been scanned landed on the router's own Device object. bacpro now reads the target's identity first and sends a targeted Who-Is before any request. Error replies never create routes. |
| 4dfb8a0, 13bb4e2 | A value object without a priority array (optional on Analog, Binary, Multi-state, Integer, Large Analog and Positive Integer Values) was written "at P8". The console then claimed to hold slot 8 and offered relinquish, but the device had replaced its value for good. Now this needs its own confirmation ("direct write, cannot be relinquished"), and relinquish is refused with nothing sent. |
| bf743d1 | Integer and Positive Integer Value writes went through a float, and widths over 32 bits were sent. They are now exact and limited to 32 bits. bacpypes3 0.2.0 itself sends 2**40 as 0. |
| b4892e2 | An MS/TP address over 254 was masked. A write to "mstp:258" changed the controller at MAC 2 (60.15 to 77.0) and then reported "No reply from MAC 258". It is refused at every layer now. |
| d1d3b7a | A Max_Master that did not fit was silently changed, which changed the stations being polled. It is refused instead. |
| 2ae7874 | A failed Modbus write did not say whether the device may have applied it, and was not always in the command log. It says which now (sent and not confirmed, or exceptions 4, 5 and 11, against never sent, or exceptions 1, 2, 3, 6 and 10), and every failed write is logged. |
| 42a4c45 | A write held off by a higher priority read as done. The answer now names the priority in control and the present value. |

### Load on the site's network

* The Modbus TCP unit sweep holds 1, 4 or 8 connections, by the Network
  load setting (8fc55c4, the owner's decision B). v1.9 opened a new
  connection for every unit, 32 at once, which could push a site BMS off a
  gateway that takes only a few. A unit whose connection the device
  refuses, or refuses because it has not yet freed the last one, is asked
  again on another connection or after a short wait, rather than read
  absent at the first refusal.
* BACnet/IP requests in flight are limited by the same setting (1a5d2d5,
  ported). Balanced starts at 4 per controller and rises to at most 8 while
  the controller keeps up (the owner's choice of 22 Dec, replacing decision
  A's fixed 4).

### Ported from the other branches

These came from the safety-review and vigilant branches
(BRANCH_RECONCILIATION.md):

* NaN, infinity, multi-state 0 and mistyped binary values are refused
  before sending (574642a);
* priority 6 is refused (3702516);
* relinquish is limited, as above (e81137d);
* invoke IDs are reserved, a write goes out on one rung, and late replies
  are accepted (059b340, 6677ec6);
* an unnamed request never goes to Device 0 (ee40793);
* Modbus unit 0 (broadcast) is refused by the master itself (f502261).

### Weakened

Nothing. Two speed targets are missed because the owner chose a lighter
load on the site over speed: decision A keeps 4 requests in flight per
controller at Balanced, and decision B holds the Modbus sweep to 1, 4 or 8
connections (section 3).

## 2. Accuracy

### Fixed in this audit

Each began with a failing test. N1 and N7 were on the brief's list; the
rest were found during the audit. Most were found by an independent party:
bacpypes3, pymodbus, tshark, or a browser driven against them.

| Commit | What was shown wrong before |
|---|---|
| d5e3b45, 6556c2c | When one RPM batch of a poll was lost, its rows kept the previous poll's values with no mark (48 of 300 rows in the Windows CI case). Those rows are now marked as last values on screen, in the drawer, in the status bar and in exports. |
| e6a5682 | A controller that slowed down once was shown as not answering for good. |
| 3bb90ae | A controller that stopped answering RPM stopped showing live values. |
| d22e280, a2798a8 | A priority array that had not been read was drawn as 16 NULL slots. One that arrived after another point was opened was drawn on that point. |
| b0e3ab2 | The drawer's main value was the commanded slot, not Present_Value: a fan in hand showed "Stopped" while running. Decimal places reached only some views. |
| bd5adfe | NaN or infinity broke the page load, 0.004 showed as "0.00", and a multi-state input without State_Text showed nothing. |
| bdbccda | A Binary Input did not show the controller's own state texts. |
| d1c6e1e | Every CharacterString was decoded as UTF-8, whatever character set it named: a UCS-2 name showed as "\x00Z\x00o..." (N1, from the brief's list). |
| b898d4b | The vendor table held two entries, so a controller whose Vendor_Name could not be read showed as "Vendor N" (N7, from the brief's list). It now has the 1,708 ASHRAE assigned IDs. |
| 8ee4554, 584ea97, 7702296 | Values that were cut short, of the wrong width or of the wrong type were misread rather than refused. Nested constructed values were decoded wrongly. |
| ad726ee, ae6f198 | A Modbus read in an unknown format was shown as a 32-bit number. A float register holding NaN or infinity was not named as such. |
| b4ad634 | A Modbus RTU unit whose reply came back garbled during a sweep was counted silent. It is asked again, and if it garbles again it is listed as garbled. |
| 5fb1281 | Modbus RTU accepted 7 data bits, which drop the top bit of every frame byte. It is refused now. |
| 557cac5 | A sweep through a gateway listed a unit as online, with the gateway's data, when the gateway answered Read Device Identification itself but returned 0x0B for every read. |
| 17563b1 | A Modbus TCP sweep named a unit from its first Read Device Identification reply only. A pymodbus unit whose objects needed two replies was listed with its vendor and without its product code or revision. |
| 66c470a | Every date read "None:None". Dates and times now read as bacpypes3 prints them. |
| 06a7ec7 | A failed read on a device a BBMD relayed said "Replies must go back through the BBMD". Requests go to the device's own address, and the message now says so. |
| cb4fc4c | A device opened while the scan was still reading it kept the name "Device-&lt;instance&gt;" in every write confirmation. |
| cd5c42f | The table and the CSV showed a binary point as On/Off only; the controller's Active_Text and Inactive_Text were in the drawer alone. They now show as "On (Occupied)" (Phase 5 item 7, checked against a bacpypes3 device). |
| (22 Dec) | A saved point list was reused for a week whenever the controller had the same number of objects. A controller reprogrammed with the same count kept its old names and state labels, on screen, in exports and in the write confirmation. The Database_Revision is compared too now, every name is read again in the background, and a write from an unchecked list first reads that point again. |

The simulator itself encoded four things wrongly, and bacpro's lenient
decoder had hidden them (82abab7). The interop suite found them. Since
then, no protocol row in CONFORMANCE.md counts a simulator-only test as
evidence.

### Tests that checked nothing

tests/test_mstp_conformance.py's header test sent nothing, so its loop over
the sent APDUs was empty (54db1bc). It now uses a real transport and fails
on the behaviour it covers.

### Conformance

CONFORMANCE.md has 83 rows: 66 Pass, 3 Deviation, 3 Needs hardware,
7 Not supported and 4 Not tested. There are no Fail rows. Every Pass names
a test that uses bacpypes3, pymodbus, bacnet-stack, tshark or byte vectors
from a published source. tests/test_conformance_doc.py enforces this.

The new protocol tests on this branch were also run with the behaviour
they cover broken, one change at a time, with bytecode caching off. Each
broken version failed its test.

## 3. Speed

Measured on 21 Dec 2026 on a quiet machine, in the isolated namespace,
with the same tools/bench.py on both sides. Base is v1.9 (c0991fa) and
head is 2cb6aef (after decision B). Each figure is the median of 3 runs. docs/audit/BENCH.md
has every cell.

| Target | Result |
|---|---|
| First scan rows < 1.5 s (1, 50 and 250 controllers) | Met under every condition (0.53–0.81 s), the same as v1.9 |
| 3,000 points < 2 s | Met at 0 ms (0.27 s) and at 0 ms with 2 % loss (0.50 s). **Missed** at 40 ms (2.14 s; v1.9 1.20 s) and at 200 ms (9.84 s; v1.9 5.36 s, which also misses) |
| Write + read-back < 1 s | Met under every condition |
| 247-unit Modbus sweep < 3 s | **Missed** by v1.9 (3.25–3.63 s on 32 connections) and by head by design (24.5–24.7 s on 4 connections at Balanced with the API's 0.4 s; decision B). Through the API with the console's 0.3 s: 73.6 s at Gentle, 18.4 s at Balanced, 9.4 s at Fast |
| Start < 3 s | Met (0.16–0.24 s; 0.22 s in this matrix) |
| Smooth scrolling at 10,000 rows | Met: 95th-percentile frame 17 ms, no long tasks |

Fixed on the way:

* The adaptive timeout learned bacpro's own waits as the device's round
  trip. 3,000 points at 40 ms with 2 % loss took 5.6 s and now takes
  2.4 s (8d0b51b).
* The ported MS/TP module built a 65,536-entry CRC table at import. Start
  is back to v1.9's (bb695fb).
* The RPM probe reads the object count without a separate read (bf55455).
* One Who-Is per adapter is sent, not four (95dcaf9).

Slower than v1.9: opening large controllers over a slow link. Every such
cell comes from one cause, the in-flight limit (decision A below). With
Balanced at v1.9's 8, head matched or beat v1.9 in every load_200 and
load_3000 cell (docs/audit/bench_balanced8.json).

### Decisions made by the owner (21 Dec 2026)

* **A: keep 4.** Requests in flight per controller at the Balanced pace
  stay at 4 (from safety-review, which found 8 floods small controllers
  and 2-buffer routers), against v1.9's 8. Fast already allows 8. Keeping
  4 misses the 3,000-point target at 40 ms; 8 would meet it. No code
  change.
* **B: pace-driven connections** (8fc55c4). The Modbus TCP sweep holds 1
  connection at Gentle (bacpro's own), 4 at Balanced and 8 at Fast, where
  v1.9 opened 32 at once. It misses the 3 s target by design: about 18 s
  at Balanced. This settles BRANCH_RECONCILIATION row 150 (Superseded) and
  row 65 (Rejected).

## 4. Not done

* **Speed targets missed by the owner's choice:** 3,000 points at 40 ms
  and 200 ms (decision A) and the 247-unit sweep (decision B). The bench
  gate in check_release.py fails on these cells; it has no waiver, and none
  was added.
* **The 4-hour soak:** stopped at the owner's request after 16 minutes.
  The 10-minute interim result passed (docs/audit/soak_interim_10min.json),
  but it says nothing about leaks or slowdown over hours.
* **CONFORMANCE rows Not tested (4):**
  * BIP-7 needs a broadcast domain with a second party;
  * MB-18: neither pymodbus nor Wireshark's dissector offers the
    byte-swapped orders, so the vectors are worked by hand;
  * R24-1 and R24-3 need the 135-2024 text, which was not available.
* **Needs hardware (3):** MSTP-12, MSTP-13 and MB-15. They are in
  SITE_TEST.md.
* **Windows platform skips (5 files):**
  * two launcher tests whose stand-in browser is a POSIX shell script;
  * the Linux sysfs adapter check;
  * test_rs485_pty (pseudo-terminals);
  * test_uart_drain_shim (an LD_PRELOAD library).

  On Linux nothing is skipped. The release gate allows only Needs
  hardware skips, and it runs on Linux.
* **Findings not fixed:** the list is in AUDIT_PROGRESS.md under "Findings
  not yet fixed". The ones that touch the field:
  * the Modbus RTU sweep asks a silent unit once;
  * each read attempt goes out once per source socket on a laptop with
    many adapters;
  * the API accepts a BBMD TTL from 1 s, while the console starts at 30 s;
  * on Windows, SO_EXCLUSIVEADDRUSE is not set.
* **Segmentation:** after a window that arrived out of order, each later
  window draws a negative ACK and is sent twice. bacpypes3's own client
  does the same. Recorded, not changed (CONFORMANCE APDU-4).
* **A UI test that fails now and then on Linux CI:** the priority-switch
  test failed in runs 50779371490 and 50854329110, and never on Windows CI
  or locally (it was not reproduced under CPU load or with the browser
  throttled 8x). In the second failure the drawer stayed on the first
  point for 8 s after a click on another. No code path in the console puts
  the first point back, so the click seems not to have reached the row
  handler. The cause is not known. The test now records every click and
  every change of the drawer heading, so the next failure shows which it
  is. It is not marked flaky or skipped.
* **Start time:** over 15 starts each, head's median is 0.191 s against
  v1.9's 0.169 s, with a longer tail. A 3-run median can read 0.24 s,
  which the bench gate counts as slower.
* **No LICENSE file:** the owner has to choose one. docs/audit/LICENSES.md
  lists what the Windows build bundles and their licences.
* **Code signing for the exe:** not done (no certificate).
* **VERSION:** 1.10.0, so the exe and installer say what they are. No tag, release or merge.

## 5. Release gate

**The full release check was not completed.** It was started on 384089c
and stopped 7 minutes into its first of three suite runs at the owner's
request ("Can we skip this, this is taking too long"). The definition of
done (brief section 7) is therefore not met. The static gates, run on
384089c on 21 Dec 2026:

```
FAIL  suite            not run (--static)
FAIL  interop          not run (--static)
PASS  reconciliation
PASS  conformance
FAIL  bench            decision A cells (load_200 at 200 ms; load_3000 at
                       40 and 200 ms and at 0 ms with 2 % loss; load_10000
                       at 40 and 200 ms) slower than v1.9 or over target;
                       sweep_247 in every condition (decision B)
PASS  lint
FAIL  browser sizes    not run (--static)
RELEASE CHECK FAILED: suite, interop, browser sizes, bench
```

What was run instead:

* Full local suite on 624aeba (isolated namespace, 22 Dec 2026): **all
  passed**: every legacy script and 1,512 pytest tests, no skips.
* **Windows CI on 624aeba passed in full** (run 50932869698): every test,
  then the exe built and smoke-tested (start, then a demo scan, load,
  write and relinquish), and the installer built and smoke-tested
  (install, start, uninstall). The portable exe and the installer are the
  run's artifacts. The Segoe UI row check that failed on fbb330a was
  fixed in dc467c9 (fixed line heights; test_ui_sizes now simulates
  Segoe UI's line metrics on Linux).
* Linux CI on 624aeba was cancelled by its 30-minute limit, 80 % through
  with no failure; the limit is 45 minutes from cd9714d, as on Windows.
  Linux CI on cd9714d (the workflow limit only) passed: run 50937951507.
* The independent reviewer subagent was not run.
