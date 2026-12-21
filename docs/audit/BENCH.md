# Phase 4 benchmark

`tools/bench.py` measures bacpro on loopback against its own simulators,
which run in a separate process. Latency and loss are added in user space,
because this kernel has no netem. The docstring at the top of bench.py
explains each scenario.

* **base** is v1.9.0, main c0991fa (a `git archive` copy).
* **head** is audit/v1.10.
* Each figure is the median of 3 runs.
* A condition is written latency/loss: the added round trip in milliseconds,
  then the percentage of datagrams lost in each direction.

Raw results:

* `bench_base.json` and `bench_head.json`: the full matrix, with head at
  c65e507, before the fixes below;
* `soak_interim_10min.json`: the first 10 minutes of the soak. The
  4-hour soak was stopped at the owner's request and has no result.

## Targets

| Target | Result |
|---|---|
| First scan row < 1.5 s (1, 50, 250 controllers) | **Met** under every condition: 0.53–0.81 s, the same as base |
| 3,000 points < 2 s | **Met at 0 ms** (0.31 s) and with 2% loss at 0 ms (0.44 s). **Missed at 40 ms** (2.2 s, base 1.2 s) and at 200 ms (10.3 s, base 5.4 s). See "In-flight limit" |
| Write + read-back < 1 s | **Met** under every condition (0.004–0.61 s) |
| 247-unit Modbus sweep < 3 s | **Missed by base and head** (3.2–3.6 s). See "Sweep" |
| Start < 3 s | **Met**: 0.24 s (base 0.21 s) |
| Smooth scrolling at 10,000 rows | **Met**: 95th-percentile frame 16.8 ms, no long tasks (base 16.8 ms) |

## Slower than base, and what was done

"Slower" means more than 10% and more than 50 ms.

| Scenario | First matrix, head vs base | Cause | Now |
|---|---|---|---|
| write at 200 ms | 0.61 s vs 0.40 s | Head reads Priority_Array before a write, to find a value object that has none (the direct-write guard), one round trip more | In the console the point's drawer has already read the priority array before Write is pressed, so the write itself costs what base's does. bench.py now times it that way: 0.084 s vs 0.083 s at 40 ms. The cold figure is kept as `write_cold_s` |
| load_200 at 40 and 200 ms | 0.40 s vs 0.27 s | (1) a separate read of the object count after the RPM probe; (2) an identify read when a controller is opened by bare address without a scan; (3) the in-flight limit | (1) fixed in bf55455: the probe reads the count. (2) is not in the console's flow (scan, then open), and bench.py now scans first. (3) is below. Now 0.31 s vs 0.27 s at 40 ms |
| load_3000 and load_10000 at 40 and 200 ms | 2.28 s vs 1.24 s (3,000 points at 40 ms) | The in-flight limit | Unchanged, pending your decision: now 2.16 s vs 1.21 s |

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

Raising Balanced would weaken a network-load guard, so it waits for your
decision (PHASE5_PROPOSAL.md, item A).

## Sweep

The 247-unit Modbus TCP sweep takes 3.24 s on head and 3.25 s on base, with
three units present and the rest silent. Both open a new TCP connection for
each probe, 32 at a time, and wait 0.4 s for an absent unit: 8 rounds of
0.4 s.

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
