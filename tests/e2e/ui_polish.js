// UI polish e2e: navigation, labels and layout regressions found in the
// walkthrough.  Drives the real console in headless Chromium against the
// built-in loopback BACnet simulator.  Usage: node ui_polish.js <baseUrl>
// Prints one JSON line per check: {"id","ok","detail"} and exits 0.
const { chromium } = require("playwright");

const base = process.argv[2];
const results = [];
const check = (id, ok, detail) => results.push({ id, ok: !!ok, detail: detail === undefined ? "" : String(detail).slice(0, 400) });

async function api(path, body) {
  const res = await fetch(base + path, body === undefined ? {} : {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body),
  });
  return res.json();
}

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1500, height: 940 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  // A Content-Security-Policy violation is logged, not thrown: it counts as
  // a page error, so a policy that blocks part of the console fails here.
  page.on("console", (m) => {
    if (/Content Security Policy/i.test(m.text())) errors.push("CSP: " + m.text());
  });
  const inDevice = async () => (await page.locator("#deviceTabs").count()) > 0;
  const drawerOpen = () => page.$eval("#drawer", (d) => !d.hidden);

  try {
    await api("/api/simulator/start", {});
    await page.goto(base + "/");
    await page.click("#scanBtn");
    const card = page.locator('.arch-node[data-inst="1001"]').first();
    await card.waitFor({ timeout: 20000 });
    await card.click();
    const bo = page.locator('tr[data-key="4:101"]');
    await bo.waitFor({ timeout: 20000 });

    // ---- D-40 binary points speak the device's own Active_Text / Inactive_Text
    await bo.click();
    await page.locator("#cmdValue").waitFor({ timeout: 10000 });
    await page.waitForFunction(() => /Start/.test(document.querySelector("#cmdValue").textContent), null, { timeout: 8000 }).catch(() => {});
    const opts = await page.$$eval("#cmdValue option", (os) => os.map((o) => o.textContent.trim()));
    check("UI-P1 binary command options use device texts",
      opts.length === 2 && /Active.*Start/.test(opts[0]) && /Inactive.*Stop/.test(opts[1]), JSON.stringify(opts));
    const big = await page.locator("#drawer").innerText();
    check("UI-P1 drawer value uses device text", /Active \(Start\)/.test(big), big.slice(0, 120));

    // ---- Status column is never pushed out of view by the drawer
    const clip = await page.evaluate(() => {
      const th = [...document.querySelectorAll("table.points thead th")].find((h) => /status/i.test(h.textContent));
      const wrap = document.querySelector("table.points").closest(".table-wrap, .points-wrap, .card, section") || document.querySelector("table.points").parentElement;
      if (!th) return { found: false };
      const a = th.getBoundingClientRect(); const b = wrap.getBoundingClientRect();
      return { found: true, thRight: Math.round(a.right), wrapRight: Math.round(b.right), w: Math.round(a.width) };
    });
    check("UI-P2 Status column visible with drawer open",
      clip.found && clip.w > 0 && clip.thRight <= clip.wrapRight + 1, JSON.stringify(clip));

    // ---- D-42 one Escape = one step back
    await page.keyboard.press("Escape");
    await page.waitForTimeout(300);
    check("UI-P3 Escape closes the drawer only", !(await drawerOpen()) && (await inDevice()),
      `drawer=${await drawerOpen()} inDevice=${await inDevice()}`);
    await page.click("#pointSearch");
    await page.keyboard.type("fan");
    await page.keyboard.press("Escape");
    await page.waitForTimeout(300);
    check("UI-P3 Escape in a field stays in the device", await inDevice(), "left the device");
    await page.fill("#pointSearch", "");

    // ---- Device info Max APDU agrees with the I-Am
    await page.click('button[data-tab="info"]');
    const info = await page.locator("#devicePanel").innerText();
    const maxApdu = (info.match(/Max APDU\s+(\d+)/) || [])[1];
    check("UI-P4 Max APDU matches the I-Am (1476)", maxApdu === "1476", maxApdu);
    await page.click('button[data-tab="points"]');

    // ---- Alarms: badge and view agree; a row opens its point
    await page.click('.rail-btn[data-view="alarms"]');
    const chip = await page.locator("#main .chips").innerText();
    const badge = await page.$eval("#railAlarmCount", (b) => (b.hidden ? "0" : b.textContent.trim()));
    check("UI-P5 alarm badge equals alarms view", chip.includes(`${badge} active`), `badge ${badge} / ${chip}`);
    const row = page.locator("button.alarm-row").first();
    if (await row.count()) {
      await row.click();
      await page.waitForTimeout(800);
      const view = await page.$eval(".rail-btn.active", (b) => b.dataset.view);
      check("UI-P5 alarm row opens its point", view === "devices" && (await drawerOpen()),
        `view=${view} drawer=${await drawerOpen()}`);
      await page.keyboard.press("Escape");
    } else {
      check("UI-P5 alarm row opens its point", false, "no alarm rows (simulator BI 102 should alarm)");
    }

    // Leave the controller: the badge must not keep its alarm count.
    await page.click("#main h1");
    await page.keyboard.press("Escape");
    await page.waitForTimeout(400);
    const hidden = await page.$eval("#railAlarmCount", (b) => b.hidden);
    check("UI-P6 alarm badge clears when leaving the device", hidden && !(await inDevice()),
      `badge hidden=${hidden} inDevice=${await inDevice()}`);

    // ---- Count labels are singular for one
    await page.click('.rail-btn[data-view="settings"]');
    await page.locator("#cacheCount").waitFor({ timeout: 5000 });
    const mem = (await page.textContent("#cacheCount")).trim();
    check("UI-P7 singular count label", /^1 device in memory$/.test(mem) || /^(0|[2-9]\d*) devices in memory$/.test(mem), mem);

    check("UI-P no page errors", errors.length === 0, errors.join(" | "));
  } catch (exc) {
    check("e2e harness", false, exc.stack || exc);
  } finally {
    await browser.close();
    for (const r of results) console.log(JSON.stringify(r));
  }
})();
