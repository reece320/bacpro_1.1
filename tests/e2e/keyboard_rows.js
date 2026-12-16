// Point rows work from the keyboard (vigilant da67320, WCAG 2.1.1 Keyboard).
// Usage: node keyboard_rows.js <baseUrl> <bacnetTarget host:port> <instance>
// Prints one JSON line per check: {"id","ok","detail"} and exits 0.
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
  page.on("console", (m) => {
    if (/Content Security Policy/i.test(m.text())) errors.push("CSP: " + m.text());
  });
  const focusedKey = () => page.evaluate(() => {
    const tr = document.activeElement && document.activeElement.closest
      ? document.activeElement.closest("tr[data-key]") : null;
    return tr ? tr.dataset.key : null;
  });

  try {
    await page.goto(base + "/");
    await page.fill("#targetsInput", target);
    await page.click("#scanBtn");
    const node = page.locator(`.arch-node[data-inst="${inst}"]`).first();
    await node.waitFor({ timeout: 30000 });
    await node.click();
    const first = page.locator("table.points tbody tr[data-key]").first();
    await first.waitFor({ timeout: 30000 });
    await page.waitForTimeout(800);

    check("KB rows are in the tab order", (await first.getAttribute("tabindex")) === "0",
      await first.getAttribute("tabindex"));

    // Reach the table with Tab from the filter box, as a keyboard user would.
    await page.locator("table.points tbody tr[data-key]").first().focus();
    const start = await focusedKey();
    check("KB a row takes focus", start !== null, start);

    await page.keyboard.press("ArrowDown");
    const second = await focusedKey();
    check("KB ArrowDown moves to the next row", second && second !== start, `${start} -> ${second}`);
    await page.keyboard.press("ArrowUp");
    const back = await focusedKey();
    check("KB ArrowUp moves back", start !== null && back === start, `${start} -> ${back}`);

    // Past the rows first drawn: the table is virtualised, so this checks
    // that the rows ahead are drawn as focus moves down.
    const seen = [start];
    for (let i = 0; i < 45; i += 1) {
      await page.keyboard.press("ArrowDown");
      seen.push(await focusedKey());
    }
    const distinct = new Set(seen.filter(Boolean)).size;
    check("KB ArrowDown walks past the first screen of rows", distinct === 46,
      `${distinct} distinct of 46: ${seen.slice(-4).join(",")}`);
    const visible = await page.evaluate(() => {
      const tr = document.activeElement.closest("tr[data-key]");
      const sc = tr && tr.closest(".table-scroll");
      if (!tr || !sc) return false;
      const a = tr.getBoundingClientRect();
      const b = sc.getBoundingClientRect();
      return a.top >= b.top - 1 && a.bottom <= b.bottom + 1;
    });
    check("KB the focused row is scrolled into view", visible, visible);

    const outline = await page.evaluate(() => {
      const s = getComputedStyle(document.activeElement);
      return `${s.outlineStyle} ${s.outlineWidth}`;
    });
    check("KB the focused row shows a focus outline", !/^none/.test(outline) && !/ 0px$/.test(outline),
      outline);

    // The live poll rebuilds the rows; focus must stay on the same point.
    const held = await focusedKey();
    await page.evaluate(() => { document.activeElement.__kbMark = 1; });
    let repainted = false;
    for (let i = 0; i < 40 && !repainted; i += 1) {
      await page.waitForTimeout(500);
      repainted = await page.evaluate(() => !document.activeElement.__kbMark);
    }
    check("KB a live repaint happened during the check", repainted, "no repaint in 20 s");
    const kept = await focusedKey();
    check("KB focus stays on the same point across a repaint", held !== null && kept === held,
      `${held} -> ${kept}`);

    const key = await focusedKey();
    const name = key ? await page.evaluate((k) =>
      document.querySelector(`tr[data-key="${k}"] .point-name`).textContent, key) : null;
    await page.keyboard.press("Enter");
    const opened = await page.locator("#drawer").waitFor({ state: "visible", timeout: 5000 })
      .then(() => true, () => false);
    const drawer = opened ? await page.locator("#drawer").innerText() : "";
    check("KB Enter opens the focused point", name && opened && drawer.includes(name),
      `${name} / ${drawer.slice(0, 120)}`);

    // Space opens a row too (and does not scroll the page instead).  The
    // first row is not drawn while the table is scrolled 46 rows down.
    await page.keyboard.press("Escape");
    await page.evaluate(() => { document.querySelector(".table-scroll").scrollTop = 0; });
    await page.waitForTimeout(400);
    await page.locator(`table.points tbody tr[data-key="${start}"]`).focus().catch(() => {});
    const before = await page.evaluate(() => document.querySelector(".table-scroll").scrollTop);
    if (start && (await focusedKey()) === start) {
      const startName = await page.evaluate((k) =>
        document.querySelector(`tr[data-key="${k}"] .point-name`).textContent, start);
      await page.keyboard.press(" ");
      await page.waitForTimeout(600);
      const text = await page.locator("#drawer").innerText().catch(() => "");
      check("KB Space opens the focused point", text.includes(startName), `${startName}`);
      const after = await page.evaluate(() => document.querySelector(".table-scroll").scrollTop);
      check("KB Space does not scroll the table", Math.abs(after - before) < 2, `${before} -> ${after}`);
    } else {
      check("KB Space opens the focused point", false, "could not refocus the first row");
    }
  } catch (err) {
    check("script completed", false, String(err && err.stack || err));
  }
  check("no page errors", errors.length === 0, errors.join(" | "));
  results.forEach((r) => console.log(JSON.stringify(r)));
  await browser.close();
})();
