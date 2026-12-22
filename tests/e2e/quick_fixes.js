// Small console details: the BACnet name, one time format, "/" to search.
// Usage: node quick_fixes.js <baseUrl> <target> ; device 1001 is opened.
// The browser is US English, whose own clock would say "9:42:01 PM".
const { chromium } = require("playwright");

const [base, target] = process.argv.slice(2);
const results = [];
const check = (id, ok, detail) =>
  results.push({ id, ok: !!ok, detail: detail === undefined ? "" : String(detail).slice(0, 600) });

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1366, height: 768 }, locale: "en-US" });
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  const text = async (sel) => ((await page.textContent(sel)) || "").trim();
  const focused = () => page.evaluate(() => (document.activeElement || {}).id || "");
  try {
    await page.goto(base + "/");
    check("the menu says BACnet", (await text('.rail-btn[data-view="devices"] span')) === "BACnet",
      await text('.rail-btn[data-view="devices"] span'));
    await page.keyboard.press("/");
    check("with no points on screen / does nothing", (await focused()) !== "pointSearch");
    await page.fill("#targetsInput", target);
    await page.click("#scanBtn");
    await page.waitForSelector('.sum-row[data-inst="1001"]', { timeout: 30000 });
    await page.waitForFunction(() => /Scanned/.test(document.querySelector("#statusUpdated").textContent),
      null, { timeout: 15000 });
    const scanned = await text("#statusUpdated");
    check("the scan time is in 24-hour form",
      /\b([01]\d|2[0-3]):[0-5]\d:[0-5]\d$/.test(scanned) && !/[AP]M/i.test(scanned), scanned);
    await page.click('.sum-row[data-inst="1001"]');
    await page.waitForSelector("table.points tr.vrow", { timeout: 15000 });

    await page.locator("table.points tr.vrow").first().focus();
    await page.keyboard.press("/");
    check("/ goes to the point search", (await focused()) === "pointSearch", await focused());
    check("the / itself is not typed", (await page.inputValue("#pointSearch")) === "",
      await page.inputValue("#pointSearch"));
    await page.keyboard.type("fan");
    await page.keyboard.press("/");
    check("inside a box / is an ordinary character",
      (await page.inputValue("#pointSearch")) === "fan/", await page.inputValue("#pointSearch"));
    await page.fill("#pointSearch", "");

    // Not while a write is waiting for its answer: the focus stays on it.
    await page.click('tr.vrow[data-key="2:101"]');
    await page.waitForSelector("#cmdWrite:not([disabled])");
    await page.waitForTimeout(600);
    await page.fill("#cmdValue", "21");
    await page.click("#cmdWrite");
    await page.waitForSelector(".confirm-card");
    await page.keyboard.press("/");
    check("/ does not leave an open write confirmation", (await focused()) !== "pointSearch");
    await page.keyboard.press("Escape");

    await page.route("**/api/audit", (route) => route.fulfill({ json: { entries: [
      { time: new Date(2026, 0, 5, 21, 7, 9).getTime() / 1000, action: "bbmd-register",
        target: "10.0.0.1", ttl: 300, ok: true }] } }));
    await page.click('.rail-btn[data-view="commissioning"]');
    await page.waitForFunction(() => /10\.0\.0\.1/.test(document.querySelector("#main").textContent),
      null, { timeout: 5000 });
    const log = await text("#main");
    check("the command log is in 24-hour form", /21:07:09/.test(log) && !/\d [AP]M/.test(log), log);
  } catch (err) {
    check("script completed", false, err.stack || err);
  }
  check("no page errors", errors.length === 0, errors.join(" | "));
  await browser.close();
  for (const r of results) console.log(JSON.stringify(r));
})();
