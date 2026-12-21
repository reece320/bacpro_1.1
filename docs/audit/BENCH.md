# Phase 4 benchmark

`tools/bench.py` measures bacpro on loopback against its own simulators,
which run in a separate process. Latency and loss are added in user space,
because this kernel has no netem. The docstring at the top of bench.py
explains each scenario.

* **base** is v1.9.0, main c0991fa (a `git archive` copy).
* **head** is audit/v1.10 at bb695fb.
* Both were measured on 21 Dec 2026 with the same bench.py, on a quiet
  machine, in the isolated network namespace.
* Each figure is the median of 3 runs.
* A condition is written latency/loss: the added round trip in milliseconds,
  then the percentage of datagrams lost in each direction.

Raw results:

* `bench_base.json` and `bench_head.json`: the full matrix (base 604 s,
  head about 14 minutes);
* `bench_balanced8.json`: load_200 and load_3000 with the Balanced limit
  raised to v1.9's 8 requests in flight, an experiment for decision A (a
  scratch copy of 06a7ec7, not committed);
* `soak_interim_10min.json`: the first 10 minutes of the soak. The
  4-hour soak was stopped at the owner's request and has no result.

## Targets

| Target | Result |
|---|---|
| First scan row < 1.5 s (1, 50, 250 controllers) | **Met** under every condition: 0.53–0.81 s, the same as base |
| 3,000 points < 2 s | **Met at 0 ms** (0.30 s) and at 0 ms with 2% loss (0.57 s). **Missed at 40 ms** (2.12 s, base 1.20 s), at 40 ms with 2% loss (2.44 s, base 1.60 s) and at 200 ms (9.86 s; base 5.36 s, which also misses). See "In-flight limit" |
| Write + read-back < 1 s | **Met** under every condition (0.003–0.41 s), the same as base |
| 247-unit Modbus sweep < 3 s | **Missed by base and head** (3.24–3.63 s). See "Sweep" |
| Start < 3 s | **Met**: 0.24 s in the matrix (base 0.18 s). Over 15 starts each the medians are 0.191 s and 0.169 s. See "Start" |
| Smooth scrolling at 10,000 rows | **Met**: 95th-percentile frame 17 ms, no long tasks (base 17 ms) |

## Slower than base, and what was done

"Slower" means more than 10% and more than 50 ms.

| Scenario | Head vs base | Cause | Now |
|---|---|---|---|
| load_3000 and load_10000 at 40 and 200 ms, with and without loss; load_3000 at 0 ms; load_200 at 200 ms | 3,000 points at 40 ms: 2.12 s vs 1.20 s | The in-flight limit | Waits for your decision (A). With 8 in flight, head matches base in every one of these cells it was run on (below) |
| load_3000 at 40 ms with 2% loss, in the first head run (bbd9461) | 5.6 s vs 1.6 s | The adaptive timeout learned bacpro's own waits as the device's round trip | Fixed in 8d0b51b: 2.44 s. The rest is the in-flight limit. See "Loss" |
| start, in the first head run (06a7ec7) | 0.239 s vs 0.161 s (5 runs each) | The MS/TP module built a 256 × 256 CRC table at import: 31 ms | Fixed in bb695fb: 0.158 s vs 0.161 s (7 runs). The matrix's 0.24 s is the noise of 3 samples. See "Start" |
| write at 200 ms (earlier matrix) | 0.61 s vs 0.40 s | Head reads Priority_Array before a write, to find a value object that has none (the direct-write guard), one round trip more | In the console the point's drawer has already read the priority array before Write is pressed. bench.py times it that way: 0.405 s vs 0.403 s at 200 ms. The cold figure is kept as `write_cold_s` |
| load_200 at 40 and 200 ms (earlier matrix) | 0.40 s vs 0.27 s at 40 ms | (1) a separate read of the object count after the RPM probe; (2) an identify read when a controller is opened by bare address without a scan; (3) the in-flight limit | (1) fixed in bf55455. (2) is not in the console's flow (scan, then open), and bench.py now scans first. (3) is below. Now 0.31 s vs 0.27 s at 40 ms |

## In-flight limit

The rig counts the most requests one controller had waiting at once:

| | Balanced (default) | Fast | v1.9 |
|---|---|---|---|
| Plain controller | 4 | 8 | 8 per address (DEVICE_CONCURRENCY in server.py) |
| Router | 2 | 4 | the same 8 per address, shared by everything behind it |
| Routed controller | 1 | 2 | shares the router's 8 |

