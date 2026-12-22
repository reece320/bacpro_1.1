// A value object without a priority array is offered a direct write, not a
// priority and a Relinquish; a commandable one keeps both.
// Usage: node direct_write.js <baseUrl> <target> <deviceInstance>
const { chromium } = require("playwright");

const [base, target, inst] = process.argv.slice(2);
const results = [];
const check = (id, ok, detail) =>
  results.push({ id, ok: !!ok, detail: detail === undefined ? "" : String(detail).slice(0, 600) });

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1366, height: 768 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
  const card = () => page.locator('[data-confirm-slot="cmd"] .confirm-card');
  try {
    await page.goto(base + "/");
    await page.fill("#targetsInput", target);
    await page.click("#scanBtn");
    await page.waitForSelector(`.sum-row[data-inst="${inst}"]`, { timeout: 30000 });
    await page.click(`.sum-row[data-inst="${inst}"]`);
    await page.waitForSelector("#pointSearch", { timeout: 30000 });

    // MSV 1 has no priority array (bacpypes3 MultiStateValueObject).
    await page.click('tr.vrow[data-key="19:1"]');
    await page.waitForSelector("#drawer:not([hidden]) #drawerBig");
    const shown = await page.waitForSelector("#directNote", { timeout: 8000 })
      .then(() => true, () => false);
    check("the drawer says the point has no priority array", shown,
      shown ? await page.textContent("#directNote") : await page.textContent("#drawer"));
    check("no priority is offered", (await page.$("#cmdPriority")) === null);
    check("no Relinquish is offered", (await page.$("#cmdRelinquish")) === null);
    check("no priority-array table is drawn", (await page.$("#prioTable")) === null);

    await page.selectOption("#cmdValue", "2");
    await page.click("#cmdWrite");
    await card().waitFor({ timeout: 5000 });
    const text = (await card().innerText()).replace(/\s+/g, " ");
    check("the confirmation names a direct write with no priority",
      /Confirm direct write/.test(text) && /None — no priority array/.test(text) &&
      /cannot be relinquished/.test(text) && !/Priority\s*8/.test(text), text);
    check("the confirmation names the point", /Occupancy/.test(text), text);
    await card().locator(".confirm-ok").click();
    await page.waitForFunction(() => [...document.querySelectorAll(".toast")]
      .some((t) => /Wrote/.test(t.textContent)), null, { timeout: 8000 }).catch(() => {});
    const toast = (await page.locator(".toast").allInnerTexts()).join(" | ");
    check("the result says it was a direct write", /direct: no priority array/.test(toast), toast);
    await page.waitForTimeout(500);

    // AV 4 is commandable: the priority and Relinquish stay.
    await page.keyboard.press("Escape");
    await page.click('tr.vrow[data-key="2:4"]');
    await page.waitForSelector("#drawer:not([hidden]) #cmdPriority", { timeout: 8000 });
    await page.waitForTimeout(800);
    check("a commandable value object keeps its priority and Relinquish",
      (await page.$("#cmdRelinquish")) !== null && (await page.$("#directNote")) === null &&
      (await page.$("#prioTable")) !== null);
  } catch (err) {
    check("script completed", false, err.stack || err);
  }
  check("no page errors", errors.length === 0, errors.join(" | "));
  await browser.close();
  for (const r of results) console.log(JSON.stringify(r));
})();
