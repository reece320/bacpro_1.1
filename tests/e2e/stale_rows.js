// A point the last poll did not read is shown as an earlier value, not as a
// live one: on its row, in its drawer, in the status bar and in the CSV and
// JSON exports, and a redraw of the table (Live toggle, search, sort, filter
// chip) keeps it so.  The controller loses every read that asks for one
// point while the test says so (stdin "lose" / "restore"), and answers the
// rest of each poll; then it stops answering altogether ("mute" / "unmute").
// Usage: node stale_rows.js <baseUrl> <target> <deviceInstance> <rowKey> <search>
const readline = require("readline");
const fs = require("fs");
const { chromium } = require("playwright");

const [base, target, inst, rowKey, search] = process.argv.slice(2);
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
  const src = text.replace(/^\ufeff/, "");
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
  const page = await browser.newPage({ viewport: { width: 1366, height: 768 },
                                       acceptDownloads: true });
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  const row = `tr.vrow[data-key="${rowKey}"]`;
  const download = async () => {
    const [dl] = await Promise.all([page.waitForEvent("download"), page.click("#exportCsv")]);
    return fs.readFileSync(await dl.path(), "utf8");
  };
  try {
    await api("/api/settings", { export_format: "csv" });
    await page.goto(base + "/");
    await page.fill("#targetsInput", target);
    await page.click("#scanBtn");
    await page.waitForSelector(`.sum-row[data-inst="${inst}"]`, { timeout: 30000 });
    await page.click(`.sum-row[data-inst="${inst}"]`);
    await page.waitForSelector("#pointSearch", { timeout: 30000 });
    // The table draws only the rows in view: search for the point first.
    await page.fill("#pointSearch", search);
    await page.waitForSelector(row, { timeout: 30000 });
    check("a point that was read is not marked",
      !(await page.$(`${row} td.pv.stale`)), await page.innerHTML(`${row} td.pv`));
    await page.click(row);
    await page.waitForSelector("#drawer:not([hidden]) #drawerBig", { timeout: 8000 });

    await ask("lose");
    const marked = await page.waitForSelector(`${row} td.pv.stale`, { timeout: 30000 })
      .then(() => true, () => false);
    const cell = (await page.innerText(`${row} td.pv`)).replace(/\s+/g, " ").trim();
    check("a point the last poll did not read is marked on its row",
      marked && /last/i.test(cell), cell);
    const title = await page.getAttribute(`${row} td.pv`, "title");
    check("the mark says why", /not read/i.test(title || ""), title);
    const note = await page.$("#drawerStale");
    const noteShown = note && await note.isVisible();
    check("the open drawer says the value is not from the last poll",
      noteShown, note ? await note.innerText() : "no #drawerStale");
    const bar = (await page.textContent("#statusUpdated")).trim();
    check("the status bar counts the points not read", /\b\d+ points? not read/.test(bar), bar);

    // The CSV says what the row says (the whole table: clear the search).
    await page.fill("#pointSearch", "");
    await page.waitForTimeout(400);
    const csv = parseCsv(await download());
    const head = csv[0] || [];
    const noteCol = head.indexOf("value_note");
    const lostRow = csv.slice(1).find((r) => (r[2] || "").includes(search));
    const readRow = csv.slice(1).find((r) => !(r[2] || "").includes(search));
    check("the CSV marks the value the last poll did not read",
      noteCol >= 0 && lostRow && /not read/i.test(lostRow[noteCol] || ""),
      JSON.stringify({ head, lostRow }));
    check("and leaves the values it did read unmarked",
      noteCol >= 0 && readRow && readRow[noteCol] === "", JSON.stringify(readRow));
    await page.fill("#pointSearch", search);
    await page.waitForSelector(row, { timeout: 30000 });

    // Redrawing the table must not bring back older values.  Pausing Live,
    // a search, a sort and a filter chip rebuilt it from the point list
    // captured when the device was opened, so the row lost its mark (and
    // showed the value read then).  Paused, no poll can put it right.
    const markedNow = async () => {
      await page.waitForSelector(row, { timeout: 5000 }).catch(() => {});
      await page.waitForTimeout(150);
      const td = await page.$(`${row} td.pv`);
      return { ok: !!td && /\bstale\b/.test(await td.getAttribute("class")),
               html: td ? await td.innerHTML() : "no row" };
    };
    await page.click("#livePill");
    let now = await markedNow();
    check("pausing Live keeps the mark", now.ok, now.html);
    await page.fill("#pointSearch", "");
    await page.waitForTimeout(200);
    await page.fill("#pointSearch", search);
    now = await markedNow();
    check("a search keeps the mark", now.ok, now.html);
    await page.click('table.points th[data-sort="name"]');
    now = await markedNow();
    check("sorting keeps the mark", now.ok, now.html);
    await page.click('.filter-chip[data-filter="analog"]');
    now = await markedNow();
    check("a filter chip keeps the mark", now.ok, now.html);
    await page.click('.filter-chip[data-filter="all"]');
    await page.waitForSelector(row, { timeout: 30000 });
    await page.click("#livePill");
    await page.waitForTimeout(400);

    await ask("restore");
    // The row must be on screen and unmarked: "no marked cell" alone is also
    // true while the table is being redrawn and the row is briefly absent.
    const cleared = await page.waitForFunction((sel) => {
      const td = document.querySelector(sel + " td.pv");
      return !!td && !td.classList.contains("stale");
    }, row, { timeout: 30000 }).then(() => true, () => false);
    check("the mark clears once the point is read again", cleared,
      await page.innerHTML(`${row} td.pv`));
    const noteAfter = await page.$("#drawerStale");
    check("and the drawer note goes with it", !noteAfter || !(await noteAfter.isVisible()));
    const barAfter = (await page.textContent("#statusUpdated")).trim();
    check("and the status bar no longer counts it", !/not read/.test(barAfter), barAfter);

    // A device that stops answering: a JSON export says so, row by row.
    await api("/api/settings", { export_format: "json" });
    await page.reload();
    await page.waitForSelector(`.sum-row[data-inst="${inst}"]`, { timeout: 30000 }).catch(() => {});
    if (await page.$(`.sum-row[data-inst="${inst}"]`)) await page.click(`.sum-row[data-inst="${inst}"]`);
    await page.waitForSelector("#pointSearch", { timeout: 30000 });
    await page.waitForFunction(
      () => /Updated/.test(document.querySelector("#statusUpdated").textContent),
      null, { timeout: 30000 });
    await ask("mute");
    const silent = await page.waitForFunction(
      () => /Not answering/.test(document.querySelector("#statusUpdated").textContent),
      null, { timeout: 40000 }).then(() => true, () => false);
    const json = JSON.parse(await download());
    const objs = json.objects || [];
    check("a JSON export from a device that is not answering says so",
      silent && json.device_answering === false,
      JSON.stringify({ silent, device_answering: json.device_answering }));
    check("and marks every value as a last value",
      objs.length > 0 && objs.every((o) => o.stale === true && /not answering/i.test(o.value_note || "")),
      JSON.stringify(objs.slice(0, 2)));
    await ask("unmute");
  } catch (err) {
    check("script completed", false, err.stack || err);
  }
  check("no page errors", errors.length === 0, errors.join(" | "));
  await api("/api/settings", { export_format: "csv" }).catch(() => {});
  await browser.close();
  for (const r of results) console.log(JSON.stringify(r));
  lines.close();
})();
