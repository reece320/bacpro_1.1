// Change-of-value updates on screen.  The refresh interval is 60 s, so any
// change seen within seconds came from the controller's own report.
// Usage: node cov.js <baseUrl> <target> <instance> ; the test changes AV 1 on
// the controller when this prints "READY".
const { chromium } = require("playwright");

const [base, target, inst] = process.argv.slice(2);
const results = [];
const check = (id, ok, detail) =>
  results.push({ id, ok: !!ok, detail: detail === undefined ? "" : String(detail).slice(0, 600) });
const say = (word) => process.stdout.write(word + "\n");
const heard = (word) => new Promise((resolve) => {
  const on = (data) => { if (String(data).includes(word)) { process.stdin.off("data", on); resolve(); } };
  process.stdin.on("data", on);
});

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1366, height: 768 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  let covCalls = 0;
  page.on("request", (r) => { if (r.url().endsWith("/api/cov")) covCalls += 1; });
  const bar = async () => ((await page.textContent("#statusPoll")) || "").trim();
  const setting = async (on) => {
    await page.click('[data-view="settings"]');
    await page.waitForSelector("#set_poll_cov", { state: "attached" });
    if ((await page.isChecked("#set_poll_cov")) !== on) {
      await page.evaluate(() => document.querySelector("#set_poll_cov").click());
    }
    await page.click("#settingsSave");
    await page.waitForTimeout(500);
    await page.click('[data-view="devices"]');
  };
  try {
    await page.goto(base + "/");
    await page.fill("#targetsInput", target);
    await page.click("#scanBtn");
    await page.waitForSelector(`.sum-row[data-inst="${inst}"]`, { timeout: 30000 });
    await page.click(`.sum-row[data-inst="${inst}"]`);
    await page.waitForSelector('tr.vrow[data-key="2:1"] td.pv');
    await page.waitForTimeout(1800);
    check("off by default: the controller is not asked", covCalls === 0, covCalls);

    await setting(true);
    // Saving any setting dropped the open controller, and this page said "No
    // device selected" until the next poll (here 60 s).
    const back = await page.waitForSelector('tr.vrow[data-key="2:1"] td.pv', { timeout: 5000 })
      .then(() => true, () => false);
    check("the open controller is still open after saving settings", back);
    const on = await page.waitForFunction(() =>
      /change of value/i.test(document.querySelector("#statusPoll").textContent), null,
      { timeout: 10000 }).then(() => true, () => false);
    check("the status bar says changes are reported", on, await bar());
    say("READY");
    const seen = await page.waitForFunction(() =>
      /^88/.test(document.querySelector('tr.vrow[data-key="2:1"] td.pv').textContent.trim()),
      null, { timeout: 5000 }).then(() => true, () => false);
    check("a change shows without waiting for a poll", seen,
      await page.textContent('tr.vrow[data-key="2:1"] td.pv'));
    await page.click('tr.vrow[data-key="2:1"]');
    await page.waitForSelector("#drawer:not([hidden]) #drawerBig");
    say("AGAIN");
    const drawer = await page.waitForFunction(() =>
      /99/.test(document.querySelector("#drawerBig").textContent), null, { timeout: 5000 })
      .then(() => true, () => false);
    check("the open point follows too", drawer, await page.textContent("#drawerBig"));
    say("COUNT");
    await heard("COUNTED");

    await setting(false);
    await page.waitForTimeout(1500);
    const calls = covCalls;
    await page.waitForTimeout(2500);
    check("switched off, the console stops asking", covCalls === calls, covCalls - calls);
  } catch (err) {
    check("script completed", false, err.stack || err);
  }
  check("no page errors", errors.length === 0, errors.join(" | "));
  await browser.close();
  for (const r of results) console.log(JSON.stringify(r));
  process.exit(0);
})();
