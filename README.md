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

> **UDP port:** bacpro binds to UDP **47808** (the standard BACnet port) for its client
> socket. If another BACnet tool is already running on your laptop, close it first, or
> expect discovery to be one-sided.
>
> A site that runs its BACnet/IP on another port (47809 and up are common) is set under
> **Settings → Adapters → BACnet/IP UDP port** (1024–65535). bacpro then listens on that
> port, sends its Who-Is broadcasts to it, and uses it for any address you type without a
> port (`10.0.0.5` means `10.0.0.5:<that port>`). An address with a port is used as typed.
> Devices already found keep the address and port they answered from, so a write to one
> of them goes exactly where it went before the change. A port outside the range is
> refused and nothing in the form is saved. The demo network uses UDP 47809, so the two
> cannot share it.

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

### Protocol conformance: BACnet, MS/TP and Modbus to the letter (1.9.0)

A layer-by-layer audit against ASHRAE 135-2020 and the Modbus MB-AP, MB-TCP and MB-SL
specifications found and fixed 23 defects (D-20 to D-42). Each fix was checked against an
independent stack (bacpypes3, pymodbus) or the standard's own test vector. The full write-up
is in [DEFECTS.md](DEFECTS.md) and [TEST_REPORT.md](TEST_REPORT.md).

* **Writes reach exactly one device.**
  * A device found through a BBMD is written at its own address, never via the BBMD.
  * A write is never redirected to port 47808, which is a different node.
  * A write is sent once, on a route proven by a read first, and is never re-sent after a lost reply.
* **BACnet encoding follows clause 20.** Booleans, extended tags, 64-bit integers and
  unspecified dates are correct. Large object lists and wide reads arrive segmented instead
  of aborting. An Error reply ends the request.
* **MS/TP works with standard devices.** The frame format matches Annex G, and the master
  follows the clause 9 state machine: it never creates a second token, it gives up on a missing reply
  after about 270 ms (the limit is 255–300 ms) and passes the token on, and it handles Reply Postponed. Reads, RPMs and writes from the console
  work over MS/TP.
* **Modbus:**
  * RTU connect and Read Device Identification work.
  * The unit scan honours its timeout and probe register, and re-asks units a gateway refused.
  * Malformed replies are refused, not shown as data.
  * Unit 255 (TCP) and 8N2 framing are supported.
* **Console:**
  * Binary points use the controller's own state names ("Active (Start)").
  * The Status column stays visible with the drawer open.
  * One Escape takes one step back.
  * The alarm badge matches the Alarms view.

Tests: 1,004 checks (733 legacy, 271 pytest, of which 36 drive the real console in a headless browser).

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
| Display | Units, decimal places, descriptions, row density, display scale (Auto fits the console to your screen, or a fixed 80–200 %), opening tab, default sort |
| Routing & BBMD | BBMD address, foreign-device TTL, auto-registration, hidden networks |
| Adapters | Preferred network card, extra directed broadcast addresses |
| Cache & export | Cache lifetime in hours, CSV or JSON export, three cache-clearing buttons |
| Object types | The point types (the nine standard ones, and since 1.10 Integer, Positive Integer and Large Analog Value) plus the ten optional non-point types |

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

#### Relinquish clears every priority (bounded in 1.8.2)

