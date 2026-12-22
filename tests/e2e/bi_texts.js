// A Binary Input shows the controller's own state text (Active_Text /
// Inactive_Text) in the drawer, as binary outputs and values already did.
// Usage: node bi_texts.js <baseUrl> <target>
// Phase 5 item 7: the table and the CSV export name the state in the
// controller's words too ("On (Proven)"), before any drawer is opened.
const fs = require("fs");
const { chromium } = require("playwright");

const [base, target] = process.argv.slice(2);
const results = [];
const check = (id, ok, detail) =>
  results.push({ id, ok: !!ok, detail: detail === undefined ? "" : String(detail).slice(0, 600) });

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1366, height: 768 }, acceptDownloads: true });
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  try {
    await page.goto(base + "/");
    await page.fill("#targetsInput", target);
    await page.click("#scanBtn");
    await page.waitForSelector('.sum-row[data-inst="1001"]', { timeout: 30000 });
    await page.click('.sum-row[data-inst="1001"]');
    await page.waitForSelector("#pointSearch", { timeout: 30000 });

    // The table, before any drawer has been opened.
    const cell = async (key) => ((await page.textContent(`tr.vrow[data-key="${key}"] td.pv`)) || "").trim();
    await page.waitForSelector('tr.vrow[data-key="3:101"] td.pv');
    const t101 = await cell("3:101");
    const t103 = await cell("3:103");
    const t102 = await cell("3:102");
    check("the table names an active state in the device's words", t101 === "On (Proven)", t101);
    check("the table names an inactive state in the device's words", t103 === "Off (No Flow)", t103);
    check("the table keeps On/Off for a point without texts", /^(On|Off)$/.test(t102), t102);
    // The CSV carries what the table shows.
    const [dl] = await Promise.all([page.waitForEvent("download"), page.click("#exportCsv")]);
    const csv = fs.readFileSync(await dl.path(), "utf8");
    const line = (inst) => csv.split(/\r?\n/).find((l) => new RegExp(`^"Binary Input","${inst}",`).test(l)) || "";
    check("the CSV names the state in the device's words",
      /"On \(Proven\)"/.test(line(101)) && /"Off \(No Flow\)"/.test(line(103)),
      `${line(101)} | ${line(103)}`);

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
