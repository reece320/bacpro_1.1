// Every kind of Command log entry in Chromium: each row says what was done,
// and its outcome is the one the CSV export gives it (audit_log._row).
// Usage: node command_log_rows.js <baseUrl>.  One JSON line per check.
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
    await page.click('.rail-btn[data-view="commissioning"]');
    await page.waitForSelector(".audit-row", { timeout: 10000 });
    const rows = await page.$$eval(".audit-row", (els) => els.map((e) => ({
      text: e.innerText.replace(/\s+/g, " ").trim(),
      name: ((e.querySelector(".audit-main b") || {}).textContent || "").trim(),
      outcome: ((e.querySelector(".outcome") || {}).textContent || "").trim(),
      cls: (e.querySelector(".outcome") || { className: "" }).className,
    })));
    const find = (re) => rows.find((r) => re.test(r.text)) || { text: "", outcome: "", cls: "" };
    const dump = rows.map((r) => `${r.text} [${r.outcome}|${r.cls}]`).join(" / ");

    const blank = rows.filter((r) => !r.outcome || !/^(ok|failed)$/.test(r.outcome));
    check("no row shows an empty or unknown outcome", rows.length === 10 && !blank.length,
          blank.map((r) => r.text).join(" / ") || dump);
    const nameless = rows.filter((r) => !r.name);
    check("every row names what was done", !nameless.length, nameless.map((r) => r.text).join(" / "));
    const mismatch = rows.filter((r) => !r.cls.split(" ").includes(r.outcome));
    check("each outcome badge is coloured by its outcome", !mismatch.length,
          mismatch.map((r) => `${r.text} [${r.outcome}|${r.cls}]`).join(" / "));

    const settings = find(/Settings changed/);
    check("a settings change names what changed and is ok",
          /poll_ms/.test(settings.text) && settings.outcome === "ok", settings.text || dump);
    const reg = find(/BBMD registration/);
    check("a refused BBMD registration is shown failed",
          /192\.168\.1\.10/.test(reg.text) && /TTL 300/.test(reg.text) && reg.outcome === "failed",
          `${reg.text} [${reg.outcome}]` || dump);
    const cache = find(/Cache cleared/);
    check("a cache clear says what and how many", /12 removed/.test(cache.text), cache.text || dump);
    const mstp = find(/MS\/TP connected/);
    check("an MS/TP connection shows port, baud and MAC",
          /\/dev\/ttyUSB0/.test(mstp.text) && /38400/.test(mstp.text) && /MAC 3/.test(mstp.text),
          mstp.text || dump);
    const adapter = find(/Adapter check/);
    check("an adapter check shows its verdict", /verdict fail/i.test(adapter.text), adapter.text || dump);
    const detect = find(/line search/i);
    check("a Modbus line search shows its result, not a blank unit",
          /Found 2 units/.test(detect.text) && !/unit\s*(·|$)/.test(detect.text),
          detect.text || dump);

    const chips = await page.$$eval(".device-header .chip", (els) => els.map((e) => e.textContent.trim()));
    const failedRows = rows.filter((r) => r.outcome === "failed").length;
    check("the header counts agree with the rows",
          failedRows === 2 && chips.includes("2 failed") && chips.includes("8 ok"),
          `${chips.join(", ")} (rows failed: ${failedRows})`);

    check("no page errors", errors.length === 0, errors.join(" | "));
  } catch (err) {
    check("script completed", false, err && err.stack ? err.stack : err);
  } finally {
    await browser.close();
    for (const r of results) process.stdout.write(JSON.stringify(r) + "\n");
  }
})();
