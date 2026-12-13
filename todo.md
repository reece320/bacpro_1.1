# ROUND P — RS-485 review and optimisation: USB converters and drivers

## 1. Converters and drivers
- [x] Windows driver errors in plain words (WinError 31, 121 semaphore timeout, 1167, 22, 995,
      87 / refused baud, 5 access denied), whatever the host the message is read on
- [x] FTDI with "Load VCP" off and WinUSB / Zadig-bound converters found and explained
      (no COM port); FTDIBUS PNP ids (VID_0403+PID_6001) parsed
- [x] RTS set before open for RTS-switched converters (no transmit glitch at open)
- [x] ASYNC_LOW_LATENCY for every USB converter, sysfs latency timer for FTDI
- [x] Unplug: one message, "stopped responding ... unplugged or lost power", for MS/TP and RTU

## 2. BACnet MS/TP
- [x] in_ring was still True while the converter was unplugged
- [x] Latency recomputed from the converter found on replug

## 3. Modbus RTU
- [x] RTU master reopens the converter after an unplug (same serial number, new path)
- [x] Unit sweep stops on a lost link instead of reporting every unit absent
- [x] 8N2 framing in the console; parity and stop bits sent on connect
- [x] Find line settings: listen first (no transmit), then probe 16 common settings
- [x] RTU slave frames by 3.5-character silence; recovers from garbage on the line

## 4. Testing
- [x] rs485_hub: bit-level UART model (baud + parity mismatch), unplug / replug
- [x] test_rs485_pty: line settings + unplug over ptys (64 checks); full suite 1027
- [x] pymodbus interop PASS 9600-115200, 16 ms latency, echo. Find line settings finds
      pymodbus at 9600 only (pymodbus frames by length, not silence): reported as a note

# ROUND O — RS-485 review: BACnet MS/TP and Modbus RTU against other implementations

## 1. Interop harness
- [x] tools/rs485_hub.py: pseudo-terminal RS-485 trunk (wire timing, per-octet arrival,
      baud-mismatch garbling, converter latency / echo, collision log)
- [x] tools/interop_modbus_rtu.py vs pymodbus: PASS 9600-115200, 16 ms latency, echo
- [x] tools/interop_mstp.py vs bacnet-stack bacserv (smoke run: join 4.2 s, Who-Is, reads)
- [x] Full bacnet-stack run through the server API at 38400 (4 devices: join 3.4 s, discover 2.3 s, 40 points, read 73 ms, 0 collisions)
- [x] BACnet error names corrected to ASHRAE 135 numbering (40 write-access-denied, 31 unknown-object, ...); harness writes to a point the device reports
- [x] bacnet-stack run at 9600/19200/38400/76800/115200: all PASS (join 0.5 s, write/read back/priority/relinquish)
- [x] Auto MAC follows a sweep made in one token hold, and ranks by join + successor search
- [x] test_rs485_pty.py: MS/TP + RTU through real OS serial ports (42 checks)

## 2. Modbus RTU fixes
- [x] FC 43 replies were cut at 8 octets over RTU (Device Identification never worked)
- [x] Unit sweep ignored its 0.3 s timeout: absent units cost 2 x the read timeout
      (1-247 took ~17 min with the default 2 s timeout; now ~80 s)
- [x] Frames of unknown length end on 3.5-character silence; long replies never cut off
- [x] Unit 0 broadcast waits for no reply; simulator frames FC 43 requests correctly

## 3. MS/TP improvements
- [x] Devices behind a router on the trunk (ALC Local Access / ARC156, BACnet routers):
      global Who-Is, routed I-Ams kept, requests carry DNET/DADR, replies matched
- [x] Ranged Who-Is sent as ranges (no site-wide I-Am flood through routers)
- [x] Auto MAC (default): survey the ring, take the address polled soonest
- [x] Network view marks routers and their networks

# ROUND N — every USB to RS-485 converter, Carrier / ALC USB Link, Test adapter

## 1. Converter identification (bacnet/adapters.py)
- [x] Chip families: FTDI (+ B&B / Sealevel / Elsner OEM IDs), CP210x, CH34x, PL2303,
      Exar, Moxa, CDC; per-chip driver, latency budget, notes
- [x] Products: NOVUS USB-i485, Carrier / ALC USB Link (USB-L: CP210x, 115200 first,
      polarity / isolator warning, Local Access notes); counterfeit FTDI (PID 0000)
- [x] Driver problems for converters that never show up as a port: Windows Device Manager
      codes (28/22/10/43...), Linux sysfs (no driver bound, brltty, counterfeit)

## 2. Direction control
- [x] Direction: Automatic / RTS = send / RTS low = send; Linux kernel RS-485 mode, else
      RTS raised per frame and released when the last bit has left (MS/TP and Modbus RTU)

## 3. Test adapter (bacnet/adapter_check.py, POST /api/mstp/check, UI button)
- [x] identify -> driver -> open -> baud rates -> latency -> line (listen) -> transmit
      (silent line only) -> verdict with reason and fix; live-link check while connected
- [x] No-traffic connect errors: bytes-heard (wires / ARC156) vs silence (USB Link 115200)

## 4. Verification
- [x] test_adapters.py (67 checks), added to CI; full suite green
- [ ] Bench run with a real USB Link on an ALC Local Access port (needs hardware)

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
