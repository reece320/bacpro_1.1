# Designing a Fast, Responsive BACnet + Modbus Discovery Tool

### What makes ComfortPoint-class tools good, what makes them great, and how to engineer discovery that never feels slow or broken

* * *

## 1\. First, define the job correctly

Most people describe the product as "a discovery tool." That framing is the root of most bad implementations, because it implies a single action: press **Scan**, wait, get a list.

What ComfortPoint Online and its peers actually do is run a **continuous, incremental, multi-protocol inventory pipeline** that happens to have a Scan button on top. The distinction matters enormously for performance:

-   A _discovery tool_ treats the network as a thing you interrogate once.
-   An _inventory pipeline_ treats the network as a thing you continuously reconcile against a known model.

The second framing is what makes a tool feel fast, because almost all of the perceived speed comes from **not doing work you already did**, and almost all of the perceived reliability comes from **knowing the difference between "absent" and "unreachable."**

Honeywell ComfortPoint Online is a cloud-connected head-end for ComfortPoint Open controllers and third-party BACnet/Modbus devices. Its value proposition is not exotic: it discovers devices across BACnet/IP and Modbus TCP/RTU, pulls in their objects and points, gives them names and graphics, alarms and trends them, and lets a technician commission a plant from a browser. What makes it _good_ is that it does the boring parts correctly — stable device identity, sane point naming, predictable polling, and a UI that never lies about what it knows. What would make any tool in this class _great_ is speed and honesty under imperfect network conditions.

So the design question is really three questions stacked:

1.  **Can I find everything that is actually there?** (completeness)
2.  **Can I do it without hammering the network or waiting on dead devices?** (efficiency)
3.  **Can the user see progress, trust the result, and understand every failure?** (responsiveness and honesty)

Everything below maps back to those three.

* * *

## 2\. What makes a BACnet/Modbus discovery tool "good"

### 2.1 Correct device identity, not just an IP address

The single most important data-model decision is that **a device is not an IP address**. In BACnet, a device has three identities:

| Identity | Range | Scope | Stability |
| --- | --- | --- | --- |
| Device instance | 0 – 4,194,302 | Unique across the entire site internetwork | Very stable — this is the name |
| Network number | 1 – 65,534 | Unique across the site | Stable, but misconfigurable |
| Network address | IP:port, or MS/TP MAC 0–254 | Unique on that network only | Volatile — DHCP, replacements, re-IP |

A good tool keys its inventory on the **device instance**, stores the address as a _current binding_, and keeps a history of address changes. That one decision gives you free features that users love: "this device moved from 10.20.4.31 to 10.20.4.87," "this is the same controller we saw last Tuesday," "this instance is now answering from two different IPs — you have a duplicate."

Tools that key on IP address inevitably produce duplicate rows, orphaned points, and lost history after a DHCP lease change. That is the classic "clunky" failure mode, and it is a schema bug, not a performance bug.

Modbus has no equivalent stable identity. A Modbus TCP device is `ip:port:unitId`, and that is all you get. A good tool therefore layers a **fingerprint** on top: vendor identification via function code 43/14 (Read Device Identification), register-map signature, response-timing signature, and exception behaviour. Two devices that answer identically on the same register block are probably the same model — and the tool should say "probable model" rather than pretending to certainty.

### 2.2 Honest, layered status — never a binary "found / not found"

The most damaging thing a discovery tool can do is collapse many distinct outcomes into one red X. A good tool distinguishes at minimum:

-   **Responded and identified** — I-Am received, device object read.
-   **Responded but unreadable** — I-Am received, but ReadProperty or ReadPropertyMultiple timed out or was rejected. This is the NAT/firewall/segmentation case, and it is _extremely_ common.
-   **Reachable, not BACnet** — ICMP or TCP connect succeeded, no protocol response. Could be a PC, a printer, a switch, or a device with BACnet disabled.
-   **Address conflict** — two devices claiming one instance, or two instances on one IP.
-   **Routed but not discovered** — known from a previous scan, currently silent. Probably behind a router, or powered down.
-   **Refused / exception** — the device actively said no (Modbus exception 0x01, 0x02, 0x0B; BACnet error/reject/abort PDUs).

