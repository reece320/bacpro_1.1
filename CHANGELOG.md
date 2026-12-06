# Changelog

What changed in each bacpro release, newest first, with the field problem behind each change
where there was one. Setup and usage are in [README.md](README.md).

The version is set in one place, the `VERSION` file at the project root.

## 1.8.8 — Security hardening and accessibility (full review)

**Critical / high (all reproduced before fixing, with tests that replay each attack):**

* **DNS rebinding.** A web page whose domain resolved to 127.0.0.1 could drive the console's
  API, including writes at priority 1. Requests must now be addressed to `127.0.0.1` or
  `localhost` (`security.py`).
* **Cross-site requests.** Any web page could reset settings, clear the cache, start the
  simulators or start a scan of a network it chose. API requests a browser marks as coming
  from another site (`Sec-Fetch-Site`, `Origin`, including another local port) are refused.
  Scripts, tests and the launcher are unaffected.
* **Script injection from a device.** A device that reported HTML for Max_APDU had it run
  in the console. Device-supplied numbers are now numbers, the value is escaped, and a
  Content-Security-Policy only lets the page run bacpro's own script.

**Medium:** the BACnet demo network (and the Modbus simulator's default) listen on loopback
only; the commissioning log is kept across sessions in `audit.jsonl` with **Export CSV**;
point rows are reachable and openable by keyboard; the Windows Firewall rule is scoped to
the bacpro executable (still on every network profile, because isolated BMS LANs are
classified as Public) and old port-wide rules are replaced; the launcher checks what holds
its TCP port -- it reuses the same bacpro version, replaces an older one, and moves to the
next free port if another program has 5001; the API reference lists every endpoint with its
real method, and the endpoints the UI does not use now have tests.

**Low:** inventory saves are serialised (concurrent saves could drop changes on Windows);
malformed frames raise only `ValueError`, checked by a fuzz test; the port watcher, the
audit log and the request guard live in their own modules; the Windows build signs the
`.exe` and installer when a certificate is configured (see BUILD.md); text colours meet WCAG
AA contrast, and an axe-core audit of every screen reports no violations (labels, headings,
definition lists and the drawer's resize handle fixed too).

## 1.8.7 — Release cleanup

`python server.py` listens on 127.0.0.1 only, as documented. The version is set in one
place (`VERSION`), read by the service, the console footer and the installer; `paths.py`
holds the shared data folder. The test suites' cross-checks against `pymodbus` and
`bacpypes3` run in the Windows build (`requirements-dev.txt`). README split: release history
moved here, plus Tests and Development sections. Screenshots retaken and compressed; unused
code, styles, images and files removed.

## 1.8.6 — Remaining audit fixes

* **Explanations:** on a PC that shares UDP 47808 with a BMS server, a controller that does
  not answer is described as most likely offline first; the "replies go to the BMS server"
  explanation is the second possibility, not the only one.
* **Decoder:** a property value containing a nested structure no longer makes the whole
  ReadPropertyMultiple reply unreadable.
* **Segmented replies:** bacpro never offers segmentation, so the unused (and non-standard)
  reassembly code is gone. A device that sends a segmented reply anyway now fails the request
  at once with a clear error, and batched reads halve themselves to fit.
* **Device instance 0** is treated as a real device in the API and the route table.
* **Modbus:** `probe()` honours its timeout.
* **`tools/ui_check.js`** refuses to run without `BACPRO_UI_CHECK=1`, scans only the demo
  network, and exercises Settings -> Reset only with `BACPRO_UI_CHECK_RESET=1`.
* Removed two stale files (a root-level copy of the BACnet client and of the build workflow).
* New tests: Retry unreadable, explanation wording, request-ID exhaustion, probe timeout,
  segmented-reply handling.

## 1.8.5 — Pre-release audit fixes

* **Requests only ever use their own controller's route.** When bacpro had no route for the
  exact controller it borrowed the newest route at the same IP, which behind a router
  belongs to a *different* controller. After one such request, reads of a VAV failed, and a
  write meant for one routed controller could change another. A controller bacpro has no
  I-Am for, at an address that routes to others, is now located first; if it cannot be
  placed, the request is refused instead of guessed.
* **One lost reply no longer switches a controller to single reads.** Before a controller is
  marked as ignoring ReadPropertyMultiple, a second small RPM must also go unanswered.
* **Slow routed controllers are asked once.** Routed requests use one socket, so an MS/TP or
  ARCNET controller answering in 1-2 s no longer processes every request twice.
* **BBMD on a BMS host.** Registration, table reads and Distribute-Broadcast leave from
  bacpro's own adapter socket, so the BBMD's replies and forwarded broadcasts reach bacpro.
* **Adapter choice.** Requests to another subnet leave from the adapter the operating system
  routes them by, never from an unconfigured 169.254 adapter.
* The Windows build now also runs the routing, point-load and inventory suites.

## 1.8.4 — Devices that ignore ReadPropertyMultiple, and automatic second chances

Field report: after 1.8.3, 115 of 116 controllers on the site read; the last, a Carel
pCOWeb card (vendor 77), stayed *Unreadable*, although Diagnose reached it in 9 ms.

pCOWeb cards neither answer nor reject ReadPropertyMultiple; they drop it. bacpro retried
the RPM, which used up the scan's time limit before the plain reads that pCOWeb does answer
were ever tried. Now, after one silent RPM, bacpro sends one plain ReadProperty. If it
answers, the device is switched to single reads at once; if not, the device is offline and
bacpro stops instead of waiting out more timeouts. A device load also starts with one small
RPM, so a pCOWeb opened before any scan is recognised in seconds.

* Controllers that miss a scan's read are retried once automatically after it finishes.
* When Diagnose finds a working route, the controller loads immediately.
* An offline controller behind a router is given up on after one timeout plus one plain read,
  not three timeouts, so a trunk with dead VAVs finishes scanning sooner.
* If another program on this PC owns UDP 47808, a direct controller that never answers is
  explained in those terms.
* `tools/ui_check.js` walks every view and action in a real browser (scan, device page,
  filters, sort, search, writes to analog, binary and value points, priority, relinquish,
  exports, alarms, commands, network, settings, Modbus master and simulator, MS/TP tab) and
  fails on any page error or failed API call.

## 1.8.3 — Running bacpro on the BMS server itself

Field report: on a WebCTRL Premium Server (192.168.168.80), controllers on an ARCNET trunk
behind an OFBBC router were discovered but every read timed out, and Diagnose showed the
only answer coming back on bacpro's own adapter port.

The cause was the shared port. WebCTRL binds `192.168.168.80:47808`; bacpro's receiver is
`0.0.0.0:47808`. Windows delivers a *unicast* reply to the most specific binding, so every
reply to a request bacpro had sent from 47808 went to WebCTRL. Who-Is still worked because
an I-Am is broadcast, and every listener receives a broadcast.

Requests now leave from the adapter's own socket (bacpro's IP and a port only bacpro owns),
so the reply always comes back to bacpro, whatever else runs on the machine. The 47808
receiver is still used to hear broadcasts, and stays as a fallback rung for the rare device
that only answers requests sent from 47808.

## 1.8.2 — Controllers behind routers, MS/TP, and Modbus gateways that misbehave

Field report: on an ALC site, two of five ZN341A VAVs behind an OFBBC router came back
*Unreadable* with "Device rejected request: code 31", while Diagnose could reach them.

**Behind a router (ARCNET, MS/TP).**

* A device that announced itself with a source network is never sent a bare unicast. That
  reached the router's own device, which answered *unknown object* (error 31), and that
  misleading error was what the console showed.
* Replies that arrive late still count. On a token bus a reply routinely takes longer than
  the first rung's share of the timeout; it used to be thrown away and the read retried.
* Routed traffic is throttled: one request at a time per device, two per router, with a
  2.5 s minimum timeout. A controller that has just timed out moves to a slot of its own,
  so dead VAVs on a trunk can no longer starve the live ones beside them.
* Timing, RPM support and batch sizes are learned per controller, not per router address,
  and batches use the controller's own Max-APDU from its I-Am (480 for a ZN341A).
* Opening a routed controller now loads *its* points. Several object-list reads did not say
  which controller they were for, so they went to whichever VAV had answered Who-Is last.
  Writes and priority-array reads name the controller for the same reason.
* A controller opened from the saved inventory before any scan is found with a targeted
  Who-Is and read over the route that comes back.
* Error-PDUs read as errors ("Device returned error: unknown object ...") with correct code
  names, and no longer count as "RPM not supported".

**MS/TP.** Every console read, point load and write over MS/TP failed: the server passed a
`device` argument the MS/TP client did not accept. Fixed, with a test that drives the
console path rather than the client alone.

**Modbus TCP.** A gateway that closes an idle connection is reconnected automatically; a
late reply is never taken as the answer to the next request; Read Device Identification
works over RTU; and a unit sweep against a gateway that allows only a few TCP clients asks
again on fewer connections instead of reporting every unit absent. The sweep also waits its
full timeout for each unit (any unit slower than 250 ms, normal behind a TCP-to-RTU
gateway, used to be reported absent), and a unit that answers "illegal function" to the
identification probe now counts as online, which is how most PLCs, meters and drives reply.

**UDP 47808 held by another program.** Only the owner of 47808 hears an I-Am that a
controller broadcasts, so bacpro on a fallback port can miss controllers. bacpro now names
the program holding the port in a sidebar banner, closes it automatically if it is an older
copy of bacpro, and moves onto 47808 by itself within a few seconds of it becoming free, so
no restart is needed. Other programs are never touched (on a BMS host that would take the
building's server off the network); close them yourself and bacpro does the rest.

**Discovered devices page.** An unreadable controller shows *why* under its name, and a
**Retry unreadable** button re-reads just those controllers in a few seconds without a new
scan.

## 1.8.1 — Scan a controller by its IP address, back in the main bar

The directed-target box had been tucked inside the *Advanced routing* disclosure, so on a
fresh install it was effectively gone. It is back as **Device IP**, directly under Device ID
in the discovery bar, and it does more than it used to.

**It now means "only this controller".** Typing an address used to *add* it to the normal
broadcast scan, so you still got every device on the VLAN. Now a host address, range or
subnet switches the scan to unicast only: the Who-Is goes to those addresses and nowhere
else, the re-verify sweep of previously known devices is skipped, and only replies from the
named addresses are kept. A router at that IP still forwards the request downstream, so its
ARCNET and MS/TP controllers are found too. A directed broadcast such as `10.0.5.255` keeps
its old meaning and finds the whole subnet.

**Ranges and subnets.** `192.168.1.10-20`, `192.168.1.10-192.168.1.20` and
`192.168.1.0/24` all work, with an optional `:port`. Expansion is capped at 1,024 addresses
so a typo cannot become a sweep of a /8.

**Typos are caught, not broadcast.** A live hint under the box says what the scan is about to
do ("Asks only this address, plus anything routed behind it"). An invalid entry turns the box
red, the Scan button refuses with a clear message, and the server rejects it as well — a
mistyped IP never silently turns into a full-site broadcast.

Covered by 16 new checks, including live scans against a plain controller and a router with
an ARCNET segment behind it, IP combined with Device ID, and an address where nothing
answers.

## 1.8.0 — Faster on every controller, and a scan that stays out of the way

This release is mostly about time. A first load of a controller is now several times quicker,
a controller that does not implement ReadPropertyMultiple is *thirty* times quicker, and a scan
no longer drops you inside a controller you did not choose.

### A scan always lands on Discovered devices

Opening the first controller automatically was a convenience on a three-device demo and a
nuisance on a real site: the first device to answer is rarely the one you want, and reading its
points costs real time before you have even seen the network. The behaviour is now fixed rather
than optional — a scan finishes on the architecture view, nothing is read from any controller,
and the **Jump to controller** list is there when you want to move. The old
"open the first controller after a scan" setting has been retired.

### A way back, right where you need it

With a controller open, the sidebar now carries an **All devices** button above the device
filter, with a count of everything the scan found. It returns to the architecture view the same
way the breadcrumb does, and it disappears on the summary page itself, because there is nowhere
to go back to.

### Device ID is a column, not a subtitle

The controller inventory table gained a dedicated **Device ID** column. Sorting a site by
instance number, or reading one off to quote in a commissioning sheet, no longer means
squinting at the small grey number under the controller name.

### The measurements

Cold loads against the demo controllers, 40 ms simulated wire latency, disk cache cleared before
each run:

| Scenario | 1.7.1 | 1.8.0 | |
|---|---|---|---|
| Site controller, 135 points | 0.58 s | 0.26 s | 2.2× |
| Same, 150 ms wire | 2.12 s | 0.92 s | 2.3× |
| Same, no ReadPropertyMultiple (B-ASC) | 37.6 s | 1.15 s | **33×** |
| Large controller, 1,000 points | 3.50 s | 0.65 s | 5.4× |
| Large controller, 3,000 points | 11.07 s | 1.90 s | 5.8× |

Every figure is a cold load with the disk cache cleared, so the walk happens for real. A poll of
3,000 points takes 0.77 s. Where the time went:

**The simulator was lying about latency.** Its receive loop slept for the simulated wire delay
before handling each datagram, so latency behaved like serialisation: a client firing 32
requests in parallel saw them answered one at a time, and every benchmark measured the fake
device rather than the console. Latency is now a dispatch delay — datagrams wait in a due-time
queue and are answered in arrival order — so the delays overlap the way they do on a real
network. This also makes the built-in demo network feel like a real site.

**A Reject no longer costs three round trips.** When a device answered with a Reject or Abort,
the client used to try the next route strategy anyway, waiting out a 250 ms rung each time before
giving up. A Reject is the device answering the service itself, so the ladder now stops there.
A plain Error PDU still walks the ladder, because on a routed segment it can mean "wrong DNET on
this rung", which the next rung fixes.

**"I do not implement this service" is now recognised as final.** The Reject-PDU reason code is
parsed and carried into the error, so reason 9 (*unrecognized-service*) demotes a device to
single reads immediately instead of after two strikes and two timeouts. Reason 7
(*too-many-arguments*) still halves the batch and retries, because that one is recoverable and
demoting a device over it would be a big loss.

**Live values are no longer read twice on a first load.** A walk already carries present-value,
status-flags and units in the same ReadPropertyMultiple request as the names. The load then
swept every point again, which was a third of all requests on a fresh controller and pure waste
on a device without RPM, where every read is a round trip. A walk that just finished is now
trusted; an explicit Refresh still sweeps, and a load from the disk cache still sweeps.

**Sixteen device summaries in flight, not eight.** Phase two of a scan reads one small Device
object per controller, so a wider pool costs nothing on the wire and halves the tail on a site
with dozens of controllers.

Accuracy was checked after every change, not just speed: 135 points across AI, AO, AV, BI, BO,
BV, MSI, MSO and MSV, in five controller personalities — normal, no RPM, RPM with a two-property
limit, silent unknown properties, and no whole-array object list. Every one returns 135 objects,
zero missing names, zero missing values, zero missing units, and correct multi-state text.

**The Modbus traffic panel now shows unit sweeps.** A scan opens a short connection per probe so
the probes can run in parallel, and those frames used to be thrown away with the connection — the
panel looked dead immediately after a scan. Probe frames are now folded back into the session log
and re-sorted on a wall-clock key, so a sweep reads as real traffic in the order it happened.
Verified end to end: read, write and read-back on holding registers and coils, input registers,
a six-unit sweep in 0.26 s, and a traffic log carrying every frame.

## 1.7.1 — Gutters, honest obscure points, and a quieter sidebar

Three small things that add up to a console you can leave open all day.

**Every field sits on the same gutter.** The connection panel used to let a few widgets hug
the panel edge while others floated in from it, so the left column read as slightly crooked.
All horizontal padding now lives in one place on the panel body, and the segmented control,
adapter picker, device-ID box, routing disclosure, timeout, Scan button, result chips, log
toggle, filter and device cards all start and end on the same 14 px line. The panel also has a
single scroll container, so the last device card is no longer clipped.

**An obscure point tells you the truth instead of guessing.** On a live site a third-party
controller will hand back objects with a cryptic name and no description at all. bacpro does
not invent one. The table row shows only the real name; open the drawer and the subtitle reads
*no description on device* in italic grey, with a small `i` line giving the object type's
generic purpose ("Analogue setpoint or calculated value"). The point detail adds a
**Description** field that says *Not reported by this controller*. Everything else — present
value, status, priority array, command form — is exactly as for any other point. Nothing is
hidden, nothing is fabricated, and the layout does not grow a single extra row. The demo
network now ships two such objects (`AV_17_XDCR` and `Spare AV 3`) so you can see it without a
site visit.

**The sidebar gets out of the way on the summary page.** With the architecture map in the main
pane, the full filter-and-cards device list on the left was redundant clutter. While you are on
**Discovered devices** the list collapses to a single **Jump to controller** dropdown — every
controller with its address or network number — plus one line of context. Open a controller
and the full list comes straight back. You keep a fast way to jump between controllers without
the panel fighting the map for attention.

![an undescribed analogue value shown honestly](docs/screenshot-obscure.png)

## 1.7.0 — The discovered-devices summary, and a console that reads at a glance

A scan used to drop you straight into whichever controller answered first. That is the wrong
default on a site with a dozen controllers and a hundred VAVs behind them: you cannot see the
shape of the network, and the first thing bacpro does is spend a minute reading points you did
not ask for. This release puts an architecture view between the scan and the controller.

### Discovery now lands on a summary, not a controller

When a scan finishes you are taken to **Discovered devices**, which answers the two questions
an engineer actually has: *what is here*, and *how is it wired*.

The architecture block groups devices by the IP address and port they answered from. Devices
that answered for themselves sit at the root of the segment; devices that arrived with a
network number and a remote MAC (`via_router`) are nested underneath in a labelled
`Network 100 · ARCNET / MS-TP` branch, with their MAC shown next to the name. If a
segment reports children but the router itself never answered, a ghost *Router at this
address* node is drawn so the tree still makes sense. MS/TP devices found on the local RS-485
bus form their own segment. Each segment header carries the controller count, and each node
carries a state dot — operational, reading, refused, silent — so a dead controller is
obvious before you click it.

Below that is the controller inventory: controller, model, vendor, firmware, address, network,
MAC, max APDU, segmentation, status and round-trip time, one row per device. **Export
inventory** writes the same table to CSV for a commissioning record.

### It costs nothing on the wire

The summary is built entirely from the I-Am and the device-object read that discovery already
performed. No point data is requested until you open a controller, so landing on the summary
is instant and does not add a single packet. `applyScan()` re-renders the tree as I-Ams arrive,
so the page fills in live during the scan rather than appearing at the end.

### Forwards and backwards, like a browser

Selecting a controller pushes a history entry (`#device-1001`), and the breadcrumb grows an
**‹ All devices** button. The browser's back and forward buttons walk between the summary
and the controllers you were reading, `Escape` steps back one level (closing the point drawer
first if it is open), and a deep link to `#device-<instance>` reopens that controller after a
reload. Nothing is a dead end.

### The rest of the polish

* The left rail is now **BacNet, Modbus, Alarms, Commands, Network, Settings**, in the order a
  commissioning session actually runs.
* The Modbus panel is rebuilt to match the BACnet panel exactly: the same segmented transport
  control, the same paired field rows, the same full-width primary button, and the same
  connection-guide disclosure pinned at the bottom.
* Both connection panels now carry a **Connection guide** — a short numbered walkthrough of
  what each field is for, what to leave blank, and what to check when nothing answers.
* The point drawer has a drag handle on its left edge. Drag it, or focus it and use the arrow
  keys, to widen the panel for long descriptions; double-click (or `Home`) restores the stock
  width. The width is remembered per browser.
* Settings is compacted into a card grid that fills the page, and the object-type list now
  explains what each type *is* rather than how many points it costs.
* `disc_auto_select` now defaults to off, so a scan never hijacks the view.

## 1.6.0 — Routed (ARCNET) discovery and a UI that gets out of the way

Automated Logic and other site controllers are frequently not on the IP network at all: they
sit on an ARCNET or MS/TP segment behind a BACnet router. This release makes those devices
discoverable and writable, and reworks the console shell so the connection panel is only
present when it is useful.

### Why ARCNET devices were invisible

An ARCNET controller has a one-octet MAC and no IP address. It never hears a plain Who-Is,
because a plain Who-Is has no destination specifier and a router will not forward it. What a
router *will* forward is a Who-Is carrying either a global broadcast (DNET `0xFFFF`) or the
number of the downstream network, both with a zero-length DADR. bacpro now sends those in
addition to the ordinary local broadcast, so one scan finds the IP devices and everything
behind every router at once.

The subtle bug was in the NPDU encoder, which tested the destination address for truthiness:

```python
if dnet is not None and dadr:      # b"" is falsy -> the specifier was dropped
```

A zero-length DADR is exactly what a routed broadcast needs, so the request silently went out
as a local one and the router ignored it. The test is now `dadr is not None`.

### Routes are keyed by device, not by address

Every device behind one router answers from the router's own IP and port. Keying the learned
route table on `(host, port)` alone meant the last I-Am won and every read went to the wrong
MAC — which surfaces as "answered Who-Is but not ReadProperty". Routes are now keyed on
`(host, port, device_instance)`, with a newest-first fallback for callers that only know the
address.

### What the device list shows

A routed device carries its network number and remote MAC, so the row reads
`via router, net 100, MAC 05` instead of pretending to be an IP device. The sidebar has a
**Routed networks** field for naming segments directly, and the global broadcast is on by
default.

### The sidebar is a tool, not furniture

The connection panel now appears only on the two views that connect to something: **Devices**
shows the BACnet panel, **Modbus** shows the Modbus panel, and Alarms, Command, Network and
Settings get the full width. The panel can be collapsed to a 20 px tab, dragged between 240
and 560 px, and trimmed field by field through the sliders button. All of it is remembered in
`localStorage`, so the console opens the way it was left. Double-clicking the drag handle
resets the width.

### A real settings suite

Settings is now eight sections, all persisted server-side in `settings.json` and all wired to
behaviour rather than decoration:

| Section | What it controls |
| --- | --- |
| Discovery | Who-Is wait, global broadcast, routed networks, auto-open first device, re-verify, report missing |
| Polling | Refresh interval, pause while the window is in the background |
| Writes & overrides | Default priority, confirm before writing, relinquish-all behaviour |
| Display | Units, decimal places, descriptions, row density, opening tab, default sort |
| Routing & BBMD | BBMD address, foreign-device TTL, auto-registration, hidden networks |
| Adapters | Preferred network card, extra directed broadcast addresses |
| Cache & export | Cache lifetime in hours, CSV or JSON export, three cache-clearing buttons |
| Object types | The nine point types plus the ten optional non-point types |

Every key is clamped on the server (`settings.SPEC` holds a cleaner and a default for each),
so an old file or a hand-edited one still loads. Clearing the cache drops the in-memory
object lists, the on-disk device cache, and the learned RPM batch widths independently.

## 1.5.0 — Load speed, units, priorities and the points bar

This release is mostly about the two things an operator notices first: how long a big
controller takes to open, and whether the numbers on screen are the numbers the controller
is actually running on.

### Load speed: size the request from the reply

Every request bacpro sends is a ReadPropertyMultiple carrying many objects at once, so the
load time is essentially *the number of requests times the round-trip time*. The batch size
was derived from the device's Max APDU Length Accepted with a flat eight bytes per property.
That is wrong in both directions. A `present-value` is five bytes; an `object-name` or
`description` is up to forty. And a device loaded by address never sends an I-Am, so the
code fell back to a 480-byte APDU even on a BACnet/IP controller that accepts 1476.

`_apdu_batch_size()` now takes the actual property list and costs each one separately
(`_PROP_COST`), sizes against the 1476-byte BACnet/IP default when the APDU is unknown, and
keeps a per-device, per-request-width record of what the controller has actually accepted.
A rejected or timed-out request is halved and the smaller size is remembered, so the cost is
paid once per device rather than once per batch. The learned widths are written into the
device cache on disk and restored on the next launch.

A first group is also probed on its own before the rest are fanned out, so a controller with
a small APDU pays one reject instead of one per concurrent batch.

Measured against the simulator, at 40 ms per request (and 150 ms for the last row):

| profile | before | after |
| --- | --- | --- |
| site controller, 135 points | 1.22 s | **0.17 s** |
| 1,000 points | 8.21 s | **0.94 s** |
| 3,000 points | 25.05 s | **2.94 s** |
| 3,000 points, 150 ms RTT | 90.40 s | **9.98 s** |

That is roughly eight to nine times faster, and the 3,000-point figure is now dominated by
the simulator answering one datagram at a time rather than by anything bacpro does.

The static half of a device — object list, names, descriptions, units — is also cached on
disk (`~/.local/share/bacpro/devices/<sha1>.json`) and reused when the controller still
reports the same object count, so reopening a commissioned device after a restart costs one
count read plus the value sweep instead of a full metadata walk.

### Engineering units are the BACnet enumeration

Units were rendered from a hand-written table of about fifty entries, and it was wrong in
dozens of places. Unit 53 (pascals) was not in it at all, which is why a static-pressure
point showed `unit 53`; 109 was labelled `in. w.c.` when the standard says `currency5`; 95
is `no-units`. `bacnet/units.py` now carries the full standard enumeration — 416 entries,
ids 0–254 and 47808–47981 — generated from the authoritative `bacpypes3` table, and
`unit_label()` is the only way the rest of the code turns an id into text. An id that is
genuinely not in the standard still says `unit N` rather than pretending.

### Intermittent "Unknown" points

A point occasionally flipped to *Unknown* until the device was reloaded. Two causes: a
status-flags array that arrived as a tuple, a dict or a short list was treated as an error,
and a property that did not come back at all blanked the row instead of leaving it alone.
`status_from_flags()` now accepts all of those shapes and returns `None` — not "Unknown" —
when the device did not answer, and `read_live_batch()` keeps the last good value, status and
units when a sweep comes back empty. One lost datagram is no longer visible to the operator.

### Present value is the highest priority

The drawer's large value was the raw `present-value` from the last poll, which could lag the
priority array. It is now derived by `controlDisplay()` from the lowest occupied priority
slot, so the sidebar can never disagree with the array beneath it. The main table shows the
controller's own `present-value`, which is the same thing by definition.

### Written-by-bacpro badge

Any point the operator has written this session is flagged in the table with a small amber
`WRITTEN` pill next to its name, with the priority and time in the tooltip. The server keeps
the record in `WRITTEN` and stamps it onto every load, so a poll can never clear it; a
relinquish removes it.

### Relinquish clears every priority

Relinquishing a point used to write NULL to the one priority the operator had selected,
leaving a value held by the control program at another priority still driving the point.
bacpro now reads the priority array, collects every occupied slot, and writes NULL to each,
reporting the cleared slots in the toast and the audit log.

### Refresh is scoped to the selected type

Pressing Refresh on the Analog tab re-reads only analog points. The rest of the table keeps
the values it already had, which matters on a slow MS/TP link where re-reading ninety binary
values for no reason is the difference between a snappy button and a sluggish one. The
`/api/device` endpoint takes a `types` parameter and `load_device(..., only_types=[...])`
does the rest.

### Filter and sort on the points bar

The points bar gained an exact object-type dropdown (AI, AO, AV, BI, BO, BV, MSI, MSO, MSV
— only the types the device actually has) and a sort dropdown for type, instance, point
name, present value and status. The column headers are clickable too, and sort direction
toggles on a second click. Both work with the virtualised table, so a 3,000-point device
sorts in the same time as a 40-point one.

### The alarm banner is gone

The red banner across the top of the points view duplicated the alarm count already in the
stat tiles and the rail badge. It has been removed; the rail badge and the Alarms view remain.

## 1.4.2 — Load speed on a real site controller, Refresh, and Settings

A site controller with 297 objects — AI 3, AO 2, AV 30, BI 9, BV 90, MSV 1, Calendar 5,
File 64, Program 14, Trend Log 79 — still took over a minute to load. Only 135 of those
objects are points. The other 162 are Calendars, Files, Programs and Trend Logs, none of
which has a present-value at all, and the walk was asking every one of them for
present-value and status-flags.

On a controller that answers `unknown-property` that is merely wasteful. On a controller
that *silently drops* a request naming a property the object does not have, each of those
requests sits out a full timeout. Measured against a simulator shaped like the site
controller, at 40 ms per request, the load took **72.12 s** in that mode against **1.02 s**
on a well-behaved one.

Three changes fix it.

**Only ask for a present-value where one exists.** `VALUE_TYPES` in `bacnet/constants.py`
lists the object types that actually carry a present-value, and `ANALOG_TYPES` the subset
that also carries engineering units. The metadata pass and the live pass both go through
one helper, `_value_props()`, so a File or a Trend Log is asked for its name and nothing
else. The Device object is no longer asked for a description either: not every controller
has one there, and two such requests were the last 6 s of the 7 s that remained after the
first fix.

**Self-correcting, per device.** If a type the map says has values comes back with nothing
for every one of its objects, while other types in the same pass answered fine, bacpro
records `(device, type)` in `NO_VALUE_TYPES` and stops asking. A controller that disagrees
with the map pays for the discovery once, not on every poll.

**Settings.** A new Settings view in the rail lets the operator choose which object types
are discovered at all. The nine point types are on by default; Calendar, File, Program,
Trend Log, Event Log, Notification Class, Event Enrollment, Schedule and Network Port are
off. Turning a type off means the walk never asks for it, which is the single biggest lever
on load time for a controller like this one. The choice is saved to `settings.json` in the
same per-user directory as the inventory, and changing it clears the cached object lists so
the next load re-walks under the new filter. The same panel sets the poll interval
(1–60 s, default 4 s).

The site profile is now a first-class test: `test_points.py` builds it with
`site_device=True` at 40 ms per request, both well-behaved and silently-dropping, and
requires all 135 points to load with values in under 5 s. Both pass in about 0.8 s.

**Refresh now refreshes.** The Refresh button reused a cached result when it landed within
two seconds of the last walk, so pressing it after a poll often repainted the same numbers.
It also re-walked the whole object list, which is the expensive part and changes nothing.
Refresh now always re-reads every point value for the open device, reusing the cached
object list, and writes the result back into the cache so the next poll shows it too. A
toast reports how many points were refreshed. `test_refresh_rereads_values` drives a
priority-array write between two immediate refreshes and requires the new value both times.

## 1.4.1 — Blank point names, values and units

1.4.0 made the load fast and, on some controllers, empty. Points appeared with a
placeholder name (`AI-101`), no present value, no units and status *Unknown*. Two bugs
combined, and both are now covered by tests.

**The fallback stored property keys in the wrong shape.** When a device has no
ReadPropertyMultiple, or rejects a request, bacpro reads each property individually. The
RPM path keys a result by property id (`77`); the fallback keyed it by `(77, None)`. Every
caller then asked for `values.get(77)`, got `None`, and the row was built from nothing. The
keys are normalised in both fallbacks now, which also fixes the value readback after a
write on a non-RPM device.

**The merged request was wider than some devices accept.** Folding present-value,
status-flags and units into the metadata request halved the round trips, but a controller
that caps how many properties it will return per object rejects the wider request outright.
That device then fell into the broken fallback above, so *every* point came back blank.
bacpro now probes with the first batch: if the merged request is refused it marks that
device as metadata-only and walks the rest without live properties, then reads values in
the normal live pass. One wasted request per device per session, no loss of information.

The simulator gained `refuse_rpm` and `max_props_per_object` options so both personalities
are exercised in `test_points.py`: a device that refuses RPM entirely and one that refuses
anything wider than two properties per object must still report a name, a value, units and
a status for every point.

## 1.4.0 — Load speed, write speed, and all nine point types

1.2.4 fixed *why* a load hung. 1.4.0 fixes *how long* it takes, because a hang and a
four-minute wait are different complaints. On a 3,000-point controller the first load was
over four minutes and every write took five seconds or more. Both numbers were structural,
not tuning.

**The batches were sequential.** `read_metadata_batch` and `read_live_batch` built
ReadPropertyMultiple requests of 32 objects and then sent them one after another. A
3,000-point device is 94 requests; at a 40 ms round trip that is 3.8 seconds per pass, and
the first load made three passes — object list, metadata, live values — so the bill was
paid three times, and a slow or routed device multiplied it. Both functions now build the
same request list and hand it to a shared `ThreadPoolExecutor` of 24 workers, six requests
in flight per device (a per-device semaphore keeps one controller from starving the rest of
the site). 94 round trips became 16 overlapping waves. The measured first load of a
3,000-object device is **0.91 s**, and a live re-sweep of 1,200 objects is **0.13 s**.

**Request size now follows the device.** A fixed 32 objects per request wastes a device
that advertises `max-apdu` 1024 and overruns one that advertises 480. The batch size is
derived from the I-Am's `max_apdu`: `per_object = 6 + props × 4` bytes, then
`(max(480, max_apdu) − 32) // per_object`, clamped to 4–64. A 1024-APDU controller now
gets 40 objects per request; a 480-APDU one gets 18.

**One pass instead of two.** Metadata and live values were separate sweeps of the same
object list. `read_metadata_batch(..., with_live=True)` folds present-value, status-flags
and units into the same RPM request as name and description, halving the round trips of a
cold load. A poll that arrives within the freshness window reuses the cached walk instead
of re-reading the object list at all.

**The object list is read whole, not index by index.** Reading 3,000 indices one at a time
is 3,000 requests. bacpro reads index 0 for the count, then — only when the count exceeds
64 — asks for the whole array in a single segmented reply, and trusts it only if the reply
actually contains `min(count, MAX_OBJECTS)` items. If the device refuses that read (some
controllers do not support whole-array or segmented replies) it falls back to parallel
batches of 32 indices, 64 where RPM is unsupported. Both paths are tested: 3,000 objects
load in 0.91 s through the whole-array path, and 1,500 objects load in 1.18 s through the
indexed fallback.

**Writes were paying for the route ladder every time.** `_transact` splits its timeout
across every rung — the port the device answered on, 47808, each adapter's sender — and it
did that on every request, including the tenth write to a device that had answered on the
same socket all afternoon. A successful confirmed request now *pins* the route: the
socket, destination and kwargs that worked are stored with a timestamp, and the next
request tries that rung first with the **whole** timeout instead of a fraction of it. The
pin is dropped the moment a pinned rung goes silent, so a device that moves is
re-discovered rather than stuck. Writes also stopped using a flat 4 s timeout: they use the
device's own adaptive timeout (`p95 × 3`, floored at 1 s), and the post-write readback is a
single `read_props` for present-value and status-flags instead of two sequential
`link_read` calls. Writes now land in **under a second**, typically 0 ms in the audit log.

**Polling scales with the device.** A fixed 4 s poll is right for a 200-point VAV and
wrong for a 4,000-point plant controller. The poll is now self-scheduling:
`min(20 s, 4 s + floor(points / 250) × 1 s)`, so a large controller is refreshed every
20 seconds instead of being hammered 15 times a minute. A successful write also bumps the
load sequence number, so a poll already in flight cannot repaint the pre-write value, and
the priority-array read no longer blocks the drawer from rendering.

**All nine standard point types.** AI, AO, AV, BI, BO, BV, MSI (type 13), MSO (type 14)
and MSV (type 19) are all first-class: present-value decoding (real, unsigned, enumerated),
units for the analog types, `active-text`/`inactive-text` for the binary types,
`number-of-states` and `state-text` for the multi-state types, and commandability derived
from the priority array rather than assumed from the type. Earlier releases fetched state
text only for MSV; MSI and MSO now get it too, so a fan-speed stage reads *Low* rather
than *2*. The simulator carries at least one of every type, and `test_points.py` writes to
every commandable type and confirms that AI, BI and MSI refuse a write.



Discovery is a two-socket job, and getting this wrong is the single most common reason
a tool finds nothing on a healthy network. A socket bound to a *specific* adapter
address (`10.20.30.5:47808`) **cannot receive broadcast datagrams at all** — the
kernel only delivers a broadcast to a wildcard-bound socket. Conversely, a socket bound
to `0.0.0.0` receives everything but lets the kernel choose the egress interface, so on
a multi-homed laptop the Who-Is can leave by Wi-Fi instead of the plant NIC.

bacpro therefore splits the roles, exactly as YABE and CAS BACnet Explorer do:

* **One receiver** on `0.0.0.0:47808`. This is what hears the I-Am replies, because
  devices send them back to the source port of the Who-Is or to 47808 itself.
* **One sender per adapter**, bound to `(adapter_ip, 0)`. A socket pinned to a local
  address always egresses that interface, so the broadcast lands on the right VLAN.
  Each sender uses an ephemeral port and is also read from, so a device that answers
  the ephemeral source port is still heard.

Every socket is read by its own thread, so a reply is picked up whichever port it
arrives on. `SO_REUSEADDR` is deliberately **not** set: on UDP it lets a second process
bind the same port and the kernel then splits datagrams between them at random, which
looks like intermittent discovery.

A scan also repeats the Who-Is. UDP broadcast is lossy and a cold controller can take a
second or two to answer, so bacpro sends three bursts spread across the timeout window
rather than one datagram and a long wait. That is why a 2-second scan finds devices a
single-shot tool misses.

> **UDP port ownership matters.** A BACnet/IP client has to own 47808 to receive
> broadcast I-Am. If another tool already holds it, bacpro says so in the status bar and
> falls back to an ephemeral port rather than pretending the network is empty — but in
> that state only directed/unicast targets will answer.

## 1.3.0, extended in 1.3.1 — The inventory pipeline: two-phase discovery

1.2.4 made discovery *work* and made a single device load quickly. 1.3.0 changes what a
scan *is*, because "fast" and "correct" are different problems once a site has hundreds of
controllers.

**Rows first, detail second.** The old scan was one blocking request: Who-Is, then read
every device's Device object, then return the whole list. On a 400-device site that meant
the operator watched a spinner for a minute with nothing to look at. A scan is now a job
with two phases. Phase 1 is presence only — Who-Is, collect I-Ams, return — and it
completes in about a second. Every device that answered appears immediately as a row with
its instance, address, vendor id and advertised APDU size. Phase 2 reads each Device
object in a background pool of eight workers and streams the result into the row that is
already on screen. The console polls the job every 800 ms and patches rows in place, so a
device turns from *Reading…* to *identified* without the list ever rebuilding or losing
scroll position or selection.

**A device is its instance, not its IP address.** Addresses move: DHCP leases roll, a
controller is re-addressed, a router changes which subnet a device appears on. Keying rows
on `address:port` meant a re-scan produced a second row for the same controller and lost
the operator's place. The identity registry now keys on device instance and stores the
address as a *binding* with first-seen/last-seen history (the last ten are kept). Re-scan
after a lease change and the row stays put, marked `moved`, with the old address in its
tooltip. The registry persists to `inventory.json` in the platform data directory, so a
restart does not forget the site.

**Status is layered, not binary.** "Found" hid four different failures. A row now carries
one of `identified` (answered and read), `unreadable` (answered Who-Is but not
ReadProperty — firewall, NAT, or still booting), `refused` (answered with a protocol
error), `conflict` (the same instance answering from two addresses), `silent` (known from
a previous scan, absent now) or `probing`. Each non-green row carries a sentence explaining
what to check, and the sidebar dot is coloured to match. A summary strip counts them live:
*412 discovered · 388 read · 17 timeouts · 5 conflicts · 2 refused*.

**"Answered Who-Is but not ReadProperty" is a routing problem, not a firewall.**
This was the most misleading message in the tool, and 1.3.1 fixes the cause rather than
the wording. A BACnet router forwards a broadcast from a device on a downstream network
and stamps the NPDU with that device's *source network* and *source MAC*. A plain unicast
sent back to the router's IP carries no destination network, so the router drops it
silently — the device answered Who-Is and then appeared to ignore every read. The same
happens in reverse with a BBMD: a relayed I-Am (BVLC-Forwarded-NPDU) carries the device's
real address, which is not on this subnet at all, so a reply has to go back through the
BBMD addressed to that device. bacpro now parses the NPCI properly, remembers the route
learned from each I-Am, and addresses replies with `DNET`/`DADR` when the device is behind
a router or with the BBMD as the next hop when it was relayed. Unicast also leaves from
the socket that heard the device, which matters on a multi-homed laptop and on devices
that only accept requests from the port they were discovered on.

Every read walks a short ladder — routed, then direct on the port it answered from, then
direct on 47808, then out of each adapter — with the total budget capped at the device's
timeout so a silent device still costs one timeout and not four. The failure page now has
a **Diagnose** button that tries each rung in turn and shows what every one of them did,
with the working route named if there is one. "Check that UDP 47808 is not blocked" is
still possible advice, but it is now only offered when the evidence actually points there.

**Timeouts adapt per device.** A fixed 1.5 s timeout is wrong in both directions: too slow
for a device answering in 4 ms, too short for one behind a slow router. Each device now has
a rolling p95 of its own successful round trips, and its timeout is `p95 × 3`, floored at
250 ms and capped at 5 s. Fast devices are polled fast; slow ones are not declared dead
early.

**A broken device cannot slow the scan.** Three consecutive failures open a per-device
circuit breaker for two minutes. The device is quarantined with the reason recorded, the
rest of the scan continues at full speed, and pressing Refresh is the explicit retry. This
is what stops one dead controller from adding fourteen seconds to every scan.

**Re-verification is unicast.** A repeat scan sends Who-Is directly to every address the
registry already knows, and only broadcasts for devices that are new or have moved. That
keeps the broadcast domain quiet on a live job and makes an incremental scan cheap.

**The table is virtualised.** A 20,000-point controller used to mean 20,000 DOM rows and a
table that stuttered on every scroll. The point table now renders only the rows inside the
viewport plus a small overscan, with fixed-height spacers standing in for the rest: 201
points and 20,000 points both keep about twenty rows in the DOM, and scrolling is a
constant-cost repaint.

**Modbus discovery identifies what it finds.** A unit sweep used to send one read per unit
id and report a bare number. Each unit is now probed with a single pipelined burst —
Read Device Identification (FC 43/14), holding registers, input registers and coils, sent
together on one TCP connection and matched back by transaction id — so a unit costs one
round trip instead of four and a silent unit costs one timeout instead of four. Results
carry the vendor, product code and revision where the slave supports FC 43/14, and the
exception codes are read properly: `0x0B` (gateway target failed to respond) means the unit
is absent, `0x0A` (gateway path unavailable) is a gateway fault worth showing, and `0x06`
(slave busy) means the device exists and should be backed off, not written off. All 247
unit ids sweep in about two seconds at 32-way concurrency.

## 1.2.4 — Speed and the "Loading device…" hang

Once discovery worked, two new complaints arrived: a scan felt slow, and a discovered
device sat on "Loading device…" without ever showing its object list.

**Discovery was slow for two reasons.** The Who-Is loop always ran to the full timeout,
even when every device had already answered within 300 ms — a 3-second scan took exactly
3.01 seconds, and an 8-second scan took 8. It now ends once at least one I-Am has arrived
and nothing new has come in for a short settling window (0.35–0.7 s), while still waiting
out the full timeout when nothing answers, because "no reply yet" is not "no devices". A
scan that finds something now returns in about a second.

The other reason was per-device enrichment. After the scan, bacpro reads thirteen
properties from every device to fill in the vendor, model, firmware and status columns. A
device that answers Who-Is but ignores ReadProperty — a router with the wrong device
instance, a controller still booting, a firewall dropping unicast — used to add about
fourteen seconds to the scan while those reads timed out and then fell back to
single-property reads. That read is now bounded to four seconds, after which the console
uses the vendor and APDU size from the I-Am and moves on.

**"Loading device…" was a request storm.** The object list was read one array index per
request, then each object's name and description one property at a time, then its present
value one property at a time. A 3,000-point controller meant roughly 9,000 round trips,
and the console polls every four seconds — so a second full walk started while the first
was still running, and the two competed for the same device's request queue. Neither
finished and the page never left "Loading device…".

Three changes fix that. ReadPropertyMultiple is a SEQUENCE OF ReadAccessSpecification, so
one datagram can carry dozens of objects: the object list, the metadata pass and the live
poll now each batch 32 objects per request, turning ~9,000 requests into ~280. A
per-device lock means a poll that arrives mid-walk waits for the walk in progress and
reuses its result instead of starting a competing one. And the RPM-unsupported fallback
now reads properties in parallel rather than one after another, which is what made a
B-ASC device (no RPM support) take half a minute just for its summary.

Measured against a real bacpypes3 controller with 200 analog inputs: a cold load is 0.16 s
and 21 RPM requests (was 0.3 s and 201), a poll is 0.09 s and 7 requests (was 201), and
four simultaneous cold polls share a single walk and all return in 0.36 s.

**The console also tells you what is happening.** The loading panel counts elapsed seconds
and says so when a controller is taking a while. A failed load now keeps the device
selected and shows a "Could not load device" page with the reason and a **Try again**
button, instead of silently dropping back to the empty screen. A failed *refresh* keeps the
data already on screen rather than blanking it, and backs off for twenty seconds so a dead
device cannot make the page flicker between loading and error.

One more latent bug was found while testing this: the simulator's own I-Am used the wrong
context tags (`0x09` is tag 0, not tag 1), so its max-APDU and segmentation fields were
being misread. It now emits the standard form and the tests assert the decoded fields, not
just the device instance.

## 1.2.3 — The I-Am decoder

Versions up to 1.2.2 could not see a single real controller, on any site, in any mode.
The network adapters were never at fault. The bug was one line in the I-Am decoder.

An I-Am carries its device identifier as a *tagged* four-octet value. bacpypes3 and most
gateways send it as application tag 12, so the bytes are `10 00 C4 02 00 03 …`; the
literal clause 16.9.2 form uses context tag 0, `10 00 0C 02 00 03 …`. Either way one tag
octet precedes the four value octets. The old decoder read four raw octets starting at
`apdu[2]`, which folded the `C4` into the identifier: `0xC4020003` decodes as object type
784, not device type 8, so the frame was discarded and the station list stayed empty.
Directed scans, full-network scans and administrator rights all failed for the same
reason — the reply arrived, and was then thrown away.

The decoder is now tag-aware and accepts application tag 12, context tag 0, and the
untagged form some hand-rolled stacks emit. The trailing fields (max APDU, segmentation,
vendor) are decoded by tag rather than by fixed offset because they too appear both
context- and application-tagged in the wild. The same fix was applied to the MS/TP path,
which shared the decoder.

Two related interop bugs surfaced while testing against a real stack and are fixed in the
same release: our ReadPropertyMultiple request wrapped its body in an outer opening tag
that the standard does not use, and our RPM-ACK parser demanded the same wrapper plus an
opening tag around each ReadResult. Real devices rejected the request with error 31 and
the console showed blank names, vendors and firmware. Both now match bacpypes3 byte for
byte, and the test suite stands up a live bacpypes3 device to prove discovery and RPM
work against a stack that is not ours.
