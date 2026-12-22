# bacpro backlog: proposed features (not built)

These are proposals from the v1.10 audit (brief section 5, "propose in
BACKLOG.md"). None of them is implemented. Each says what it would give a
technician on site, how it would work, what it risks, and what it would
cost. The ranking follows the brief's priority order: anything that could
write to plant, or make a value look different from what the device holds,
is treated with suspicion first and judged on speed or convenience second.

Clause numbers are not given: none was checked against the standard for
this file ("clause not verified" throughout). The BIBB names are the ones
bacnet-stack's source uses (its EPICS template, apps/server/epics_vts3.tpi,
and its service files).

Not on this list on purpose: DeviceCommunicationControl and
ReinitializeDevice. The brief excludes them ("do not build"), and
test_bacnet_audit.py::test_no_hidden_write_services keeps them out.

| # | Feature | Gives the technician | Writes to plant? | New dependency | Effort | Proposal |
|---|---|---|---|---|---|---|
| 1 | SubscribeCOV (DS-COV-A) | Values that change at once, with far fewer requests on a busy trunk | No (a subscription is state in the device) | None | M | Built 22 Dec 2026 (off by default; unconfirmed notifications) |
| 2 | ReadRange of Trend Logs (T-VMT-A) | The controller's own history beside the live value | No | None | M | Build |
| 3 | Who-Has (DM-DOB-A) | Find which controller holds a point by name or object id | No | None | S | Build |
| 4 | Alarm and event summary (AE-INFO-A, AE-ASUM-A) | The controller's active alarms, not only the Status_Flags bit | No | None | M | Build (read side only) |
| 5 | XLSX export | A points list that opens in a spreadsheet with types intact | No | None (stdlib zip + XML) | S | Build |
| 6 | Schedule viewer (SCHED-A, read side only) | See what a schedule will command, and when | No | None | M | Build read-only; editing needs its own safety review |
| 7 | TimeSynchronization / UTCTimeSynchronization (DM-TS-A, DM-UTC-A) | Set a controller's clock during commissioning | Yes (device clock) | None | S | Later, behind a confirmation like a write |
| 8 | WritePropertyMultiple (DS-WPM-A) | Several properties in one request | Yes | None | M | Do not build for now |
| 9 | Modbus FC 23 (read/write multiple registers) | One round trip for read-modify-write | Yes | None | S | Do not build for now |
| 10 | BACnet/IPv6 (Annex U) | Sites that run BACnet over IPv6 | n/a | None | L | Wait for a site that needs it |
| 11 | BACnet Secure Connect (Annex AB) | Sites that require TLS/WebSocket BACnet | n/a | TLS + WebSocket stack (would break "no new runtime dependencies") | XL | Not without a decision on dependencies |

Effort: S about a day, M a few days, L a week or more, XL several weeks.
Every estimate includes independent tests: bacpypes3 or bacnet-stack for
BACnet, pymodbus for Modbus, as the brief requires for protocol code.

## 1. SubscribeCOV

**Why.** The console polls every point every few seconds. On an MS/TP trunk
behind a router that is most of the trunk's capacity for a large controller,
and a value that changes between polls is late by up to a poll interval.
With COV the device sends a notification only when a value changes.

**How.** Subscribe to the points on screen (the table's visible rows and the
open drawer), unconfirmed notifications, a lifetime of a few minutes renewed
while the device is open, and cancelled when it is closed. Polling continues
for points the device refuses to subscribe (it may support COV on some types
only) and as a slow safety net, so a lost notification never leaves a stale
value looking live: a value not confirmed by a notification or a poll within
its window gets the existing "last" mark.

**Risks.** A controller has a small subscription table; a technician's laptop
must not fill it and starve the building's own supervisory station. Limit
subscriptions per device (for example 32), always use lifetimes (never
indefinite), cancel on close and at shutdown. Notifications arrive on the
47808 receiver, so they need the same source checks as I-Am.

**Tests.** bacpypes3 local objects support COV: subscribe, change the value
in bacpypes3, see the notification decoded; lifetime expiry; cancel; a
refused subscription falls back to polling.

## 2. ReadRange of Trend Logs

**Why.** "Was this valve really at 100 % last night?" The Trend Log in the
controller already knows. Showing its buffer beside the live sparkline
answers that without another tool.

**How.** List Trend Log objects (type 20 is already an optional type in
Settings), read Log_Buffer with ReadRange by position or by time, newest
first, in pages that fit the device's APDU. Draw it in the drawer. Read
only; never clear or reconfigure the log.

