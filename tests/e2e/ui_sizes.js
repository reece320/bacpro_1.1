// The console at every size the brief names (1280x720, 1366x768, 1920x1080,
// 125% and 150% scaling): WCAG 2.2 A and AA by axe-core, no console errors,
// no sideways scrolling, and enough of the point list on screen.
// Usage: node ui_sizes.js <baseUrl> <target> <axe.min.js> [fonts JSON]
// The fonts are installed fallbacks for the console's font stack: the point
// list is measured again at 1280x720 in each, since a machine without the
// font the layout was tuned in (a site laptop, a CI runner) draws wider text.
const fs = require("fs");
const { chromium } = require("playwright");

const [base, target, axePath, fontsJson] = process.argv.slice(2);
const FONTS = JSON.parse(fontsJson || "[]");
const SEGOE_METRICS = "Segoe UI metrics";
const AXE = fs.readFileSync(axePath, "utf8");
const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];
const SIZES = [
  { id: "1280x720", width: 1280, height: 720, scale: 1 },
  { id: "1366x768", width: 1366, height: 768, scale: 1 },
  { id: "1920x1080", width: 1920, height: 1080, scale: 1 },
  // Windows display scaling: the CSS viewport of a 1920x1080 screen.
  { id: "125pct", width: 1536, height: 864, scale: 1.25 },
  { id: "150pct", width: 1280, height: 720, scale: 1.5 },
];
const VIEWS = ["modbus", "alarms", "commissioning", "network", "settings"];

const results = [];
const check = (id, ok, detail) =>
  results.push({ id, ok: !!ok, detail: detail === undefined ? "" : String(detail).slice(0, 1200) });

async function axe(page) {
  await page.evaluate(AXE);
  return page.evaluate(async (tags) => {
    const r = await window.axe.run(document, { runOnly: { type: "tag", values: tags } });
    return r.violations.map((v) => `${v.id} (${v.impact}): ${v.nodes.length} element(s), e.g. ` +
      v.nodes.slice(0, 2).map((n) => n.target.join(" ")).join(" | "));
  }, TAGS);
}

// Sideways scrolling of the page itself, or of the main area.
async function sideways(page) {
  return page.evaluate(() => {
    const doc = document.scrollingElement;
    const out = [];
    if (doc.scrollWidth > doc.clientWidth + 1) out.push(`page ${doc.scrollWidth} > ${doc.clientWidth}`);
    for (const sel of [".main", "#main", ".sidebar"]) {
      const el = document.querySelector(sel);
      if (el && el.scrollWidth > el.clientWidth + 1 && getComputedStyle(el).overflowX !== "hidden") {
        out.push(`${sel} ${el.scrollWidth} > ${el.clientWidth}`);
      }
    }
    return out;
  });
}

// Point rows wholly on screen.
async function fullRows(page) {
  return page.evaluate(() => {
    const scroller = document.querySelector(".table-scroll") || document.querySelector(".table-wrap");
    if (!scroller) return -1;
    const box = scroller.getBoundingClientRect();
    const bottom = Math.min(box.bottom, window.innerHeight);
    const head = scroller.querySelector("thead");
    const top = Math.max(box.top, head ? head.getBoundingClientRect().bottom : box.top);
    return [...scroller.querySelectorAll("tr.vrow")].filter((tr) => {
      const r = tr.getBoundingClientRect();
      return r.top >= top - 0.5 && r.bottom <= bottom + 0.5 && r.height > 0;
    }).length;
  });
}

