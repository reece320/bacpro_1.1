// "Reset to defaults" asks in bacpro's inline confirmation card, like every
// write, not in the browser's native confirm dialog (Phase 5 item 8).
// Usage: node settings_reset.js <baseUrl>.  One JSON line per check.
const { chromium } = require("playwright");

const [base] = process.argv.slice(2);
const results = [];
const check = (id, ok, detail) =>
  results.push({ id, ok: !!ok, detail: detail === undefined ? "" : String(detail).slice(0, 600) });
const settings = async () => (await fetch(base + "/api/settings")).json();
const post = (path, body) => fetch(base + path, {
  method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) });

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1366, height: 768 } });
  const errors = [];
  const dialogs = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  // A native dialog is itself a failure; dismissing it answers "no".
  page.on("dialog", async (d) => { dialogs.push(d.message()); await d.dismiss(); });
  try {
    await post("/api/settings", { poll_ms: 7000 });
    await page.goto(base + "/");
    await page.click('.rail-btn[data-view="settings"]');
    await page.waitForSelector("#settingsReset", { timeout: 10000 });

    await page.click("#settingsReset");
    const card = page.locator('[data-confirm-slot="reset"] .confirm-card[role="alertdialog"]');
    const shown = await card.waitFor({ timeout: 3000 }).then(() => true, () => false);
    check("the reset asks in the inline confirmation card", shown && dialogs.length === 0,
          `card ${shown}, native ${JSON.stringify(dialogs)}`);
    const text = shown ? await card.innerText() : "";
    check("the card says what is reset and what is kept",
          /factory default/i.test(text) && /command log/i.test(text), text);
    const focused = await page.evaluate(() =>
      (document.activeElement || {}).className || "");
    check("Cancel has the focus, not Reset", /confirm-cancel/.test(focused), focused);

    // Cancel and Esc both answer no: nothing is reset.
    if (shown) await card.locator(".confirm-cancel").click();
    const afterCancel = await settings();
    check("Cancel resets nothing", afterCancel.poll_ms === 7000, afterCancel.poll_ms);
    await page.click("#settingsReset");
    await card.waitFor({ timeout: 3000 }).catch(() => {});
    await page.keyboard.press("Escape");
    const afterEsc = await settings();
    const gone = await card.count();
    check("Esc resets nothing", afterEsc.poll_ms === 7000 && gone === 0,
          `${afterEsc.poll_ms}, cards ${gone}`);

    // Confirming resets.
    await page.click("#settingsReset");
    await card.waitFor({ timeout: 3000 }).catch(() => {});
    await card.locator(".confirm-ok").click({ timeout: 3000 }).catch(() => {});
    await page.waitForTimeout(500);
    const afterOk = await settings();
    check("confirming resets every setting", afterOk.poll_ms !== 7000, afterOk.poll_ms);
    check("no native dialogs", dialogs.length === 0, JSON.stringify(dialogs));
    check("no page errors", errors.length === 0, errors.join(" | "));
  } catch (err) {
    check("script completed", false, err && err.stack ? err.stack : err);
  } finally {
    await browser.close();
    for (const r of results) process.stdout.write(JSON.stringify(r) + "\n");
  }
})();
