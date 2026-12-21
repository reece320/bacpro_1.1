# Phase 5: points screen, before and proposed after

Approved by the owner on 21 Dec 2026 ("Approve Phase 5") and built on
audit/v1.10: items 1-6 and the WCAG fixes in 8e89817, item 7 in cd5c42f,
item 8 in 8f6558b. The `*_after_*` screenshots are now of the built code
(tools/screenshots.py); `survey_after.json` is the proposal's
measurement, and tests/test_ui_sizes.py checks the built code at every
size.

## How this was measured

* bacpro's demo network, opened to AHU-1, with the Points tab, in Chromium.
* Five sizes:
  * 1280×720, 1366×768 and 1920×1080;
  * 125% scaling (1536×864 CSS pixels at 1.25);
  * 150% scaling (1280×720 CSS pixels at 1.5).
* Each size was shot twice: with the point drawer closed, and with it open.
* axe-core 4.14.1 checked the WCAG 2.0/2.1/2.2 A and AA rules, and the browser
  console was recorded.
* The raw results are in `phase5/survey_before.json` and
  `phase5/survey_after.json`.

| Size | Rows on screen, before → after | axe findings, before → after | Console errors |
|---|---|---|---|
| 1280×720 | 8 → 10 full rows (drawer closed) | 2 rules, 61 elements → 0 | 0 → 0 |
| 1366×768 | 12 → 13 | 2 rules, 68 elements → 0 | 0 → 0 |
| 1920×1080 | 13 → 14 | 2 rules, 70 elements → 0 | 0 → 0 |
| 125% | 13 → 14 | 2 rules, 72 elements → 0 | 0 → 0 |
| 150% | 10 → 12 (rows partly visible included) | 2 rules, 61 elements → 0 | 0 → 0 |

No size scrolls sideways, before or after.

Screenshots, before and after (`docs/audit/phase5/`):

* `points_before_1280x720.png` / `points_after_1280x720.png`
* `drawer_before_1280x720.png` / `drawer_after_1280x720.png`
* `points_before_1920x1080.png` / `points_after_1920x1080.png`
* `points_before_150pct.png` / `points_after_150pct.png`
* `drawer_before_150pct.png` / `drawer_after_150pct.png`

## Proposed changes

None of these removes a feature, changes saved data or touches a write
guard.

### Accessibility (WCAG 2.2 AA)

1. **Text contrast.**
   * The muted grey used for labels, units, instance numbers, table headings,
     the status bar and the breadcrumb was #6b7d8f. That is 3.7–4.2:1 on
     bacpro's backgrounds, under the 4.5:1 that AA needs for small text.
   * It becomes #5a6b7d, which is at least 4.7:1 on every panel background.
   * Six other colours are raised to 4.5:1 or better: the rail footer, the
     sidebar footer, the "silent" chips, the LIVE pill, and the BI and BO
     type badges.
   * The look is the same, a shade darker. axe found 60–78 elements before
     and finds none after.
2. **The drawer's resize handle states its width.**
   * The handle is a focusable separator, and its arrow keys already resize
     the drawer.
   * It had no value and no name, so a screen reader announced nothing. axe
     rates this critical.
   * It now carries `aria-valuenow`, `aria-valuemin`, `aria-valuemax` and
     the label "Point panel width".

### Layout: more of the point list at 1280×720

3. **One summary strip instead of four tall cards.**
   * Objects, Alarms, Faults and Overridden stay in the same order, with the
     same numbers and colours.
   * They sit in one 38-pixel strip instead of 85-pixel cards.
4. **One toolbar row.**
   * At 1280 the search box used to wrap onto a line of its own.
   * It now shares the filter row: it shrinks to 130 pixels before
     wrapping, and grows to 240.
5. **Title and chips on one line.**
   * The device's chips (instance, vendor, model, status, address) sit
     beside its name.
   * When they do not fit (drawer open at 1280), vendor, model and status
     are cut with an ellipsis, and each shows its full text as a tooltip.
   * The device instance and the address are never cut.
6. **"Advanced routing" is no longer cut to "Advanced routi…"** in the
   discovery sidebar at 1280. Its hint ("ARCNET / MS-TP") gives way
   instead.

Together, items 3–5 give the table about 110 pixels more at 1280×720:

| 1280×720 | Before | After |
|---|---|---|
| Point list, drawer closed | 8 full rows | 10 full rows |
| Point list, drawer open | 7 full rows | 9 full rows |

### Approved and built after the checkpoint

7. **Binary points show the device's own state texts in the table and the
   CSV.**
   * Today the table and CSV show "On" or "Off", and the device's
     Active_Text and Inactive_Text appear only in the drawer, for example
     "Occupied/Unoccupied".
   * This is an accuracy improvement.
   * It costs one extra request on the first open, for each batch of about
     30 binary points. The texts are then cached with the device, like
     State_Text is today.
8. **Reset all settings uses bacpro's inline confirmation card** instead of
   the browser's native confirm dialog, like every write does.

## Two speed decisions (Phase 4): decided by the owner on 21 Dec 2026

These come from the benchmark (docs/audit/BENCH.md). Each changes how hard
bacpro works a site's network, so the owner chose:

* **A: keep 4** requests in flight per controller at Balanced. No change.
* **B: pace-driven connections**, built in `8fc55c4`. Measured on
  loopback with the console's 0.3 s timeout, 247 ids take 74 s at Gentle,
  18 s at Balanced and 9 s at Fast.

The options as they were put:

* **A. Requests in flight per controller at the default "Balanced" pace.**
  * Head allows 4 requests in flight per controller at Balanced. v1.9
    allowed 8.
  * Head's limit came from the safety-review branch, which used 4, because 8
    floods small controllers and 2-buffer routers. Routers keep their own,
    lower limit either way.
  * The cost: opening a 3,000-point controller takes 2.2 s instead of 1.2 s
    at a 40 ms round trip. That misses the 2 s target.
  * The "Fast" pace already allows 8.
  * The options:
    * keep 4 (my recommendation);
    * raise Balanced to 6;
    * raise Balanced to 8, as in v1.9.
* **B. The Modbus TCP unit sweep (1–247).**
  * Both v1.9 and head open a new TCP connection for every probe, 32 at a
    time.
  * Many gateways accept only a few connections, and some site BMSs hold one
    of them. 32 at once can push the BMS off, or the gateway can refuse the
    connections. When a connection is refused, bacpro retries that unit
    rather than calling it absent.
  * The sweep takes 3.2 s against a 3 s target. It is bound by 0.4 s of
    silence per absent unit.
  * The options:
    * keep the current sweep;
    * move to the safety-review design: 2 persistent connections, one request
      at a time on each. That takes about 50 s when most units are silent,
      and far less when the gateway answers "absent" itself;
    * pace-driven connections: 1 at Gentle, 4 at Balanced, 8 at Fast. That
      takes about 25 s at Balanced when most units are silent.