That taxonomy is the difference between a tool a technician trusts and a tool they stop using after the second confusing site.

### 2.3 A point model that survives reality

Discovery is only half the job; the output is a point list. Good tools get these right:

-   **Stable point keys.** `deviceInstance/objectType/objectInstance/property` for BACnet, `ip/unitId/registerType/address` for Modbus. Never key on the display name, because names get edited.
-   **Units, resolution, and engineering range** pulled from the device where available (`units`, `resolution`, `min_pres_value`, `max_pres_value` in BACnet; scaling metadata in a Modbus template).
-   **Commandability** derived from `priority_array` presence and `commandable` flags, not guessed from the name.
-   **Reliability and out-of-service flags** surfaced, because a point that reads fine but has `reliability = no-fault-detected` versus `unreliable-other` means different things to a technician.
-   **Provenance.** Every point should record _how_ it was obtained and _when_, so a later "this value is stale" is explainable.

### 2.4 Deterministic, polite network behaviour

A good tool is a good network citizen:

-   Bounded concurrency, never unbounded fan-out.
-   Configurable inter-request pacing per subnet.
-   Broadcast discovery throttled and scheduled (a global Who-Is on a 2,000-device site produces a synchronised I-Am storm — real deployments schedule this for off-hours).
-   No repeated broadcast retries in a tight loop.
-   Clear separation between _broadcast_ discovery (cheap, one-to-many) and _unicast_ interrogation (expensive, one-to-one).

### 2.5 Export and integration that matches how engineers work

Point lists go into spreadsheets, commissioning docs, and other head-ends. CSV/XLSX export with a stable column contract, plus a JSON/API surface, is table stakes. Great tools also do **diffing**: "here is what changed since the last scan" is worth more than the scan itself.

* * *

## 3\. What makes it _great_

Good is correctness. Great is the intersection of speed, transparency, and graceful degradation. Six things separate the two.

### 3.1 Two-phase discovery: "fast list" then "deep read"

The perceived speed of a discovery tool is dominated by **time to first useful row**, not total completion time. Great tools split the work:

-   **Phase 1 — Presence (seconds).** Broadcast Who-Is, collect I-Am, render rows immediately with instance, address, vendor ID, max APDU, segmentation support. For Modbus, TCP-connect and unit-ID probe in parallel, render reachable endpoints immediately.
-   **Phase 2 — Depth (background).** Read Device object, Object\_List, and points per device, streaming results into the already-visible rows.

The user sees a populated table in 2–5 seconds on a normal site, and watches it fill in. A tool that shows a spinner for 90 seconds and then dumps 400 rows feels four times slower than a tool that shows 400 skeleton rows in 3 seconds and completes in 90.

This is the single highest-leverage UX decision in the entire product.

### 3.2 Incremental, resumable, cancellable

Every long operation must be:

-   **Cancellable** mid-flight, with partial results retained.
-   **Resumable** — if the user closes the tab, the backend keeps going and the results are there on return.
-   **Incremental** — results persist as they arrive, not in one transaction at the end.

The anti-pattern is a `for` loop that awaits 400 devices, accumulates into a list, and writes once at the end. Cancel that and you lose everything. Kill the browser and you lose everything. That is the definition of clunky.

### 3.3 Adaptive timeouts instead of fixed ones

Fixed timeouts are the main cause of both slowness and false negatives.

-   3,000 ms timeout on a healthy 200-device network: worst case is minutes of dead air.
-   300 ms timeout on a congested MS/TP segment behind a router: you will miss real devices.

Great tools measure. Keep a rolling per-device and per-subnet RTT estimate, set the timeout to something like `max(floor, p95_rtt * 3)`, and clamp it. Start conservative on unknown devices, tighten after the first successful exchange. This alone typically cuts scan time by 40–70% versus a flat 3-second timeout, while _improving_ completeness.

### 3.4 Never let one bad device stall the scan

A single device that accepts a TCP connection and then never responds will hang a naive scanner for the full timeout on every request. Great tools:

-   Run each device in its own task with a **hard deadline** for the whole device, not just per request.
-   Use a **circuit breaker**: after N consecutive timeouts, mark the device degraded, stop interrogating it, and move on. Record why.
-   Quarantine "slow" devices into a second pass rather than letting them occupy the fast lane.
-   Never share a single connection/sequence-number space across devices in a way that lets one device's stall block another's response.

