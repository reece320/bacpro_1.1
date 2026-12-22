// Drive the bacpro console in Chromium the way a technician does
// (friendly-bohr 248c89b tools/ui_e2e.js, adapted).
//
//   node tests/e2e/ui_flow.js <console URL> <control URL> <ports JSON>
//
// Started by test_browser.py, which serves the console against loopback
// simulators: the demo network behind router network 5, LARGE-4 (20,000
// points), FADING-1, GONE-1 and a router that never answers Who-Is, each on
// a port the OS chose (the ports JSON names them).  The control URL
// switches a simulator off (/stop/<name>) so offline behaviour can be seen.
//
// Changes from the branch: writes and relinquishes are confirmed through
// main's confirmation card (.confirm-ok), which main requires for every
// write; simulator ports come from the harness instead of 47870-47873.
// Prints PASS / FAIL lines and exits non-zero on any failure or any browser
// console error.  BACPRO_UI_SHOTS=<folder> also saves screenshots.
"use strict";
const { chromium } = require("playwright");
const path = require("path");
const fs = require("fs");

const [BASE, CTL, PORTS_JSON] = process.argv.slice(2);
const PORTS = JSON.parse(PORTS_JSON || "{}");
const at = (name) => `127.0.0.1:${PORTS[name]}`;
const SHOTS = process.env.BACPRO_UI_SHOTS || "";
let pass = 0;
let fail = 0;
function check(label, ok, detail) {
  if (ok) { pass += 1; console.log(`  PASS  ${label}`); }
  else { fail += 1; console.log(`  FAIL  ${label}  ${detail === undefined ? "" : JSON.stringify(detail)}`); }
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function shot(page, name) {
  if (!SHOTS) return;
  fs.mkdirSync(SHOTS, { recursive: true });
  await page.screenshot({ path: path.join(SHOTS, name + ".png") });
}

async function scan(page, targets) {
  await page.fill("#targetsInput", targets || "");
  await page.click("#scanBtn");
  await page.waitForFunction(() => document.querySelector("#scanBtn").disabled, null, { timeout: 5000 })
    .catch(() => {});
  await page.waitForFunction(() => !document.querySelector("#scanBtn").disabled, null, { timeout: 60000 });
}

async function openDevice(page, inst) {
  await page.click(`.sum-row[data-inst="${inst}"]`);
  await page.waitForSelector("#pointSearch", { timeout: 60000 });
}

// The point search box is drawn before the point rows arrive, so a step that
// clicks a row waits for an analog row (AV, else AO) to be drawn first.
async function analogRow(page) {
  const sel = 'tr.vrow[data-key^="2:"], tr.vrow[data-key^="1:"]';
  await page.waitForSelector(sel, { timeout: 30000 }).catch(() => null);
  return await page.$('tr.vrow[data-key^="2:"]') || await page.$('tr.vrow[data-key^="1:"]');
}

(async () => {
  const browser = await chromium.launch();
  const context = await browser.newContext({ viewport: { width: 1500, height: 940 },
                                             acceptDownloads: true, deviceScaleFactor: SHOTS ? 2 : 1 });
  const page = await context.newPage();
  // JavaScript errors always fail the run.  A failed request is the browser's
  // own log line for a non-2xx reply: expected only while a controller is
  // offline (the API answers 502 and the page says "Could not load device").
  const errors = [];
  const offlineReplies = [];
  let offlinePhase = false;
  page.on("pageerror", (e) => errors.push(String(e)));
  page.on("console", (m) => {
    if (m.type() !== "error") return;
    if (/^Failed to load resource/.test(m.text())) {
      (offlinePhase ? offlineReplies : errors).push(m.text());
    } else {
      errors.push(m.text());
    }
  });
  page.on("dialog", (d) => d.accept());

  await page.goto(BASE);
  await page.waitForSelector(".rail-btn");

  console.log("== rail ==");
  const rail = await page.$$eval(".rail-btn", (b) => b.map((x) => x.dataset.view));
  check("rail order: BACnet, Modbus, Alarms, Commands, Network, Settings",
        JSON.stringify(rail) === JSON.stringify(["devices", "modbus", "alarms", "commissioning", "network", "settings"]),
        rail);
  // The rail-foot is filled from the first /api/status reply, which can land
  // after the rail buttons appear (Windows CI 49918759089 read it empty).
  const railAsked = Date.now();
  await page.waitForFunction(
    () => (document.querySelector(".rail-foot")?.textContent || "").trim() !== "",
    null, { timeout: 10000 }).catch(() => {});
  const version = await page.textContent(".rail-foot");
  check("rail shows the version", /^v\d+\.\d+\.\d+$/.test(version.trim()),
        `${JSON.stringify(version)} after ${Date.now() - railAsked} ms`);

  console.log("== scan lands on Discovered devices ==");
  await scan(page, "");
  await page.waitForSelector(".sum-row");
  const heading = await page.textContent("#main h1");
  check("a scan lands on Discovered devices", heading.trim() === "Discovered devices", heading);
  check("no controller is opened automatically",
        !(await page.$("#pointSearch")) && !/#device-/.test(page.url()), page.url());
  const rows = await page.$$eval(".sum-row", (r) => r.map((x) => Number(x.dataset.inst)));
  check("the demo controllers are listed", [1001, 2002, 3003].every((i) => rows.includes(i)), rows);
  check("controllers behind the router are listed too", rows.length > 3, rows);
  check("routed controllers sit under their router in the tree",
        (await page.$$(".arch-node")).length >= rows.length);
  await shot(page, "summary");

  // "Scan again" used to throw a ReferenceError (startScan was never defined).
  const before = errors.length;
  await page.click("#sumScan");
  await page.waitForFunction(() => document.querySelector("#scanBtn").disabled, null, { timeout: 5000 })
    .then(() => true, () => false)
    .then((started) => check("Scan again starts a scan", started));
  await page.waitForFunction(() => !document.querySelector("#scanBtn").disabled, null, { timeout: 60000 });
  check("Scan again raised no error", errors.length === before, errors.slice(before));
  check("and lands on Discovered devices again",
        (await page.textContent("#main h1")).trim() === "Discovered devices");

  console.log("== open a controller, history, deep link ==");
  await openDevice(page, 1001);
  check("opening a controller sets #device-1001", page.url().endsWith("#device-1001"), page.url());
  await page.goBack();
  await page.waitForSelector(".sum-row");
  check("Back returns to Discovered devices", !(await page.$("#pointSearch")));
  await page.goForward();
  await page.waitForSelector("#pointSearch", { timeout: 30000 });
  check("Forward reopens the controller", page.url().endsWith("#device-1001"));
  await page.click("#crumbBack");
  await page.waitForSelector(".sum-row");
  check("All devices returns to the summary", !(await page.$("#pointSearch")));

  const deep = await context.newPage();
  deep.on("pageerror", (e) => errors.push(String(e)));
  await deep.goto(BASE + "/#device-1001");
  const opened = await deep.waitForSelector("#pointSearch", { timeout: 30000 }).then(() => true, () => false);
  check("a #device-1001 link opens that controller on a fresh page", opened);
  await deep.close();

  // The status bar used to say "Live polling 4 s" whatever the Refresh
  // interval was set to.
  await context.request.post(BASE + "/api/settings", { data: { poll_ms: 6000 } });
  const slow = await context.newPage();
  slow.on("pageerror", (e) => errors.push(String(e)));
  await slow.goto(BASE + "/#device-1001");
  await slow.waitForSelector("#pointSearch", { timeout: 30000 });
  const label = await slow.waitForFunction(
    () => (document.querySelector("#statusPoll") || {}).textContent === "Live polling 6 s",
    null, { timeout: 20000 }).then(() => "Live polling 6 s",
    async () => slow.textContent("#statusPoll"));
  check("the status bar shows the configured refresh interval", label === "Live polling 6 s", label);
  await slow.close();
  await context.request.post(BASE + "/api/settings", { data: { poll_ms: 4000 } });

  console.log("== drawer and Escape ==");
  await openDevice(page, 1001);
  await shot(page, "points");
  const avRow = await analogRow(page);
  check("AHU-1 has a commandable analog point", !!avRow);
  await avRow.click();
  await page.waitForSelector("#drawer:not([hidden]) #cmdValue");
  check("clicking a point opens the drawer", true);
  await page.keyboard.press("Escape");
  await sleep(300);
  const drawerHidden = await page.$eval("#drawer", (d) => d.hidden);
  const stillOnDevice = !!(await page.$("#pointSearch"));
  check("Escape closes the drawer", drawerHidden);
  check("and only the drawer: the controller stays open", stillOnDevice);
  await page.keyboard.press("Escape");
  await sleep(300);
  check("a second Escape steps back to the summary", !(await page.$("#pointSearch")));

  console.log("== command entry survives polling; write and relinquish ==");
  await openDevice(page, 1001);
  const cmdRow = await analogRow(page);
  check("the analog point is listed again", !!cmdRow);
  await cmdRow.click();
  await page.waitForSelector("#cmdValue");
  await page.fill("#cmdValue", "42.5");
  await page.dispatchEvent("#cmdValue", "input");
  await sleep(9000);                                   // two 4 s polls
  check("a half-typed command survives two polls", (await page.inputValue("#cmdValue")) === "42.5",
        await page.inputValue("#cmdValue"));
  check("Holding your entered value is shown", await page.isVisible("#cmdHold"));
  await page.click("#cmdReset");
  await sleep(300);
  check("use live value drops the hold", !(await page.isVisible("#cmdHold")));
  await page.fill("#cmdValue", "33");
  await page.dispatchEvent("#cmdValue", "input");
  await page.selectOption("#cmdPriority", "8").catch(() => page.fill("#cmdPriority", "8"));
  await page.click("#cmdWrite");
  await page.click(".confirm-ok");            // main: every write is confirmed
  await sleep(1500);
  const written = await page.$eval("#drawer", (d) => d.textContent);
  check("the written value shows in the drawer", written.includes("33"), written.slice(0, 200));
  await shot(page, "drawer");
  await sleep(4500);                                   // one poll after the write
  const badge = await page.$$eval("tr.vrow", (r) => r.some((x) => /written/i.test(x.innerHTML)));
  check("the point carries the Written badge after the next poll", badge);
  const shownValue = await page.$eval("tr.vrow.selected", (r) => r.textContent).catch(() => "");
  check("the poll after the write shows the written value, not the old one",
        shownValue.includes("33"), shownValue);
  await page.click("#cmdRelinquish");
  await page.click(".confirm-ok");            // main: every relinquish is confirmed
  await sleep(1500);
  await page.keyboard.press("Escape");
  await sleep(300);

  console.log("== polling never rebuilds what the operator is doing ==");
  await page.fill("#pointSearch", "Temp");
  await page.dispatchEvent("#pointSearch", "input");
  await page.click('.filter-chip[data-filter="analog"]');
  await page.fill("#pointSearch", "Temp");
  await page.dispatchEvent("#pointSearch", "input");
  await sleep(9000);
  check("search text survives polling", (await page.inputValue("#pointSearch")) === "Temp");
  check("the active filter chip survives polling",
        await page.$eval('.filter-chip[data-filter="analog"]', (c) => c.classList.contains("active")));
  const download = page.waitForEvent("download");
  await page.click("#exportCsv");
  const file = await (await download).path();
  const csv = fs.readFileSync(file, "utf8").trim().split(/\r?\n/);
  const shown = await page.$$eval("tr.vrow", (r) => r.length);
  check("CSV exports the filtered table, not every object", csv.length - 1 === shown,
        { csvRows: csv.length - 1, tableRows: shown });
  check("every exported row matches the search", csv.slice(1).every((l) => /temp/i.test(l)),
        csv.slice(1, 4));
  await page.click('.filter-chip[data-filter="all"]');
  await page.fill("#pointSearch", "");
  await page.dispatchEvent("#pointSearch", "input");
  await page.click("#crumbBack");

  console.log("== a point with no description ==");
  await openDevice(page, 1001);
  await page.click('tr.vrow[data-key="2:102"]');
  await page.waitForSelector("#drawer:not([hidden]) #cmdValue");
  await sleep(600);
  const drawerText = await page.$eval("#drawer", (d) => d.textContent);
  check("an undescribed point says so instead of inventing one",
        /no description on device/i.test(drawerText) && /not reported by this controller/i.test(drawerText),
        drawerText.slice(0, 300));
  await shot(page, "obscure");
  await page.keyboard.press("Escape");
  await page.click("#crumbBack");

  console.log("== 20,000 points: virtualised table ==");
  await scan(page, at("big"));
  await page.waitForSelector('.sum-row[data-inst="4004"]');
  const loadStart = Date.now();
  await page.click('.sum-row[data-inst="4004"]');
  const sawTimer = await page.waitForSelector("#loadingElapsed", { timeout: 5000 })
    .then(() => true, () => false);
  check("the loading page is shown while the controller loads", sawTimer);
  await page.waitForSelector("#pointSearch", { timeout: 120000 });
  const loadMs = Date.now() - loadStart;
  console.log(`        LARGE-4 (20,000 points) opened in ${(loadMs / 1000).toFixed(1)} s`);
  const domRows = await page.$$eval("tr.vrow", (r) => r.length);
  check("20,000 points keep only a few dozen rows in the DOM", domRows > 5 && domRows <= 60, domRows);
  await page.$eval(".table-scroll", (w) => { w.scrollTop = 400000; w.dispatchEvent(new Event("scroll")); });
  await sleep(400);
  const scrolled = await page.$$eval("tr.vrow", (r) => r.map((x) => x.dataset.key));
  check("scrolling renders rows deep in the list", scrolled.some((k) => Number(k.split(":")[1]) > 5000),
        scrolled.slice(0, 2));
  const top = await page.$eval(".table-scroll", (w) => w.scrollTop);
  await sleep(9000);
  const topAfter = await page.$eval(".table-scroll", (w) => w.scrollTop);
  check("scroll position survives polling", Math.abs(top - topAfter) < 2, { top, topAfter });
  await page.click("#crumbBack");

  console.log("== offline controllers ==");
  offlinePhase = true;
  await scan(page, `${at("fading")}, ${at("gone")}`);
  await page.waitForSelector('.sum-row[data-inst="720001"]');
  await openDevice(page, 710001);
  const control = await context.newPage();
  await control.goto(CTL + "/stop/fading").catch(() => {});
  await control.close();
  await page.bringToFront();
  const notAnswering = await page.waitForFunction(
    () => /Not answering · last values \d/.test(document.querySelector("#statusUpdated").textContent),
    null, { timeout: 30000 }).then(() => true, () => false);
  check("a controller that goes offline shows Not answering · last values HH:MM:SS", notAnswering,
        await page.textContent("#statusUpdated"));
  check("its last values stay on screen", (await page.$$eval("tr.vrow", (r) => r.length)) > 0);
  await page.click("#crumbBack");

  const ctl = await context.newPage();
  await ctl.goto(CTL + "/stop/gone").catch(() => {});
  await ctl.close();
  await page.click('.sum-row[data-inst="720001"]');
  const failed = await page.waitForSelector("#retryLoad", { timeout: 60000 }).then(() => true, () => false);
  check("a controller that cannot be read shows Could not load device", failed);
  check("with Try again and Diagnose", !!(await page.$("#retryLoad")) && !!(await page.$("#diagnoseLoad")));
  if (failed) {
    await page.click("#diagnoseLoad");
    const diag = await page.waitForFunction(() => document.querySelector("#diagOut")
      && document.querySelector("#diagOut").textContent.trim().length > 10, null, { timeout: 30000 })
      .then(() => true, () => false);
    check("Diagnose explains what each route did", diag);
    await shot(page, "could-not-load");
  }
  await page.click("#crumbBack").catch(() => {});

  offlinePhase = false;
  check("the offline controller's failed reads were answered 502, nothing else",
        offlineReplies.every((t) => /502/.test(t)), offlineReplies);

  console.log("== router that does not answer Who-Is: ghost node ==");
  await scan(page, at("router"));
  await page.waitForSelector('.sum-row[data-inst="7001"]', { timeout: 30000 });
  check("architecture tree draws the silent router as a ghost node",
        !!(await page.$(".arch-node.ghost")));
  check("its three controllers on network 7 are listed",
        (await page.$$eval(".sum-row", (r) => r.map((x) => x.dataset.inst)))
          .filter((i) => ["7001", "7002", "7003"].includes(i)).length === 3);
  await shot(page, "router-ghost");

  console.log("== Network view keeps a typed BBMD address ==");
  await page.click('.rail-btn[data-view="network"]');
  await page.waitForSelector("#bbmdInput");
  await page.fill("#bbmdInput", "10.20.30.40");
  await page.dispatchEvent("#bbmdInput", "input");
  await sleep(9000);
  check("a typed BBMD address survives refreshes", (await page.inputValue("#bbmdInput")) === "10.20.30.40",
        await page.inputValue("#bbmdInput"));
  for (const view of ["modbus", "alarms", "commissioning", "settings", "devices"]) {
    await page.click(`.rail-btn[data-view="${view}"]`);
    await sleep(500);
  }
  check("every rail view opens", true);

  check("no browser console errors at any point", errors.length === 0, errors.slice(0, 5));
  await browser.close();
  console.log(`\n${pass} passed, ${fail} failed`);
  process.exit(fail ? 1 : 0);
})().catch((err) => {
  console.log(`  FAIL  the browser run stopped: ${err && err.stack ? err.stack.split("\n").slice(0, 3).join(" | ") : err}`);
  console.log(`\n${pass} passed, ${fail + 1} failed`);
  process.exit(1);
});
