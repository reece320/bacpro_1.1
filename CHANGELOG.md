# Changelog

## Unreleased

Fixes from a full review of 1.10.0. Each has a test that failed before it.

- A BACnet write whose reply was lost is logged as "unconfirmed", not
  "failed": the controller may have carried it out. bacpro reads the point
  back, says what the priority now holds, and keeps track of a slot it may be
  commanding, so the point is badged and "relinquish all" releases it.
- A point type is no longer dropped from every later poll because one batch
  was lost. Its old values then stayed on screen without the "last" mark.
- Setting the PC clock back no longer stops polling, or stretches timeouts
  and quarantines: durations and deadlines do not use the wall clock.
- A BBMD's reply only answers the request sent to that BBMD. A late OK from
  one could report a registration with another as successful.
- A controller that returns to an earlier address is known at that address,
  not at the one it left. An inventory saved in the old order is put right.
- Points or names lost while a list is first read are read again. If some
  are still missing the list says so, is not saved, and is completed in the
  background.
- bacpro no longer closes itself while its page is only minimised or in a
  background tab (when it runs in a browser window it cannot track).
- A BBMD that refuses a request is reported as refusing it. bacpro said
  "incorrect length", which the reply does not mean.

Writes (safety):

- An object number that does not fit in BACnet is refused. It was cut to
  size, so an API write to instance 4194305 went to instance 1. The API also
  refuses fractions: instance 1.9 was written as 1, and priority 8.7 as 8.
- "Clear device cache" forgets everything it says it does. It kept which
  points have a priority array, so after a reprogramming a point that had lost
  its array could be written, for good, without the warning. That is also
  forgotten when a controller reports a new Database_Revision.
- The command box starts from the point's value, not from two decimals of it.
  For 0.004 it offered 0.00, so Write on an untouched box changed the point.
- Only a write to Present_Value counts as holding a priority. After an API
  write to another property, "relinquish all" could release a priority
  another system had set.
- A multi-state output with one unread state label can be written again.

Network adapters:

- "All adapters" in the scan panel means all of them. Once an adapter had been
  used, or a preferred one was saved, scans kept going out of that one only,
  under the text "Broadcasting on every local subnet".
- Every IPv4 address of an adapter is scanned. Only the first was, so a second
  address added for a controller's own subnet was ignored.
- An adapter plugged in, or an address changed, after bacpro started is used
  from the next scan. It took a restart.

Reliability:

- A request that cannot be encoded gives its request ID back. After 255 of
  them no request could be sent until bacpro was restarted.
- A settings file or request with an infinite number no longer stops bacpro
  from starting, or answers HTTP 500.
- A damaged saved point list, or a controller that answers a name with bytes
  instead of text, no longer stops the controller from being opened.
- The device inventory is saved in full at exit. Changes made within five
  seconds of the last save were lost.
- Clearing the cache during a change-of-value poll, and a wrong router network
  number for the demo, no longer answer HTTP 500.

Speed:

- State labels are asked for in replies that fit the controller's APDU. In
  tests/test_full_review.py, 120 multi-state points with 40 states on a
  480-octet controller take 324 requests and no refusals (592 and 188 before),
  and nothing learned from refusals slows the later polls.
- The Modbus and MS/TP checksums use tables: about 8 and 4 times faster.

Tests: bacpro now also runs against bacnet-stack over BACnet/IP, through its
BBMD and its MS/TP router, on a private network with real broadcasts, and
tshark reads the captures (tests/test_interop_bacnet_stack.py, Linux CI).

## 1.10.0 (22 December 2026)

Changes since 1.9.0 (main at c0991fa). Each line names the commit that
made the change, so you can look up its test. docs/audit/AUDIT_PROGRESS.md has the
detail and lists what is still open.

### Writes (safety)

- Every write and relinquish still needs a confirmation that names the
  controller, its address, the object, the point, the value and the
  priority. Priorities 1 and 2 still need a second, explicit step, and the
  server refuses them without it.
- Relinquish releases the slot you choose. With "relinquish all" on, it
  also releases only the lower slots bacpro itself wrote this session,
  never another system's command at any other slot. The confirmation lists
  the slots left in place (e81137d). Priority 6, the device's own minimum
  on/off slot, is refused (3702516).
- NaN, infinity, multi-state 0 and mistyped binary values are refused before
  they are sent (574642a). Integer and Positive Integer Value writes are
  exact and limited to 32 bits (bf743d1).
- A write is sent once, on a route that has already been proven, and is never
  sent again on another route (059b340, 6677ec6). A request to a routed
  controller is never addressed to its router (258efea), and an unnamed
  request never goes to Device 0 (ee40793).
- A value object without a priority array gets a direct write with its own
  confirmation ("cannot be relinquished"), not a write "at P8" that
  replaces the value for good. This covers Analog, Binary and Multi-state
  Values (4dfb8a0) and Integer, Large Analog and Positive Integer Values
  (13bb4e2).
- After a write, the console says which priority is in control. A write
  held off by a higher priority no longer reads as done (42a4c45).
