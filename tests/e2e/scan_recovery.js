// Recovery of controllers that miss the scan's summary read (see
// tests/test_scan_recovery_ui.py).
// Usage: node scan_recovery.js <baseUrl> <targets> <flagDir> <portOfB>
// Controllers: A=1001, B=2002, C=3003, each muted while <flagDir>/<X>.mute exists.
// Prints one JSON line per check: {"id","ok","detail"} and exits 0.
const fs = require("fs");
const path = require("path");
const { chromium } = require("playwright");

const [base, targets, flagDir, portB] = process.argv.slice(2);
const results = [];
const check = (id, ok, detail) =>
  results.push({ id, ok: !!ok, detail: detail === undefined ? "" : String(detail).slice(0, 600) });
const unmute = (name) => fs.rmSync(path.join(flagDir, `${name}.mute`), { force: true });

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1500, height: 940 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  // A Content-Security-Policy violation is logged, not thrown: it counts as
  // a page error, so a policy that blocks part of the console fails here.
  page.on("console", (m) => {
    if (/Content Security Policy/i.test(m.text())) errors.push("CSP: " + m.text());
  });
  page.on("dialog", async (d) => { errors.push("dialog: " + d.message()); await d.dismiss(); });

  const rowText = (inst) => page.locator(`.sum-row[data-inst="${inst}"]`).innerText()
    .catch(() => "");
  async function waitRow(inst, re, timeout) {
    const until = Date.now() + timeout;
    let text = "";
    while (Date.now() < until) {
      text = await rowText(inst);
      if (re.test(text)) return [true, text];
      await page.waitForTimeout(200);
    }
    return [false, text];
  }

  try {
    await page.goto(base + "/");
    await page.fill("#targetsInput", targets);
    await page.click("#scanBtn");
    const unread = /Unreadable/;
    const [a0, ta] = await waitRow(1001, unread, 30000);
    const [b0, tb] = await waitRow(2002, unread, 5000);
    const [c0, tc] = await waitRow(3003, unread, 5000);
    check("scan marks all three unreadable", a0 && b0 && c0, [ta, tb, tc].join(" | "));

    // A comes back straight after the scan; nobody presses anything.
    unmute("A");
    const [a1, ta1] = await waitRow(1001, /AHU-1[\s\S]*Operational/, 15000);
    check("one automatic retry reads a controller that missed the scan", a1, ta1);
    // The automatic retry asked B and C too (one request): both still silent.
    await page.waitForTimeout(500);
    check("the automatic retry leaves a still-silent controller unreadable",
      unread.test(await rowText(2002)) && unread.test(await rowText(3003)),
      `${await rowText(2002)} | ${await rowText(3003)}`);

    // B: open it while it is unreadable, then it answers; Diagnose finds it.
    await page.locator('.sum-row[data-inst="2002"]').click();
    await page.locator("#diagnoseLoad").waitFor({ timeout: 15000 });
    unmute("B");
    await page.click("#diagnoseLoad");
    await page.locator("#diagOut .diag-note").last()
      .filter({ hasText: /Working route|No route answered/ }).waitFor({ timeout: 20000 })
      .catch(() => {});
    const diagText = await page.locator("#diagOut").innerText().catch(() => "");
    check("diagnose asks the device on the port it answered from",
      /Working route/.test(diagText) && diagText.includes(`:${portB}`), diagText);
    const loaded = await page.locator("tr[data-key]").first()
      .waitFor({ timeout: 20000 }).then(() => true, () => false);
    check("a working diagnose route loads the controller", loaded,
      (await page.locator("#main").innerText().catch(() => "")).slice(0, 300));
    await page.locator("#crumbBack").click({ timeout: 10000 }).catch(() => {});
    const [b1, tb1] = await waitRow(2002, /VAV-2-14[\s\S]*Operational/, 10000);
    check("a successful load marks its scan row operational", b1, tb1);

    // C: the Retry button names what is left and reads it again.
    const retry = page.locator("#sumRetry");
    const retryText = await retry.innerText({ timeout: 5000 }).catch(() => "");
    check("the retry button counts what is still unreadable", /\b1\b/.test(retryText),
      retryText || "no Retry button");
    unmute("C");
    if (retryText) await retry.click();
    const [c1, tc1] = await waitRow(3003, /CH-1[\s\S]*Operational/, 15000);
    check("the retry button reads it again", c1, tc1);
  } catch (err) {
    check("script completed", false, String(err && err.stack || err));
  }
  check("no page errors", errors.length === 0, errors.join(" | "));
  results.forEach((r) => console.log(JSON.stringify(r)));
  await browser.close();
})();