### 3.5 A live, honest activity log

Users forgive slowness they can see. They do not forgive slowness they cannot explain. A great tool has a collapsible live log with per-device state transitions, timings, and errors, plus a summary strip: `412 discovered · 388 fully read · 17 read timeouts · 5 conflicts · 2 refused`.

This is also your best support tool. When a customer says "it missed a controller," the log answers in ten seconds whether the I-Am arrived, whether the read failed, and what the error PDU said.

### 3.6 Conflict and drift detection as first-class features

Because you have stable identity and history, you can detect the things that actually break buildings:

-   Duplicate device instances (two devices answering for one identity).
-   Duplicate network numbers across routers.
-   Same instance appearing from two source addresses.
-   Devices present last scan, absent now.
-   Points present last scan, gone now (or newly appeared).
-   Firmware/vendor/protocol-revision changes.

None of these require extra network traffic. They are pure derived value from a good data model, and they are what turns a scanner into a commissioning tool.

* * *

## 4\. BACnet discovery: the mechanics that determine performance

### 4.1 The base exchange

A client broadcasts a **Who-Is** ( optionally with a device-instance range) to UDP 47808. Every matching device replies with a unicast **I-Am** carrying:

-   device instance
-   max APDU size accepted
-   segmentation supported (both / transmit / receive / none)
-   vendor ID

The client binds instance → source address. Then it reads the Device object, typically `object-list`, to enumerate objects, then reads properties per object.

Key performance facts:

-   **Who-Is is one packet; I-Am is N packets.** The broadcast is free; the response storm is the cost. On large sites, use **range-scoped Who-Is** (`Who-Is 0–9999`, then `10000–19999`, …) to shape the response burst and get partial results faster.
-   **I-Am carries no object data.** Everything else is a separate round trip. This is why naive tools are slow: they do one round trip per point.
-   **Broadcasts do not cross IP routers.** Devices on other subnets are invisible unless BBMDs exist or you register as a **foreign device**. A great tool has explicit UI for BBMD address, TTL, and foreign-device registration, and clearly labels results as "local subnet only" when neither is configured.
-   **MS/TP slaves cannot answer Who-Is.** They never hold the token. A router or slave proxy answers for them, or you bind them statically. A tool that doesn't understand this will report "device missing" for a perfectly healthy slave.

### 4.2 The three performance multipliers

**1\. ReadPropertyMultiple (RPM) instead of ReadProperty.** RPM lets you fetch many objects and many properties in one request. Instead of 200 round trips for 200 points, you do 4–10. This is the biggest single win in BACnet interrogation — often 10–50× fewer packets.

Practical rules:

-   Batch by object: one RPM with a list of `(objectId, [present-value, units, status-flags, reliability, out-of-service, ...])`.
-   Respect the device's **max APDU**. A device advertising 480 bytes cannot take a 4 KB request. Chunk to fit, and never exceed the advertised `max-apdu-length-accepted`.
-   If the device returns `abort` with `buffer-overflow` or `segmentation-not-supported`, halve the batch and retry. Adaptive batch sizing converges in 2–3 requests and then stays optimal.
-   Some devices claim RPM support and then fail on it. Fall back to ReadProperty per object, and remember that fact in the device cache so you never pay the discovery cost twice.

**2\. Chunked `object-list` reads with array index.** `object-list` is an array. Read it with `ReadProperty(object-list, index=N)` in chunks (e.g. 50–100 per request) rather than asking for the whole array. Whole-array reads on a 3,000-object controller will either segment, abort, or take forever.

**3\. COV subscriptions instead of polling — after discovery.** Discovery should not poll. Once the point list exists, use **SubscribeCOV** (or COV with confirmed notifications where needed) so the device pushes changes. Polling is the fallback for devices with broken COV, and should be an explicit per-device setting, not the default. Misconfigured COV thresholds (e.g. threshold = 1 on airflow) can flood a network worse than polling — so expose the threshold and warn on obviously noisy subscriptions.

### 4.3 Directed (unicast) Who-Is for known devices