- Modbus: unit 0 (broadcast) is refused by the master itself (f502261). A
  failed write says whether the device may have applied it, and every
  failed write is in the command log (2ae7874).
- MS/TP: an address outside 0-254 is refused. Before, a write to
  "mstp:258" reached the controller at MAC 2 (b4892e2). A Max_Master that
  does not fit is refused, not changed (d1d3b7a).

### What the console shows (accuracy)

- A binary point names its state in the controller's words in the table
  and in CSV and JSON exports ("On (Occupied)"), not only in the drawer.
  The texts come in one extra request per batch of binary points when a
  device is opened, and are skipped on a controller without
  ReadPropertyMultiple (cd5c42f).
- A value the last poll did not read is marked as a last value: on its row,
  in the drawer, in the status bar and in CSV and JSON exports (d5e3b45,
  6556c2c). Rows from a batch that was lost are marked unread, not left
  with old values.
- A priority array bacpro has not read is shown as unknown, not as 16 NULL
  slots, and both confirmations say so (d22e280). A priority array that
  arrives after you have opened another point is not drawn on that point
  (a2798a8).
- The drawer's main value is Present_Value as the device reports it, not the
  highest priority slot (b0e3ab2). Decimal places apply everywhere.
- NaN, very small values and multi-state points without state texts are shown
  as the device reports them (bd5adfe). A Binary Input shows the
  controller's own state texts (bdbccda).
- A CharacterString is decoded in the character set it names (d1c6e1e).
  Vendors are named from the ASHRAE assigned vendor IDs list (b898d4b).
- A value that is cut short, of the wrong width or of the wrong type is
  refused, not misread (8ee4554, 584ea97). Nested constructed values
  decode correctly (7702296).
- Modbus: a read in an unknown format is refused instead of shown as a 32-bit
  number (ad726ee). A float register holding NaN or infinity says so
  (ae6f198).
- Modbus RTU: a unit whose reply comes back garbled during a sweep is asked
  again and, if it garbles again, listed as garbled with a hint to check
  baud rate, parity and wiring, instead of counted as silent (b4ad634).
- Modbus RTU refuses 7 data bits, which drop the top bit of every byte of a
  frame; RTU needs 8 (5fb1281).
- A controller that slows down is read again, not shown as not answering for
  ever (e6a5682). One that stops answering RPM still shows live values
  (3bb90ae).
- Modbus: a sweep through a gateway no longer lists a unit as online because
  the gateway answered Read Device Identification itself while it answered
  every read for that unit with exception 0x0B (target failed to respond).
  pymodbus' server does this; so does a gateway that names itself (557cac5).
- When a read fails on a device a BBMD relayed, the console no longer says
  replies must go back through the BBMD. It names the device's own
  address, where bacpro sends its requests, and says what to check (NAT,
  a VPN, a firewall). A device behind a router there is still addressed
  through the BBMD, and its message says so (06a7ec7).
- Modbus: a TCP sweep names a unit with all its identification objects.
  A unit whose objects need more than one reply (More Follows) was listed
  with those of the first reply only, such as its vendor without its
  product code and revision (17563b1).
- Dates and times are shown as dates and times, in bacpypes3's notation
  ("2024-5-21 tue", "*-5-* *" with the unspecified parts as "*",
  "12:*:*.*"). A Date Value point read "None:None" whatever its date
  (66c470a).

### Interface (Phase 5)

- WCAG 2.2 AA at 1280×720, 1366×768, 1920×1080, 125 % and 150 %: text
  contrast raised to 4.5:1 or better, including the "other" object badge;
  the drawer's resize handle states its width; definition lists are
  marked up as lists; target sizes hold at the console's own zoom
  (8e89817). tests/test_ui_sizes.py checks every view with axe-core at
  each size.
- More of the point list at 1280×720: one summary strip instead of four
  cards, one toolbar row, title and chips on one line (8e89817).
- "Reset to defaults" asks in bacpro's inline confirmation card, which
  says what is reset and what is kept, not in a browser dialog (8f6558b).
- Clearer Discovery settings wording; unused CSS removed (585a85b).
- README screenshots retaken from this version (tools/screenshots.py).

### New

- Modbus: BADC and DCBA byte orders, 64-bit integers and floats, scale and
  offset, and one bit of a register. The write confirmation shows the
  registers (aa5247a, 94d5f7b).
- Integer, Positive Integer and Large Analog Values are read, shown and
  edited (334c237). Existing settings gain them through a migration.
- The BACnet/IP UDP port can be set in Settings (1fb3558).
- Network load setting (gentle, balanced or fast) for every BACnet/IP
  request (1a5d2d5). Polling never keeps a slow device more than about 20%
  busy (e0dd53f). Balanced holds 4 requests per controller at first and up
  to 8 while the controller keeps up; it drops back to 4 on a lost reply,
  when the controller is out of resources, or when its replies slow down.
- Optional: update by change of value (Settings, Polling; off by default).
  Controllers that support COV report the points on screen as they change.
- A change made on the Settings page is no longer lost, while Save reported
  success, when the page redrew itself before you saved.
