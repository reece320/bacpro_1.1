// The BBMD card on the Network view: a failing renewal is shown with the
// time left before the BBMD drops this PC, and Unregister says whether the
// BBMD confirmed the removal (friendly-bohr bb27292).
// Usage: node bbmd_status.js <baseUrl>
// /api/bbmd/status and /api/bbmd/unregister are stubbed.  One JSON line per check.
const { chromium } = require("playwright");

const [base] = process.argv.slice(2);
const results = [];
const check = (id, ok, detail) =>
  results.push({ id, ok: !!ok, detail: detail === undefined ? "" : String(detail).slice(0, 600) });

const HOSTILE = '<img src=x onerror="window.__pwned=1">';
const stub = { foreign: null, deleted: null };

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1366, height: 768 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  page.on("console", (m) => {
    if (/Content Security Policy/i.test(m.text())) errors.push("CSP: " + m.text());
  });
  await page.route("**/api/bbmd/status", (route) => route.fulfill({
    contentType: "application/json",
    body: JSON.stringify({ foreign: stub.foreign, simulator: null }),
  }));
  await page.route("**/api/bbmd/unregister", (route) => {
    stub.foreign = null;
    return route.fulfill({ contentType: "application/json",
      body: JSON.stringify({ ok: true, foreign: null, deleted: stub.deleted }) });
  });
  const statusText = () => page.textContent("#main .mod-card .mod-status");
  // The Network view renders the last known status first and then fetches a
  // fresh one: wait (up to 5 s) for the stubbed answer to show before
  // reading, else the read races the fetch.  A mismatch still fails below.
  const open = async (expect) => {
    await page.click('.rail-btn[data-view="network"]');
    await page.waitForSelector("#bbmdBtn", { timeout: 10000 });
    if (expect) {
      await page.waitForFunction(
        (src) => new RegExp(src).test(
          (document.querySelector("#main .mod-card .mod-status") || {}).textContent || ""),
        expect.source, { timeout: 5000 }).catch(() => {});
    }
  };

  try {
    await page.goto(base + "/");
    stub.foreign = { bbmd: "10.9.9.9:47808", ttl: 300, age: 400, renewed_age: 12,
                     renewals: 2, expires_in: 318, ok: true, last_error: null };
    await open(/renewed 12 s ago/);
    let text = await statusText();
    check("a healthy registration says when it was last renewed",
      /Registered with 10\.9\.9\.9:47808/.test(text) && /renewed 12 s ago/.test(text), text);
    check("the dot is on for a healthy registration",
      await page.$eval("#main .mod-card .mod-status .dot", (d) => d.classList.contains("on")));

    stub.foreign = { bbmd: "10.9.9.9:47808", ttl: 300, age: 700, renewed_age: 310,
                     renewals: 2, expires_in: 20.4, ok: false,
                     last_error: "No BVLC reply " + HOSTILE };
    await page.click('.rail-btn[data-view="devices"]').catch(() => {});
    await open(/failing/);
    text = await statusText();
    check("a failing renewal is shown with the BBMD's last answer",
      /Renewal with 10\.9\.9\.9:47808 failing/.test(text) && text.includes("No BVLC reply <img"), text);
    check("the time left before the BBMD drops this PC is shown",
      /drops this PC in 20 s/.test(text), text);
    check("the dot is off while the renewal fails",
      !(await page.$eval("#main .mod-card .mod-status .dot", (d) => d.classList.contains("on"))));

    stub.deleted = { ok: false, message: "No BVLC reply (function 0x00)" };
    await page.click("#bbmdBtn");
    await page.waitForFunction(() => /did not confirm/.test(document.body.textContent),
      null, { timeout: 10000 });
    check("unregister says when the BBMD did not confirm the removal", true);

    stub.foreign = { bbmd: "10.9.9.9:47808", ttl: 300, age: 1, renewed_age: 1, renewals: 0,
                     expires_in: 329, ok: true, last_error: null };
    stub.deleted = { ok: true, message: "Successful completion", address: "10.0.0.5:51000" };
    await page.click('.rail-btn[data-view="devices"]').catch(() => {});
    await open(/renewed 1 s ago/);
    await page.click("#bbmdBtn");
    await page.waitForFunction(() => /removed from the BBMD/.test(document.body.textContent),
      null, { timeout: 10000 });
    check("unregister says the entry was removed from the BBMD", true);
    check("nothing from the stubs ran as HTML",
      !(await page.evaluate(() => window.__pwned)) && !(await page.$("#main .mod-card img")));
  } catch (err) {
    check("script completed", false, err && err.stack ? err.stack : err);
  }
  check("no page errors", errors.length === 0, errors.join(" | "));
  await browser.close();
  results.forEach((r) => console.log(JSON.stringify(r)));
})();
