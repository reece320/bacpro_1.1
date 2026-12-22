// CSV / JSON export is the point table on screen: same filter chips, type
// filter, search and sort, and no Device object row (friendly-bohr 248c89b;
// README: "CSV exports the currently filtered table").
// Usage: node export_table.js <baseUrl>.  One JSON line per check.
const fs = require("fs");
const { chromium } = require("playwright");

const [base] = process.argv.slice(2);
const results = [];
const check = (id, ok, detail) =>
  results.push({ id, ok: !!ok, detail: detail === undefined ? "" : String(detail).slice(0, 600) });

async function api(path, body) {
  const res = await fetch(base + path, body === undefined ? {} : {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body),
  });
  return res.json();
}

// The exporter quotes every field and starts with a byte-order mark.
function parseCsv(text) {
  const rows = [];
  let row = [];
  let field = "";
  let quoted = false;
  const src = text.replace(/^﻿/, "");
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
  page.on("console", (m) => {
    if (/Content Security Policy/i.test(m.text())) errors.push("CSP: " + m.text());
  });

  // What the footer says the table holds ("12 of 40 points") and the keys
  // of the rows drawn at the top, in screen order.
  const tableState = async () => page.evaluate(() => {
    const foot = (document.querySelector(".table-foot span") || {}).textContent || "";
    const m = /^(\d+) of/.exec(foot.trim());
    const keys = [...document.querySelectorAll("table.points tbody tr[data-key]")]
      .map((tr) => tr.dataset.key);
    return { shown: m ? Number(m[1]) : -1, keys, foot };
  });
  const download = async () => {
    const [dl] = await Promise.all([page.waitForEvent("download"), page.click("#exportCsv")]);
    return fs.readFileSync(await dl.path(), "utf8");
  };
  const csvKeys = (rows, typeNames) => rows.slice(1).map((r) => `${typeNames[r[0]]}:${r[1]}`);

  try {
    await api("/api/settings", { export_format: "csv" });
    await api("/api/simulator/start", {});
    await page.goto(base + "/");
    await page.click("#scanBtn");
    const card = page.locator(".arch-node-main", { hasText: "AHU-1" }).first();
    await card.waitFor({ timeout: 20000 });
    await card.click();
    await page.locator('tr[data-key="2:101"]').waitFor({ timeout: 20000 });
    const typeNames = await page.evaluate(() => {
      const out = {};
      // type_name -> type number, from the type filter's options
      document.querySelectorAll("#typeFilter option[value]").forEach((o) => {
        if (o.value) out[o.textContent.trim()] = o.value;
      });
      return out;
    });

    let table = await tableState();
    let rows = parseCsv(await download());
    check("unfiltered: one CSV row per point in the table",
      rows.length - 1 === table.shown, `csv ${rows.length - 1}, table "${table.foot}"`);
    check("the Device object is not exported as a point",
      !rows.slice(1).some((r) => /^device$/i.test(r[0])), rows.slice(1, 4).map((r) => r.join("|")).join(" / "));

    await page.click('.filter-chip[data-filter="binary"]');
    await page.waitForFunction(() => document.querySelector('.filter-chip.active[data-filter="binary"]'));
    table = await tableState();
    rows = parseCsv(await download());
    check("filter chip: the CSV holds only the filtered rows",
      rows.length - 1 === table.shown && table.shown > 0
      && rows.slice(1).every((r) => /binary/i.test(r[0])),
      `csv ${rows.length - 1} (${rows.slice(1).map((r) => r[0]).join(",")}), table "${table.foot}"`);

    await page.click('.filter-chip[data-filter="all"]');
    await page.fill("#pointSearch", "temp");
    await page.waitForTimeout(400);
    await page.selectOption("#sortBy", "name");
    await page.waitForTimeout(300);
    // Descending: click the Point name header once more.
    await page.click('table.points th[data-sort="name"]');
    await page.waitForTimeout(300);
    table = await tableState();
    rows = parseCsv(await download());
    const keys = csvKeys(rows, typeNames);
    check("search and sort: the CSV has the same rows in the same order",
      rows.length - 1 === table.shown && table.shown > 1
      && table.keys.every((k, i) => keys[i] === k),
      `csv ${keys.slice(0, 6).join(",")} / table ${table.keys.slice(0, 6).join(",")} (${table.foot})`);

    await api("/api/settings", { export_format: "json" });
    await page.reload();
    await page.locator(".arch-node-main", { hasText: "AHU-1" }).first().waitFor({ timeout: 20000 }).catch(() => {});
    const again = page.locator(".arch-node-main", { hasText: "AHU-1" }).first();
    if (await again.count()) await again.click();
    await page.locator('tr[data-key="2:101"]').waitFor({ timeout: 20000 });
    await page.click('.filter-chip[data-filter="analog"]');
    await page.waitForFunction(() => document.querySelector('.filter-chip.active[data-filter="analog"]'));
    table = await tableState();
    const json = JSON.parse(await download());
    const objs = json.objects || [];
    check("JSON export follows the table too",
      objs.length === table.shown && table.shown > 0
      && objs.every((o) => /analog/i.test(o.type_name || "")) && !objs.some((o) => o.type === 8),
      `json ${objs.length} (${objs.map((o) => o.type_name).join(",")}), table "${table.foot}"`);
  } catch (err) {
    check("script completed", false, err.stack || err);
  } finally {
    check("no page errors", errors.length === 0, errors.join(" | "));
    await api("/api/settings", { export_format: "csv" }).catch(() => {});
    await browser.close();
    for (const r of results) console.log(JSON.stringify(r));
  }
})();
