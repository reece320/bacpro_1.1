// Phase 3: what the console shows is what the device holds.
// Usage: node accuracy.js <baseUrl> <target> <deviceInstance>.  One JSON line per check.
//
// The device (tests/test_accuracy_ui.py) is bacpypes3:
//   AI 1  Duct Static   0.004       AI 7  Zone Temp  21.456
//   MSO 1 Damper Mode   2 of Closed/Min/Open
//   AV 1  Held Setpoint priority 5 holds 30.0
//   BO 1  Fan           hand switch: Present_Value active, slot 8 inactive, overridden
const fs = require("fs");
const { chromium } = require("playwright");

const [base, target, inst] = process.argv.slice(2);
const results = [];
const check = (id, ok, detail) =>
  results.push({ id, ok: !!ok, detail: detail === undefined ? "" : String(detail).slice(0, 600) });

async function api(path, body) {
  const res = await fetch(base + path, body === undefined ? {} : {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body),
  });
  return res.json();
}

function parseCsv(text) {
  const rows = [];
  let row = [];
  let field = "";
  let quoted = false;
  const src = text.replace(/^\uFEFF/, "");
  for (let i = 0; i < src.length; i++) {
    const c = src[i];
    if (quoted) {
      if (c === '"' && src[i + 1] === '"') { field += '"'; i++; }
      else if (c === '"') quoted = false;
      else field += c;
    } else if (c === '"') quoted = true;
    else if (c === ",") { row.push(field); field = ""; }
    else if (c === "\n" || c === "\r") {
      if (c === "\r" && src[i + 1] === "\n") i++;
      row.push(field); rows.push(row); row = []; field = "";
    } else field += c;
  }
  if (field || row.length) { row.push(field); rows.push(row); }
  return rows;
}

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1366, height: 768 }, acceptDownloads: true });
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
  const cell = async (key) => {
    const td = page.locator(`tr.vrow[data-key="${key}"] td.pv`);
    return ((await td.count()) ? (await td.first().innerText()) : "(no row)").trim();
  };
  const openPoint = async (key) => {
    if (await page.$("#drawer:not([hidden])")) {
      await page.keyboard.press("Escape");
      await page.waitForTimeout(200);
    }
    await page.click(`tr.vrow[data-key="${key}"]`);
    await page.waitForSelector("#drawer:not([hidden]) #drawerBig");
    await page.waitForTimeout(800);            // priority array and texts arrive
  };
  const toasts = async () => (await page.locator(".toast").allInnerTexts()).join(" | ");
  const writeAndConfirm = async () => {
    await page.click("#cmdWrite");
    await page.locator('[data-confirm-slot="cmd"] .confirm-card .confirm-ok').click({ timeout: 5000 });
    await page.waitForFunction(() => [...document.querySelectorAll(".toast")]
      .some((t) => /Wrote/.test(t.textContent)), null, { timeout: 8000 });
  };

  try {
    await api("/api/settings", { export_format: "csv", disp_decimals: 1 });
    await page.goto(base + "/");
    await page.fill("#targetsInput", target);
    await page.click("#scanBtn");
    await page.waitForSelector(`.sum-row[data-inst="${inst}"]`, { timeout: 30000 });
    await page.click(`.sum-row[data-inst="${inst}"]`);
    await page.waitForSelector('tr.vrow[data-key="0:7"]', { timeout: 30000 });

    let text = await cell("0:1");
    check("a small value is not shown as zero", text === "0.004", text);
    text = await cell("0:7");
    check("the table uses the Decimal places setting", text === "21.5", text);

    await openPoint("0:7");
    text = (await page.textContent("#drawerBig")).trim();
    check("the drawer shows the value as the table does", text === "21.5", text);

    const [dl] = await Promise.all([page.waitForEvent("download"), page.click("#exportCsv")]);
    const rows = parseCsv(fs.readFileSync(await dl.path(), "utf8"));
    const head = rows[0] || [];
    const at = head.indexOf("present_value");
    const byInst = (type, i) => rows.find((r) => r[0] === type && r[1] === String(i)) || [];
    const ai7 = byInst("Analog Input", 7)[at];
    const ai1 = byInst("Analog Input", 1)[at];
    check("the CSV holds the values as the table shows them", ai7 === "21.5" && ai1 === "0.004",
      JSON.stringify({ head, ai7, ai1 }));

    // A multi-state output written to state 3 shows the state's name at once.
    await openPoint("14:1");
    await page.selectOption("#cmdValue", "3");
    await writeAndConfirm();
    text = await cell("14:1");
    check("a written multi-state output shows its state text at once", text === "Open", text);

    // Priority 5 holds AV 1: a write at 8 lands in slot 8 but does not take control.
    await openPoint("2:1");
    await page.fill("#cmdValue", "50");
    await page.dispatchEvent("#cmdValue", "input");
    await page.selectOption("#cmdPriority", "8").catch(() => page.fill("#cmdPriority", "8"));
    await writeAndConfirm();
    await page.waitForTimeout(300);
    const said = await toasts();
    check("a write held off by a higher priority says which priority is in control",
      /P5/.test(said) && /30(\.0)?\b/.test(said), said);
    text = await cell("2:1");
    check("the row shows the device's value after that write", text === "30.0", text);

    // The fan is in hand at the panel: the device says active, slot 8 says inactive.
    await openPoint("4:1");
    text = (await page.textContent("#drawerBig")).trim();
    check("the drawer shows the device's present value, not the commanded slot",
      /Running/.test(text) && !/Stopped/.test(text), text);

    // Decimal places 3: the table follows the setting.
    await api("/api/settings", { disp_decimals: 3 });
    await page.reload();
    await page.waitForSelector(`.sum-row[data-inst="${inst}"]`, { timeout: 30000 }).catch(() => {});
    if (await page.$(`.sum-row[data-inst="${inst}"]`)) await page.click(`.sum-row[data-inst="${inst}"]`);
    await page.waitForSelector('tr.vrow[data-key="0:7"]', { timeout: 30000 });
    text = await cell("0:7");
    check("changing Decimal places changes the table", text === "21.456", text);
  } catch (err) {
    check("script completed", false, err.stack || err);
  }
  check("no page errors", errors.length === 0, errors.join(" | "));
  await browser.close();
  for (const r of results) console.log(JSON.stringify(r));
})();
