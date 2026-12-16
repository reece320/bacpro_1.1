// The status bar shows the interval the live poll really runs at, not a
// fixed "4 s" (friendly-bohr 6741c55).  Usage: node status_poll.js <baseUrl>
const { chromium } = require("playwright");

const [base] = process.argv.slice(2);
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
  const bar = () => page.textContent("#statusPoll");
  try {
    await api("/api/settings", { poll_ms: 10000 });
    await api("/api/simulator/start", {});
    await page.goto(base + "/");
    await page.waitForFunction(() => /\d/.test(
      (document.querySelector("#statusPoll") || {}).textContent || ""), null, { timeout: 5000 })
      .catch(() => {});
    const status = await api("/api/status");
    await page.waitForFunction((v) => ((document.querySelector(".rail-foot") || {}).textContent || "")
      .includes(v), status.version, { timeout: 5000 }).catch(() => {});
    check("the rail shows the version the service reports",
      (await page.textContent(".rail-foot")).trim() === "v" + status.version,
      `${await page.textContent(".rail-foot")} vs ${status.version}`);
    check("at start the bar shows the saved Refresh interval", /Live polling 10 s/.test(await bar()),
      await bar());
    await page.click("#scanBtn");
    const card = page.locator(".arch-node-main", { hasText: "AHU-1" }).first();
    await card.waitFor({ timeout: 20000 });
    await card.click();
    await page.locator('tr[data-key="2:101"]').waitFor({ timeout: 20000 });
    await page.waitForTimeout(500);
    check("with a device open it shows the interval in use", /Live polling 10 s/.test(await bar()),
      await bar());
    await page.click("#livePill");
    check("pausing says paused", /paused/i.test(await bar()), await bar());
    await page.click("#livePill");
    check("resuming shows the real interval again, not 4 s",
      /Live polling 10 s/.test(await bar()), await bar());
  } catch (err) {
    check("script completed", false, err.stack || err);
  } finally {
    check("no page errors", errors.length === 0, errors.join(" | "));
    await api("/api/settings/reset", {}).catch(() => {});
    await browser.close();
    for (const r of results) console.log(JSON.stringify(r));
  }
})();