(async () => {
  const browser = await chromium.launch();
  for (const size of SIZES) {
    const context = await browser.newContext({
      viewport: { width: size.width, height: size.height }, deviceScaleFactor: size.scale,
      // No slide or fade: axe measures a toast as drawn, not half faded in.
      reducedMotion: "reduce",
    });
    const page = await context.newPage();
    const errors = [];
    page.on("pageerror", (e) => errors.push(String(e)));
    page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
    const at = (what) => `${size.id}: ${what}`;
    try {
      await page.goto(base + "/");
      await page.waitForSelector("#scanBtn");
      check(at("discovery has no WCAG A/AA violations"), true, "");
      const first = await axe(page);
      results[results.length - 1] = { id: at("discovery has no WCAG A/AA violations"),
        ok: first.length === 0, detail: first.join(" || ").slice(0, 1200) };
      const adv = await page.evaluate(() => {
        const s = document.querySelector("#sbAdv > summary span");
        return s ? { text: s.textContent.trim(), cut: s.scrollWidth > s.clientWidth + 1 } : null;
      });
      check(at('"Advanced routing" is not cut'), adv && !adv.cut, JSON.stringify(adv));

      await page.fill("#targetsInput", target);
      await page.click("#scanBtn");
      await page.waitForSelector('.sum-row[data-inst="1001"]', { timeout: 30000 });
      await page.waitForTimeout(500);
      const summary = await axe(page);
      check(at("device list has no WCAG A/AA violations"), summary.length === 0, summary.join(" || "));

      await page.click('.sum-row[data-inst="1001"]');
      await page.waitForSelector("tr.vrow", { timeout: 30000 });
      await page.waitForTimeout(800);
      // One badge of every object-type colour, so a colour no point on this
      // controller uses is checked too (the "other" badge was 4.24:1).
      await page.evaluate(() => {
        const css = [...document.styleSheets].flatMap((s) => {
          try { return [...s.cssRules]; } catch { return []; }
        }).map((r) => r.selectorText || "").join(" ");
        const names = [...new Set(css.match(/\.obj-(?:\d+|other)\b/g) || [])].map((n) => n.slice(1));
        const strip = document.createElement("div");
        strip.id = "badgeProbe";
        strip.innerHTML = names.map((n) => `<span class="obj-badge ${n}">${n.slice(4).toUpperCase()}</span>`).join(" ");
        (document.querySelector(".device-header") || document.body).appendChild(strip);
      });
      const points = await axe(page);
      await page.evaluate(() => document.getElementById("badgeProbe").remove());
      check(at("points screen has no WCAG A/AA violations"), points.length === 0, points.join(" || "));
      const wide = await sideways(page);
      check(at("points screen does not scroll sideways"), wide.length === 0, wide.join("; "));
      const closed = await fullRows(page);

      await page.click("tr.vrow");
      await page.waitForSelector("#drawer:not([hidden]) #drawerBig", { timeout: 15000 });
      await page.waitForTimeout(1200);
      const drawer = await axe(page);
      check(at("point drawer has no WCAG A/AA violations"), drawer.length === 0, drawer.join(" || "));
      const wideOpen = await sideways(page);
      check(at("points screen with the drawer open does not scroll sideways"),
        wideOpen.length === 0, wideOpen.join("; "));
      const open = await fullRows(page);
      // The device instance and its address chip are never cut.
      const chips = await page.evaluate(() =>
        [...document.querySelectorAll(".device-title .chip.mono")].map((c) =>
          ({ text: c.textContent.trim(), cut: c.scrollWidth > c.clientWidth + 1 })));
      check(at("the device instance and address are not cut"),
        chips.length > 0 && chips.every((c) => !c.cut), JSON.stringify(chips));
      if (size.id === "1280x720") {
        check("1280x720: at least 10 full point rows with the drawer closed", closed >= 10, closed);
        check("1280x720: at least 9 full point rows with the drawer open", open >= 9, open);
      }
      await page.keyboard.press("Escape");

      for (const view of VIEWS) {
        await page.click(`.rail-btn[data-view="${view}"]`);
        await page.waitForTimeout(700);
        const found = await axe(page);
        check(at(`${view} view has no WCAG A/AA violations`), found.length === 0, found.join(" || "));
        const w = await sideways(page);
        check(at(`${view} view does not scroll sideways`), w.length === 0, w.join("; "));
      }
    } catch (err) {
      check(at("script completed"), false, err.stack || err);
    }
    check(at("no console errors"), errors.length === 0, errors.join(" | "));
    await context.close();
  }
  // 1280x720 in each fallback font: the toolbar stays on one row and the
  // point list keeps its rows.
  for (const font of FONTS) {
    const context = await browser.newContext({ viewport: { width: 1280, height: 720 },
      reducedMotion: "reduce" });
    const page = await context.newPage();
    const at = (what) => `1280x720 in ${font}: ${what}`;
    try {
      await page.goto(base + "/");
      // "Segoe UI metrics": Liberation Sans with Segoe UI's line metrics
      // (ascent 2210, descent 514 per 2048 units, no line gap), so a machine
      // without Segoe UI still measures Windows' taller lines.
      await page.addStyleTag({ content: font === SEGOE_METRICS
        ? ["400", "600 700"].map((w) => `@font-face { font-family: "${font}"; font-weight: ${w}; ` +
            `src: local("Liberation Sans${w === "400" ? "" : " Bold"}"); ascent-override: 107.91%; ` +
            "descent-override: 25.1%; line-gap-override: 0%; }").join(" ") +
          `:root { --font: "${font}", sans-serif !important; }`
        : `:root { --font: "${font}", sans-serif !important; }` });
      await page.fill("#targetsInput", target);
      await page.click("#scanBtn");
      await page.waitForSelector('.sum-row[data-inst="1001"]', { timeout: 30000 });
      await page.click('.sum-row[data-inst="1001"]');
      await page.waitForSelector("tr.vrow", { timeout: 30000 });
      await page.waitForTimeout(800);
      const bar = await page.evaluate(() => {
        const tb = document.querySelector(".toolbar");
        const tops = [...tb.children].map((c) => c.getBoundingClientRect().top);
        return { spread: Math.max(...tops) - Math.min(...tops), height: tb.getBoundingClientRect().height };
      });
      check(at("the filter toolbar is one row"), bar.spread < 8, JSON.stringify(bar));
      const closed = await fullRows(page);
      check(at("at least 10 full point rows with the drawer closed"), closed >= 10, closed);
      await page.click("tr.vrow");
      await page.waitForSelector("#drawer:not([hidden]) #drawerBig", { timeout: 15000 });
      await page.waitForTimeout(800);
      const open = await fullRows(page);
      check(at("at least 9 full point rows with the drawer open"), open >= 9, open);
    } catch (err) {
      check(at("script completed"), false, err.stack || err);
    }
    await context.close();
  }
  await browser.close();
  for (const r of results) console.log(JSON.stringify(r));
})();
