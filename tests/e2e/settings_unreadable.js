// An unreadable settings file, in Chromium: the console says at once that
// bacpro is on the defaults and where the file was kept, the Settings view
// says so until a save, and a save clears it.
// Usage: node settings_unreadable.js <baseUrl>.  One JSON line per check.
const { chromium } = require("playwright");

const [base] = process.argv.slice(2);
const results = [];
const check = (id, ok, detail) =>
  results.push({ id, ok: !!ok, detail: detail === undefined ? "" : String(detail).slice(0, 600) });

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1366, height: 768 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  page.on("console", (m) => {
    if (/Content Security Policy/i.test(m.text())) errors.push("CSP: " + m.text());
  });
  try {
    await page.goto(base + "/");
    const toast = page.locator(".toast.warn").first();
    await toast.waitFor({ timeout: 10000 }).catch(() => {});
    const text = await toast.innerText().catch(() => "");
    check("the console says at start that bacpro is on the defaults",
          /could not be read/.test(text) && /using the defaults/.test(text), text);
    check("the warning says where the file was kept",
          /settings\.json\.unreadable/.test(text), text);
    await page.click('.rail-btn[data-view="settings"]');
    await page.waitForSelector("#set_poll_ms", { timeout: 10000 });
    const note = await page.locator(".settings-unreadable").innerText().catch(() => "");
    check("the Settings view says the defaults are in use",
          /could not be read/.test(note) && /save them/.test(note), note);
    await page.click("#settingsSave");
    await page.waitForFunction(() => !document.querySelector(".settings-unreadable"),
      null, { timeout: 10000 }).catch(() => {});
    const after = await page.locator(".settings-unreadable").count();
    check("a save clears the warning", after === 0, `notes left: ${after}`);
    check("no page errors", errors.length === 0, errors.join(" | "));
  } catch (err) {
    check("script completed", false, err && err.stack ? err.stack : err);
  } finally {
    await browser.close();
    for (const r of results) process.stdout.write(JSON.stringify(r) + "\n");
  }
})();
