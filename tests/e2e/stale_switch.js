// After a large controller, a small one is polled at its own interval, so a
// small controller that stops answering is shown as not answering within one
// poll.  Usage: node stale_switch.js <baseUrl> <targets> <muteFlagPath>
const fs = require("fs");
const { chromium } = require("playwright");

const [base, targets, muteFlag] = process.argv.slice(2);
const results = [];
const check = (id, ok, detail) =>
  results.push({ id, ok: !!ok, detail: detail === undefined ? "" : String(detail).slice(0, 600) });

async function api(path, body) {
  const res = await fetch(base + path, body === undefined ? {} : {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body),
  });
  return res.json();
}

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1366, height: 768 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  try {
    await api("/api/settings", { poll_ms: 4000 });
    await page.goto(base + "/");
    await page.fill("#targetsInput", targets);
    await page.click("#scanBtn");
    await page.waitForSelector('.sum-row[data-inst="4004"]', { timeout: 30000 });
    await page.waitForSelector('.sum-row[data-inst="1001"]', { timeout: 30000 });

    // The large controller: 5,000 objects, so its poll interval is ~24 s.
    await page.click('.sum-row[data-inst="4004"]');
    await page.waitForSelector("#pointSearch", { timeout: 60000 });
    await page.waitForFunction(() => /^Updated/.test(
      (document.querySelector("#statusUpdated") || {}).textContent || ""), null, { timeout: 60000 });
    // Wait for a poll of it: that poll sets the next timer from its size.
    await page.waitForRequest((r) => r.url().includes("/api/device") && r.url().includes("instance=4004"),
      { timeout: 30000 });
    const bigBar = await page.textContent("#statusPoll");

    // Switch to the small controller, then take it off the air.
    await page.click("#crumbBack");
    await page.click('.sum-row[data-inst="1001"]');
    await page.waitForSelector("#pointSearch", { timeout: 30000 });
    await page.waitForFunction(() => /^Updated/.test(
      (document.querySelector("#statusUpdated") || {}).textContent || ""), null, { timeout: 30000 });
    const smallBar = await page.textContent("#statusPoll");
    check("the status bar shows the small controller's interval after the switch",
      /Live polling 4 s/.test(smallBar), `large: ${bigBar} / small: ${smallBar}`);
    fs.writeFileSync(muteFlag, "");
    const started = Date.now();
    const shown = await page.waitForFunction(() => /Not answering/.test(
      (document.querySelector("#statusUpdated") || {}).textContent || ""), null, { timeout: 12000 })
      .then(() => true, () => false);
    check("a small controller that stops answering is flagged within one poll, not the large one's",
      shown, `${await page.textContent("#statusUpdated")} after ${Date.now() - started} ms` +
      ` (large controller's bar said "${bigBar}")`);
  } catch (err) {
    check("script completed", false, err.stack || err);
  } finally {
    check("no page errors", errors.length === 0, errors.join(" | "));
    await api("/api/settings/reset", {}).catch(() => {});
    await browser.close();
    for (const r of results) console.log(JSON.stringify(r));
  }
})();