Broadcast is for _finding new_ devices. For _re-verifying known_ devices, send a **unicast Who-Is** directly to each cached address. It's cheaper, it doesn't disturb the broadcast domain, and it confirms the instance↔address binding hasn't changed. A great incremental scan is: unicast Who-Is to all known addresses in parallel, plus one broadcast pass for unknowns. Typically 5–10× faster than a full broadcast scan.

### 4.4 Segmentation, APDU size, and the "answers broadcast but not unicast" trap

A device that responds to Who-Is but fails every read is almost always one of:

-   Behind NAT, so the I-Am source address isn't routable back.
-   Firewalled for inbound unicast but broadcast passes.
-   Returning a response larger than the client's advertised max APDU, with segmentation unsupported.

A good tool detects this pattern explicitly and reports **"responds to broadcast, unicast read failed"** as its own status, with the likely causes. That single message saves hours of field troubleshooting and is a hallmark of a mature tool.

### 4.5 BBMD and foreign device registration

For multi-subnet sites:

-   If you can be a **foreign device**, register with the site BBMD (`Register-Foreign-Device` with a TTL), then send Who-Is through it. TTL must be refreshed (typically every 30–60 s) or discovery silently stops working mid-scan.
-   If you must use a **BBMD**, understand that BDT entries and broadcast distribution lists determine what you can see.
-   Always show the user _which_ path a device was discovered through: local broadcast, BBMD, foreign device, or routed unicast. That provenance is diagnostic gold.

### 4.6 MS/TP realities

MS/TP is a shared token-passing bus at 9.6–76.8 kbps. Performance rules are physical before they are software:

-   Keep chains to roughly 25–35 devices; beyond that, token rotation latency dominates.
-   Set `Max_Master` to a few above the highest real address, never 127.
-   Eliminate address gaps — each gap costs a poll every ~50 token passes.
-   Expect per-device RTT in the tens to hundreds of milliseconds, and scale concurrency _down_ for MS/TP-behind-router devices. Flooding an MS/TP segment with parallel requests makes it slower, not faster. A great tool detects the network number of a device and applies a **per-network concurrency limit**, not a global one.

That last point is subtle and important: **concurrency must be scoped per network segment**, because IP can take 64 parallel requests and an MS/TP bus behind a router cannot. A single global semaphore is a common design mistake that produces both timeouts on MS/TP and underutilised IP.

* * *

## 5\. Modbus discovery: there is no discovery protocol, so you build one

This is the part most tools get wrong, because Modbus has no Who-Is. "Discovery" is really three separate problems.

### 5.1 Problem 1 — find the endpoints

-   **Modbus TCP:** TCP connect to port 502 (and configurable alternates). A successful connect means _something_ is listening. It does not mean a Modbus device is there. Many gateways accept connections and then never answer.
-   **Modbus RTU:** you cannot discover at all without a serial scan. You must iterate **baud rate × parity × stop bits** combinations (9600/19200/38400/57600/115200 × none/even/odd), and for each combination probe unit IDs 1–247. This is combinatorially expensive, so it must be aggressively parallelised _per port_ and must use short, baud-derived timeouts.

### 5.2 Problem 2 — find the unit IDs

A TCP gateway can front dozens of RTU devices on unit IDs 1–247. Probing all 247 IDs at 200 ms each, serially, is 49 seconds per IP — unusable. At concurrency 32 it's ~2 seconds. At concurrency 64 with adaptive timeout it's under a second for a responsive gateway.

Probe with the cheapest, most universally supported request. Options:

-   **FC 03 (Read Holding Registers)** at address 0, quantity 1 — most widely implemented.
-   **FC 04 (Read Input Registers)** — catches devices that only expose input registers.
-   **FC 01/02 (coils/discrete inputs)** — catches relay and I/O modules.
-   **FC 43/14 (Read Device Identification)** — the closest thing Modbus has to an I-Am, and it returns vendor name, product code, revision, and often a tag. Not universally supported, but when it works it's the best possible result.

A good scanner tries FC 43/14 first (cheap, hugely informative), then falls back to FC 03, then FC 04, then coils. A great scanner **does all four in a single pipelined burst per unit ID** rather than sequentially, so a unit costs one round-trip-time, not four.

### 5.3 Problem 3 — identify and map

