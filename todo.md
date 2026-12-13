# ROUND M — NOVUS USB-i485 / MS/TP data link

## 1. MS/TP data link to ASHRAE 135 clause 9
- [x] Frame format: Length counts data only; no data CRC on header-only frames (Annex G vectors)
- [x] Receive state machine: split reads, noise, CRC errors, Tframe_abort, COBS frames
- [x] Master node state machine (token, PFM, NO_TOKEN slots, PASS_TOKEN retry, sole master)
- [x] Reply Postponed, 480-octet APDUs, no segmentation (abort segmented replies)
- [x] Listen before transmit; MAC clash detection before bacpro ever transmits
- [x] Silent on an unreadable line (wrong baud / swapped A-B); idle sole master steps back
- [x] Echoing adapters filtered; waits stretched for the adapter latency
- [x] Unplug: requests fail fast, adapter reopened by USB serial number, ring rejoined
- [x] Baud auto-detection (listen only)

## 2. USB RS-485 adapter layer (bacnet/rs485.py)
- [x] NOVUS / FTDI / CP210x / CH340 identification, converters listed first
- [x] FTDI latency timer: Linux low-latency flag + sysfs, Windows registry read + advice
- [x] Port claims so MS/TP and Modbus RTU cannot share one adapter
- [x] Actionable open errors (not found / busy / dialout permission)

## 3. Server, Modbus RTU, UI
- [x] /api/mstp/connect: validation, auto baud, wait for ring, reconnect closure
- [x] Fix: MstpClient accepts device= (server reads over MS/TP used to fail)
- [x] Fix: Modbus RTU connect crashed on missing parity/bytesize/stopbits and leaked the port
- [x] Modbus RTU: echo handling, no Windows flush() stall
- [x] UI: adapter labels, Auto-detect + 57600 baud, ring state, join hint, warnings,
      Disconnect button, Network view stations table and correct token counters

## 4. Verification
- [x] test_mstp.py rewritten (117 checks): codec, receiver, trunk scenarios, server
- [x] Full suite green, MS/TP suite also green under full CPU load
- [ ] Interop run against bacnet-stack on real hardware (needs the user's approval / bench)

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