- Saving settings no longer leaves the open controller blank ("No device
  selected") until the next poll.
- A controller opened before shows its saved point list at once. The list is
  marked until its names have been read again; a write from an unchecked list
  first checks the point, and stops if its name or labels have changed. A
  reprogrammed controller used to keep its old names for up to a week.
- A Modbus RTU sweep asks a silent unit again after the first pass
  (d7ab770). A read no longer goes out from adapters that cannot reach the
  controller (48d0d28). The API refuses a BBMD registration under 30 s, as
  Settings does (b3c8e50).
- Modbus TCP: the unit sweep holds as many connections as Network load
  allows: 1 at Gentle (bacpro's own), 4 at Balanced, 8 at Fast. v1.9
  opened a new connection for every unit, 32 at once, which could push a
  site BMS off a gateway that takes only a few. The sweep is slower: 247
  ids take about 18 s at Balanced with the console's 0.3 s timeout, where
  v1.9 took about 3 s (8fc55c4).
- Controllers that missed the scan can be read again without a new scan
  (e78e967, 393ec89).
- MS/TP: a new data link adopted from the friendly-bohr branch, keeping
  main's MS/TP rules (f70dbb0). It adds auto baud and MAC, a Test adapter
  button and link health (5d0304c).
- Modbus RTU through USB converters: echo handling, reconnect, and a line
  finder that works out the line settings (f6fe15b, 5b10a8a).
- Foreign-device registration: unregister deletes the entry, renewals are
  reported, and "Register automatically" now works (1f79e22, 94f0b23).
- bacpro names the program holding UDP 47808 and takes the port back when it
  is free (7d4ef41).
- The command log is saved to disk and survives a restart (55011ca). Every
  entry says what was done, not only writes (eaf6fa9).

### Reliability and data files

- An unreadable settings.json or inventory.json is kept aside (as
  `.unreadable`) instead of being overwritten, and bacpro says it is on the
  defaults (a2d39e2, 39458d3).
- A command log entry or settings change the disk refused is not reported as
  saved. The console says what will be lost when bacpro stops (20ff736,
  383bb16).
- The Settings view no longer asks for the settings in a tight loop while
  bacpro is not answering (7eb8bde). The Command log no longer says "No
  commands issued yet" when it could not read the log (6046d0c).
- A terminate request shuts bacpro down cleanly (ecab65d). Changing the
  network adapter moves a BBMD registration and stops the old reader threads
  (b6ae903, 03c58ca).
- A lost datagram no longer raises a controller's timeout. The adaptive
  timeout learns the time from sending a request to its answer, not the wait
  for an in-flight slot or for a reply that was lost. Opening 3,000 points at
  40 ms with 2 % loss took 5.6 s; it takes 2.4 s (8d0b51b).

### Security

- The API and console refuse requests from any peer but this machine
  (8b3f480). JSON bodies that are not objects are refused (5f7279d).
- Content-Security-Policy and framing, sniffing and referrer headers
  (3af803c). Device-supplied text never becomes markup (5617b90).
- CSV exports start with a byte-order mark and cannot run formulas (9be8083).
- The Modbus simulator listens only on loopback (a36a9be). The Windows
  firewall rule opens UDP 47808 for bacpro only (fd18536).

### Windows and build

- Windows CI runs the whole suite on every pull request (be8fa2d). It
  builds the exe and installer and smoke-tests what the exe does (ef87a75,
  ec735e0).
- bacpro.exe carries a version resource read from VERSION (8438ac6).
- The Windows build signs the exe and the installer when a certificate is
  set in the repository's secrets; without one it warns and builds unsigned.

### Documentation

- README is a user guide; the notes for earlier versions are in
  docs/HISTORY.md (94b09c1). It lists every API route with its method; a
  test keeps the list complete (91bfc00).
- SITE_TEST.md: the test on a real site, read-only steps first, and writes
  only to a spare point you name before the visit (e58c349).
- Clause numbers in the code and the tests that were not checked against
  the standard are marked "clause not verified" (c2f3f42, d0588ce).
- docs/audit/CONFORMANCE.md is a rule-by-rule record with its evidence, and has a draft
  PICS (ee4a252). Clause numbers that have not been checked against the
  standard are marked "clause not verified".
- docs/audit/LICENSES.md: the repo has no LICENSE file (a licence has to be
  chosen by the owner), and it lists what the Windows build bundles
  (a81eb71).
- docs/audit/EXCEPTS.md: every exception handler that drops an error, and
  every front-end catch that ignores one, and why (6add5de, 3364d89).

### Known issues

See "Findings not yet fixed" in docs/audit/AUDIT_PROGRESS.md. In short: the Modbus RTU
sweep asks a silent unit once, so a unit that misses its one reply on a
noisy line is counted silent; the 4-hour stability run was stopped at the owner's request
after 10 minutes. Opening a large controller over a slow link is about
twice as slow as v1.9 (four requests in flight per controller against
eight), and the 247-unit Modbus TCP sweep is several times slower (above).
Both are the owner's choices for the site's sake (decisions A and B in
docs/audit/BENCH.md), and both miss their speed targets. The
MS/TP interop failures at 9600 baud came from the test rig, not bacpro,
and are fixed (61ce6fc).