The limits are in bacnet/client.py `PACE_LIMITS` and are set by the "network
load" setting. A request never goes out past its limit.

Head's Balanced limit of 4 comes from the safety-review branch. That branch
used 4 per address, because 8 floods small controllers and 2-buffer routers.

The cost is set by the round trip. Opening a 3,000-point controller sends
about 190 RPMs. At 4 in flight and 40 ms, that is about 2 s; at 8 in flight,
about 1 s.

The experiment (`bench_balanced8.json`) raised only the plain-controller
limit of Balanced to 8; routers and routed controllers kept 2 and 1. It
covered load_200 and load_3000, not load_10000:

| Opening | base (8) | head (4) | head with 8 |
|---|---|---|---|
| 3,000 points, 0 ms | 0.22 s | 0.30 s | 0.25 s |
| 3,000 points, 40 ms | 1.20 s | 2.12 s | 1.21 s |
| 3,000 points, 200 ms | 5.36 s | 9.86 s | 5.36 s |
| 3,000 points, 0 ms, 2% loss | 0.46 s | 0.57 s | 0.43 s |
| 3,000 points, 40 ms, 2% loss | 1.60 s | 2.44 s | 1.42 s |
| 3,000 points, 200 ms, 2% loss | 6.41 s | 10.47 s | 5.97 s |
| 200 points, 200 ms | 1.23 s | 1.43 s | 1.23 s |

So the limit is the whole of the remaining gap in these cells, and with 8
head meets the 3,000-point target at 40 ms. No limit meets it at 200 ms:
190 RPMs, 8 at a time, at 0.2 s each is about 4.8 s.

Raising Balanced would weaken a network-load guard, so it waits for your
decision (PHASE5_PROPOSAL.md, item A).

## Loss

The first head run (bbd9461) took 5.6 s to open 3,000 points at 40 ms with
2% loss, against base's 1.6 s, with the same number of datagrams. A log of
every request in one load showed why. The adaptive timeout's samples were
0.086–0.17 s for a 0.04 s round trip, because each one included the wait
for an in-flight slot and, after a loss, the wait for the reply that never
came. Each lost datagram therefore raised the timeout, and one RPM was
re-sent only after 3.3 s.

8d0b51b samples only the time from sending a request to its answer
(tests/test_rtt_learning.py, failing first). The same load now takes
2.44 s; the rest is the in-flight limit (1.42 s with 8, above).

## Start

The first head run took 0.239 s to start against base's 0.161 s, over 5
runs each with compiled bytecode. `python -X importtime` put 31 ms of that
in bacnet.mstp, which built a 256 × 256 header CRC table at import (65,536
calls), MS/TP in use or not. bb695fb builds 256 entries instead; a test
checks all 65,536 pairs against the step function. The module now imports
in 0.8 ms.

Start is noisy at this scale. Over 15 starts each, with the same probe:

* base: median 0.169 s, all within 0.148–0.191 s;
* head: median 0.191 s, range 0.169–0.254 s, with 4 starts above 0.21 s.

The spread is in importing the server and creating the BACnet client (100
to 196 ms between the launcher's first two log lines); everything after
that takes a steady 20–30 ms. A 3-run median can land in head's tail, as
the matrix's 0.241 s did. Both are well inside the 3 s target.

## Sweep

The 247-unit Modbus TCP sweep takes 3.24–3.63 s on both head and base, with
three units present and the rest silent. Both open a new TCP
connection for each probe, 32 at a time, and wait 0.4 s for an absent unit:
8 rounds of 0.4 s.

Meeting 3 s would need either:

* more than 34 connections at once, which is worse for gateways that accept
  only a few connections (some site BMSs hold one); or
* a shorter wait, which would report slow units absent.

Accuracy and site safety outrank speed, so neither is done. The connection
pattern itself is a site risk. A safer design is slower; the options are in
PHASE5_PROPOSAL.md, item B.

## Soak

`tools/soak.py` ran the real app for 4 hours at 40 ms and 2% loss. During that
time a driver:

* polled a 3,000-point and a small controller every 3 s;
* read Modbus every 2 s;
* wrote and relinquished every 5 min;
* scanned every 15 min.

The 4-hour run was stopped at the owner's request after 16 minutes, so
there is no 4-hour result. The last interim result, at 10 minutes, is in
`soak_interim_10min.json`; it shows no failed requests or short polls,
but is too short to show leaks or slowdown. See AUDIT_PROGRESS.md.
