// The Command log when the disk refuses the log file, in Chromium: the view
// says how many entries are in memory only and why, the entry itself is
// marked, and the CSV export still carries it.
// Usage: node command_log_disk.js <baseUrl> <reason>, where <reason> is the
// OS's own text for the refusal ("Is a directory" on Linux, "Permission
// denied" on Windows).  One JSON line per check.
const { chromium } = require("playwright");

const [base, reason] = process.argv.slice(2);
const says = (text) => !!reason && String(text).includes(reason);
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
  page.on("console", (m) => {
    if (/Content Security Policy/i.test(m.text())) errors.push("CSP: " + m.text());
  });
  try {
    // One logged change while the log file cannot be written.
    const before = await api("/api/settings");
    await api("/api/settings", { poll_ms: before.poll_ms === 5000 ? 6000 : 5000 });
    await page.goto(base + "/");
    await page.click('.rail-btn[data-view="commissioning"]');
    await page.waitForSelector(".audit-row", { timeout: 10000 });
    const warn = await page.locator(".audit-unsaved").innerText().catch(() => "");
    check("the command log says an entry could not be saved, and why",
          /^1 entry could not be saved to the log file/.test(warn) && says(warn),
          warn);
    check("the command log says the entry is lost when bacpro stops",
          /lost when bacpro stops/.test(warn) && /Export the CSV now/.test(warn), warn);
    const row = await page.locator(".audit-row").first().innerText();
    check("the entry itself is marked not saved", /not saved to the log file/.test(row), row);
    const csv = await (await fetch(base + "/api/audit/export")).text();
    check("the CSV export still carries the entry", /"settings"/.test(csv), csv.slice(0, 300));
    await api("/api/settings", { poll_ms: before.poll_ms });
    check("no page errors", errors.length === 0, errors.join(" | "));
  } catch (err) {
    check("script completed", false, err && err.stack ? err.stack : err);
  } finally {
    await browser.close();
    for (const r of results) process.stdout.write(JSON.stringify(r) + "\n");
  }
})();