Relinquishing a point used to write NULL to the one priority the operator had selected,
leaving a value held by the control program at another priority still driving the point.
With **Settings → Writes → Relinquish clears lower priorities too** switched on, bacpro reads
the priority array and writes NULL to every occupied slot *from the selected priority down
to 16*, reporting the cleared slots in the toast and the audit log. Since 1.8.2 it never
releases a slot above the selected one (1–7 belong to life safety, critical equipment and
minimum on/off, ASHRAE 135 Table 19-1), never writes blind NULLs when the array cannot be
read, and the option is **off** by default.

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
are discovered at all. The point types are on by default (since 1.10 that includes Integer,
Positive Integer and Large Analog Value; a settings file still holding the old default list
gains them, any other list is left as the operator chose it); Calendar, File, Program,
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
| **Baud** | **38400** | Must match the trunk exactly. 9600 and 76800 also common |
| **MAC address** | **1** | Your station address. Must be unique on the segment. Avoid 0 (often the router/BBMD) and 255 (broadcast) |
| **Max Master** | **127** | Highest MAC in use on the segment. Lower it (e.g. 32) to speed up token rotation on small trunks |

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
single TCP connection — Read Device Identification (FC 43/14), holding registers, input
registers and coils — with the replies matched back by MBAP transaction id. A unit
therefore costs one round trip rather than four, and a unit that is not there costs one
timeout rather than four. Results show the unit ID, its vendor, product code and revision
where the slave supports FC 43/14, the round-trip time, and its status. Exception codes are
read as meaning, not as failure: `0x0B` *gateway target failed to respond* means the unit
is absent, `0x0A` *gateway path unavailable* is a gateway fault, and `0x06` *slave busy*
means the unit exists and should be retried later. All 247 IDs sweep in about two seconds
at 32-way concurrency. RTU sweeps are sequential, because the bus is.

### Registers

The viewer reads 1–125 registers or 1–2000 coils at a time from any of the four tables.
**Every address field in bacpro is the 0-based PDU address** (Modbus Application Protocol
4.4): Modicon register 40001 is address 0, 40101 is address 100.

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

The audit suite (see `TEST_PLAN.md`, `DEFECTS.md`, `TEST_REPORT.md`) covers ASHRAE 135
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
| GET | `/api/discover` | Who-Is scan (`transport`, `timeout`, `targets`, `instances`, `iface`) |
| POST | `/api/scan/start` | Two-phase scan job, JSON body (same fields); poll `/api/scan/status?id=` |
| GET | `/api/scan/status` | Progress, rows and log of a scan job (`id`) |
| POST | `/api/scan/cancel` | Stop a scan job (`id`); rows already found are kept |
| POST | `/api/devices/recheck` | Re-read the Device object of the listed controllers (`devices`) without a new Who-Is; reads only |
| GET | `/api/inventory` | The saved device registry, with each device's address history |
| GET | `/api/diagnose` | Why a device that answered Who-Is ignores reads (`address`): which routes were tried and what came back |
| GET | `/api/device` | Full object inventory for one device |
| POST | `/api/read` | Read one property (`address`, `object_type`, `instance`, `property`, optional `array_index`, `device_instance`) |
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
| POST | `/api/modbus/scan` | Scan a range of unit IDs |
| POST | `/api/modbus/detect` | Find an RTU line's baud rate, parity and stop bits (`serial_port`); listens first and transmits only on a silent line |
| POST | `/api/modbus/read` | Read registers or coils. Optional `format`, `scale`, `offset` (adds `scaled`) and `bit` 0–15 for 16-bit formats (adds `bits`) |
| POST | `/api/modbus/write` | Write registers or coils. Optional `scale`/`offset` (value in engineering units, exact inverse or 400); `dry_run: true` returns the function code and registers without sending; `expect` (the registers from the dry run) makes the server refuse with 409 if what it would send differs |
| POST | `/api/modbus/sim/start` \| `/stop` | Start (loopback only) or stop the built-in slave simulator |
| GET | `/api/modbus/sim/status` \| `/registers` | Simulator state; its register image (`unit`, `start`, `count`) without a protocol round trip |

---

## 11. Troubleshooting

**Nothing found on BACnet/IP**
Check you are on the right VLAN and that UDP 47808 is not blocked. Try a directed target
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
priority array — a slot numbered lower than yours is winning.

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

bacpro is an independent implementation of the BACnet protocol as defined by ASHRAE
Standard 135, and of the Modbus application protocol. BACnet is a registered trademark of
ASHRAE; Modbus is a registered trademark of Schneider Electric USA, Inc. Both names are
used here only to describe the protocols this tool speaks. bacpro is not affiliated with,
endorsed by, or sponsored by ASHRAE, Schneider Electric, or any other organisation.
