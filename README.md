# bacpro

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
9. [Safety](#9-safety)
10. [Architecture](#10-architecture)
11. [Troubleshooting](#11-troubleshooting)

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

---

## 3. Connecting to a building

### BACnet/IP

1. Plug your laptop into the building network (or the BBMD-enabled subnet).
2. Select the **BACnet/IP** tab in the discovery panel.
3. Optionally narrow the scan with **Device ID** — leave it blank to sweep the whole
   network, or give it a single instance (`1001`) or an inclusive range (`1001-1050`,
   `1001..1050` or `1001:1050`). Several selectors can be mixed with commas:
   `1001, 2000-2010, 3003`. bacpro sends one Who-Is per range with the optional
   *device-instance-range* parameters (ASHRAE 135 clause 16.10.1), so a controller
   answers only if its instance falls inside the window. This is the fastest way to
   find one known device on a busy network, and it also works over MS/TP, where the
   range is applied to the I-Am replies. A filter bacpro cannot use exactly as typed is
   refused with the part it could not read (`'abc' is not a device ID or range`), so
   `1001, abc` or `99999999` never turns into a different scan from the one you meant.
   Device IDs run 0 -- 4194302; a range that runs past the top (`1001-9999999`) means "to
   the end".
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

> **UDP port:** bacpro binds to UDP **47808** (the standard BACnet port) for its client
> socket. If another BACnet tool is already running on your laptop, close it first, or
> expect discovery to be one-sided.

### The I-Am decoder (1.2.3)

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

### Speed and the "Loading device…" hang (1.2.4)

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

### The inventory pipeline: two-phase discovery (1.3.0, extended in 1.3.1)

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

### Load speed, write speed, and all nine point types (1.4.0)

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

### Discovery and point loads at site scale (1.8.1)

A system review measured discovery and point loads from one controller up to 250, with slow,
silent and routed devices mixed in. Several of the results were bugs, not slowness, and they
are fixed.

**Silent controllers no longer freeze the app.** Each silent controller held a worker thread
while waiting on another worker from the same pool. About 16 of them starved the pool for
around 30 seconds, and 32 deadlocked it outright. After that, every later scan reported
healthy controllers as unreadable until the app was restarted. Work is now split across pools
that never wait on each other. A scan's device summaries share one 3.5 s budget, and at most
16 run per address at once. Forty silent controllers now cost one budget, not a queue.

**Every controller behind a router can be opened.** The point list, the RTT model, the circuit
breaker and RPM support were all keyed by the router's address. As a result, only the last
controller to answer a Who-Is could be opened, a B-ASC box without RPM demoted its neighbours
to single reads, and one dead controller quarantined all the others. All of these are now
kept per controller. Writes and the priority-array view also name the device they are for.

**An offline controller costs one timeout.** A 300-point controller that went offline after it
was loaded made the next poll take 142 s and send about 4,000 requests. At 3,000 points the
poll never finished. Now a controller counts as silent only after two timed-out requests
*and* two seconds with no reply. After that, each poll sends one probe and keeps the last
values on screen, and the status bar reads **Not answering · last values HH:MM:SS** until the
controller answers again. A timeout no longer shrinks the learned batch size either; that
shrinkage used to make polls seven times slower after the controller came back.

**Late I-Ams are found.** A scan used to end one second after the first reply, whatever the
timeout, so a device behind an MS/TP trunk or a remote BBMD that answered after 1.2 s was
dropped. Now the scan waits for a quiet period of half the timeout (at least 0.35 s, at most
4 s), and only new devices restart that wait. A Device IP scan ends 0.5 s after every named
address has answered. The I-Am receive buffer is raised to 4 MB, so a 250-device reply burst
no longer overflows it.

**Narrow RPM, real max APDU.** A controller that accepts only two or three properties per
object used to be demoted to single reads for the whole session. Now its requests are split
into narrower passes. Requests are also sized from the device's own *Max APDU Length
Accepted* (from its I-Am or its Device object), and learned limits expire after an hour.
Reject-PDU reasons were also read from the wrong byte, so a "too big" reject could be taken
for "not supported"; that is fixed.

| Scenario | Before | After |
|---|---|---|
| Scan with 32 silent and 5 healthy controllers | deadlock; later scans unreadable | 4.6 s; later scans fine |
| Poll a 300-point controller that went offline | 142 s, ~4,000 requests | 2.0 s, 12 requests |
| Poll a 3,000-point controller that went offline | did not finish (> 180 s) | 2.9 s, 12 requests |
| Polls after a brief outage | 7× the requests | unchanged |
| Device IP scan, one controller | 1.0 s | 0.5 s |
| 250 controllers at 50 ms latency | 242–247 found | 250 found, 3 of 3 runs |
| Devices answering after 1.2 s, 3 s timeout | half found | all found |
| Two-properties-per-object controller: open / poll | 8.0 s / 3.1 s, 3,000 requests | 2.0 s / 0.4 s, 32 requests |

Covered by 59 new checks: 40 silent controllers in one scan, late responders, routed
controllers loaded, written and demoted independently, an offline controller and its
recovery, a two-properties-per-object controller, per-device max APDU, and the Reject reason.
44 of them fail against the code before this change; the other 15 pin down behaviour that
already worked, such as plain routed reads, so it cannot regress.

One trade-off: a broadcast scan of a small, fast site with the default 3 s timeout now takes
about 1.5 s instead of 1.0 s, because the scan has to wait out the quiet period. Raise the
timeout for sites whose devices answer slowly. A device that answers later than half the
timeout can still be missed.

### Scan a controller by its IP address, back in the main bar (1.8.1)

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
`192.168.1.0/24` all work; a single address or a range takes an optional `:port`. Expansion is capped at 1,024 addresses
so a typo cannot become a sweep of a /8.

**Typos are caught, not broadcast.** A live hint under the box says what the scan is about to
do ("Asks only this address, plus anything routed behind it"). An invalid entry turns the box
red, the Scan button refuses with a clear message, and the server rejects it as well — a
mistyped IP never silently turns into a full-site broadcast.

Covered by 16 new checks, including live scans against a plain controller and a router with
an ARCNET segment behind it, IP combined with Device ID, and an address where nothing
answers.

### Faster on every controller, and a scan that stays out of the way (1.8.0)

This release is mostly about time. A first load of a controller is now several times quicker,
a controller that does not implement ReadPropertyMultiple is *thirty* times quicker, and a scan
no longer drops you inside a controller you did not choose.

#### A scan always lands on Discovered devices

Opening the first controller automatically was a convenience on a three-device demo and a
nuisance on a real site: the first device to answer is rarely the one you want, and reading its
points costs real time before you have even seen the network. The behaviour is now fixed rather
than optional — a scan finishes on the architecture view, nothing is read from any controller,
and the **Jump to controller** list is there when you want to move. The old
"open the first controller after a scan" setting has been retired.

#### A way back, right where you need it

With a controller open, the sidebar now carries an **All devices** button above the device
filter, with a count of everything the scan found. It returns to the architecture view the same
way the breadcrumb does, and it disappears on the summary page itself, because there is nowhere
to go back to.

#### Device ID is a column, not a subtitle

The controller inventory table gained a dedicated **Device ID** column. Sorting a site by
instance number, or reading one off to quote in a commissioning sheet, no longer means
squinting at the small grey number under the controller name.

#### The measurements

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

### Gutters, honest obscure points, and a quieter sidebar (1.7.1)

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

### The discovered-devices summary, and a console that reads at a glance (1.7.0)

A scan used to drop you straight into whichever controller answered first. That is the wrong
default on a site with a dozen controllers and a hundred VAVs behind them: you cannot see the
shape of the network, and the first thing bacpro does is spend a minute reading points you did
not ask for. This release puts an architecture view between the scan and the controller.

#### Discovery now lands on a summary, not a controller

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

#### It costs nothing on the wire

The summary is built entirely from the I-Am and the device-object read that discovery already
performed. No point data is requested until you open a controller, so landing on the summary
is instant and does not add a single packet. `applyScan()` re-renders the tree as I-Ams arrive,
so the page fills in live during the scan rather than appearing at the end.

#### Forwards and backwards, like a browser

Selecting a controller pushes a history entry (`#device-1001`), and the breadcrumb grows an
**‹ All devices** button. The browser's back and forward buttons walk between the summary
and the controllers you were reading, `Escape` steps back one level (closing the point drawer
first if it is open), and a deep link to `#device-<instance>` reopens that controller after a
reload. Nothing is a dead end.

#### The rest of the polish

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

### Routed (ARCNET) discovery and a UI that gets out of the way (1.6.0)

Automated Logic and other site controllers are frequently not on the IP network at all: they
sit on an ARCNET or MS/TP segment behind a BACnet router. This release makes those devices
discoverable and writable, and reworks the console shell so the connection panel is only
present when it is useful.

#### Why ARCNET devices were invisible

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

#### Routes are keyed by device, not by address

Every device behind one router answers from the router's own IP and port. Keying the learned
route table on `(host, port)` alone meant the last I-Am won and every read went to the wrong
MAC — which surfaces as "answered Who-Is but not ReadProperty". Routes are now keyed on
`(host, port, device_instance)`, with a newest-first fallback for callers that only know the
address.

#### What the device list shows

A routed device carries its network number and remote MAC, so the row reads
`via router, net 100, MAC 05` instead of pretending to be an IP device. The sidebar has a
**Routed networks** field for naming segments directly, and the global broadcast is on by
default.

#### The sidebar is a tool, not furniture

The connection panel now appears only on the two views that connect to something: **Devices**
shows the BACnet panel, **Modbus** shows the Modbus panel, and Alarms, Command, Network and
Settings get the full width. The panel can be collapsed to a 20 px tab, dragged between 240
and 560 px, and trimmed field by field through the sliders button. All of it is remembered in
`localStorage`, so the console opens the way it was left. Double-clicking the drag handle
resets the width.

#### A real settings suite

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

### Load speed, units, priorities and the points bar (1.5.0)

This release is mostly about the two things an operator notices first: how long a big
controller takes to open, and whether the numbers on screen are the numbers the controller
is actually running on.

#### Load speed: size the request from the reply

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

#### Engineering units are the BACnet enumeration

Units were rendered from a hand-written table of about fifty entries, and it was wrong in
dozens of places. Unit 53 (pascals) was not in it at all, which is why a static-pressure
point showed `unit 53`; 109 was labelled `in. w.c.` when the standard says `currency5`; 95
is `no-units`. `bacnet/units.py` now carries the full standard enumeration — 416 entries,
ids 0–254 and 47808–47981 — generated from the authoritative `bacpypes3` table, and
`unit_label()` is the only way the rest of the code turns an id into text. An id that is
genuinely not in the standard still says `unit N` rather than pretending.

#### Intermittent "Unknown" points

A point occasionally flipped to *Unknown* until the device was reloaded. Two causes: a
status-flags array that arrived as a tuple, a dict or a short list was treated as an error,
and a property that did not come back at all blanked the row instead of leaving it alone.
`status_from_flags()` now accepts all of those shapes and returns `None` — not "Unknown" —
when the device did not answer, and `read_live_batch()` keeps the last good value, status and
units when a sweep comes back empty. One lost datagram is no longer visible to the operator.

#### Present value is the highest priority

The drawer's large value was the raw `present-value` from the last poll, which could lag the
priority array. It is now derived by `controlDisplay()` from the lowest occupied priority
slot, so the sidebar can never disagree with the array beneath it. The main table shows the
controller's own `present-value`, which is the same thing by definition.

#### Written-by-bacpro badge

Any point the operator has written this session is flagged in the table with a small amber
`WRITTEN` pill next to its name, with the priority and time in the tooltip. The server keeps
the record in `WRITTEN` and stamps it onto every load, so a poll can never clear it; a
relinquish removes it.

#### Relinquish clears every priority

Relinquishing a point used to write NULL to the one priority the operator had selected,
leaving a value held by the control program at another priority still driving the point.
bacpro now reads the priority array, collects every occupied slot, and writes NULL to each,
reporting the cleared slots in the toast and the audit log.

#### Refresh is scoped to the selected type

Pressing Refresh on the Analog tab re-reads only analog points. The rest of the table keeps
the values it already had, which matters on a slow MS/TP link where re-reading ninety binary
values for no reason is the difference between a snappy button and a sluggish one. The
`/api/device` endpoint takes a `types` parameter and `load_device(..., only_types=[...])`
does the rest.

#### Filter and sort on the points bar

The points bar gained an exact object-type dropdown (AI, AO, AV, BI, BO, BV, MSI, MSO, MSV
— only the types the device actually has) and a sort dropdown for type, instance, point
name, present value and status. The column headers are clickable too, and sort direction
toggles on a second click. Both work with the virtualised table, so a 3,000-point device
sorts in the same time as a 40-point one.

#### The alarm banner is gone

The red banner across the top of the points view duplicated the alarm count already in the
stat tiles and the rail badge. It has been removed; the rail badge and the Alarms view remain.

### Load speed on a real site controller, Refresh, and Settings (1.4.2)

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

### Blank point names, values and units (1.4.1)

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

### Windows Firewall

On Windows the first bind to UDP 47808 usually raises a prompt. If it was dismissed, or
the machine is on a domain policy, inbound UDP 47808 is dropped silently and the symptom
is indistinguishable from "there are no devices" — ping still works. bacpro handles this
at both ends: the installer adds an inbound and outbound rule for UDP 47808 on all
profiles, and at run time `bacnet/firewall.py` checks for the rule and reports it in
`/api/status` so the condition is visible instead of mysterious.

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
live values. Every stage uses **ReadPropertyMultiple** (Clause 15.7) first, because one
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
array in the drawer, with the active slot highlighted.

| Priority | Typical use |
|---|---|
| 1–2 | Life safety / fire override |
| 3 | Critical interlock |
| 4–7 | Energy / demand limiting |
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

The drawer keeps polling the point every four seconds so the live value, status flags and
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

### What you can and cannot write

| Object type | Writable in bacpro |
|---|---|
| AO, AV, BO, BV, MSO, MSV | Yes — commandable |
| AI, BI, MSI | No — inputs are read-only; the device returns *write access denied* |
| Device object | Read-only properties only |

bacpro surfaces the device's own error text (`write access denied`, `value out of range`,
`invalid priority`, `unknown property`) rather than a generic failure, so you know whether
the problem is permissions, range, or addressing.

---

## 5. MS/TP over RS-485

BACnet MS/TP is the two-wire RS-485 field bus used by VAVs, fan coils, and unitary
controllers. bacpro implements the MS/TP master node of ASHRAE 135 clause 9 — frame
format and CRCs exactly as Annex G specifies them, the receive state machine, token
passing, Poll For Master, Reply Postponed, and every master-node state — so a USB-to-RS-485
converter on your laptop becomes a well-behaved MS/TP station that joins a live trunk
without disturbing it.

### Supported USB to RS-485 converters

Every USB to RS-485 converter is a USB UART chip behind an RS-485 transceiver, and the chip
decides what matters: the driver, how long received bytes are held before the PC sees them,
and which baud rates it can generate. bacpro identifies the chip from the converter's USB
IDs and descriptor strings, lists it by name, budgets its timing for that chip, and tells
you what to do when it is not working.

| Converter / chip | Driver | Receive latency | Notes |
|---|---|---|---|
| **NOVUS USB-i485** (FTDI) | FTDI VCP (Windows Update); Linux `ftdi_sio`; macOS built in | 16 ms default, set to 1 ms | Automatic direction. See below |
| **Carrier / ALC USB Link (USB-L)** (Silicon Labs CP210x) | CP210x VCP (installed with i-Vu / WebCTRL, Windows Update or silabs.com); Linux `cp210x` | about 2 ms | Local Access port at 115200. See below |
| Any **FTDI** converter (FT232R, FT-X, FT2232/4232, FT232H), B&B / Advantech, Sealevel, Elsner | as NOVUS | 16 ms default, set to 1 ms | Counterfeit chips (product ID 0000) are flagged |
| **Silicon Labs CP210x** (CP2102/4/5/8, CP2102N) | as USB-L | about 2 ms | |
| **WCH CH340 / CH341 / CH343 / CH9102** | WCH CH341SER (Windows Update); Linux `ch341` / `cdc_acm` | about 4 ms | On Ubuntu `brltty` grabs CH340s: bacpro says so |
| **Prolific PL2303** | Prolific driver | about 2 ms | Old / counterfeit chips are refused by the current Windows driver (code 10); some round 76800 |
| **MaxLinear / Exar XR21V14xx** | MaxLinear driver; Linux `xr_serial` | about 1 ms | |
| **Moxa UPort** | Moxa driver | about 2 ms | Set the port to RS-485 2-wire in the Moxa utility |
| USB CDC serial (MCP2200, ttyACM) | built in | about 1 ms | |
| Built-in COM / ttyS ports | built in | — | Need an external RS-485 transceiver |

* **A converter with no driver** never appears as a serial port at all. bacpro looks past
  the port list at the USB bus — Windows Device Manager's problem codes, Linux sysfs — and
  shows, above the port list, *which* converter is plugged in and what is wrong: *no driver
  installed (code 28)*, *disabled (code 22)*, *driver refused to start (code 10 — on a
  PL2303 the phased-out-chip message)*, *Linux has no `cp210x` driver bound (`sudo modprobe
  cp210x`)*, *claimed by `brltty`* (`sudo apt remove brltty`), and so on.
* **Direction control.** Almost every converter (all those above) switches its transmitter
  on and off by itself. For the rare one that needs the PC to drive RTS, set **Direction**
  next to Max Master to *RTS = send* or *RTS low = send*: bacpro then uses the Linux
  kernel's RS-485 mode where the driver offers it, and otherwise raises RTS for each frame
  and drops it the moment the last bit has left. Leave it on **Automatic** otherwise.
* **Test adapter** (next to Connect) checks a converter end to end and gives a verdict with
  the reason and the fix — see [Test adapter](#test-adapter).

### The NOVUS USB-i485

bacpro is tested against the behaviour of the **NOVUS USB-i485**.

* **What it is.** A USB-to-RS-485 converter built on an FTDI USB UART, with *automatic
  direction control* in 2-wire (half-duplex) mode: it switches its driver on while the PC
  transmits and off afterwards, so there is no RTS setting to get right. Its 300 bps –
  250 kbps range covers every MS/TP baud rate (9600 – 115200).
* **Drivers.** Windows: the FTDI VCP driver, normally installed by Windows Update the first
  time the converter is plugged in (otherwise from NOVUS or FTDI); it appears as
  *USB Serial Port (COMn)*. Linux: the kernel's `ftdi_sio` driver, port `/dev/ttyUSB0`.
  macOS: the built-in FTDI driver, port `/dev/cu.usbserial-…`. No vendor software is
  needed.
* **In bacpro.** The port list shows NOVUS and FTDI converters first and labels them
  (*/dev/ttyUSB0 — NOVUS USB-i485*). A unit whose USB descriptor carries FTDI's default
  strings is listed as *FTDI FT232R* — the same hardware. Press the ⟳ button next to the
  list after plugging the converter in.

#### Wiring

```
   NOVUS USB-i485                        MS/TP trunk (daisy chain)
   ┌──────────────┐                    ┌───────────────┐
   │ D1  (+)      │ ───────────────────┤ + / A / Net+  ├──── + device 2 ...
   │ D0  (−)      │ ───────────────────┤ − / B / Net−  ├──── −
   │ GND          │ ───────────────────┤ REF / shield  ├──── REF
   └──────────────┘                    └───────────────┘
```

* **D1 to the trunk's +, D0 to −, GND to the trunk's signal reference** (or the shield
  drain, at one point only). The terminal names and any 2-wire / 4-wire mode selector differ
  between hardware revisions: follow the diagram printed on your converter's label. MS/TP
  needs **2-wire half-duplex**.
* **Polarity.** BACnet controllers label the pair `+/−`, `A/B` or `Net+/Net−`, and vendors
  disagree about which of A and B is +. If bacpro reports *"Bytes are arriving but no valid
  MS/TP frame has been decoded"* at the right baud rate, swap D1 and D0.
* **Termination: 120 Ω at the two physical ends of the trunk only.** The USB-i485 carries a
  120 Ω terminator that is switched in by a jumper or a terminal link (marked RT on most
  revisions — see the label). Enable it only if the laptop really is at an end of the
  trunk; clipped on at a controller in the middle, leave it off.
* **Bias.** The segment needs fail-safe bias in one place, usually a controller or the
  router. An unbiased, idle line produces noise that bacpro reports as an unreadable line.
* **Cable.** Shielded twisted pair, 24 AWG or heavier, as a daisy chain with short stubs.

#### The latency timer (the setting that matters most)

FTDI converters hold received bytes for up to their **latency timer** — 16 ms by default —
before passing them to the PC. MS/TP gives a station 20 ms to answer a Poll For Master or
start using the token, so at 16 ms a laptop may never be admitted to the ring.

* **Linux:** nothing to do. bacpro sets the port's low-latency mode when it opens it (no
  root needed) and reads the result back from sysfs. To make it permanent for every program,
  add a udev rule:
  `ACTION=="add", SUBSYSTEM=="usb-serial", DRIVER=="ftdi_sio", ATTR{latency_timer}="1"`.
  If opening the port fails with *Permission denied*, add yourself to the serial group and
  log in again: `sudo usermod -aG dialout $USER` (Arch: `uucp`).
* **Windows:** set it once per converter: **Device Manager → Ports (COM & LPT) → USB Serial
  Port (COMn) → Properties → Port Settings → Advanced → Latency Timer (msec) = 1**, then
  OK and reconnect in bacpro. bacpro reads the driver's setting and shows a warning with
  these steps while it is above 2 ms.

bacpro also stretches its own waits by the adapter latency it detects, and reports Poll For
Master frames it answered too late, so a slow adapter is diagnosed rather than silently
failing.

### The Carrier / ALC USB Link (USB-L)

The **USB Link** (Carrier part *USB-L*, from Automated Logic) is the service cable for
Carrier and ALC controllers: a USB to RS-485 converter on a **Silicon Labs CP210x** chip
with a cable for the controller's **Local Access** port. bacpro recognises it by its USB
descriptor (*Carrier / ALC USB Link (USB-L)*); a USB Link whose descriptor carries only the
Silicon Labs defaults is listed as *Silicon Labs CP2102 / CP2104*, with a note that it may
be a USB Link.

* **Driver.** The Silicon Labs CP210x VCP driver, installed with i-Vu / WebCTRL v5 and
  later, by Windows Update, or from silabs.com. It appears as *Silicon Labs CP210x USB to
  UART Bridge (COMn)*. Linux: the kernel's `cp210x` driver; macOS 10.15 and later: built in.
  CP210x chips have no latency timer to set and answer within about 2 ms.
* **Baud.** The Local Access port runs at **115200**. Choosing the USB Link sets the baud
  to 115200, and Auto-detect tries 115200 first on it (and on any CP210x).
* **Connect the cable to the controller's Local Access port**, then Connect to bus (or
  Test adapter first). The controller and anything it routes to appear in a Scan.
* **Polarity and grounding — read this before plugging in.** Carrier warns that if the
  laptop is earthed through its AC adapter and the controller's power is wired with the
  opposite polarity, the USB Link *and the controller can be damaged*. Run the laptop on
  battery, or put a USB isolator between the laptop and the USB Link.
* **Some controllers turn the Local Access port off while their MS/TP port is
  connected** (for example the ALC M0320 family). If the Local Access line is silent,
  unplug the controller's MS/TP connector and cycle its power.
* **What it cannot do.** Newer ALC / Carrier controllers (OptiFlex, TruVu, XT-LB) have an
  Ethernet or USB service port instead of an RS-485 Local Access port: connect to those over
  BACnet/IP. An **ARC156** trunk is ARCNET, not MS/TP, and no UART converter can read it:
  read those devices through their router over BACnet/IP (see routed discovery). On an
  ARC156 trunk bacpro reports *bytes arrive but none decode* and says this.
* **On an MS/TP trunk** the USB Link works like any converter: wire it to the trunk and
  use the trunk's baud rate.

The USB Link's Local Access protocol is not published. bacpro speaks BACnet MS/TP, and the
**Test adapter** check tells you plainly whether MS/TP frames are present on the line it
is connected to.

### Test adapter

**Test adapter** checks the selected converter and reports, in order:

1. **Identified** — which converter and chip it is, its driver, and known problems
   (a counterfeit FTDI chip — product ID 0000 — fails the test).
2. **Driver** — whether the operating system has a working driver for it; a missing port
   is explained by the converter's Device Manager / sysfs problem.
3. **Port opens** — or why not: in use by another program, held by Modbus RTU in bacpro,
   permission denied (with the `dialout` fix), unplugged.
4. **Baud rates** — that the chip accepts every MS/TP rate.
5. **Latency** — the receive latency; an FTDI latency timer above 2 ms is flagged with the
   Device Manager steps.
6. **Line** — it *listens* (at every MS/TP rate, the USB Link's 115200 first, when baud is
   Auto): valid MS/TP frames and the stations heard (pass), a share of corrupted frames
   (warning: termination / bias), bytes that never decode (fail: swap the wires, wrong
   baud, or an ARC156 trunk), or silence (warning, with the wiring checklist).
7. **Transmit** — only when the line is silent, so a working trunk is never disturbed: four
   idle bytes are sent and, if the converter echoes, the echo is compared (pass when they
   match). Most converters do not echo; that is reported as normal.

The verdict is **Working**, **Working, with warnings** or **Not working**, with the reason
and the fix. While bacpro is connected to the bus, the test checks the live link instead:
being admitted to the token ring proves the converter transmits and receives.

### Settings in bacpro

| Setting | Recommended | Notes |
|---|---|---|
| **Serial port** | your converter | Named converters (NOVUS, USB Link) are listed first, then every other USB converter by chip |
| **Baud** | **Auto-detect** or the trunk's rate | Auto-detect only *listens*, at each MS/TP rate in turn, and picks the one that carries valid frames. 38400 and 76800 are the most common |
| **Our MAC** | **auto** | bacpro listens to the trunk, maps the token ring and takes the free address the ring will poll soonest (see below). Or type 0 – 127 |
| **Max Master** | **127** | The highest address bacpro polls. Must be at least bacpro's own MAC |
| **Direction** | **Automatic** | Only for a converter that needs the PC to drive RTS |

Press **Connect to bus**. bacpro then:

1. listens without transmitting -- with **auto** MAC it maps the ring and picks its
   address here; with a typed MAC it listens for a second so a clash with another
   station's MAC shows up before bacpro has sent anything;
2. waits for an existing master to poll its MAC with Poll For Master, answers, and is
   passed the token; on a trunk with no other master it becomes the *sole master*;
3. reports **In token ring** (or **Sole master**) with the number of other masters, the
   token rotation time and how long joining took.

#### Why auto MAC joins in a second or two

A master counts 50 token passes, then *sweeps* the empty addresses between itself and the
next master -- one Poll For Master per token visit -- and starts counting again (clause
9.5.6.6). An address is therefore polled once per cycle, and on a trunk whose controllers
sit at contiguous addresses (1, 2, 3, ...) the one gap after the last controller is
100-plus addresses wide: a typed MAC in the middle of it can wait a whole sweep, tens of
seconds on a busy 9600-baud trunk. **auto** listens until it has seen a full token
rotation, then takes either the address the sweep in progress reaches just after bacpro
can answer, or the address the next sweep starts with -- never an address any station was
heard from, slaves included, and never above Max Master. The status shows which MAC was
chosen and why, and the expected join time. On a simulated trunk of controllers at 1, 2,
3 bacpro joins in 0.8 s with auto, against 3 -- 6 s with MAC 4 or 60 typed in.

Some masters (bacnet-stack among them) sweep their whole gap in **one** hold of the token
rather than one poll per visit, so a few seconds of listening may hear nothing but that
sweep and no token at all. auto still follows the sweep and takes the address just ahead
of it.

Joining is only half the cost. A master that has just joined does not know its next
station: it polls the addresses after its own, one by one, until a master answers (clause
9.5.6.5), and holds the token while it does, so the whole trunk waits. Joining right after
the highest master means polling all the way round to the lowest, about 3 s with 4
controllers. auto ranks every candidate by expected join time **plus** this search, so on a
trunk of 2, 3, 7, 12 it takes 4 (3 polls to find 7), not 13 (117 polls to find 2).
Against four bacnet-stack controllers bacpro joined in 0.5 s at 9600 -- 76800 baud.

Then run a **Scan** exactly as with IP. MS/TP requests carry at most 480 octets and never
ask for segmented replies, as clause 9 requires.

### Devices behind a router on the trunk (ALC Local Access, ARC156, other networks)

The Who-Is goes out as a **global broadcast** (DNET 0xFFFF), as it does on BACnet/IP (the
*Global broadcast* scan setting turns it off for both). The controllers on the trunk
answer it as usual, and every BACnet router on the trunk forwards it to its other
networks, so a controller whose Local Access port routes to the ARC156 or MS/TP network it
sits on, or a BACnet/IP router on the trunk, brings back the devices behind it. They are
listed with their **network number** and remote address, *via router* MS/TP MAC n; their
points load and write like any other device: bacpro sends each request to the router's
MAC with the device's network and address, waits out the router's Reply Postponed, and
matches the reply. A device-ID range in the scan goes into the Who-Is itself, so on a big
site only the devices asked for answer. The Network view marks routers and the networks
behind them.

### bacpro never disrupts a working trunk

* **MAC clash:** if bacpro hears a frame sent from its own MAC, or a Token addressed to its
  MAC before any master has polled it, another device owns that address. bacpro stops
  transmitting at once, shows **MAC n already in use**, and suggests a free address.
* **Wrong baud rate or swapped wires:** if bytes arrive but no frame decodes, bacpro stays
  silent (**Unreadable line**) instead of adding its own frames at the wrong speed, and says
  why.
* **Idle sole master:** when bacpro holds the token alone and has nothing to send, it falls
  silent for longer than every station's token-recovery slot every few seconds, so
  controllers that power up later always get to start their own ring.
* **Echo:** converters that hear their own transmission are detected and the echo is
  filtered.
* **Reply Postponed** from slow controllers is honoured: the token is released and the reply
  collected when the controller next holds it.
* **Unplugged USB cable:** requests fail at once with a clear message, and bacpro reopens
  the same converter (found by its USB serial number, even if it comes back as a different
  port name) and rejoins the ring automatically.
* **One adapter, one protocol:** a port open for MS/TP cannot also be opened for Modbus RTU
  in another tab, and vice versa.

### Network view

The **Network** view shows the link: adapter and latency timer, link state, tokens received
and passed, token rotation, next station, frames, CRC errors, frame aborts, reply timeouts,
Reply Postponed count and echo detection, plus every station heard on the trunk with its
role, the station it passes the token to, and its device instance once it has answered a
Who-Is. **CRC errors climbing** almost always means wiring, termination or bias.

### Troubleshooting MS/TP

| What bacpro says | Likely cause and fix |
|---|---|
| *Nothing has been heard on the RS-485 trunk* | Wiring (D1/D0/GND), controllers unpowered, or the converter not in 2-wire mode |
| *Bytes are arriving but no valid MS/TP frame* / **Unreadable line** | Wrong baud rate (use Auto-detect) or D1/D0 swapped |
| *Masters … are passing the token, but none has polled MAC n* | The controllers' Max_Master is below bacpro's MAC, or the gap is large: use the suggested MAC |
| *MAC n was polled but never received the token* | The reply arrives too late: set the latency timer to 1 ms |
| **MAC n already in use** | Another device has that address: disconnect and use the suggested MAC |
| *The adapter latency timer is 16 ms* | Windows: Device Manager → Port Settings → Advanced → Latency Timer = 1 |
| *corrupted frames against … good ones* | Termination (two ends only), bias, shield and reference |
| *… is in use by another program* | Close the other serial tool (or the Modbus RTU connection in bacpro) |
| *Permission denied opening /dev/ttyUSB0* | Linux: `sudo usermod -aG dialout $USER`, then log in again |
| **Adapter lost — reconnecting** | USB cable unplugged or the converter reset; bacpro reconnects by itself |
| Works on the bench, fails on site | Missing bias/termination, or the cable too long for the baud rate |
| *… is plugged in but … has no driver installed* | Install the driver named in the message, unplug and replug the converter, press ⟳ |
| *… has a driver problem (code 10)* on a PL2303 | Old or counterfeit chip refused by the current driver: use an FTDI or CP210x converter |
| *counterfeit FTDI chip* | Product ID 0000: replace the converter |
| *claimed by brltty* (Linux) | `sudo apt remove brltty`, then replug |
| USB Link: *nothing has been heard* on Local Access | Baud 115200; the controller may disable Local Access while its MS/TP port is connected |
| *bytes arrive but none decode* on an ALC trunk | It is ARC156 (ARCNET), not MS/TP: use BACnet/IP through the router |
| *…stopped responding: it was unplugged or lost power* | USB cable or hub; bacpro reopens the converter by itself (MS/TP and Modbus RTU), under a new port name if need be |
| *…the driver reports the device is not working* (Windows) | Counterfeit PL2303/FTDI chip or a broken driver: another USB socket, reinstall the driver, or another converter |
| *…stopped answering its driver ("semaphore timeout")* (Windows) | Unplug for five seconds; avoid unpowered hubs and long USB extensions |
| *The driver for COMn refused 76800 baud* | The chip cannot make that speed (older PL2303 / CH340): another baud rate or an FTDI / CP210x converter |
| *…the FTDI driver is set not to create a COM port ("Load VCP" is off)* | Device Manager → USB Serial Converter → Properties → Advanced → tick Load VCP, replug |
| *…bound to the WinUSB driver, so it has no COM port* | Zadig or a firmware tool replaced the driver: Update driver → pick the vendor's COM-port driver |

---

## 6. Modbus master

The **Modbus** rail button opens a Radzio-style master that talks to PLCs, VFDs, meters,
valve actuators and anything else speaking Modbus TCP or Modbus RTU over RS-485.

### Connect

Pick **Modbus TCP** (host + port, default 502) or **RTU · RS-485** (COM port, baud,
parity). The unit ID and timeout live in the same bar. *Connect* opens the link and keeps
it open; every subsequent read and write reuses it, exactly like a bench master. RTU uses
the same USB→RS-485 converter as the MS/TP section (the NOVUS USB-i485 works as is) —
D1/+ to +, D0/− to −, GND to reference, 120 Ω at both ends — and the same port handling:
the FTDI latency timer is lowered on Linux, a converter that echoes its own request is
detected, and a port already open for MS/TP is refused with a clear message. Framing is
8N1, 8E1, 8O1 or **8N2** (the Modbus specification's choice when there is no parity;
some meters and drives insist on it).

If the converter is unplugged, or its driver resets, the next request says so in plain
words and every following request tries to reopen it -- under its new name if the
operating system gave it one (matched by the converter's USB serial number) -- so a
replugged converter just carries on. A unit sweep stops with that message instead of
reporting every unit absent.

### Find line settings

The slowest part of Modbus RTU on site is guessing the baud rate and parity. **Find line
settings** (RTU, under Connect) finds them and fills the form:

1. **It listens first.** If another master -- a BMS controller, a PLC -- is polling the
   trunk, bacpro must not talk: two masters corrupt each other's frames. It listens at
   each common speed and parity for CRC-valid Modbus frames and reports the settings and
   the unit IDs that master polls, without sending a byte. An MS/TP trunk, swapped wires
   or noise are reported as such, also without sending.
2. **On a silent line it probes** the unit ID in the form (or up to ten, e.g. `1-5`) with a
   one-register read at 16 common settings, most common first: 9600 and 19200 8N1/8E1,
   38400, 115200, 8N2, 4800, 57600, odd parity, 2400. Any CRC-valid answer -- data or a
   Modbus exception -- proves the settings. A typical find takes 1--2 s; a unit that never
   answers is reported after about 5 s with what to check (unit ID, A/B swapped,
   termination, power).

Stop bits cannot be heard (a receiver set to one stop bit reads two as well), so listening
reports 1. Even and odd parity read the same on most drivers; listening then reports even,
the Modbus default, and says so.

### What is online

**Unit scan** walks a range of unit IDs (1–247). Each unit gets one pipelined burst on a
single TCP connection — Read Device Identification (FC 43/14), holding registers, input
registers and coils — with the replies matched back by MBAP transaction id. A unit
therefore costs one round trip rather than four, and a unit that is not there costs one
timeout rather than four. Results show the unit ID, its vendor, product code and revision
where the slave supports FC 43/14, the round-trip time, and its status. Exception codes are
read as meaning, not as failure: `0x0B` *gateway target failed to respond* means the unit
is absent, `0x0A` *gateway path unavailable* is a gateway fault, and `0x06` *slave busy*
means the unit exists and should be retried later. All 247 IDs sweep in about two seconds
at 32-way concurrency. RTU sweeps are sequential, because the bus is, and each absent
unit costs the sweep's own short timeout (0.3 s) once -- not the connection's read
timeout twice -- so units 1 -- 247 on RS-485 take about 80 s instead of many minutes.
Read Device Identification (FC 43) is read whole over RTU, and unit 0 writes go out as a
broadcast that waits for no reply, as the RTU specification says.

### Registers

The viewer reads 1–125 registers or coils at a time from any of the four tables:

| Table | Function | Address range |
|---|---|---|
| Holding registers | 03 | 0–65535 (40001– in Modicon notation) |
| Input registers | 04 | 0–65535 (30001–) |
| Coils | 01 | 0–65535 (00001–) |
| Discrete inputs | 02 | 0–65535 (10001–) |

Each row shows the address, the raw register word(s), hex, and a decoded value. **Format**
changes the decoding without another read: unsigned/signed 16-bit, unsigned/signed 32-bit,
32-bit float, hex, binary, ASCII, and both word orders for 32-bit values. 32-bit formats
consume two registers and the second row is marked as a continuation, so a float spread
across 40001/40002 reads as one number.

### Writing

Write a single register (06), a block of registers (16), a single coil (05), or a block of
coils (15). Values are entered in the same format as the viewer, so typing `21.5` with
*float* selected writes the correct two words. Every write is echoed in the **Command** log
with the target, address, value and result, and Modbus exceptions are surfaced in plain
English (*illegal data value*, *server device failure*, and so on) rather than as a timeout.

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
  automatically every half TTL (at least every 10 s), so a long commissioning session keeps
  working and one lost renewal still leaves a second try before the BBMD's TTL + 30 s runs
  out. A renewal that fails is shown on the card ("Renewal … failing", with the seconds
  left before the BBMD drops this PC); if the link stays down, the registration expires on
  its own and the BBMD forgets you.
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

**Register automatically.** In **Settings, Routing & BBMD**, save the BBMD address and turn
on *Register as a foreign device automatically*. Every BACnet/IP scan then registers with
that BBMD first if this PC is not already registered there, and the scan log says so. If
the BBMD does not answer, the scan carries on without it and says why, and bacpro waits a
minute before trying that BBMD again so the scans stay fast.

**Leaving.** When bacpro exits (window closed, Ctrl+C, or a terminate request from a
service manager) it unregisters from the BBMD, so the BBMD stops forwarding its subnet's
broadcasts to this PC at once instead of for the rest of the TTL. It also leaves the MS/TP
ring and closes any Modbus link, so the serial port is free for the next program.

The **demo network** acts as a BBMD too: register against `127.0.0.1:47809` and you can
watch the BDT/FDT fill in and a Who-Is travel the whole foreign-device path on one machine.

---

## 8. The interface

bacpro uses a fixed three-pane console layout:

* **Left icon rail** — Devices, Alarms, Command (audit log), Modbus, Network, Settings.
* **Station tree** — every discovered device, grouped by transport, with instance numbers.
* **Alarm banner** — a red strip across the top when any point is in alarm, with a jump link.
* **Points table** — object badge, instance, name, description, present value, units,
  sparkline trend, and status. Filter chips for All / Analog / Binary / Multistate /
  Alarms / Overridden / Commandable, plus free-text search.
* **Device header** — object count, alarms, faults, and overridden count as stat tiles.
* **Modbus traffic** — a hex log of every request and response, with timings.
* **Point drawer** — full point detail, priority array, and command panel.
* **Status bar** — transport, port, device count, poll state, last update time.
* **Modbus view** — connection bar, unit scan, register viewer/writer, slave simulator.
* **Network view** — transport and MS/TP statistics, plus the BBMD / foreign-device card.
* **Settings view** — which object types are discovered, and the poll interval.

Values are polled every 4 seconds (configurable in Settings) and patched into the table in
place, so the screen stays live without flicker. **Refresh** re-reads every point value for
the open device immediately. **CSV** exports the currently filtered table.

**Polling never rebuilds the page.** That is a deliberate rule, applied everywhere: the
point table updates cell by cell, the drawer updates only its read-only parts, the device
info tab refreshes its values in place, the station list only re-renders when a device
appears or disappears, and the Network view carries your BBMD entry across its own
refresh. Nothing you have typed or selected — a search term, a filter chip, the active
tab, a scroll position, a half-entered command or BBMD address — is ever thrown away by a
background refresh.

---

## 9. Safety

**Read this before pointing bacpro at a live building.**

Writing to a BACnet point changes real equipment. A command to a supply fan, valve, or
damper affects the physical plant and the people in the building.

* **Use priority 8 for manual commands.** Higher priorities (1–3) are usually reserved for
  life-safety and critical interlocks; writing there can override protective logic.
* **Always relinquish when you are done.** A forgotten override at priority 8 will hold a
  valve or fan at your value indefinitely, regardless of schedule.
* **Check the point before you write it.** Writing a setpoint to a valve position, or a
  binary command to an analog point, produces unpredictable behaviour.
* **Coordinate with the site.** Tell the building operator you are commissioning. A fan
  stopping unexpectedly is an incident.
* **Test on the demo network first.** The built-in simulator (see below) lets you exercise
  every feature with zero risk.

The **Command** log records every write with a timestamp, so there is an audit trail of
what you changed and when.

### Demo network

Press **Demo network** in the discovery panel to start a built-in virtual BACnet/IP device
set (AHU-1, VAV-2-14, CH-1 on UDP 47809). It behaves like real hardware: 16-slot priority
arrays, status flags, alarm states, and write rejection on input objects. This is the
fastest way to learn the tool, and it is what the automated tests run against.

---

## 10. Architecture

```
run.py                  Desktop launcher: local server + app window, single instance
server.py               Flask API + static hosting
settings.py             User settings: discovered object types, poll interval
bacpro.spec             PyInstaller build definition
build_windows.bat       One-click Windows build
build_linux.sh          One-click Linux build

bacnet/
  constants.py          Object types, property IDs, service codes
  encoding.py           ASHRAE 135 tag encode/decode (app + context tags, NULL)
  client.py             BACnet/IP client: Who-Is, ReadProperty, WriteProperty, BBMD
  simulator.py          Virtual BACnet/IP device with priority arrays + BBMD behaviour
  mstp.py               MS/TP (clause 9): Annex G CRCs, frame codec, receive and master
                        node state machines, transport, baud probe, MS/TP client
  mstp_sim.py           Simulated RS-485 trunk (octet timing, echo, latency, collisions)
                        and MS/TP controllers for hardware-free testing
  rs485.py              USB RS-485 adapters: identification (NOVUS / FTDI / CP210x /
                        CH340), latency timer, port claims, open errors, reconnect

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
installer/bacpro.iss    Inno Setup script (optional Windows installer)
testenv.py              Imported first by every test: private data folder, loopback-only
                        network guard (drops any packet for a real network and reports
                        it), and skip() that fails under BACPRO_REQUIRE_ORACLES=1
test_protocol.py        IP discover/read/write/relinquish, error codes
test_mstp.py            Annex G vectors, receiver edge cases, master node
                        on a simulated trunk (join, echo, latency, Reply Postponed, MAC
                        clash, empty trunk, wrong baud, unplug), adapter layer, server
test_adapters.py        Converter identification (NOVUS, USB Link, FTDI,
                        CP210x, CH34x, PL2303, Exar, Moxa, CDC, counterfeit), driver
                        problems (Device Manager codes, FTDI "Load VCP" off, WinUSB /
                        Zadig, fake sysfs), Windows and Linux driver errors in words, RTS
                        direction at open, Test adapter verdicts, /api/mstp/check and
                        USB Link on a 115200 link
test_bbmd.py            Foreign-device registration, renewal, renewal failure, unregister
                        (Delete-FDT-Entry), expiry, BDT/FDT, the BBMD API, large device
test_modbus.py          Codec, CRC, TCP/RTU master-slave, RTU adapter + echo, gateway
                        exceptions 0x0A/0x0B, a slow (350 ms) unit, thread-safe traffic
                        log, live pymodbus server
test_modbus_api.py      Modbus HTTP API end to end, RTU connect
test_discovery.py       Device-instance ranges, socket layout, live scan, host-machine
                        port busy, demo isolation, localised ipconfig, bacpypes3 interop
test_inventory.py       Identity registry, two-phase scan job, save retry
test_routing.py         Routed devices (DNET/DADR), ghost routers, routed segmentation,
                        a route the PC cannot send on
test_points.py          All nine point types, speed guarantees, awkward controllers
test_api.py             Every HTTP route: scan job, read, writes at priorities 1-16,
                        relinquish, audit, settings, cache, diagnose, request guard
test_scale.py           250 controllers at 50 ms latency, 50 back-to-back scans with no
                        leaked threads or sockets, a 247-unit Modbus TCP sweep
test_run.py             The launcher: headless, single instance, a foreign program on the
                        port, window close, idle timeout, unbindable port, log rotation
test_ui.py              Console Device IP validator vs. server parser (Node), event
                        handlers all defined, version strings agree
test_browser.py         The console end to end in Chromium (drives tools/ui_e2e.js):
                        scan, routing, history, drawer, writes, 20,000-point virtual
                        table, offline device, ghost router, BBMD, every rail view
tools/ui_e2e.js         The Playwright script test_browser.py runs
tools/smoke_exe.py      Smoke test of a built bacpro.exe: demo scan, load, write, read
                        back, relinquish, log file (run by CI after PyInstaller)
test_rs485_pty.py       MS/TP and Modbus RTU through real OS serial ports (pseudo-terminals
                        joined by tools/rs485_hub.py): auto-baud, join, scan, load, write,
                        16 ms converter latency, wrong baud, Find line settings (8E1,
                        listening to a BMS master, echo), unplug and replug of the
                        converter for MS/TP and RTU; Linux / macOS only
tools/rs485_hub.py      A virtual RS-485 trunk of pseudo-terminals, for interop testing
tools/interop_mstp.py   bacpro against the open-source bacnet-stack MS/TP server
tools/interop_modbus_rtu.py  bacpro's RTU master against pymodbus RTU slaves
```

Every API route is transport-agnostic. The server resolves a device reference to either an
`(ip, port)` tuple or an MS/TP MAC, then calls the same `read_property` / `write_property`
interface on either client. Adding a transport means implementing one client class, not
touching the UI.

### Testing against other implementations

The suites above test bacpro against its own simulators. Three tools test it against
independent implementations, over the operating system's real serial path (pyserial,
termios, tty buffering), on Linux or macOS:

* `tools/rs485_hub.py` joins pseudo-terminals into one RS-485 trunk: octets reach the
  other stations as they leave the wire. A bit-level UART model garbles octets between
  stations at different baud rates or parity as a real line does (mostly framing errors).
  A port can echo or buffer like a USB converter, or be unplugged and plugged back in, and
  talking over another station is counted as a collision.
* `tools/interop_modbus_rtu.py` runs pymodbus RTU slaves (`pip install pymodbus`) and
  drives bacpro through the console's API: connect, unit sweep with Device
  Identification, FC 1/2/3/4 reads (125 registers, 2000 bits), FC 5/6/15/16 writes and read
  back, an illegal address (exception 2) and an absent unit. Passes at 9600 -- 115200 baud,
  with a 16 ms converter latency and with an echoing converter. Find line settings runs
  last and finds pymodbus at 9600 only: pymodbus frames requests by length and never by
  the RTU silence timer, so after the first probe at a wrong speed it stays out of step
  until restarted. A slave that follows the Modbus RTU silence rule, as bacpro's own
  slave does, recovers after one silent gap. The
  harness reports this as a note, not a failure.
* `tools/interop_mstp.py --bacserv <path>` runs the open-source bacnet-stack server
  (`make BACDL=mstp server`) as third-party MS/TP controllers and drives connect with
  auto-baud, join, scan, point loads, write / priority array / relinquish at every MS/TP
  baud rate. Passes with 4 controllers at 9600, 19200, 38400, 76800 and 115200: bacpro
  joins in 0.5 s (2.7 s at 115200), finds all 4, loads 40 points with every value and
  name, and commands an analog output at priority 8. Collisions between two of the other
  controllers are listed as notes; one that involves bacpro fails the run.

### Tests

```bash
pip install -r requirements-dev.txt   # bacpypes3 + pymodbus: the independent oracles
python test_protocol.py     # 36 passed, 0 failed
python test_mstp.py         # 145 passed, 0 failed (about 2 minutes: real bus timing)
python test_adapters.py     # 85 passed, 0 failed
python test_rs485_pty.py    # 64 passed, 0 failed (Linux / macOS; skipped on Windows)
python test_bbmd.py         # 49 passed, 0 failed
python test_modbus.py       # 93 passed, 0 failed
python test_modbus_api.py   # 53 passed, 0 failed
python test_discovery.py    # 177 passed, 0 failed
python test_inventory.py    # 74 passed, 0 failed
python test_routing.py      # 81 passed, 0 failed
python test_points.py       # 176 passed, 0 failed
python test_ui.py           # 68 passed, 0 failed (the Node checks need Node)
python test_api.py          # 108 passed, 0 failed
python test_scale.py        # 20 passed, 0 failed
python test_run.py          # 25 passed, 0 failed (Linux / macOS; skipped on Windows)
python test_browser.py      # 47 passed, 0 failed (needs Node + Playwright; about 2 minutes)
```

1301 checks in total with the oracles installed, and CI runs every file with
`BACPRO_REQUIRE_ORACLES=1`, so a missing bacpypes3 or pymodbus fails the build instead of
skipping checks. Without them installed, those checks print SKIP and the counts above are
lower. Every test file imports `testenv` first,
which points the run at its own temporary data folder (`BACPRO_DATA_DIR`) and deletes it
at exit, so the suite never reads or writes your real inventory, settings or device cache. It also
installs a network guard: any packet addressed off this machine (a Who-Is broadcast, a write,
a BBMD registration) is dropped and listed at exit, so the suite cannot touch a real site.
`test_ui.py` runs the console's Device IP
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
learned once and pays no rejects on the next sweep. The MS/TP test needs no serial
hardware: it runs bacpro's master node on a simulated RS-485 trunk with real octet timing
against simulated controllers that follow clause 9, and the bus counts collisions — bacpro
must cause none while joining a running ring, behind an echoing adapter, with a 16 ms
latency timer, against controllers that postpone their replies, with a clashing MAC, at the
wrong baud rate, or when its USB cable is pulled and plugged back in.

The protocol encoders are checked against independent implementations rather than against
themselves — `bacpypes3` for BVLC headers, ASHRAE 135 tag encoding and WriteProperty
payloads, the worked CRC examples of ASHRAE 135 Annex G for MS/TP, and `pymodbus` for every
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
| GET \| POST | `/api/ping` | Liveness check (`app`, `version`); the desktop window pings it to keep the server alive |
| GET | `/api/status` | Transport, simulator, MS/TP link state |
| GET | `/api/modbus/traffic` | Last transactions as raw hex (`limit` 1–200) |
| POST | `/api/modbus/traffic/clear` | Empty the traffic buffer |
| GET | `/api/interfaces` | Local IPv4 adapters, netmasks and directed broadcast addresses |
| GET | `/api/discover` | Who-Is scan (`transport`, `timeout`, `targets`, `instances`, `iface`) |
| POST | `/api/scan/start` | Two-phase scan job, JSON body (same fields); poll `/api/scan/status?id=` |
| GET | `/api/scan/status` | Scan job progress and rows (`id`) |
| POST | `/api/scan/cancel` | Stop a scan job (`id`); rows already read are kept |
| GET | `/api/inventory` | The persisted identity registry (inventory.json) with address history per device |
| GET | `/api/device` | Full object inventory for one device |
| POST | `/api/read` | Read one property (`address`, `object_type`, `instance`, `property`, `array_index`) |
| GET | `/api/priority` | Read a point's 16-slot priority array |
| POST | `/api/write` | WriteProperty with priority / relinquish |
| GET | `/api/audit` | Command log |
| GET \| POST | `/api/settings` | Read or change settings (flat dict of keys; unknown keys ignored, out-of-range values clamped) |
| POST | `/api/settings/reset` | Factory defaults for every setting |
| POST | `/api/cache/clear` | Forget learned device data (`what`: `all`, `memory`, `disk`) |
| GET | `/api/diagnose` | Try every route to a BACnet/IP device that answered Who-Is but not reads (`address`, `instance`) |
| GET | `/api/mstp/ports` | Serial ports, converters first, with converter, chip family, product, default baud, latency timer, notes and problems; `problems` lists converters with no working driver (`?refresh=1` rescans); `directions` the direction modes |
| POST | `/api/mstp/check` | Test adapter: `port`, `baud` (rate or `"auto"`), `direction`, `transmit`. Returns `verdict` (`pass`/`warn`/`fail`), `summary`, `fix` and the `checks` list |
| POST | `/api/mstp/connect` | Open the RS-485 link: `port`, `baud` (rate or `"auto"`), `mac` (0-127 or `"auto"`, the default; the reply's `mac_choice` says which and why), `max_master`, `max_info_frames`, `direction` (`auto`, `rts`, `rts-inverted`), `join_wait` s. 400 bad settings, 409 port held by Modbus RTU, 502 open failure or no MS/TP traffic found |
| POST | `/api/mstp/disconnect` | Close the link |
| GET | `/api/mstp/status` | Link state, ring membership, join hint, warnings, stations heard, statistics |
| POST | `/api/simulator/start` \| `/stop` | Demo network control |
| GET | `/api/bbmd/status` | Foreign-device state + simulator BDT/FDT |
| POST | `/api/bbmd/register` \| `/unregister` | Register as a foreign device |
| GET | `/api/bbmd/bdt` \| `/fdt` | Read a BBMD's tables |
| POST | `/api/bbmd/delete` | Delete one foreign-device entry |
| GET | `/api/modbus/ports` | Enumerate serial ports |
| POST | `/api/modbus/connect` \| `/disconnect` | Open / close a Modbus link |
| POST | `/api/modbus/detect` | Find line settings for an RTU port (`serial_port`, `units`, `timeout`, `direction`, `probe`) |
| GET | `/api/modbus/status` | Connection + simulator state |
| POST | `/api/modbus/scan` | Scan a range of unit IDs |
| POST | `/api/modbus/read` | Read registers or coils |
| POST | `/api/modbus/write` | Write registers or coils |
| POST | `/api/modbus/sim/start` \| `/stop` | Start / stop the built-in slave simulator |
| GET | `/api/modbus/sim/status` \| `/registers` | Simulator state and register contents |

---

## 11. Troubleshooting

**Nothing found on BACnet/IP**
Check you are on the right VLAN and that UDP 47808 is not blocked. Try a directed target
(the device's IP) instead of broadcast. Confirm the device's BACnet/IP is enabled and its
Device Instance is non-zero.

**"Address in use" on launch**
Another program holds UDP 47808 or TCP 5001. Close other BACnet tools, or start bacpro with
`--port 5002`. If another program holds TCP 5001, bacpro says "TCP port 5001 is used by
another program" and exits instead of opening a window onto that program's page.

**Values don't update**
Live polling is on by default; check the **LIVE** pill in the points toolbar. If a device is
slow, increase the Who-Is timeout and re-scan — some controllers drop reads while busy. If the
status bar reads **Not answering · last values**, the controller has stopped replying. The
table keeps its last values, and each poll sends one cheap probe until the controller
answers again.

**Write returns "write access denied"**
The point is an input (AI/BI/MSI), the device is in a locked/handoff state, or your BACnet
client is not in the device's write list. Check the object type first.

**Write succeeds but the value doesn't change**
Something at a higher priority is holding the point. Open the drawer and look at the
priority array — a slot numbered lower than yours is winning.

**MS/TP: connected but not in the token ring**
Read the line under the status: bacpro says what it is waiting for (nothing heard, an
unreadable line, never polled, polled but too slow, MAC in use) and what to change. The
full table is in [Troubleshooting MS/TP](#troubleshooting-mstp).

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

bacpro is an independent implementation of the BACnet protocol as defined by ASHRAE
Standard 135, and of the Modbus application protocol. BACnet is a registered trademark of
ASHRAE; Modbus is a registered trademark of Schneider Electric USA, Inc. Both names are
used here only to describe the protocols this tool speaks. bacpro is not affiliated with,
endorsed by, or sponsored by ASHRAE, Schneider Electric, or any other organisation.
