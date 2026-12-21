// A priority array bacpro has not read is not drawn as sixteen NULL slots.
// NULL means "nothing commands this slot": shown for an array that is still
// being read, or that the controller did not answer, it tells the operator a
// point is free when nobody knows.  The controller drops every read of one
// point's Priority_Array while the test says so (stdin "restore" ends it).
// Usage: node priority_unread.js <baseUrl> <target> <deviceInstance> <rowKey>
const readline = require("readline");
const { chromium } = require("playwright");

const [base, target, inst, rowKey] = process.argv.slice(2);
const results = [];
const check = (id, ok, detail) =>
  results.push({ id, ok: !!ok, detail: detail === undefined ? "" : String(detail).slice(0, 600) });

const lines = readline.createInterface({ input: process.stdin });
const waiting = [];
lines.on("line", (line) => { const next = waiting.shift(); if (next) next(line.trim()); });
const ask = (what) => new Promise((resolve) => {
  waiting.push(resolve);
  console.log(JSON.stringify({ phase: what }));
});

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1366, height: 768 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  page.on("console", (m) => {
    // The priority read the controller does not answer comes back 502: the
    // browser logs that response itself.  Anything else is an error.
    if (m.type() === "error" && !/status of 502/.test(m.text())) errors.push(m.text());
  });
  const card = () => page.locator('[data-confirm-slot="cmd"] .confirm-card');
  const slots = () => page.$$eval("#prioTable .prio-value", (cells) => cells.map((c) => c.textContent.trim()));
  const drawerText = async () => (await page.textContent("#drawer")).replace(/\s+/g, " ");
  try {
    await page.goto(base + "/");
    await page.fill("#targetsInput", target);
    await page.click("#scanBtn");
    await page.waitForSelector(`.sum-row[data-inst="${inst}"]`, { timeout: 30000 });
    await page.click(`.sum-row[data-inst="${inst}"]`);
    await page.waitForSelector("#pointSearch", { timeout: 30000 });

    await page.click(`tr.vrow[data-key="${rowKey}"]`);
    await page.waitForSelector("#drawer:not([hidden]) #prioTable", { timeout: 8000 });
    let shown = await slots();
    check("while the priority array is being read, no slot says NULL",
      shown.length === 16 && !shown.includes("NULL"), shown.join(","));

    const failed = await page.waitForFunction(
      () => /could not be read/.test(document.querySelector("#drawer").textContent),
      null, { timeout: 20000 }).then(() => true, () => false);
    shown = await slots();
    check("an unread priority array is not drawn as NULL slots",
      failed && shown.length === 16 && !shown.includes("NULL"), shown.join(","));
    const text = await drawerText();
    check("the drawer says the priority array could not be read, and why",
      /priority array could not be read \(.+?\)/i.test(text), text);
    check("and that a higher priority may be holding the point",
      /higher priority may be holding/i.test(text), text);
    if (process.env.BACPRO_E2E_SHOT) {
      await page.locator("#drawer").screenshot({ path: process.env.BACPRO_E2E_SHOT });
    }

    await page.click("#cmdRelinquish");
    await card().waitFor({ timeout: 5000 });
    let confirmText = (await card().innerText()).replace(/\s+/g, " ");
    check("the relinquish confirmation says the other slots are not known",
      /Other slots\s*Not known/i.test(confirmText), confirmText);
    await card().locator(".confirm-cancel").click();

    await page.fill("#cmdValue", "2.5");
    await page.click("#cmdWrite");
    await card().waitFor({ timeout: 5000 });
    confirmText = (await card().innerText()).replace(/\s+/g, " ");
    check("the write confirmation says the priority array was not read",
      /Priority array\s*Not read/i.test(confirmText), confirmText);
    await card().locator(".confirm-cancel").click();

    await ask("restore");
    const retry = await page.$("#prioRetry");
    check("a Retry reads the priority array again", retry !== null);
    if (retry) await retry.click();
    const read = await page.waitForFunction(
      () => !/could not be read/.test(document.querySelector("#drawer").textContent) &&
            [...document.querySelectorAll("#prioTable .prio-value")].every((c) => c.textContent.trim() === "NULL"),
      null, { timeout: 15000 }).then(() => true, () => false);
    shown = await slots();
    check("once read, the empty slots say NULL and the note goes",
      read, `${shown.join(",")} | ${await drawerText()}`);
  } catch (err) {
    check("script completed", false, err.stack || err);
  }
  check("no page errors", errors.length === 0, errors.join(" | "));
  await browser.close();
  for (const r of results) console.log(JSON.stringify(r));
  process.exit(0);
})();
