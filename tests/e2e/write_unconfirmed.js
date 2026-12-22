// A write whose reply was lost, and the heartbeat of a hidden page.
// Usage: node write_unconfirmed.js <baseUrl> <target> <deviceInstance>
const { chromium } = require("playwright");

const [base, target, inst] = process.argv.slice(2);
const results = [];
const check = (id, ok, detail) =>
  results.push({ id, ok: !!ok, detail: detail === undefined ? "" : String(detail).slice(0, 600) });

(async () => {
  const browser = await chromium.launch();
  const errors = [];
  try {
    const hidden = await browser.newPage();
    await hidden.addInitScript(() => {
      Object.defineProperty(document, "visibilityState", { get: () => "hidden" });
      Object.defineProperty(document, "hidden", { get: () => true });
    });
    let pings = 0;
    hidden.on("request", (r) => { if (r.url().endsWith("/api/ping")) pings += 1; });
    await hidden.goto(base + "/");
    await hidden.waitForTimeout(6000);
    check("a hidden page keeps its heartbeat", pings >= 2, pings);
    await hidden.close();

    const page = await browser.newPage({ viewport: { width: 1366, height: 768 } });
    page.on("pageerror", (e) => errors.push(String(e)));
    await page.goto(base + "/");
    await page.fill("#targetsInput", target);
    await page.click("#scanBtn");
    await page.waitForSelector(`.sum-row[data-inst="${inst}"]`, { timeout: 30000 });
    await page.click(`.sum-row[data-inst="${inst}"]`);
    await page.click('tr.vrow[data-key="1:101"]', { timeout: 30000 });
    await page.waitForSelector("#cmdPriority");
    await page.waitForTimeout(800);
    await page.fill("#cmdValue", "33");
    await page.click("#cmdWrite");
    await page.locator('[data-confirm-slot="cmd"] .confirm-ok').click();
    await page.locator(".toast", { hasText: "may have applied" }).waitFor({ timeout: 15000 });
    await page.waitForTimeout(800);
    const toast = (await page.locator(".toast").allInnerTexts()).join(" | ");
    check("the toast says what was read back", /may have applied/.test(toast) &&
      /priority 8 holds 33/.test(toast), toast);
    const badge = page.locator('tr.vrow[data-key="1:101"] .written-badge');
    check("the point is badged as possibly written", await badge.count() === 1 &&
      /may have been written/.test(await badge.getAttribute("title")),
      await badge.count() ? await badge.getAttribute("title") : "no badge");
    const slots = await page.locator("#prioTable .prio-value").allInnerTexts();
    check("the priority array is read again", slots.some((t) => /^33/.test(t)), slots.join(","));
    await page.click('.rail-btn[data-view="commissioning"]');
    const pill = page.locator(".audit-row .outcome").first();
    await pill.waitFor({ timeout: 8000 });
    check("the Command log calls it unconfirmed, not failed",
      (await pill.innerText()) === "unconfirmed" &&
      /unconfirmed/.test(await pill.getAttribute("class")) &&
      /1 unconfirmed/.test(await page.textContent(".device-header")) &&
      /0 failed/.test(await page.textContent(".device-header")),
      await page.textContent("#main"));
  } catch (err) {
    check("script completed", false, err.stack || err);
  }
  check("no page errors", errors.length === 0, errors.join(" | "));
  await browser.close();
  for (const r of results) console.log(JSON.stringify(r));
})();
