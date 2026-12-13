# ROUND M — v1.9.0 (live-building safety review)

- [x] MS/TP: listen-before-join, duplicate-MAC refusal, token only on silent line
- [x] MS/TP: bounded token hold, Reply-Postponed, one PFM per pass, far successor
- [x] MS/TP: server read/write path fixed (device kwarg), Who-Is range encoding
- [x] Relinquish releases only bacpro's own priorities; P6 blocked; P1-5 confirm
- [x] Write value validation (finite analog, multi-state >= 1, binary)
- [x] Network load setting + wire gate on every request (incl. single-read fallback)
- [x] Who-Is: one broadcast per adapter; routed ladder de-duplicated
- [x] Adaptive polling (<= ~20 % duty)
- [x] Modbus: txn matching, RTU unit check, no unit 0, no write retries
- [x] Modbus: one-probe unit sweep on few persistent connections; RTU FC 43
- [x] server.py binds loopback; non-loopback peers refused; CSV formula escaping
- [x] Settings copy rewritten; duplicate routed-networks field removed
- [x] Full suite green (759 checks, was 724)

# ROUND L — v1.8.0

## 1. Scan always lands on Discovered devices
- [x] Remove auto-select of the first controller from the scan flow
- [x] Retire the disc_auto_select setting (default = summary, always)
- [x] Verify a scan never opens a controller

## 2. Back-to-summary button in the sidebar
- [x] "All devices" button above the device filter
- [x] Only visible when a controller is open
- [x] Wired to backToSummary with history push

## 3. Device ID column in the inventory table
- [x] Dedicated Device ID column, sortable-looking mono cell
- [x] Drop the duplicate #id from the name cell

## 4. Discovery + point-load performance round
- [x] Measure baseline with the benchmark harness
- [x] Audit and improve Who-Is / device-object read concurrency
- [x] Audit and improve point loading (batching, negative caches, circuit breaker)
- [x] Verify accuracy: names, units, values, status for AI/AO/AV/BI/BO/BV/MSI/MSO/MSV
- [x] Verify MS/TP and routed (ARCNET) architectures still work
- [x] Modbus master + slave end-to-end re-check
- [x] Fix: Modbus traffic panel now logs unit-sweep frames

## 5. Release
- [x] Version 1.8.0 everywhere
- [x] Full test suite green (529 checks, 0 failed)
- [x] Source zip + one-file build + smoke test
- [x] Screenshots refreshed
