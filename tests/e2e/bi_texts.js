// A Binary Input shows the controller's own state text (Active_Text /
// Inactive_Text) in the drawer, as binary outputs and values already did.
// Usage: node bi_texts.js <baseUrl> <target>
const { chromium } = require("playwright");

const [base, target] = process.argv.slice(2);
const results = [];
const check = (id, ok, detail) =>
  results.push({ id, ok: !!ok, detail: detail === undefined ? "" : String(detail).slice(0, 600) });

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1366, height: 768 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  try {
    await page.goto(base + "/");
    await page.fill("#targetsInput", target);
    await page.click("#scanBtn");
    await page.waitForSelector('.sum-row[data-inst="1001"]', { timeout: 30000 });
    await page.click('.sum-row[data-inst="1001"]');
    await page.waitForSelector("#pointSearch", { timeout: 30000 });

    // BI 101 is active, with Active_Text "Proven"; BI 103 is inactive, "No Flow".
    await page.click('tr.vrow[data-key="3:101"]');
    await page.waitForSelector("#drawer:not([hidden]) #drawerBig");
    const active = await page.waitForFunction(() =>
      /Proven/.test((document.querySelector("#drawerBig") || {}).textContent || ""),
      null, { timeout: 8000 }).then(() => true, () => false);
    check("an active Binary Input shows its Active_Text", active,
      await page.textContent("#drawerBig"));
    await page.keyboard.press("Escape");
    await page.click('tr.vrow[data-key="3:103"]');
    await page.waitForSelector("#drawer:not([hidden]) #drawerBig");
    const inactive = await page.waitForFunction(() =>
      /No Flow/.test((document.querySelector("#drawerBig") || {}).textContent || ""),
      null, { timeout: 8000 }).then(() => true, () => false);
    check("an inactive Binary Input shows its Inactive_Text", inactive,
      await page.textContent("#drawerBig"));
    const text = await page.textContent("#drawerBig");
    check("the state word stays next to the text", /^Inactive \(No Flow\)$/.test(text.trim()), text);
    // A Binary Input without texts keeps the plain state word.
    await page.keyboard.press("Escape");
    await page.click('tr.vrow[data-key="3:102"]');
    await page.waitForSelector("#drawer:not([hidden]) #drawerBig");
    await page.waitForTimeout(1500);
    const plain = (await page.textContent("#drawerBig")).trim();
    check("a Binary Input without texts shows the plain state", /^(On|Off)$/.test(plain), plain);
  } catch (err) {
    check("script completed", false, err.stack || err);
  }
  check("no page errors", errors.length === 0, errors.join(" | "));
  await browser.close();
  for (const r of results) console.log(JSON.stringify(r));
})();
