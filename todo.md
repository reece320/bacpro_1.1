# bacpro — Round C: v1.3.0 "inventory pipeline"

Design brief: `bacnet-modbus-discovery-tool-design.md`. Implement what is practical in a
Flask + vanilla-JS desktop tool.

## 1. Backend — scan engine
- [x] `RttModel` per device (rolling p95 x3, floor 0.25 s, ceiling 5 s) + `rtt_timeout()`
- [x] record RTT in `read_props` and `safe_read`; persist model in memory per device
- [x] per-device circuit breaker (3 consecutive failures -> open, record reason)
- [x] stable identity registry keyed on device instance (address history, first/last seen)
- [x] persist identity + structure cache to `data/inventory.json` (survives restart)
- [x] `SCANS` job registry: start / status / cancel / log
- [x] two-phase `_run_scan`: presence rows from I-Am immediately, enrichment in background
- [x] layered status: identified / unreadable / refused / conflict / silent / probing
- [x] conflict detection (same instance, two addresses) + drift (new / moved / missing)
- [x] unicast Who-Is to known addresses + one broadcast pass for unknowns
- [x] summary counts + activity log events with timings
- [x] `/api/scan/start`, `/api/scan/status`, `/api/scan/cancel`, `/api/inventory`
- [x] keep `/api/discover` working (legacy, blocking, enriched)

## 2. Frontend — two-phase UI
- [x] `discover()` starts a scan job and renders rows as they arrive
- [x] poll `/api/scan/status` every 800 ms, patch rows in place
- [x] summary strip: discovered / fully read / timeouts / conflicts / refused
- [x] collapsible live activity log with per-device transitions
- [x] Cancel button, instant and lossless
- [x] layered status dot + tooltip explaining each red row
- [x] stable identity: `deviceKey` on instance, selection survives re-scan

## 3. Frontend — big tables
- [x] virtualised point table (windowed render) so 20,000 rows scroll at 60 fps

## 4. Modbus
- [x] FC 43/14 Read Device Identification probe (vendor/product/revision)
- [x] pipelined probe burst per unit: 43/14 -> 03 -> 04 -> 01/02, one RTT
- [x] exception semantics: 0x0B absent, 0x0A gateway fault, 0x06 back off
- [x] scan returns identification + status per unit; concurrency 32

## 5. Validation
- [x] new tests: scan engine, statuses, conflicts, drift, RTT, breaker, cancel
- [x] full suite green; README + version bump 1.3.0
- [x] PyInstaller build + zip

## 6. Round D — v1.3.1 "routing"
- [x] parse NPCI destination/source specifiers instead of discarding them
- [x] learn a route from every I-Am (SNET/SADR, BBMD relay, receiving socket)
- [x] address replies with DNET/DADR behind a router, via the BBMD when relayed
- [x] send unicast from the socket that heard the device
- [x] route ladder with a capped total budget (silent device still costs 1 timeout)
- [x] `/api/diagnose` + Diagnose button on the failure page
- [x] evidence-based failure text instead of "check UDP 47808"
- [x] test_routing.py (32 checks): routed device, BBMD-relayed device, plain device
- [x] full suite 364 green; version 1.3.1; README section
- [x] rebuild exe + source zip

## 7. Round E — v1.4.0 "fast load, fast write, all nine point types"
- [x] Diagnose: 4 s poll re-reads every object sequentially; first load is 3 sequential passes; write = ladder + 2 reads + priority read
- [x] Add a dedicated batch pool + per-device concurrency cap
- [x] Parallelise `read_metadata_batch` (including the state-text second pass)
- [x] Parallelise `read_live_batch`
- [x] Read the object list as a whole array first, fall back to indexed batches
- [x] Merge metadata + live into one first-load pass (no immediate re-sweep)
- [x] Scale the client poll interval with device size
- [x] Pin the winning route after first success; full timeout for the pinned rung
- [x] Adaptive RTT timeout for writes and priority reads
- [x] Collapse post-write present-value + status-flags into one RPM request
- [x] Fetch number-of-states/state-text for MI (13) and MO (14) too
- [x] Add BV (5), MI (13), MO (14) to the simulator with state text
- [x] Verify decode/units/flags/commandability/write encoding for all nine
- [x] Verify UI badges + Analog/Binary/Multistate filters cover all nine
- [x] Extend tests; full suite green
- [x] Bump 1.4.0, rebuild exe, regenerate zip, README, commit
- [x] Prove the indexed fallback: simulator `refuse_whole_array` flag + 1,500-object test (1.18 s)

Measured: 3,000-object first load 0.91 s (was >4 min); poll refresh 0.00 s from cache, 0.54 s live;
live sweep of 1,200 objects 0.13 s; writes 0 ms in the audit log; 424 checks green.

## 8. Round F — v1.4.1 "points actually read"
- [x] Reproduce: `max_props_per_object=2` and `refuse_rpm` personalities show AI-101 / — / Unknown
- [x] Fix fallback property keys: `(id, None)` -> `id` in `read_many` and `read_props`
- [x] Probe the merged request; degrade to metadata-only per device (`MERGED_UNSUPPORTED`)
- [x] `load_device` freshness check requires a real value, not just the key
- [x] Simulator `refuse_rpm` / `max_props_per_object` + class-level defaults for `MstpSlaveSim`
- [x] Regression tests for both personalities (70 point checks, 434 total)
- [x] Bump 1.4.1, rebuild exe, regenerate zip, README, commit