**Risks.** Large buffers on slow trunks: page, cap the first read (for
example the last 200 records), and keep within the existing in-flight
limits. Log records carry status and error choices as well as values; show
them as such, not as zeros.

**Tests.** bacnet-stack has a Trend Log object (src/bacnet/basic/object/
trendlog.c) and a readrange client app in its tree, not run yet; bacpypes3
support needs checking first.

## 3. Who-Has

**Why.** On a large site the question is often "which controller is
AHU-3 SAT?". Who-Has by object name answers it with one broadcast.

**How.** A search box on the device list: Who-Has with the name or the
object identifier, optionally limited to a device-instance range; I-Have
answers listed with their device. Read-only.

**Risks.** It is a broadcast: the same rules as the scan (the adapter the
technician chose, the BBMD when registered), and the same rate limits.

**Tests.** bacpypes3 answers Who-Has for its local objects.

## 4. Alarm and event summary

**Why.** Status_Flags shows "in alarm" per point. A controller's own event
summary gives the event state, its time stamps and whether it has been
acknowledged, which is what a technician needs to clear a commissioning
punch list.

**How.** GetEventInformation (with paging) on the open device; a list in the
Alarms view. Acknowledging alarms is a write to the building's alarm state
and is *not* in this proposal.

**Risks.** Older devices implement only GetAlarmSummary or nothing: try in
order, fall back to the Status_Flags view that exists today.

**Tests.** bacpypes3 has event algorithms and GetEventInformation; check
coverage first.

## 5. XLSX export

**Why.** The CSV export loses types: Excel turns "1E3" into a number and
drops leading zeros from instance-like text. An XLSX with typed cells
(numbers as numbers, text as text, the "last value" mark in its own column)
is what a commissioning record wants.

**How.** Write the Office Open XML parts with the standard library
(zipfile and a few fixed XML templates): one sheet, a header row, inline
strings. No library, so no new dependency. Same rows, order and value text
as the CSV (which follows the screen since v1.10).

**Risks.** Very little; the format must open in Excel, LibreOffice and
Google Sheets. Escape XML properly (point names come from devices).

**Tests.** Open the file with Python's zipfile and an XML parser in the
test; check cell types and values against the CSV; a LibreOffice headless
round trip in CI if available.

## 6. Schedule viewer

**Why.** A plant that starts at the wrong time is a common commissioning
fault. Reading the Weekly_Schedule, Exception_Schedule and the Calendar
objects shows what the controller will command.

**How.** Read-only view of Schedule (17) and Calendar (6) objects, with
the effective period and the next transitions worked out and shown with
the controller's own time.

**Risks.** Writing schedules changes when plant runs and needs its own
safety design (confirmation naming the schedule, readback, undo): out of
scope for this proposal.

**Tests.** bacpypes3 local Schedule objects.

## 7. Time synchronisation

**Why.** Controllers with the wrong clock run schedules at the wrong time
and stamp alarms wrongly.

**How.** Show the device's Local_Time / Local_Date / UTC_Offset beside the
laptop's clock; offer TimeSynchronization or UTCTimeSynchronization
(whichever the device lists in Protocol_Services_Supported) as a unicast
to the open device only, behind the same confirmation dialog as a write,
naming the device and the time being sent. Never broadcast.

**Risks.** It changes plant behaviour (schedules). Treat it as a write:
confirmation, audit log entry, readback of the clock afterwards.

## 8. WritePropertyMultiple (not proposed for now)

It would save round trips when several properties change together, but
bacpro's write safety rests on one request naming one target, confirmed by
the operator, sent once on a proven route and read back. A multi-property
write either succeeds or fails as a whole on some devices and partially on
others (the error names the first failing property), which makes "what did
I just change?" harder to answer on site. Revisit only with a concrete need.

## 9. Modbus FC 23 (not proposed for now)

Read/write multiple registers in one transaction. Few devices implement
it, and the gain over FC 16 followed by FC 3 is one round trip on a
commissioning tool. The write side carries the same safety rules as FC 6
and FC 16 (confirmation naming unit, address and value; never masked).
Revisit if a site's devices need it.

## 10. BACnet/IPv6

Needs a second datalink (UDP over IPv6 with the Annex U virtual addressing
and its own BBMD equivalent). Large, and rarely met on commissioning work
today. Wait for a site that needs it; the transport layer is already
separate enough to add it.

## 11. BACnet Secure Connect

Requires TLS 1.3 with mutual certificates and WebSocket hubs. Python's
standard library has TLS but no WebSocket client, so this would add a
runtime dependency or a hand-written WebSocket layer, which the brief's
"keep it lightweight" rules out without a decision. Certificate management
on a technician's laptop is a product question as much as a protocol one.
