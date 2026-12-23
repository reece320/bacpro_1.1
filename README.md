# bacpro

[![Tests](https://github.com/reece320/bacpro_1.1/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/reece320/bacpro_1.1/actions/workflows/tests.yml)

**A lightweight BACnet commissioning console for your laptop — discover devices, browse points, and write values over BACnet/IP or RS-485 MS/TP — with a full Modbus TCP/RTU master and slave simulator built in.**

bacpro is a single-file desktop application. It speaks BACnet natively: the whole protocol
stack (BVLC, NPDU, APDU, ASHRAE 135 tag encoding, and the MS/TP data link layer) is written
in pure Python with **no external BACnet library**, the Modbus master and simulator are
equally self-contained, and the front end is dependency-free vanilla JavaScript. No runtime,
no database, no installer bloat — one executable.

![bacpro discovered-devices summary](docs/screenshot-summary.png)

*A scan lands on the architecture summary: IP controllers at the root of each segment, ARCNET
and MS/TP devices nested underneath the router that fronts them, and a controller inventory
below. No point data is read until you open a controller.*

![bacpro points view](docs/screenshot-points.png)

> **Independent project.** bacpro is a standalone tool: it is not affiliated with,
> endorsed by, or derived from any building-controls vendor, and it ships no vendor
> code, branding or trademarks. Everything here — the BACnet stack, the MS/TP data
> link layer, the Modbus master/slave and the interface — is original work.

---

## Contents

1. [Install and run](#1-install-and-run)
2. [Building the executable](#2-building-the-executable)
3. [Connecting to a building](#3-connecting-to-a-building)
4. [Writing values and manual override](#4-writing-values-and-manual-override)
5. [MS/TP over RS-485](#5-mstp-over-rs-485)
6. [Modbus master](#6-modbus-master)
7. [BBMD and foreign device](#7-bbmd-and-foreign-device)
8. [The interface](#8-the-interface)
9. [The command log](#9-the-command-log)
10. [Safety](#10-safety)
11. [Architecture](#11-architecture)
12. [Troubleshooting](#12-troubleshooting)

---

## Documentation

| Document | What it covers |
|---|---|
| [GITHUB.md](GITHUB.md) | Getting `bacpro.exe` from GitHub Actions, click by click |
| [BUILD.md](BUILD.md) | Every way to build the executable |
| [CHANGELOG.md](CHANGELOG.md) | What changed in 1.10 |
| [docs/HISTORY.md](docs/HISTORY.md) | Release notes, 1.2 to 1.9 |
| [TEST_PLAN.md](docs/audit/TEST_PLAN.md) · [TEST_REPORT.md](docs/audit/TEST_REPORT.md) · [DEFECTS.md](docs/audit/DEFECTS.md) | The December 2026 audit: cases, results and fixes |
| [docs/audit/](docs/audit) | Everything else from the audits: progress, conformance, benchmarks and the 1.10 report |
| [Design notes](docs/bacnet-modbus-discovery-tool-design.md) | The thinking behind the discovery pipeline |

---

## 1. Install and run

### Prebuilt executable (recommended)

| Platform | File | How to run |
|---|---|---|
| Windows 10/11 | `bacpro.exe` | Double-click. A chromeless app window opens. |
| Linux | `bacpro` | `./bacpro` (make it executable with `chmod +x bacpro`) |

The first launch unpacks the bundled web UI into a temp folder and starts a private
web service on `127.0.0.1:5001`. Your firewall does not need to allow anything inbound —
the console is only reachable from your own machine. The window is drawn by the Edge or
Chrome browser that every Windows 10/11 machine already has; nothing is installed and no
Python is required.

**It behaves like a normal desktop app.** Close the window and bacpro exits — no orphaned
background process, no port left open. Launch it again and it comes straight back. If
something goes wrong there is no console to read, so everything is written to a log:

| Platform | Log file |
|---|---|
| Windows | `%LOCALAPPDATA%\bacpro\logs\bacpro.log` |
| Linux | `~/.local/share/bacpro/logs/bacpro.log` |
| macOS | `~/Library/Application Support/bacpro/logs/bacpro.log` |

The log rotates at 2 MB (three older copies kept), and a fatal startup error is also shown
in a message box pointing at that file.

**Windows SmartScreen:** because the executable is not code-signed, Windows may show
*"Windows protected your PC"*. Click **More info → Run anyway**. This is expected for an
unsigned in-house tool. If your IT policy blocks it, build from source (section 2) or ask
your administrator to sign the binary.

### From source

```bash
python -m venv .venv
.venv\Scripts\activate        # Windows
source .venv/bin/activate     # Linux / macOS
pip install -r requirements.txt

python run.py                 # desktop window
python server.py              # console only, then open http://127.0.0.1:5001
```

`run.py` switches:

| Flag | Effect |
|---|---|
| `--port 5002` | Use a different local port (handy when 5001 is taken) |
| `--no-browser` | Serve only, don't open a window |
| `--headless` | Same as `--no-browser`, for running on a server |
| `--keep-alive` | Keep serving after the window is closed (Ctrl+C to stop) |
| `--idle-timeout 180` | Seconds without a live page before exiting, when the window process cannot be tracked |
| `--verbose` | Debug-level logging |

Set the `BACPRO_DATA_DIR` environment variable to keep the inventory, settings, device
cache and logs in a folder of your choosing instead of the per-user data folder (for
example a portable install on a USB stick). The test suite uses it to run in a throwaway
folder.

bacpro is single-instance: launching it a second time just re-opens the window on the
already-running service.

---

## 2. Building the executable

> **No Python on your laptop?** You don't need any. Push the repo to GitHub and the
> included workflow builds `bacpro.exe` on a free Windows runner — see
> **[GITHUB.md](GITHUB.md)** for the click-by-click walkthrough, or **[BUILD.md](BUILD.md)**
> for that and the other build routes.

### Windows

Double-click **`build_windows.bat`**. It creates `.venv`, installs dependencies, generates
the icon, and runs PyInstaller. The result is `dist\bacpro.exe` — a single ~17 MB file you
can copy to any Windows machine (no Python needed).

There is also an **Inno Setup script** at `installer\bacpro.iss` for a proper installer
with Start Menu and desktop shortcuts and an uninstaller. Build it on Windows with Inno
Setup 6 installed (`iscc installer\bacpro.iss`), or let the GitHub workflow do both: it
publishes `bacpro.exe` (portable) and `bacpro-setup.exe` (installer).

### Linux / macOS

```bash
./build_linux.sh
# result: dist/bacpro
```

Both scripts drive the same `bacpro.spec`, which bundles `static/` and `assets/` into the
executable and excludes heavy libraries (numpy, pandas, matplotlib, tkinter) to keep the
binary small. The icon is generated by `tools/make_icon.py` from pure Pillow drawing code,
so there are no binary assets to manage in source control.

**Antivirus false positives:** PyInstaller one-file executables are occasionally flagged
by heuristic scanners. Building with `--onedir` (remove `onefile` behaviour in the spec) or
signing the binary resolves this.

**Code signing:** the Windows build signs `bacpro.exe` and the installer when the
repository has two Actions secrets: `BACPRO_SIGN_PFX_BASE64` (the certificate's `.pfx`,
base64) and `BACPRO_SIGN_PASSWORD`. Without them it builds unsigned files and says so in a
warning. The secrets are not given to pull-request builds. `tools/sign_windows.ps1` does the
signing and refuses an expired or untrusted certificate, or a signature with no timestamp.
Many certificate authorities now keep the key on a hardware token or in their cloud and do
not issue a `.pfx`; such a certificate needs the provider's own signing step in place of the
script. The uninstaller inside the installer is not signed.

---

## 3. Connecting to a building

### BACnet/IP

1. Plug your laptop into the building network (or the BBMD-enabled subnet).
2. Select the **BACnet/IP** tab in the discovery panel.
3. Optionally narrow the scan with **Device ID** — leave it blank to sweep the whole
   network, or give it a single instance (`1001`) or an inclusive range (`1001-1050`,
   `1001..1050` or `1001:1050`). Several selectors can be mixed with commas:
   `1001, 2000-2010, 3003`. bacpro sends one Who-Is per range with the optional
   *device-instance-range* parameters (ASHRAE 135, clause not verified), so a controller
   answers only if its instance falls inside the window. This is the fastest way to
   find one known device on a busy network, and it also works over MS/TP, where the
   range is applied to the I-Am replies.
4. Check **Network adapter**. This is the NIC the Who-Is leaves by, and it matters
   more than anything else on this page. A commissioning laptop is usually on three
   networks at once — wired to the plant, Wi-Fi to the office, VPN to head office —
   and `255.255.255.255` only reaches whichever one owns the default route. If that is
   the Wi-Fi card, the BACnet devices never see the broadcast and you get zero results
   on a network that is perfectly healthy. Pick the adapter whose subnet matches the
   site, and bacpro sends from a socket pinned to that IP, out to that subnet's
   *directed* broadcast (the line underneath shows it, e.g. `Sending from 10.20.30.5 ·
   directed broadcast 10.20.31.255`). Left on **All adapters**, bacpro sends to every
   local subnet's directed broadcast, which is the right default on a single-homed
   laptop.
5. Leave **Device IP** blank for a normal broadcast Who-Is, or type the controller's
   address to scan only that device (and anything routed behind it):
   - `192.168.1.10` — a single device
   - `192.168.1.10-20` or `192.168.1.10-192.168.1.20` — a range
   - `192.168.1.0/24` — every host in a subnet (capped at 1,024 addresses)
   - `10.0.5.20:47809` — a specific address and non-standard port
   - `192.168.1.255` — a directed broadcast, which finds everything on that subnet
   - Multiple entries separated by commas or spaces. Combine with **Device ID** to
     narrow further.
6. Pick a **Who-Is timeout** (2 s is fine on a flat LAN; 5–8 s for large or routed
   networks) and press **Scan**.

Every device that answers I-Am appears in the station list with its instance number,
vendor, and IP address. Click one to browse it. The **filter box** above the station list
narrows what is already on screen: type an instance (`1001`), a range (`1001-1050`), part
of a name (`vav`), a vendor, or an address (`192.168.1.10`). The counter switches to
`shown/total` while a filter is active.

> **UDP port:** bacpro binds to UDP **47808** (the standard BACnet port), or the port set
> in Settings, for its client socket. If another BACnet tool is already running on your
> laptop, close it first, or expect discovery to be one-sided. bacpro names the program
> holding the port in the status bar and takes the port back when it is free.
>
> A site that runs its BACnet/IP on another port (47809 and up are common) is set under
> **Settings → Adapters → BACnet/IP UDP port** (1024–65535). bacpro then listens on that
> port, sends its Who-Is broadcasts to it, and uses it for any address you type without a
> port (`10.0.0.5` means `10.0.0.5:<that port>`). An address with a port is used as typed.
> Devices already found keep the address and port they answered from, so a write to one
> of them goes exactly where it went before the change. A port outside the range is
> refused and nothing in the form is saved. The demo network uses UDP 47809, so the two
> cannot share it.

Release notes for 1.2 to 1.9, which used to be here, are in
[docs/HISTORY.md](docs/HISTORY.md). What changed in 1.10 is in
[CHANGELOG.md](CHANGELOG.md).

### Windows Firewall

On Windows the first bind to UDP 47808 usually raises a prompt. If it was dismissed, or
the machine is on a domain policy, inbound UDP 47808 is dropped silently and the symptom
is indistinguishable from "there are no devices" — ping still works. bacpro handles this
at both ends: the installer adds an inbound and outbound rule for UDP 47808 on all
profiles, and at run time `bacnet/firewall.py` checks for the rule and reports it in
`/api/status` so the condition is visible instead of mysterious. With another
**BACnet/IP UDP port** set, the check is for that port: the installer's rule covers 47808
only, so run bacpro once as administrator and it rewrites its own rule to cover both
47808 and the new port, or add the port in Windows Defender Firewall.

### Servers and multi-homed hosts

Installing bacpro *on the BAS server itself* is the case that used to fail, and it is
worth understanding because the failure looks exactly like "no devices on the network".

A Windows Server normally has several adapters: a management NIC, the BACnet/plant NIC,
maybe a virtual switch and a VPN. Only one of them owns the default route. A limited
broadcast (`255.255.255.255`) leaves by that one adapter and no other, so if the default
route is the management port the Who-Is never reaches the plant VLAN.

Two things made this worse in earlier builds:

- **`psutil` reports adapters as "down" on Windows Server** even while they are passing
  traffic. Discovery used to skip down adapters, which on a server meant it skipped
  *every* plant adapter and fell back to a single limited broadcast out of the management
  port. bacpro no longer filters on the up flag: every adapter that has an IPv4 address
  gets a sender and a directed broadcast.
- **A missing or wrong netmask.** If `psutil` is unavailable the stdlib fallback has to
  assume `/24`, which is wrong on the `/22` and `/16` subnets common in plant networks and
  computes a directed broadcast no device is listening on. On Windows, if `psutil` yields
  nothing, bacpro now reads the real address and mask from `ipconfig`, and `psutil` is
  named explicitly in the frozen build so it cannot go missing silently.

The practical result: a scan from a multi-homed server sends a directed Who-Is out of
*every* adapter, not just the one with the default route, and repeats it three times. If
you pin an adapter in the UI and that adapter finds nothing, bacpro automatically retries
across all adapters before reporting an empty result, because a stale saved address is
more likely than an empty building. If the server's own BACnet software already holds
UDP 47808, the Who-Is is also sent from the receiving socket so replies come back to a
port bacpro owns.

That gives two supported deployment shapes, and both are tested:

| Where bacpro runs | UDP 47808 | What happens |
| --- | --- | --- |
| Technician laptop on the plant VLAN | free | Receiver owns 47808; every adapter sends its own directed Who-Is |
| The host machine running the BMS/BACnet server | already held | Receiver falls back to an ephemeral port; the Who-Is goes out from that same socket, and devices answer its source address as ASHRAE 135 requires |

The second case is not a degraded mode. A device that answers the request's source
address is found normally; only a device that broadcasts its I-Am blindly to 47808 would
be missed, and those are rare. Windows Firewall is stateful, so the reply to an outbound
datagram is allowed even when inbound 47808 is blocked. The status bar shows the port in
use, and the Network view explains it in one sentence rather than raising an alarm.

The built-in demo network is never started automatically, and a real scan never targets
loopback. Earlier builds did both, so three simulated devices appeared in every site scan.
A commissioning tool must never invent a device: the demo only runs when the operator
presses Start, and the client only talks to loopback while it does.

### Why a scan can come back empty

Work down this list — it is ordered by how often each one is the actual cause.

1. **Wrong adapter.** See step 4 above. If the laptop is wired to the plant *and* on
   Wi-Fi, the default route is usually Wi-Fi, so a limited broadcast never touches the
   BACnet VLAN. Pick the adapter explicitly.
2. **Windows Firewall.** The first time bacpro binds UDP 47808 Windows pops a prompt;
   if it was dismissed or the machine is on a domain policy, inbound UDP 47808 is
   silently dropped and no I-Am ever arrives. Allow `bacpro.exe` on the *private* and
   *domain* profiles, or add an inbound rule for UDP 47808.
3. **Wrong subnet.** If the site is `10.20.30.0/22` and the laptop is on `10.20.30.0/24`,
   the directed broadcast `10.20.31.255` is not on-link for you. Put the device IPs in
   **Directed targets** instead — unicast Who-Is still works across a router.
4. **Managed switch dropping broadcasts.** Plenty of plant switches have broadcast
   storm control or `no ip directed-broadcast`. Unicast targets or a BBMD get around it.
5. **Devices on another subnet.** Broadcasts do not cross routers, full stop. Register
   with the site BBMD as a foreign device (section 7), or list the IPs.
6. **A device with a duplicate instance or a stale ARP entry.** Rare, but two devices
   claiming the same instance will both answer and the list will look odd rather than
   empty — that one is obvious when it happens.

A quick sanity check that the network itself is fine: run `ping <device-ip>` from the
laptop. If ping fails, it is routing or VLAN, not bacpro.

### Directed discovery

Broadcast Who-Is does not cross IP routers. On a routed job you must either:

* point bacpro at the **BBMD** (BACnet Broadcast Management Device) address, or
* list the target device IPs explicitly in **Directed targets**.

bacpro sends a unicast Who-Is to each target, so devices behind a router will answer
directly.

### How bacpro reads a device

A device load is three stages: the object list, the metadata for each object, and the
live values. Every stage uses **ReadPropertyMultiple** (clause not verified) first, because one
request that carries three properties costs the same round trip as one request that
carries one. On a 3,000-point controller that is the difference between a few hundred
datagrams and roughly twenty thousand.

RPM is not mandatory for B-ASC devices, so bacpro treats it as an optimisation rather
than an assumption. If a device answers with Reject, Abort or an error, that device is
demoted to single ReadProperty reads for the rest of the session and the load still
completes — just more slowly. A timeout is *not* treated as a rejection, because a lost
datagram is far more common than a missing service.

Large responses can also arrive **segmented**: the device splits one ComplexACK across
several APDUs and waits for a SegmentACK between them. bacpro reassembles those, which
matters for devices that report a long object list in a single response. Over MS/TP the
frame limit is 501 octets, so a response that would need segmentation is refused and the
caller falls back to smaller reads rather than returning half an answer.

---

## 4. Writing values and manual override

Click any point row to open the detail drawer. Commandable objects (analog/binary/multistate
outputs and values — AO, AV, BO, BV, MSO, MSV) show a **Command / Manual override** panel
at the bottom of the drawer.

![bacpro command drawer](docs/screenshot-command.png)

### The priority array

BACnet resolves a commandable point's Present Value by scanning the 16-slot priority array
from **priority 1 (highest)** to **16 (lowest)** and taking the first non-NULL slot. If all
16 slots are NULL, the point falls back to its Relinquish Default. bacpro shows the whole
array in the drawer, with the active slot highlighted. Until the array has been read the
slots show "…" (reading) or "?" (the controller did not answer, with the reason and a
Retry), never NULL, and the write and relinquish confirmations say the array was not read:
a higher priority may be holding the point.

| Priority | Typical use |
|---|---|
| 1–2 | Life safety / fire override |
| 3 | Critical interlock |
| 4–5 | Energy / demand limiting, critical equipment |
| 6 | Minimum on/off, kept by the device itself (bacpro refuses it) |
| 7 | Energy / demand limiting |
| **8** | **Operator manual command (bacpro default)** |
| 9–15 | Sequences, schedules, optimisers |
| 16 | Lowest-priority fallback |

### Writing a value

1. Open the point.
2. Enter the new value (a number for analog, On/Off for binary, a state name for multistate).
3. Choose a **priority** — 8 is the operator default and is what a BAS front-end normally
   uses for a manual command.
4. Press **Write**.

bacpro sends a BACnet **WriteProperty** for `present-value` at the chosen priority. The
device stores your value in that priority slot and the point immediately reads back as
**Overridden** in the points table. The write is recorded in the **Command** log with
timestamp, point, value, priority, and result.

The drawer keeps polling the point at the poll interval (4 s by default) so the live value, status flags and
priority array stay current — but it never overwrites what you are typing. As soon as you
edit the **Value** box it is marked as yours, a small *"Holding your entered value"* note
appears, and only the read-only parts of the drawer refresh. That means you can take your
time over a value on a point that is changing underneath you, then write it when you are
ready. After a successful write the field re-syncs to the new present value; the **use live
value** link discards your pending entry and re-syncs immediately.

### Releasing a command

* **Relinquish** (in the drawer) writes BACnet **NULL** to that priority slot, returning
  control to whatever is next in the array — usually the sequence or schedule.
* To release everything, relinquish each slot you own. A point is only back to
  **Normal** once no slot above the relinquish-default holds a value.
* Every write and relinquish opens a confirmation card directly below the Write and
  Relinquish buttons, naming the controller, device instance, address, object, point,
  value and priority. Nothing is sent until you press its confirm button. Cancel or Esc
  sends nothing, and the form is locked while the card is open. The confirmation cannot
  be switched off. Priorities **1–2** (life safety) need a second step in a red card, where
  you tick that the action is agreed with the site. The
  API refuses them without `confirm_life_safety: true`, and the default priority can only
  be set to 3–16.

### What you can and cannot write

| Object type | Writable in bacpro |
|---|---|
| AO, BO, MSO | Yes — commandable (always have a priority array) |
| AV, BV, MSV with a priority array | Yes — commandable |
| AV, BV, MSV without a priority array | Yes — **direct write** (see below) |
| Integer Value (45), Large Analog Value (46), Positive Integer Value (48) | Yes — commandable with a priority array, **direct write** without one |
| AI, BI, MSI | No — inputs are read-only; the device returns *write access denied* |
| Device object | Read-only properties only |

A priority array is optional on Analog, Binary and Multi-state Value objects, and on
Integer, Large Analog and Positive Integer Value objects. Where a
controller has none, a write ignores the priority, replaces the value outright and stays
until someone writes another value; there is nothing to relinquish. bacpro reads the
point's priority array once before the first write. Where there is none, the drawer
offers a **direct write** with no priority and no Relinquish button, and the confirmation
says the value cannot be relinquished. The API refuses such a write with HTTP 409
(`no_priority_array: true`) until it is resent with `confirm_no_priority_array: true`,
then sends it without a priority; it refuses a relinquish before anything is sent.

**Integer, Positive Integer and Large Analog Values (1.10).** These are walked like the
other point types and shown exactly: a Positive Integer Value of 9007199254740993 reads as
that number, not rounded through a float. The drawer gives Integer and Positive Integer
Values a whole-number editor and Large Analog Values a number editor, with the same
priority, confirmation and relinquish rules as an Analog Value. A whole number is sent
exactly as typed. bacpro refuses, before the confirmation and before anything is sent, a
fraction for an integer, a negative number for a Positive Integer Value, and anything
outside 32 bits (Integer Value -2147483648 to 2147483647, Positive Integer Value 0 to
4294967295). The 32-bit limit is deliberate: bacpypes3 0.2.0, a widely used stack, encodes
an Integer outside signed 32 bits wrongly, so a controller may not hold a wider value as
sent. Wider values already in a controller are still read and shown. A Large Analog Value
is written as a Double, so 0.1 arrives as the Double 0.1.

bacpro surfaces the device's own error, decoded with the ASHRAE 135 enumerations — for
example `write-access-denied (class property, code 40)`, `value-out-of-range`,
`unknown-object`, `unknown-property` — and Reject/Abort reasons by name, on BACnet/IP and
MS/TP alike, so you know whether the problem is permissions, range, or addressing.

---

## 5. MS/TP over RS-485

BACnet MS/TP is the two-wire RS-485 field bus used by VAVs, fan coils, and unitary
controllers. bacpro implements the full MS/TP master node: token passing, Poll-For-Master,
frame CRC, and the master state machine — so a USB-to-RS-485 converter on your laptop
becomes a BACnet MS/TP station.

### Hardware

You need a **USB to RS-485 converter** (FTDI, CH340, CP2102, or similar) that appears as a
COM port. Two-wire, half-duplex. Most industrial converters handle the direction control
automatically; if yours has a separate RTS toggle, it must be set to auto.

### Wiring

```
   bacpro laptop                         MS/TP trunk
   ┌──────────────┐                    ┌───────────────┐
   │ USB → RS-485 │  A (+) ────────────┤  A  device 1  ├──── A  device 2 ...
   │  converter   │  B (−) ────────────┤  B            │
   │              │  GND  ─────────────┤  GND / REF    │
   └──────────────┘                    └───────────────┘
```

* **A** to **A**, **B** to **B**. If you get no replies, swap A and B — manufacturers are
  inconsistent about which line is "+".
* Connect **signal ground / reference** between the converter and the trunk. RS-485 tolerates
  a common-mode offset, but not an unbounded one.
* **120 Ω termination at both physical ends of the trunk.** Not at every device — just the
  two ends. bacpro's converter is normally one end.
* **Bias resistors** (typically 560 Ω pull-up on A, pull-down on B) somewhere on the segment,
  usually at the master. Many USB converters include switchable bias and termination —
  enable them only if the segment needs it.
* Keep the trunk as a **daisy chain**, not a star. Stubs should be short (< 1 m).

### Settings in bacpro

| Setting | Recommended | Notes |
|---|---|---|
| **COM port** | your converter | The dropdown lists every serial port the OS reports |
| **Baud** | **Auto-detect** | Listens to the trunk and picks its baud; or choose it (9600, 19200, 38400, 76800, 115200). It must match the trunk exactly |
| **Our MAC** | **auto** | Listens to the trunk and takes the free address the masters will poll soonest; or type 0–127. Must be unique on the segment |
| **Max Master** | **127** | Highest MAC in use on the segment. Lower it (e.g. 32) to speed up token rotation on small trunks. A value below our MAC is refused |
| **Direction** | **Automatic** | How the converter switches between sending and receiving. Almost every converter is automatic |

**Test adapter** checks the converter step by step and says which check failed and why:
which converter it is, its driver, that the port opens, the baud rates and the receive
latency, then what it hears on the line (valid MS/TP frames and at which speed, bytes that
do not decode, or silence). On a live trunk it only listens. On a silent line it sends a
few idle-line octets, which no MS/TP station takes for a frame, to check the echo.

Press **Connect**. The status line shows the token state and frame counters. Then run a
**Scan** exactly as with IP — Who-Is goes out over MS/TP and every controller answers.

The **Network** view shows live MS/TP link statistics: tokens received, frames sent and
received, CRC errors, timeouts, and Poll-For-Master count. **CRC errors climbing** almost
always means wiring, termination, or a baud mismatch.

### Troubleshooting MS/TP

| Symptom | Likely cause |
|---|---|
| Connects but no devices answer | A/B swapped, baud mismatch, or wrong Max Master |
| CRC errors climbing | Missing/extra termination, star wiring, no ground reference |
| Tokens but no data | MAC conflict with another master on the segment |
| `could not open port` | Another program (or a previous bacpro session) holds the COM port |
| Works on short bench cable, fails on site | Bias/termination missing, or cable too long for the baud rate |

---

## 6. Modbus master

The **Modbus** rail button opens a Radzio-style master that talks to PLCs, VFDs, meters,
valve actuators and anything else speaking Modbus TCP or Modbus RTU over RS-485.

### Connect

Pick **Modbus TCP** (host + port, default 502) or **RTU · RS-485** (COM port, baud,
parity). The unit ID and timeout live in the same bar. *Connect* opens the link and keeps
it open; every subsequent read and write reuses it, exactly like a bench master. RTU uses
the same USB→RS-485 converter as the MS/TP section — A→A, B→B, GND→GND, 120 Ω at
both ends.

### What is online

**Unit scan** walks a range of unit IDs (1–247). Each unit gets one pipelined burst on a
single TCP connection — the probe register (holding register 0 unless you set another),
Read Device Identification (FC 43/14), input registers and coils — with the replies
matched back by MBAP transaction id. A unit therefore costs one round trip rather than
four, and a unit that is not there costs one timeout rather than four. Results show the unit ID, its vendor, product code and revision
where the slave supports FC 43/14, the round-trip time, and its status. Exception codes are
read as meaning, not as failure: `0x0B` *gateway target failed to respond* means the unit
is absent, `0x0A` *gateway path unavailable* is a gateway fault, and `0x06` *slave busy*
means the unit exists and should be retried later.

A TCP sweep holds as many connections as **Settings → Network load** allows: 1 at Gentle
(the connection bacpro already has, so no other is opened), 4 at Balanced and 8 at Fast.
Each connection asks one unit at a time. A range that is mostly silent therefore takes
about the probe timeout per unit, divided by the connections: with the console's 0.3 s,
all 247 IDs take about 74 s at Gentle, 18 s at Balanced and 9 s at Fast (measured on
loopback with three units present). A gateway that answers "absent" itself (`0x0B`) is
much quicker. Many gateways accept only a few connections, and a site BMS may hold one of
them. A connection the device refuses stops, and its unit is asked on the others. After a
silent unit a connection is dropped and opened again, so that the next unit does not wait
behind the silent one's requests; if the device refuses the new one because it has not
freed the old one yet, the unit is asked again a quarter of a second later. Any unit still
refused is asked once more at the end on bacpro's own connection, rather than written off
at the first refusal. (v1.9 opened a new connection for every unit, 32 at once.) RTU
sweeps are sequential, because the bus is. A unit that is silent is asked once more after the
first pass, so one lost frame does not hide it; a full 247-unit sweep of a quiet line takes
about twice as long as one pass, so narrow the range when you know it. A unit whose reply comes back garbled (bad CRC, cut short, or
another unit's frame) is asked a second time; if it garbles again it is listed as
**garbled**, which usually means the baud rate or parity is wrong, or the line is noisy.

### Registers

The viewer reads 1–125 registers or 1–2000 coils at a time from any of the four tables.
**Every address field in bacpro is the 0-based PDU address** (Modbus Application Protocol,
clause not verified): Modicon register 40001 is address 0, 40101 is address 100.

| Table | Function | Address range |
|---|---|---|
| Holding registers | 03 | 0–65535 (40001– in Modicon notation) |
| Input registers | 04 | 0–65535 (30001–) |
| Coils | 01 | 0–65535 (00001–) |
| Discrete inputs | 02 | 0–65535 (10001–) |

Each row shows the address, the raw register word(s), hex, and a decoded value. **Format**
changes the decoding without another read: unsigned/signed 16-bit, unsigned/signed/float
32-bit and 64-bit, hex and binary. Every 32- and 64-bit type comes in all four byte orders,
named by where the value's bytes land: ABCD (natural), CDAB (word swap), BADC (byte swap)
and DCBA for 32-bit, and ABCDEFGH, GHEFCDAB, BADCFEHG and HGFEDCBA for 64-bit. A 32-bit
value takes two registers and a 64-bit one four; the rows after the first are marked as a
continuation, so a float spread across 40001/40002 reads as one number. 64-bit integers are
sent to the server as typed, so no digits are lost.

**Scale** and **Offset** add a *Scaled* column beside the decoded value: raw × scale +
offset, worked in decimal so that 219 at scale 0.1 reads 21.9 (not 21.900000000000002).
They apply to the number formats, not to hex or binary, and a scale of 0 is refused.
**Bit** (16-bit formats only) adds a column with one bit of each register, 0 or 1; bit 0
is the least significant bit. Picking a bit is read-only: bacpro does not write single
bits of a register.

### Writing

Write a single register (06), a block of registers (16), a single coil (05), or a block of
coils (15). Values are entered in the same format as the viewer, so typing `21.5` with
*float* selected writes the correct two words. With a **Scale** or **Offset** the value is
in engineering units and the register gets (value − offset) ÷ scale. For an integer format
that must come out as a whole number: `21.95` at scale 0.1 is refused, naming the nearest
values that can be sent (21.9 and 22.0), rather than rounded to one you did not type. Every write is echoed in the **Command** log
with the target, address, value and result, and Modbus exceptions are surfaced in plain
English (*illegal data value*, *server device failure*, and so on) rather than as a timeout.

Since 1.8.2 a write is checked completely before anything is sent, and refused with a
plain message if it does not fit: unit 1–247 (unit 0, broadcast, is refused because no
device can confirm it), address 0–65535 with the whole block inside the address space,
each value inside its data type (no wrapping: 70000 is not a u16), at most 123 registers or
1968 coils. Every write asks for confirmation naming the target, unit, address (with its
Modicon reference) and value, and showing the function code and the exact registers (in
hex) or coil states that will go on the wire. If anything changes between the card and the
send, the server refuses the write and nothing is sent. A write is sent once and never retried behind your back, and the
slave's echo is checked against the request. Replies are matched to requests by MBAP
transaction id, and a dropped TCP connection is reopened on the next request.

**When a write fails (1.10)** the message says whether the device may have acted on it:

* *Nothing was written*: the write never reached the wire (no connection, the converter
  is missing), or the device refused it (illegal function, address or value, busy, or a
  gateway with no path to the unit).
* *The device may have applied it. Read the value back before writing again*: the write
  was sent and no confirming reply came back (timeout, dropped link, an echo that does not
  match), or the device answered with an exception that can follow an action (device
  failure, acknowledge, gateway target did not answer). Do not simply write again: read
  the register first.

Every failed write is in the **Command** log with that outcome, as a failed BACnet write
is; before 1.10 only successful Modbus writes were logged.

### Traffic — the raw frames

Radzio-style wire inspection: the **Traffic** card lists every transaction this master
put on the wire, newest first, as hex — MBAP header and PDU on TCP, unit id, PDU and CRC
on RTU — with the round-trip time in milliseconds. Exceptions and timeouts are shown in
red with the error text instead of a response. It is the fastest way to prove what a
device actually received, to compare against a vendor's protocol document, or to show a
colleague that the write really did go out. The buffer holds the last 200 transactions and
**Clear** empties it.

![bacpro traffic log](docs/screenshot-traffic.png)

### Built-in slave simulator

The **Built-in slave simulator** card starts a real Modbus TCP server on your machine
(default port 5020) serving unit IDs 1, 2, 3. Holding registers 0–19 hold `100 + 7n`,
input registers 0–9 hold `500 + 3n`, coils alternate on/off, a float `21.5` sits at address
100, and a 32-bit counter `123456` at 110. Point the master at `127.0.0.1:5020` and every
screen can be exercised — reads, formats, writes, scans — with no hardware and no risk.
Unknown unit IDs deliberately stay silent, which is what makes the scan meaningful.
The simulator listens on loopback (127.0.0.1) only: since 1.10 the API refuses any other
address, so it can never appear on the site network as a device.

---

## 7. BBMD and foreign device

BACnet/IP broadcasts (Who-Is, I-Am, COV notifications) do not cross IP routers. A **BBMD**
(BACnet Broadcast Management Device) on each subnet fixes that: it forwards broadcasts
between subnets. bacpro can register itself with a BBMD as a **foreign device**, which is
how you commission a building from a laptop plugged into a different subnet — or over a
VPN — without touching the routers.

Open **Network** and use the **BBMD / foreign device** card:

* **BBMD address** — `10.0.0.5` or `10.0.0.5:47808`.
* **TTL** — how long the registration lasts (default 300 s). bacpro renews it
  automatically at roughly two-thirds of the TTL, so a long commissioning session keeps
  working; if the link drops, the registration expires on its own and the BBMD forgets you.
* **Register / Unregister** — sends *Register-Foreign-Device* (BVLC 0x05) and reports the
  BBMD's result code, or *Delete-Foreign-Device-Table-Entry* when you unregister.
* **Read BDT** — the BBMD's Broadcast Distribution Table: the peer BBMDs it forwards to.
* **Read FDT** — the Foreign Device Table: every foreign device currently registered with
  it, with TTL and time remaining. Your own entry appears here, which is a useful proof that
  the registration is live.

Once registered, Who-Is is sent as *Distribute-Broadcast-To-Network* (BVLC 0x09) and the
replies come back wrapped in *Forwarded-NPDU* (BVLC 0x04), so devices on the far side of
the router show up in the station tree like local ones. Everything else — ReadProperty,
WriteProperty, priority arrays — is unicast and works unchanged.

The **demo network** acts as a BBMD too: register against `127.0.0.1:47809` and you can
watch the BDT/FDT fill in and a Who-Is travel the whole foreign-device path on one machine.

---

## 8. The interface

bacpro uses a fixed three-pane console layout:

* **Left icon rail** — BACnet discovery, Modbus master, Alarms, Command log, Network,
  Settings.
* **Station tree** — every discovered device, grouped by transport, with instance numbers.
* **Points table** — object badge, instance, name, description, present value, units,
  sparkline trend, and status. Filter chips for All / Analog / Binary / Multistate /
  Alarms / Overridden / Commandable, a type list, plus free-text search. A value the last
  poll did not read is marked as a last value, never shown as live.
* **Device header** — object count, alarms, faults, and overridden count as stat tiles.
* **Modbus traffic** — a hex log of every request and response, with timings.
* **Point drawer** — full point detail, priority array, and command panel. Until the
  priority array has been read its slots show as unknown, never as NULL.
* **Update by change of value (COV)** — in **Settings → Polling**, off by default. BACnet/IP
  controllers that support it report changes of the points on screen (32 at most) within
  about a second, and the full poll runs five times less often. Each point takes a place in
  the controller's own subscription table, which the BMS front end also uses, so bacpro
  gives them back when the points leave the screen or bacpro closes, and within two minutes
  if the laptop is simply unplugged. If a controller has no room, bacpro gives back every
  place it took and goes on polling. A change smaller than the point's COV increment, a
  point off the screen, or a controller that has gone quiet shows at the next full poll.
* **Saved point lists** — bacpro keeps each controller's point names on disk, so a
  controller you have opened before shows its points at once and its values as they
  arrive. The header says **Saved list · checking names** until every name has been read
  again in the background; if any point has changed, bacpro corrects the list and says how
  many. Until then a write first reads that point's name and state labels again, and stops
  if they differ or cannot be read. A controller whose object count or database revision
  has changed is read in full. **Refresh** looks at both again.
* **Status bar** — transport, port, device count, poll state, last update time.
* **Modbus view** — connection bar, unit scan, register viewer/writer, slave simulator.
* **Network view** — transport and MS/TP statistics, plus the BBMD / foreign-device card.
* **Settings view** — Discovery, Network load, Polling, Writes & overrides, Display,
  Routing & BBMD, Adapters (including the BACnet/IP UDP port), Cache & export, and which
  object types are read. If the settings could not be saved, or the settings file could
  not be read at start, the view says so.

Values are polled every 4 seconds by default (1 to 60 s in Settings; the status bar shows
the interval in use) and patched into the table in place, so the screen stays live without flicker. **Refresh** re-reads every point value for
the open device immediately. **CSV** exports the currently filtered table, with each value
as the table shows it (the Decimal places setting) and a `value_note` column that marks a
last value: a point the last poll did not read, or every point of a device that is not
answering. A JSON export carries the same mark as `stale` and `value_note` on each point,
and `device_answering` for the device.

**Polling never rebuilds the page.** That is a deliberate rule, applied everywhere: the
point table updates cell by cell, the drawer updates only its read-only parts, the device
info tab refreshes its values in place, the station list only re-renders when a device
appears or disappears, and the Network view carries your BBMD entry across its own
refresh. Nothing you have typed or selected — a search term, a filter chip, the active
tab, a scroll position, a half-entered command or BBMD address — is ever thrown away by a
background refresh.

---

## 9. The command log

The **Command log** (the rail's list icon) is the record of what bacpro changed on site.
It lists every write and relinquish, Modbus write and connect, settings change and reset,
cache clear, BBMD registration, MS/TP connect and adapter check, newest first. Each entry
says when, what, on which device and point, the value and priority where there is one,
and the outcome. A BACnet write whose reply was lost is **unconfirmed**, not failed: the
controller may have carried it out. The entry says what bacpro found when it read the
point back. A Modbus write in that state is logged as failed and says it may have applied.

* Each entry is written to `audit.jsonl` in the data folder the moment it happens, so it
  survives closing bacpro or a crash. The data folder is `%LOCALAPPDATA%\bacpro` on
  Windows, `~/Library/Application Support/bacpro` on macOS and `~/.local/share/bacpro`
  on Linux. Past 5 MB the file is rotated, keeping one previous file.
* **Export CSV** gives the whole log with the same columns. Like every bacpro export it
  starts with a byte-order mark and cannot run spreadsheet formulas.
* If the disk refuses an entry (full, or read-only), the write still happens and the entry
  is kept in memory: the view says how many entries could not be saved and why, they are
  in the export, and they are lost when bacpro stops. Export the CSV then.
* If the console cannot fetch the log from bacpro, it says so, with a Retry. It never says
  "No commands issued yet" unless it has just read an empty log.

---

## 10. Safety

**Read this before pointing bacpro at a live building.**

Writing to a BACnet point changes real equipment. A command to a supply fan, valve, or
damper affects the physical plant and the people in the building.

* **Use priority 8 for manual commands.** Priorities 1 and 2 are for life safety: bacpro asks
  a second time, naming the action, and the server refuses without that second answer.
  Priority 6 is the device's own minimum on/off slot and is refused. Other high
  priorities are often used by critical interlocks; writing there can override
  protective logic.
* **Always relinquish when you are done.** A forgotten override at priority 8 will hold a
  valve or fan at your value indefinitely, regardless of schedule.
* **Check the point before you write it.** Writing a setpoint to a valve position, or a
  binary command to an analog point, produces unpredictable behaviour.
* **Coordinate with the site.** Tell the building operator you are commissioning. A fan
  stopping unexpectedly is an incident.
* **Test on the demo network first.** The built-in simulator (see below) lets you exercise
  every feature with zero risk.

What bacpro does on its own side:

* Every write and relinquish needs a confirmation that names the controller, its address,
  the object, the point, the value and the priority.
* A write is sent once, on a route already proven to reach the controller, and is never
  sent again by another route.
* Relinquish releases the slot you choose and, with "relinquish all" on, only the lower
  slots bacpro itself wrote this session: never another system's command at any other
  slot. The confirmation lists the slots it leaves in place.
* A value object without a priority array gets a direct write with its own confirmation:
  the value replaces the current one and cannot be relinquished.
* Modbus unit 0 (broadcast) is refused, and a failed Modbus write says whether the device
  may have applied it.

The **Command log** (section 9) records every write with a timestamp, so there is a
record of what you changed and when.

### Demo network

Press **Demo network** in the discovery panel to start a built-in virtual BACnet/IP device
set (AHU-1, VAV-2-14, CH-1 on UDP 47809). It behaves like real hardware: 16-slot priority
arrays, status flags, alarm states, and write rejection on input objects. This is the
fastest way to learn the tool, and it is what the automated tests run against.

---

## 11. Architecture

```
run.py                  Desktop launcher: local server + app window, single instance
server.py               Flask API + static hosting
cov.py                  Change-of-value subscriptions for the points on screen
settings.py             User settings: discovered object types, poll interval
bacpro.spec             PyInstaller build definition
build_windows.bat       One-click Windows build
build_linux.sh          One-click Linux build

bacnet/
  constants.py          Object types, property IDs, service codes
  encoding.py           ASHRAE 135 tag encode/decode (app + context tags, NULL)
  client.py             BACnet/IP client: Who-Is, ReadProperty, WriteProperty, BBMD
  simulator.py          Virtual BACnet/IP device with priority arrays + BBMD behaviour
  mstp.py               MS/TP: CRC-16/X.25, frame codec, master state machine, transport
  mstp_sim.py           Loopback MS/TP slave for hardware-free testing

modbus/
  codec.py              RTU CRC-16, MBAP framing, PDU builders/parsers, register formats
  master.py             TCP + RTU transports, read/write, unit-ID scan
  slave.py              Slave core + TCP/RTU servers used by the simulator and tests
  api.py                Flask routes for the Modbus section

static/
  index.html            Console shell
  styles.css            Console design system
  app.js                Vanilla-JS front end (no framework)

tools/make_icon.py      Generates assets/icon.png + icon.ico
tools/screenshots.py    Retakes the README screenshots on loopback (run it with no route out)
installer/bacpro.iss    Inno Setup script (optional Windows installer)
test_protocol.py        31 assertions: IP discover/read/write/relinquish
test_mstp.py            24 assertions: MS/TP frame codec + loopback discover/read/write
test_bbmd.py            13 assertions: foreign-device registration, BDT/FDT, large device
test_modbus.py          54 assertions: codec, CRC, TCP/RTU master-slave, live pymodbus server
test_modbus_api.py      43 assertions: Modbus HTTP API end to end
test_discovery.py       73 assertions: device-instance ranges, socket layout, live scan,
                        host-machine port busy, demo isolation, localised ipconfig
test_ui.py              Console Device IP validator vs. server parser, run under Node
```

Every API route is transport-agnostic. The server resolves a device reference to either an
`(ip, port)` tuple or an MS/TP MAC, then calls the same `read_property` / `write_property`
interface on either client. Adding a transport means implementing one client class, not
touching the UI.

### Tests

```bash
python test_protocol.py     # 32 passed, 0 failed (31 if another program holds UDP 47808)
python test_mstp.py         # 27 passed, 0 failed
python test_bbmd.py         # 23 passed, 0 failed
python test_modbus.py       # 54 passed, 0 failed
python test_modbus_api.py   # 46 passed, 0 failed
python test_discovery.py    # 177 passed, 0 failed
python test_inventory.py    # 70 passed, 0 failed
python test_routing.py      # 75 passed, 0 failed
python test_points.py       # 168 passed, 0 failed
python test_ui.py           # 61 passed, 0 failed (needs Node; skipped without it)
```

Or run everything, legacy scripts and the pytest end-to-end audit suite in `tests/`, with
one command:

```bash
pip install -r requirements.txt     # includes pytest, bacpypes3, pymodbus
python run_tests.py                 # add --quick for the pytest suite only
```

The audit suite (see `docs/audit/TEST_PLAN.md`, `docs/audit/DEFECTS.md`, `docs/audit/TEST_REPORT.md`) covers ASHRAE 135
error decoding against bacpypes3, priority/relinquish safety, Modbus quantity, address,
unit and value limits, MBAP transaction matching, RTU timing and CRC, fuzzing, a 10,000-point
controller, and a headless-Chromium run of the console that tries to bypass every write
confirmation. It runs on loopback simulators only.

The legacy self-checks add up to 729, and the `Tests` workflow (`.github/workflows/tests.yml`) runs
`python run_tests.py` (legacy checks plus the pytest suite, with the browser checks required, not skipped)
on every pull request and push to `main`. Every test file imports `testenv` first,
which points the run at its own temporary data folder (`BACPRO_DATA_DIR`) and deletes it
at exit, so the suite never reads or writes your real inventory, settings or device cache. `test_ui.py` runs the console's Device IP
validator under Node and checks it accepts, refuses and counts exactly what the server
does, so the hint can never promise a scan the server will not run. `test_points.py` covers all nine standard point types end to end and
asserts the speed guarantees directly: a 3,000-object device must load in under ten
seconds, the indexed fallback must do the same, a live sweep must overlap rather than
serialise, and every commandable type must accept a write in under a second while AI, BI
and MSI refuse one. It also walks two deliberately awkward controllers -- one that refuses
ReadPropertyMultiple and one that refuses any request wider than two properties per
object -- and insists every point still has a name, a value, units and a status. It also
builds the site controller profile (297 objects, 135 points) with a 40 ms per-request
latency, both well-behaved and silently dropping inapplicable requests, and requires all
135 points in under five seconds; and it drives a write between two immediate refreshes to
prove the Refresh button re-reads rather than repaints. It also checks the engineering-unit
enumeration (unit 53 is Pa, 95 is no-units, 109 is not in. w.c.), that a status-flags array
in any shape is read and a missing one is *not* "Unknown", that a missed sweep keeps the
last good value, that Refresh with `only_types` touches only those types, that relinquish
clears every occupied priority, that the written badge appears and clears, that the device
cache round-trips without stale values, and that a controller which rejects wide requests is
learned once and pays no rejects on the next sweep. The MS/TP test runs against an in-process loopback slave, so it needs
no serial hardware: real frame encoding, CRC validation, token passing, Who-Is,
ReadProperty, WriteProperty, priority-array readback, and relinquish.

The protocol encoders are checked against independent implementations rather than against
themselves — `bacpypes3` for BVLC headers, ASHRAE 135 tag encoding and WriteProperty
payloads, the reference `bacnet-stack` CRC routines for MS/TP, and `pymodbus` for every
Modbus PDU, the RTU CRC, and a live Modbus TCP server that the master reads and writes
through. If a test passes, an independent stack agrees with our bytes.

### API reference

The API only answers on a loopback host name (`127.0.0.1`, `localhost`, `::1`) and
refuses requests a browser marks as coming from another site (`Sec-Fetch-Site:
cross-site`, or an `Origin` other than bacpro itself). The console, curl and scripts are
unaffected; a web page open in the same browser cannot drive a scan or a write.
`targets` (Device IP) is refused with 400 when the scan would run over MS/TP.

| Method | Route | Purpose |
|---|---|---|
| GET \| POST | `/api/ping` | Heartbeat from the open console; the launcher closes bacpro once no window has called it for a while |
| GET | `/api/status` | Transport, simulator, MS/TP link state |
| GET | `/api/modbus/traffic` | Last transactions as raw hex (`limit` 1–200) |
| POST | `/api/modbus/traffic/clear` | Empty the traffic buffer |
| GET | `/api/interfaces` | Local IPv4 adapters, netmasks and directed broadcast addresses |
| GET | `/api/discover` | Who-Is scan (`transport`, `timeout`, `targets`, `instances`, `iface`: an adapter's address, or `all`; without it, the preferred adapter) |
| POST | `/api/scan/start` | Two-phase scan job, JSON body (same fields); poll `/api/scan/status?id=` |
| GET | `/api/scan/status` | Progress, rows and log of a scan job (`id`) |
| POST | `/api/scan/cancel` | Stop a scan job (`id`); rows already found are kept |
| POST | `/api/devices/recheck` | Re-read the Device object of the listed controllers (`devices`) without a new Who-Is; reads only |
| GET | `/api/inventory` | The saved device registry, with each device's address history |
| GET | `/api/diagnose` | Why a device that answered Who-Is ignores reads (`address`): which routes were tried and what came back |
| GET | `/api/device` | Full object inventory for one device. `stats.list_state` is `unchecked` while the names come from a list saved by an earlier session; `quick=1` returns such a list before its values (`stats.values_pending`) |
| POST | `/api/read` | Read one property (`address`, `object_type`, `instance`, `property`, optional `array_index`, `device_instance`) |
| POST | `/api/cov` | Keep the points on screen (`points`: `[[type, instance], …]`) subscribed and return what changed after `since`; `state` is `off`, `starting`, `on` or `refused` |
| POST | `/api/point/check` | Read one point's name and state labels again and correct the saved list (nothing is written). Answers `changed`, `was` and `point` |
| GET | `/api/priority` | Read a point's 16-slot priority array (`commandable: false`, no array, for a value object that has none) |
| GET | `/api/binary_texts` | Active_Text / Inactive_Text of a binary object (BI, BO, BV) |
| POST | `/api/write` | WriteProperty with priority / relinquish (409 `no_priority_array` until `confirm_no_priority_array: true` on a value object without a priority array) |
| GET | `/api/audit` | Command log: the latest 200 entries, newest first; `unsaved` counts entries the disk refused (in memory only, with `disk_error` saying why) |
| GET | `/api/audit/export` | The whole command log as CSV, oldest first, including entries the disk refused |
| GET \| POST | `/api/settings` | Read or change the settings (a JSON object of keys; a bad BACnet/IP UDP port refuses the whole form). `save_error` says why the settings in use could not be written to disk (they apply until bacpro stops) |
| POST | `/api/settings/reset` | Factory defaults for every setting |
| POST | `/api/cache/clear` | Forget what was learned about devices (`what`: `all`, `memory`, `disk` or `learned`) |
| GET | `/api/mstp/ports` | Enumerate serial ports, with the converter each one is (`refresh=1` re-reads USB driver problems) |
| POST | `/api/mstp/connect` | Open the RS-485 link (`port`, `baud` or `auto`, `mac` or `auto`, `max_master`, `max_info_frames`, `direction`, `join_wait`) |
| POST | `/api/mstp/check` | Test adapter: identify the converter, check its driver and settings, listen to the line (`port`, `baud`, `direction`, `transmit`) |
| POST | `/api/mstp/disconnect` | Close the link |
| GET | `/api/mstp/status` | MS/TP link state, stations heard and statistics |
| POST | `/api/simulator/start` \| `/stop` | Demo network control |
| GET | `/api/bbmd/status` | Foreign-device state + simulator BDT/FDT |
| POST | `/api/bbmd/register` \| `/unregister` | Register as a foreign device |
| GET | `/api/bbmd/bdt` \| `/fdt` | Read a BBMD's tables |
| POST | `/api/bbmd/delete` | Delete one foreign-device entry |
| GET | `/api/modbus/ports` | Enumerate serial ports |
| POST | `/api/modbus/connect` \| `/disconnect` | Open / close a Modbus link |
| GET | `/api/modbus/status` | Connection + simulator state |
| POST | `/api/modbus/scan` | Scan a range of unit IDs (TCP: 1, 4 or 8 connections by Network load; the answer says how many) |
| POST | `/api/modbus/detect` | Find an RTU line's baud rate, parity and stop bits (`serial_port`); listens first and transmits only on a silent line |
| POST | `/api/modbus/read` | Read registers or coils. Optional `format`, `scale`, `offset` (adds `scaled`) and `bit` 0–15 for 16-bit formats (adds `bits`) |
| POST | `/api/modbus/write` | Write registers or coils. Optional `scale`/`offset` (value in engineering units, exact inverse or 400); `dry_run: true` returns the function code and registers without sending; `expect` (the registers from the dry run) makes the server refuse with 409 if what it would send differs |
| POST | `/api/modbus/sim/start` \| `/stop` | Start (loopback only) or stop the built-in slave simulator |
| GET | `/api/modbus/sim/status` \| `/registers` | Simulator state; its register image (`unit`, `start`, `count`) without a protocol round trip |

---

## 12. Troubleshooting

**Nothing found on BACnet/IP**
Check you are on the right VLAN and that UDP 47808 (or the port set in Settings) is not
blocked. Try a directed target
(the device's IP) instead of broadcast. Confirm the device's BACnet/IP is enabled and its
Device Instance is non-zero.

**"Address in use" on launch**
Another program holds UDP 47808 or TCP 5001. Close other BACnet tools, or start bacpro with
`--port 5002`.

**Values don't update**
Live polling is on by default; check the **LIVE** pill in the points toolbar. If a device is
slow, increase the Who-Is timeout and re-scan — some controllers drop reads while busy. If the
status bar reads **Not answering · last values**, the controller has stopped replying. The
table keeps its last values, and each poll sends one cheap probe until the controller
answers again.

A point with a grey **LAST** tag beside its value (shown in italics) was not read in the last
poll. The controller answered the rest of the poll, but this point's request was lost or not
answered in time. The value shown is the last one read, not a live reading. The status bar
counts these as **N points not read**, and the point's drawer says the same. The tag clears
as soon as a poll reads the point again. In `/api/device` such a row carries `"stale": true`.

**Write returns "write access denied"**
The point is an input (AI/BI/MSI), the device is in a locked/handoff state, or your BACnet
client is not in the device's write list. Check the object type first.

**Write succeeds but the value doesn't change**
Something at a higher priority is holding the point. Open the drawer and look at the
priority array — a slot numbered lower than yours is winning. After a write the result
says which priority is in control.

**The priority array shows "?"**
The controller did not answer the Priority_Array read in time, so nobody knows which
slots are in use: a higher priority may be holding the point. The drawer gives the reason
and a **Retry**. A write or relinquish is still possible, and its confirmation says the
array was not read.

**"The settings could not be read" or "The command log could not be read"**
The console could not reach bacpro's service (it stopped, or the laptop slept). The view
says so with a **Retry**; nothing is assumed in the meantime.

**"The settings file could not be read"**
settings.json in the data folder was damaged (a crash part-way through a save, say).
bacpro started on the defaults and kept the damaged file as `settings.json.unreadable`
beside it. Check the settings and save them. A damaged inventory.json is kept the same way,
as `inventory.json.unreadable`.

**MS/TP: connects, then immediately drops**
Usually a MAC conflict or a baud mismatch. Confirm no other master uses your MAC, and that
the trunk baud matches the setting exactly.

**The window opens blank**
The local service may still be starting. Wait a second and refresh. If it persists, run
`bacpro --no-browser` from a terminal and open `http://127.0.0.1:5001` manually to see the
error, or read the log file listed in section 1.

**The app closes as soon as it opens**
On a machine with no Edge or Chrome, bacpro falls back to the default browser and then
relies on a page heartbeat; if the browser never loads the page it exits after
`--idle-timeout` seconds. Run with `--keep-alive` to pin it open.

**Modbus: every unit looks offline**
Wrong unit ID, wrong parity/baud on RTU, or a gateway that needs a small delay between
requests. Try a single read first (holding register 0, quantity 1) and watch the error
message: a timeout means no answer at all, an exception means the slave is there but does
not have that address.

**Modbus: "address already in use" starting the simulator**
Port 5020 is taken (often by a second bacpro instance or another Modbus tool). Change the
listen port in the simulator card.

**BBMD: registration refused**
The BBMD answered with a result code — read it in the toast and the Command log. The usual
cause is a BBMD that only accepts registrations from configured addresses, or a firewall
dropping UDP 47808 to that host. `code 2` (*register foreign device denied*) means the BBMD
policy said no; nothing on the client side can override that.

---

## License and attribution

This repository has no LICENSE file: a licence has not been chosen yet. What the Windows
build bundles, with each component's own licence, is listed in
[docs/audit/LICENSES.md](docs/audit/LICENSES.md).

bacpro is an independent implementation of the BACnet protocol as defined by ASHRAE
Standard 135, and of the Modbus application protocol. BACnet is a registered trademark of
ASHRAE; Modbus is a registered trademark of Schneider Electric USA, Inc. Both names are
used here only to describe the protocols this tool speaks. bacpro is not affiliated with,
endorsed by, or sponsored by ASHRAE, Schneider Electric, or any other organisation.
