// Settings the disk will not take, in Chromium: the save applies, but the
// toast and the Settings view say the values last only until bacpro stops.
// Usage: node settings_unsaved.js <baseUrl> <reason>, where <reason> is the
// OS's own text for the refusal ("Is a directory" on Linux, "Permission
// denied" on Windows).  One JSON line per check.
const { chromium } = require("playwright");

const [base, reason] = process.argv.slice(2);
const says = (text) => !!reason && String(text).includes(reason);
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
    await page.click('.rail-btn[data-view="settings"]');
    await page.waitForSelector("#set_poll_ms", { timeout: 10000 });
    const before = Number(await page.inputValue("#set_poll_ms"));
    await page.fill("#set_poll_ms", String(before === 5 ? 6 : 5));
    await page.click("#settingsSave");
    const toast = page.locator(".toast").last();
    await toast.waitFor({ timeout: 10000 });
    const text = await toast.innerText();
    const cls = await toast.getAttribute("class");
    check("the toast does not say the settings were saved",
          !/^Settings saved/.test(text) && /could not be saved/.test(text) && says(text)
            && /\bwarn\b/.test(cls), `${text} [${cls}]`);
    await page.waitForSelector(".settings-unsaved", { timeout: 10000 }).catch(() => {});
    const note = await page.locator(".settings-unsaved").innerText().catch(() => "");
    check("the Settings view says the values last until bacpro stops",
          /could not be saved/.test(note) && /until bacpro stops/.test(note), note);
    const status = await (await fetch(base + "/api/settings")).json();
    check("the change still applies for this session",
          status.poll_ms === (before === 5 ? 6000 : 5000) && says(status.save_error || ""),
          JSON.stringify({ poll_ms: status.poll_ms, save_error: status.save_error }));
    check("no page errors", errors.length === 0, errors.join(" | "));
  } catch (err) {
    check("script completed", false, err && err.stack ? err.stack : err);
  } finally {
    await browser.close();
    for (const r of results) process.stdout.write(JSON.stringify(r) + "\n");
  }
})();