Once a unit ID answers, you have three tiers of knowledge:

1.  **Reachable** — got any valid response.
2.  **Identified** — FC 43/14 returned vendor/product/revision, or the exception pattern matches a known device family.
3.  **Mapped** — you have a register map (from a template, from a supplied CSV, or from heuristic probing).

Heuristic probing (walking address blocks looking for non-exception responses) is expensive and can return garbage, because a device may answer with `0x0000` for unmapped addresses. Use it sparingly, with clear labelling as "heuristic," and never present a heuristic map as authoritative.

### 5.4 Modbus error semantics you must respect

| Exception | Meaning | What the tool should conclude |
| --- | --- | --- |
| 0x01 Illegal Function | Device doesn't support that FC | Device is alive; stop probing this FC |
| 0x02 Illegal Data Address | FC supported, address not | Device is alive; address is unmapped |
| 0x03 Illegal Data Value | Bad quantity/format | Reduce batch size |
| 0x04 Slave Device Failure | Device internal fault | Alive but unhealthy — surface it |
| 0x05 Acknowledge | Long-running command accepted | Alive; don't treat as failure |
| 0x06 Slave Device Busy | Device overloaded | **Back off** — this is your congestion signal |
| 0x0A Gateway Path Unavailable | Gateway can't route | Gateway alive, target unit absent |
| 0x0B Gateway Target Failed to Respond | Gateway alive, target silent | **Unit ID is absent** — the key signal for unit-ID scanning |

The distinction between 0x0A and 0x0B is what makes unit-ID scanning fast: 0x0B means "stop probing this ID," while 0x0A means "the gateway itself is the problem."

### 5.5 Modbus performance rules

-   **Block reads.** Reading 50 contiguous registers in one FC 03 is 50× cheaper than 50 single reads. Cap at 125 registers (protocol max) and at whatever the device tolerates — many fail above 100.
-   **Pipeline, don't parallelise blindly.** A single Modbus TCP connection is a serial request/response channel. Use a small pool of connections per device (2–4), not 32 requests on one socket, or you'll get interleaved responses and parse errors.
-   **RTU timing is physical.** At 9600 baud, a 256-byte frame takes ~270 ms to transmit. Your timeout must be `frame_time * 2 + device_turnaround`, not a flat 1,000 ms. Compute it from baud rate.
-   **Respect 3.5-character inter-frame silence** on RTU; violating it causes framing errors that look like flaky devices.
-   **Back off on 0x06.** Slave-busy means you're overloading it. Increase inter-request delay for that device and reduce concurrency.

* * *

## 6\. Why tools feel slow and clunky — the actual root causes

Before prescribing architecture, it's worth naming the failure modes precisely, because most "slow discovery" complaints are one of these eight.

1.  **Serialised request loops.** One `await` per point. 400 devices × 40 points = 16,000 round trips. At 20 ms each, that's 5+ minutes even on a perfect network.
2.  **Flat, oversized timeouts.** 3–5 s per dead device, and dead devices are common on real sites.
3.  **Unbounded or wrongly-scoped concurrency.** Either 1 (slow) or 500 (packet loss, retries, worse than 1).
4.  **UI coupled to the scan.** The web request blocks until the whole scan finishes; the browser tab times out at 60 s; the user sees a spinner and no data.
5.  **Write-at-the-end persistence.** Nothing survives a cancel, a refresh, or a crash.
6.  **No cache.** Every scan re-reads everything, including device metadata that hasn't changed in two years.
7.  **Blocking work on the event loop.** Synchronous DNS resolution, synchronous SQLite writes, JSON serialisation of a 50 MB point list on the request thread.
8.  **Silent retries.** A device that times out gets retried 3× at every layer (transport, protocol, application), turning one dead device into nine timeouts.

Every one of these is fixable with architecture, and none of them require exotic technology.

* * *

## 7\. The architecture that makes it fast

### 7.1 Pipeline, not procedure

Model discovery as a staged pipeline with a queue between each stage:

```
[Target enumeration] → [Probe] → [Identify] → [Enumerate objects] → [Read points] → [Persist] → [Stream to UI]
```

Each stage is an async worker pool with its own concurrency limit, its own timeout policy, and its own retry budget. Benefits:

