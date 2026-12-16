// A device opened while the scan is still reading its Device object is named
// as the controller names itself once its points load: in the header and in
// a write confirmation, never the scan's placeholder "Device-<instance>".
// Usage: node name_mid_scan.js <baseUrl> <target> <deviceInstance> <deviceName>
const { chromium } = require("playwright");

const [base, target, inst, name] = process.argv.slice(2);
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
    const row = `.sum-row[data-inst="${inst}"]`;
    await page.waitForSelector(row, { timeout: 30000 });
    const rowText = await page.textContent(row);
    check("the device was opened while the scan was still reading it",
      /Device-\d+/.test(rowText), rowText);
    await page.click(row);
    await page.waitForSelector("#pointSearch", { timeout: 30000 });
    await page.waitForSelector('tr.vrow[data-key="2:4"]', { timeout: 30000 });
    const header = (await page.textContent("#stationName")).trim();
    check("the header names the controller once its points load", header === name, header);

    await page.click('tr.vrow[data-key="2:4"]');
    await page.waitForSelector("#drawer:not([hidden]) #cmdWrite", { timeout: 8000 });
    await page.fill("#cmdValue", "22");
    await page.click("#cmdWrite");
    const card = page.locator('[data-confirm-slot="cmd"] .confirm-card');
    await card.waitFor({ timeout: 5000 });
    const text = (await card.innerText()).replace(/\s+/g, " ");
    check("the write confirmation names the controller",
      text.includes(name) && !/Device-\d+/.test(text), text);
    await card.locator(".confirm-cancel").click();
  } catch (err) {
    check("script completed", false, err.stack || err);
  }
  check("no page errors", errors.length === 0, errors.join(" | "));
  await browser.close();
  for (const r of results) console.log(JSON.stringify(r));
})();
