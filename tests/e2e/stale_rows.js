// A point the last poll did not read is shown as an earlier value, not as a
// live one: on its row, in its drawer and in the status bar, and a redraw
// of the table (Live toggle, search, sort, filter chip) keeps it so.  The controller
// loses every read that asks for one point while the test says so (stdin
// "lose" / "restore"), and answers the rest of each poll.
// Usage: node stale_rows.js <baseUrl> <target> <deviceInstance> <rowKey> <search>
const readline = require("readline");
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

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1366, height: 768 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  const row = `tr.vrow[data-key="${rowKey}"]`;
  try {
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
  } catch (err) {
    check("script completed", false, err.stack || err);
  }
  check("no page errors", errors.length === 0, errors.join(" | "));
  await browser.close();
  for (const r of results) console.log(JSON.stringify(r));
  lines.close();
})();