-   A slow stage doesn't block a fast one (probing finishes and renders while point reads continue).
-   Concurrency is tunable per stage (probing can be 128-wide; point reads 16-wide per device).
-   Backpressure is natural: a bounded queue prevents the point-reader from being flooded by 4,000 discovered devices.
-   Cancellation is a single token that propagates through every stage.

### 7.2 Concurrency scoped per segment, not globally

```python
# Conceptual: two-level semaphore
global_limit   = asyncio.Semaphore(128)      # total in-flight requests
segment_limits = {
    "ip:10.20.4.0/24":   asyncio.Semaphore(64),
    "net:12":            asyncio.Semaphore(4),   # MS/TP behind a router
    "net:13":            asyncio.Semaphore(8),
}
```

A device knows its network number from its I-Am (or from the router path). Requests acquire both the global and the segment semaphore. This is the difference between "fast on IP, reliable on MS/TP" and "fast until you hit a bus, then everything times out."

### 7.3 Adaptive timeouts with a per-device RTT model

```python
class RttModel:
    def __init__(self, floor=0.25, ceiling=5.0, factor=3.0):
        self.samples = deque(maxlen=20)
        self.floor, self.ceiling, self.factor = floor, ceiling, factor

    def timeout(self):
        if len(self.samples) < 3:
            return 1.5            # conservative until we know better
        p95 = sorted(self.samples)[int(len(self.samples) * 0.95) - 1]
        return min(self.ceiling, max(self.floor, p95 * self.factor))

    def record(self, seconds):
        self.samples.append(seconds)
```

Start at 1.5 s for unknown devices, converge to `p95 × 3` (often 100–400 ms on a healthy IP network), clamp at a ceiling. Persist the model per device so the _second_ scan is fast from the first packet.

### 7.4 Retry budget, not retry loops

Give each request exactly **one** retry, and each _device_ a total retry budget (e.g. 3 failed requests → circuit opens). Retries must be:

-   Jittered (avoid synchronised retry storms).
-   Counted at one layer only (disable transport-level retries if the protocol layer retries).
-   Skipped for definitive negative answers (Modbus 0x0B, BACnet `unknown-object`) — retrying those is pure waste.

### 7.5 Cache aggressively, invalidate intelligently

Three cache tiers:

| Tier | Contents | TTL |
| --- | --- | --- |
| Identity | instance, vendor, model, firmware, max APDU, segmentation | Days–weeks; refresh on change |
| Structure | object list, point list, units, commandability | Hours–days; refresh on demand |
| Values | present values, status flags | Seconds; COV-driven |

A "quick scan" uses identity + structure cache and only re-verifies presence. A "deep scan" invalidates structure. A "full rescan" invalidates everything. Exposing these as three buttons instead of one is a major perceived-speed win — the quick scan on a known site can complete in under 5 seconds for 400 devices.

### 7.6 Persist incrementally

Write each device's result as it completes, in its own short transaction. With SQLite, use WAL mode and a single writer task consuming a queue (SQLite is fast but single-writer; concurrent writers will produce `database is locked` errors that look like application bugs). With Postgres, batch 50 devices per transaction. Either way: **never** hold a transaction open across network I/O.

### 7.7 Stream results to the UI

Use WebSocket or Server-Sent Events, not polling. Emit compact events:

```json
{"t":"device","instance":20102,"addr":"10.20.4.31","vendor":17,"status":"identified"}
{"t":"points","instance":20102,"count":42,"status":"complete"}
{"t":"error","instance":20103,"code":"read-timeout","detail":"RPM aborted after 2 attempts"}
{"t":"progress","done":318,"total":412,"eta_s":11}
```

The front end appends rows as events arrive. This is what makes a 90-second scan feel like a 3-second one.

### 7.8 Keep the event loop clean

-   Resolve DNS once, up front, in a thread pool — never per request.
-   Do JSON serialisation of large payloads off the loop (or stream it).
-   Use `asyncio`\-native DB drivers, or run sync DB calls in a thread pool.
-   Never `time.sleep`, never blocking socket calls, never `requests`.

A single blocking call in an async scanner can add seconds of latency to _every_ other in-flight request. This is the most common cause of "it's async but still slow."

* * *

## 8\. Responsiveness: the UI rules that matter

