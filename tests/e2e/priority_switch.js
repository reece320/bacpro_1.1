// A priority array that arrives after the operator has moved to another point
// belongs to the point it was read for, not the one on screen.  The
// controller answers AV 101's Priority_Array (P8 holds 9.9) a second late;
// the script opens AV 101 and then AV 103 before that answer is in.
// Usage: node priority_switch.js <baseUrl> <target> <deviceInstance> <slowKey> <otherKey>
const { chromium } = require("playwright");

const [base, target, inst, slowKey, otherKey] = process.argv.slice(2);
const results = [];
const check = (id, ok, detail) =>
  results.push({ id, ok: !!ok, detail: detail === undefined ? "" : String(detail).slice(0, 2400) });

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1366, height: 768 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
  const card = () => page.locator('[data-confirm-slot="cmd"] .confirm-card');
  const slots = () => page.$$eval("#prioTable .prio-value", (cells) => cells.map((c) => c.textContent.trim()));
  try {
    await page.goto(base + "/");
    await page.fill("#targetsInput", target);
    await page.click("#scanBtn");
    await page.waitForSelector(`.sum-row[data-inst="${inst}"]`, { timeout: 30000 });
    await page.click(`.sum-row[data-inst="${inst}"]`);
    await page.waitForSelector("#pointSearch", { timeout: 30000 });

    // A record for the failure message: every click the page receives (in the
    // capture phase, before any handler) and every change of the drawer's
    // heading, with the time.  It tells a click that never arrived from a
    // drawer that switched and was put back.
    await page.evaluate(() => {
      const t0 = window.performance.now();
      const ms = () => Math.round(window.performance.now() - t0);
      const log = (window.__switchLog = []);
      document.addEventListener("click", (e) => {
        const tr = e.target && e.target.closest ? e.target.closest("tr[data-key]") : null;
        log.push(`${ms()} click ${tr ? tr.dataset.key : e.target.tagName}` +
          (tr ? (tr.isConnected ? "" : " (detached)") : "") + (e.isTrusted ? " trusted" : ""));
      }, true);
      let last = "";
      const watch = () => {
        const head = document.querySelector("#drawer .drawer-head h2");
        const now = head ? head.textContent : "(none)";
        if (now !== last) { log.push(`${ms()} drawer ${now}`); last = now; }
      };
      new window.MutationObserver(watch).observe(document.body, { childList: true, subtree: true });
      watch();
    });
    await page.click(`tr.vrow[data-key="${slowKey}"]`);
    await page.waitForSelector("#drawer:not([hidden]) #prioTable", { timeout: 8000 });
    // Straight away, as an operator moving down the list does: no wait for
    // the drawer to finish sliding in.
    await page.$eval(`tr.vrow[data-key="${otherKey}"]`, (row) => row.click());
    const switched = await page.waitForFunction(
      (name) => ((document.querySelector("#drawer .drawer-head") || {}).textContent || "").includes(name),
      "Spare AV 3", { timeout: 8000 }).then(() => true, () => false);
    if (!switched) {
      // Say what was on screen instead, so a failure on CI can be read.
      const seen = await page.evaluate((key) => {
        // innerText: what is visible (the drawer keeps hidden notes in place).
        const text = (sel) => ((document.querySelector(sel) || {}).innerText || "")
          .replace(/\s+/g, " ").trim().slice(0, 160);
        return {
          head: text("#drawer .drawer-head"),
          drawerHidden: !!(document.querySelector("#drawer") || {}).hidden,
          rows: document.querySelectorAll("tr.vrow").length,
          otherRow: !!document.querySelector(`tr.vrow[data-key="${key}"]`),
          status: text("#statusUpdated"),
          toast: text(".toast:last-child"),
          log: (window.__switchLog || []).slice(-30),
        };
      }, otherKey);
      throw new Error("the drawer did not switch to Spare AV 3: " + JSON.stringify(seen));
    }
    // Past the late answer and at least one live poll, which redraws the slots.
    await page.waitForTimeout(4000);
    const shown = await slots();
    check("the other point's drawer does not show the late priority array",
      shown.length === 16 && shown.every((v) => v === "NULL"), shown.join(","));

    // At priority 10, so a P8 from the other point would be listed as left in place.
    await page.selectOption("#cmdPriority", "10");
    await page.click("#cmdRelinquish");
    await card().waitFor({ timeout: 5000 });
    const text = (await card().innerText()).replace(/\s+/g, " ");
    check("its relinquish confirmation does not list the other point's slot",
      /Spare AV 3/.test(text) && !/P8 \(not written by bacpro\)|Left in place/i.test(text) &&
      !/Not known/i.test(text), text);
    await card().locator(".confirm-cancel").click();

    await page.keyboard.press("Escape");
    await page.click(`tr.vrow[data-key="${slowKey}"]`);
    const own = await page.waitForFunction(
      () => [...document.querySelectorAll("#prioTable .prio-value")].some((c) => /9\.9/.test(c.textContent)),
      null, { timeout: 8000 }).then(() => true, () => false);
    check("the slow point still shows its own priority array once it is read",
      own, (await slots()).join(","));
  } catch (err) {
    check("script completed", false, err.stack || err);
  }
  check("no page errors", errors.length === 0, errors.join(" | "));
  await browser.close();
  for (const r of results) console.log(JSON.stringify(r));
})();
