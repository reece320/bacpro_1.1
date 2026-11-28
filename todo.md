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
- [ ] PyInstaller build + zip
