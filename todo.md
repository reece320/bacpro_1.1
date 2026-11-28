# bacpro — Desktop BACnet Commissioning Tool

## 1. Rebrand to bacpro
- [x] Rename app/package, window title, UI branding, footer
- [x] Keep protocol package name `bacnet` (internal), app shell `bacpro`

## 2. Write support (WriteProperty + priority array)
- [x] Encoding: context-tagged values, null relinquish
- [x] Client: WriteProperty (0x0F), SimpleACK handling, error mapping
- [x] Simulator: 16-slot priority array, commandable objects, PV resolution
- [x] Simulator: read priority-array (87), write log
- [x] Server: POST /api/write, audit log, /api/audit
- [x] UI: Command dialog (value, priority 1-16, relinquish), priority array table
- [x] UI: Manual/override indicator + release-all

## 3. MS/TP over RS-485
- [x] CRC-16 + frame codec (preamble, types, lengths)
- [x] Master node state machine (token pass, poll for master, max info frames)
- [x] MstpTransport: send/recv APDU, background thread
- [x] MstpClient: who_is / read_property / write_property over MS/TP
- [x] Serial port enumeration, baud/MAC/MaxMaster config
- [x] Loopback MS/TP slave simulator for testing
- [x] Server: /api/mstp/ports, /connect, /disconnect, /status
- [x] UI: transport switcher, RS-485 connection panel

## 4. Closer to ComfortPoint Online
- [x] Left icon rail + station tree
- [x] Alarm banner + acknowledge
- [x] Point detail drawer with priority array + command
- [x] Status bar (transport, device count, poll state)
- [x] Commissioning / audit tab

## 5. Desktop packaging
- [x] run.py launcher (local server + app window, single instance)
- [x] PyInstaller spec + build scripts (Windows .bat, Linux .sh)
- [x] requirements.txt, icon
- [x] Build Linux binary and verify it launches

## 6. Test & deliver
- [x] Protocol test (IP): discover, read, write, relinquish
- [x] MS/TP loopback test: discover, read, write
- [x] Screenshot verification
- [x] README rewrite for bacpro

## 7. Site-readiness fixes (BACnet)
- [x] Remove 250-object cap (large devices), report truncation honestly
- [x] BBMD: Register-Foreign-Device, TTL renew, Distribute-Broadcast-To-Network, Forwarded-NPDU
- [x] Simulator: BBMD behaviour so foreign-device path is testable
- [x] Server routes + UI for BBMD registration
- [x] Tests for BBMD + large device

## 8. Modbus master section
- [x] Modbus codec (RTU CRC, TCP MBAP), FC 01-06, 15, 16, exceptions
- [x] Transports: serial RTU, TCP
- [x] Slave/unit ID scan ("what's online")
- [x] Register viewer with formats + write
- [x] Built-in Modbus slave simulator + tests
- [x] Server routes + UI view

## 9. Desktop app polish + review
- [x] App exits when window closes (no orphan background process)
- [x] Log file in windowed mode
- [x] Full review pass: all tests, browser walkthrough of every view
- [x] Rebuild binary, verify; Windows .exe via CI workflow + Inno Setup installer
- [x] Docs updated

## 10. v1.2.2 — discovery on a server (two sites, zero devices)
- [x] Root cause: psutil reports server adapters "down"; discovery dropped them all
- [x] netinfo: stop filtering adapters on the up flag
- [x] netinfo: Windows ipconfig fallback for real mask (/22, /16)
- [x] client: sender + directed broadcast for every adapter with an address
- [x] client: stale saved adapter falls back to all adapters
- [x] client: send Who-Is from the receiving socket so replies reach a port we own
- [x] server: pinned-adapter scan retries across all adapters when empty
- [x] bacpro.spec: psutil hiddenimports so the frozen build cannot lose it
- [x] test: down-flagged adapter still yields its directed broadcast (59 discovery / 224 total)
- [x] version 1.2.2, README, source zip, live UI scan verified

## 11. v1.2.2 validation — laptop and BMS host, full logic pass
- [x] Reproduce host-machine case: 47808 held, receiver on ephemeral port, discovery still works
- [x] Frozen binary: falls back to ephemeral port and still discovers (verified)
- [x] Fix flaky adapter switch: join reader threads before rebinding; retry bind briefly
- [x] Demo isolation: no auto-start, no loopback target during a real scan
- [x] Language-independent ipconfig parse (English + German samples)
- [x] Reject a malformed device-ID filter with 400 instead of silently scanning everything
- [x] Fix priority-array poll sync for the two-column layout (slots 9-16 were corrupted)
- [x] Highlight the active priority cell, not the whole row
- [x] Status bar shows the real local port; port note is informational, not an error
- [x] Full suite green: 31 + 24 + 13 + 54 + 43 + 73 = 238 checks
- [x] UI walkthrough: devices, point drawer, write @ P8 and P12, alarms, command log, Modbus, network, MS/TP
- [x] PyInstaller build of the current tree succeeds (17.5 MB)