Verified through the API and the UI: a controller that refuses the merged request now
lists 21 points with real names, values, units and Normal status, and a write returns
55.5 / Overridden in 0 ms.

## 9. Round G — v1.4.2 "snappy on a real controller"
- [x] Reproduce the site profile: 297 objects, 135 points, 40 ms/request
- [x] Prove the root cause: 72.12 s when the controller silently drops inapplicable requests
- [x] `VALUE_TYPES` / `ANALOG_TYPES` capability map in `bacnet/constants.py`
- [x] `_has_value()` / `_value_props()` shared rule in `server.py`; metadata + live passes use it
- [x] Stop asking the Device object for a description (last 6 s of the 7 s that remained)
- [x] `NO_VALUE_TYPES` per-device negative cache, learned only when other types answered
- [x] Simulator: `site_device`, `latency`, `silent_unknown_property` flags
- [x] Refresh button: always re-read every point value, reuse cached object list, write back to cache
- [x] Settings view: enable/disable object types, poll interval, persisted to `settings.json`
- [x] Walk filters by enabled types; skipped count surfaced in the table footer
- [x] Tests: site profile (both personalities), refresh re-read, settings filter (85 point checks, 449 total)
- [x] Bump 1.4.2, rebuild exe, regenerate zip, README, commit

Measured: site profile 297 objects / 135 points loads in 0.78 s in both personalities (was
72.12 s); Refresh re-reads 50 -> 60 -> 70 on consecutive immediate presses; default
settings hide the 162 non-point objects, all-types-on shows 297, analog-only shows 35.

## 10. Round H — v1.5.0 "fast load, real units, real control value"
- [x] Profile the load: request *count* is the whole cost (simulator serialises, Max APDU 1476)
- [x] `_PROP_COST` table + `_apdu_batch_size()` costing each property, 1476 default for BACnet/IP
- [x] Learn the accepted batch width per device/width, halve-and-retry on Reject *and* double timeout
- [x] `_parallel_read_many()` probes group 0 alone, then re-chunks the rest to the learned width
- [x] Persist learned widths in the device cache (`blob["learned"]`) so a cold start is fast too
- [x] `_live_props()` skips `units` once known; metadata sample uses a real analog object
- [x] `bacnet/units.py`: all 416 standard engineering units generated from bacpypes3, `unit_label()`
- [x] Correct the simulator's stale unit ids (95 -> 98 %, 109 -> 58 in. w.c., 89 -> 84 cfm)
- [x] Tolerant `status_from_flags()` (None when unanswered) + keep last good value/status/units
- [x] `controlDisplay()`: present value = lowest occupied priority slot, in drawer and table
- [x] Fix `buildTable().paint()` closing over build-time rows (polled values never repainted)
- [x] `WRITTEN` registry + `.written-badge` pencil chip beside the point name
- [x] `relinquish_all` clears every occupied priority slot, returns `priorities_cleared`
- [x] Refresh scoped to the selected type (`types=` -> `only_types`), toast reports the count
- [x] Points bar: exact object-type filter + sort dropdown + clickable column headers
- [x] Remove the alarm banner from the top of the shell
- [x] Tests: units enumeration, status shapes, lost reply, scoped refresh, relinquish-all, badge,
      disk cache, APDU sizing (144 point checks, 508 total)
- [x] Bump 1.5.0, README, installer, rebuild exe, regenerate zip, commit

Measured: site 1.22 s -> 0.17 s, 1000 pt 8.21 s -> 0.94 s, 3000 pt 25.05 s -> 2.94 s,
3000 pt @150 ms 90.40 s -> 9.98 s. First sweep after a restart is now as fast as the
steady state (0.79 s cold vs 18.92 s before).

## 11. Round I — v1.6.0 "routed (ARCNET) discovery + a UI that gets out of the way"
- [x] `_npdu()` accepts a zero-length DADR so a global/remote broadcast can be encoded
- [x] `who_is(networks=, global_broadcast=)`: global broadcast (DNET 0xFFFF) + per-network
      remote broadcast, on every adapter and through a BBMD
- [x] Simulator "router" personality: local device + ARCNET devices on a downstream net that
      only answer a global/remote Who-Is and only accept reads carrying DNET/SADR
- [x] `/api/discover` + `/api/scan/start` accept `networks` and `global`; device rows carry
      `network` / `mac` so the list can show "via router, net 100, MAC 5"
- [x] Tests: NPDU encoding, global-broadcast discovery, routed read, plain scan unaffected
- [x] Sidebar only on the views that need it; BACnet panel on Devices, Modbus panel on Modbus
- [x] Sidebar collapsible, drag-resizable, and field-customisable (persisted)
- [x] Settings suite: discovery, polling, writes, display, routing, adapters, cache, export
- [x] Full UI review + screenshots
- [x] Bump 1.6.0, tests, README, exe, zip, commit