1.  **Render skeletons immediately.** Show expected rows (from cache) greyed out before the scan starts. The table is never empty.
2.  **Virtualise the table.** 5,000 points must scroll at 60 fps. Render only visible rows.
3.  **Never block the UI on a scan.** The scan is a background job with an ID; the UI subscribes to it.
4.  **Show per-device state, not just a global spinner.** A row that goes `probing → identified → reading points (12/42) → complete` tells the user far more than a progress bar.
5.  **Make cancel instant and lossless.** Cancel stops new work, lets in-flight requests finish or abort, and keeps everything already persisted.
6.  **Surface the error taxonomy inline.** Hovering a red row should explain _which_ of the six failure modes it is.
7.  **Provide a live log and a copyable diagnostic bundle.** One click to export "what happened" — invaluable for support and for the user's own trust.
8.  **Never reorder rows under the user's cursor.** Sort stably; new rows append or slot in predictably.

* * *

## 9\. Error handling: the discipline that separates great from good

### 9.1 Classify every failure at the source

Define a closed error enum and attach it at the point of failure, with the raw protocol detail preserved:

```
DNS_FAILURE, CONNECT_REFUSED, CONNECT_TIMEOUT, TLS_FAILURE,
NO_PROTOCOL_RESPONSE, MALFORMED_RESPONSE, PROTOCOL_REJECT,
PROTOCOL_ABORT, PROTOCOL_ERROR, SEGMENTATION_UNSUPPORTED,
APDU_TOO_SMALL, AUTH_FAILURE, DEVICE_BUSY, GATEWAY_NO_PATH,
TARGET_NO_RESPONSE, DUPLICATE_IDENTITY, UNSUPPORTED_SERVICE
```

Then map each to a user-facing sentence and a suggested action. `TARGET_NO_RESPONSE` on Modbus → "Unit ID 17 did not answer through gateway 10.20.4.9; the RTU device may be offline." `SEGMENTATION_UNSUPPORTED` on BACnet → "Device rejected a large request; the tool reduced batch size automatically."

### 9.2 Fail soft, always

No single device, subnet, or protocol error may abort the scan. Every stage wraps its work in a try/except that converts exceptions into classified results. The scan's exit status is "completed with N errors," never "crashed."

### 9.3 Validate before you trust

-   Reject I-Am packets whose source address doesn't match the expected network (spoofing or NAT artefacts).
-   Detect duplicate instances: same instance, two source addresses within one scan window → flag conflict, don't silently overwrite.
-   Validate BACnet APDU lengths and Modbus frame CRCs; a malformed response is a data point, not a crash.
-   Sanity-check point counts: a device reporting 50,000 objects is probably returning a malformed object list — cap and flag rather than allocating.

### 9.4 Make errors observable

Structured logs with correlation IDs (`scan_id`, `device_instance`, `request_id`), counters per error class, and timing histograms. If you can't answer "what was the p95 RPM latency on network 12 during last Tuesday's scan," you can't tune the tool.

### 9.5 Test with a hostile simulator

Build a device simulator that can be told to: delay responses, drop every Nth packet, return malformed frames, claim RPM support then abort, answer Who-Is but not unicast reads, return duplicate instances, and hold TCP connections open without responding. Run the full test suite against it in CI. This is how you get reliability without a building.

* * *

## 10\. Concrete performance targets

These are realistic numbers for a well-built tool on a normal commercial network. Use them as SLOs.

| Metric | Target |
| --- | --- |
| Time to first device row (local subnet, 200 devices) | < 2 s |
| Time to first device row (Modbus TCP, 20 IPs) | < 1.5 s |
| Full presence scan, 500 BACnet devices, single subnet | < 8 s |
| Full presence scan, 500 devices across 5 subnets via BBMD | < 20 s |
| Full point read, 500 devices / 20,000 points | < 90 s (background) |
| Quick re-scan using cache, 500 devices | < 6 s |
| Modbus unit-ID sweep, 247 IDs on one gateway | < 3 s |
| Modbus RTU port scan, 3 baud rates × 247 IDs | < 25 s |
| UI frame rate with 20,000 rows | 60 fps |
| Scan abort to UI-consistent state | < 300 ms |
| Crash/kill mid-scan, results recoverable | 100% of completed devices |

