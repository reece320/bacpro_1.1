// N4 e2e: a hostile device's strings must never become markup.
// Usage: node hostile_ui.js <baseUrl> <bacnetTarget host:port> <instance> <modbusPort>
// Prints one JSON line per check: {"id","ok","detail"} and exits 0.
const { chromium } = require("playwright");

const [base, target, inst, mbPort] = process.argv.slice(2);
const results = [];
const check = (id, ok, detail) =>
  results.push({ id, ok: !!ok, detail: detail === undefined ? "" : String(detail).slice(0, 600) });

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
  page.on("dialog", async (d) => { errors.push("dialog: " + d.message()); await d.dismiss(); });

  // The Modbus writer renders before the link is up, so wait for the
  // connection itself and, if it never comes, report what the app said.
  async function waitModbusConnected(timeout) {
    try {
      await page.waitForFunction(() => /Disconnect/.test(
        (document.querySelector("#modConnectBtn") || {}).textContent || ""), null, { timeout });
    } catch (err) {
      const toasts = await page.locator(".toast").allInnerTexts().catch(() => []);
      throw new Error(`Modbus connect did not complete in ${timeout} ms; app said: ` +
        (toasts.join(" | ") || "nothing") + ` (${err.message.split("\n")[0]})`);
    }
  }

  // Every payload carries data-xss on the element it would create and bumps
  // window.__xss if its handler runs.  Give onerror/onload a moment to fire.
  async function clean(id) {
    await page.waitForTimeout(250);
    const state = await page.evaluate(() => ({
      ran: window.__xss || 0,
      injected: document.querySelectorAll("[data-xss]").length,
      where: Array.from(document.querySelectorAll("[data-xss]"))
        .slice(0, 3).map((n) => (n.parentElement ? n.parentElement.outerHTML.slice(0, 200) : "")),
    }));
    check(id, state.ran === 0 && state.injected === 0, JSON.stringify(state));
    // Judge each screen on its own: reset the counter and drop what was
    // injected so one failure does not mark every later screen.
    await page.evaluate(() => {
      window.__xss = 0;
      document.querySelectorAll("[data-xss]").forEach((n) => n.remove());
    });
  }

  async function openRow(key) {
    const row = page.locator(`tr[data-key="${key}"]`);
    await row.waitFor({ timeout: 15000 });
    await row.click();
    await page.locator("#drawer").waitFor({ state: "visible", timeout: 10000 });
    await page.waitForTimeout(600);
  }

  try {
    await page.goto(base + "/");
    await page.fill("#targetsInput", target);
    await page.click("#scanBtn");
    const node = page.locator(`.arch-node[data-inst="${inst}"]`).first();
    await node.waitFor({ timeout: 30000 });
    // Let the summary read finish so every Device property is on screen.
    await page.waitForFunction(() => /Model/.test(document.body.innerText), null, { timeout: 15000 })
      .catch(() => {});
    await page.waitForTimeout(800);
    // Sidebar card, architecture diagram and inventory table, as first drawn.
    await clean("first screen");
    // Re-render the summary so the table is judged on a fresh DOM.
    const sumRow = await page.locator(`.sum-row[data-inst="${inst}"]`).count();
    check("summary table present", sumRow === 1, sumRow);
    await page.click('.rail-btn[data-view="alarms"]');
    await page.click('.rail-btn[data-view="devices"]');
    await page.locator(`.sum-row[data-inst="${inst}"]`).waitFor({ timeout: 10000 });
    await clean("summary table");
    const shownAsText = await page.evaluate(() =>
      document.body.innerText.includes('Device<img src=x data-xss=1') &&
      document.body.innerText.includes("Model<img"));
    check("payload text visible", shownAsText,
      (await page.evaluate(() => document.body.innerText)).slice(0, 600));
    // Max_APDU answered with a CharacterString is not a number: the console
    // shows it as unknown, not as the device's text (vigilant's typed fields).
    const numberAsText = await page.evaluate(() =>
      document.body.innerText.includes("max_apdu<img") ||
      document.body.innerText.includes("database_revision<img"));
    check("string in a numeric property not shown", !numberAsText,
      (await page.evaluate(() => document.body.innerText)).slice(0, 600));

    await node.click();
    await page.locator('tr[data-key="2:1"]').waitFor({ timeout: 30000 });
    await page.waitForTimeout(800);
    await clean("points table");

    await openRow("2:1");
    await clean("drawer AV");
    // A write confirm card names the device and point: both are hostile.
    await page.fill("#cmdValue", "5");
    await page.click("#cmdWrite");
    await page.locator('[data-confirm-slot="cmd"] .confirm-card').waitFor({ timeout: 8000 });
    await clean("write confirm card");
    await page.click('[data-confirm-slot="cmd"] .confirm-ok');
    await page.waitForTimeout(1500);

    await openRow("2:2");
    await clean("drawer string present value");
    await openRow("2:3");
    await clean("drawer string units");
    await openRow("5:1");
    await clean("drawer BV");
    await openRow("19:1");
    await clean("drawer MSV");
    await page.keyboard.press("Escape");

    await page.click('button[data-tab="info"]');
    await page.waitForTimeout(600);
    await clean("device info");
    await page.click('button[data-tab="points"]');

    await page.click('.rail-btn[data-view="alarms"]');
    await page.waitForTimeout(800);
    await clean("alarms view");

    await page.click('.rail-btn[data-view="commissioning"]');
    await page.waitForTimeout(800);
    await clean("commissioning view");

    await page.click('.rail-btn[data-view="modbus"]');
    await page.locator("#modHost").waitFor({ timeout: 8000 });
    await page.fill("#modHost", "127.0.0.1");
    await page.fill("#modPort", String(mbPort));
    await page.click("#modConnectBtn");
    await waitModbusConnected(10000);
    await page.fill("#modScanStart", "1");
    await page.fill("#modScanEnd", "2");
    await page.click("#modScanBtn");
    await page.locator("#modScanList .scan-item").first().waitFor({ timeout: 20000 });
    const scanText = await page.locator("#modScanList").innerText();
    await clean("modbus scan list");
    check("modbus identification shown", /MbVendor<img/.test(scanText), scanText);
  } catch (err) {
    check("script completed", false, String(err && err.stack || err));
  }
  check("no page errors", errors.length === 0, errors.join(" | "));
  results.forEach((r) => console.log(JSON.stringify(r)));
  await browser.close();
})();