If your numbers are 5–10× these, one of the eight root causes in §6 is present.

* * *

## 11\. Recommended stack (and why)

-   **Core scanner:** Rust (tokio) or Go. Both give you cheap, safe concurrency at thousands of in-flight sockets, precise timeout control, and no GC pauses in the hot path. Python `asyncio` is acceptable for a first version and much faster to write; it becomes a bottleneck above roughly 1,000 concurrent sockets or when parsing large object lists.
-   **Protocol libraries:** `bacnet-stack` (C) wrapped, or a native Rust BACnet implementation; for Modbus, `tokio-modbus` (Rust) or `pymodbus` (Python). Write your own thin layer for APDU sizing and batch adaptation — most libraries expose the primitives but not the policy.
-   **State:** PostgreSQL for multi-user/cloud (ComfortPoint-class), SQLite WAL for single-technician desktop. Store raw protocol responses for a rolling window so you can replay and debug.
-   **Transport to UI:** WebSocket for bidirectional control (start/cancel/pause), SSE as a simpler read-only fallback.
-   **Front end:** React/Vue with a virtualised table (`tanstack/virtual`), a state store keyed by device instance, and an event reducer that applies streaming updates idempotently.
-   **Job orchestration:** a durable queue (Redis/RabbitMQ/Postgres `SKIP LOCKED`) so scans survive process restarts and can be resumed.

* * *

## 12\. Build order — a pragmatic roadmap

**MVP (2–3 weeks of focused work)**

1.  BACnet/IP broadcast Who-Is + I-Am parsing, device table with instance/address/vendor.
2.  Device object read + chunked `object-list` + RPM point read with adaptive batching.
3.  Modbus TCP connect + unit-ID sweep with FC 43/14 then FC 03 fallback.
4.  Streaming UI with skeletons, per-row status, cancel.
5.  SQLite persistence with incremental writes and a quick-rescan mode.

**V1 (adds trust)** 6. Full error taxonomy, live log, diagnostic export. 7. BBMD / foreign-device support with path provenance. 8. Duplicate-instance and drift detection. 9. Modbus RTU serial scan with baud/parity autodetect and baud-derived timeouts. 10. CSV/XLSX export with stable column contract.

**V2 (adds "great")** 11. Per-segment concurrency and adaptive timeout models persisted per device. 12. COV subscriptions with threshold warnings; polling fallback. 13. Register-map templates and heuristic mapping, clearly labelled. 14. Diff view between scans; commissioning reports. 15. Simulator-driven chaos test suite in CI.

* * *

## 13\. The anti-pattern checklist

If you're reviewing your own design, these are the questions that predict whether it will feel clunky:

-   [ ]  Does the UI wait for the whole scan before showing anything?
-   [ ]  Is there any `for` loop awaiting one request per point?
-   [ ]  Is the timeout a constant?
-   [ ]  Is concurrency a single global number?
-   [ ]  Does one unresponsive device delay the others?
-   [ ]  Is persistence written once at the end?
-   [ ]  Is there any blocking call inside the async loop?
-   [ ]  Are retries duplicated at two layers?
-   [ ]  Is a device identified by IP address?
-   [ ]  Does a protocol error ever abort the scan?
-   [ ]  Is there any cache between scans?
-   [ ]  Can the user tell _why_ a device is red?

A "no" to all twelve is a tool that will feel fast and trustworthy. Every "yes" is a specific, fixable source of the slowness and clunkiness you're trying to avoid.

* * *

## 14\. Summary

ComfortPoint Online is good because it gets identity, point modelling, and network citizenship right. A tool becomes great by adding four things on top: **two-phase discovery** so the first row appears in seconds, **adaptive timeouts and per-segment concurrency** so dead devices and slow buses don't dominate, **incremental persistence and streaming UI** so nothing is ever lost or invisible, and **a rigorous error taxonomy** so every red row explains itself.

The protocol work is well-understood — RPM batching and chunked object lists for BACnet, pipelined unit-ID probing and block reads for Modbus. The engineering work that actually determines whether the tool feels fast is the pipeline architecture, the concurrency scoping, and the honesty of the status model. Get those three right and the rest is features.