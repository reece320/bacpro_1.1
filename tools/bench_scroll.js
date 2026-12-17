// Scroll a 10,000-point table in the real console and time every frame.
// Usage: node tools/bench_scroll.js <baseUrl> <target host:port> <deviceInstance>
// Prints one JSON line: open_ms (click to first rows), rows (table foot),
// frames, p50/p95/max frame interval in ms, long_tasks (> 50 ms), errors.
const { chromium } = require("playwright");

const [base, target, inst] = process.argv.slice(2);

(async () => {
  const out = { errors: [] };
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({ viewport: { width: 1366, height: 768 } });
    page.on("pageerror", (e) => out.errors.push(String(e)));
    await page.goto(base + "/");
    await page.fill("#targetsInput", target);
    await page.click("#scanBtn");
    await page.waitForSelector(`.sum-row[data-inst="${inst}"]`, { timeout: 60000 });
    const t0 = Date.now();
    await page.click(`.sum-row[data-inst="${inst}"]`);
    await page.waitForSelector("tr.vrow", { timeout: 180000 });
    out.open_ms = Date.now() - t0;
    await page.waitForTimeout(1500);           // let the first poll settle
    out.rows = await page.evaluate(() =>
      ((document.querySelector(".table-foot span") || {}).textContent || "").trim());
    Object.assign(out, await page.evaluate(() => new Promise((resolve) => {
      const sc = document.querySelector(".table-scroll");
      const intervals = [];
      let longTasks = 0;
      try {
        new PerformanceObserver((list) => { longTasks += list.getEntries().length; })
          .observe({ entryTypes: ["longtask"] });
      } catch (e) { /* not supported */ }
      const max = sc.scrollHeight - sc.clientHeight;
      let last = null;
      let y = 0;
      let down = true;
      const step = (ts) => {
        if (last !== null) intervals.push(ts - last);
        last = ts;
        // A brisk wheel: 6 rows a frame, down to the end and back up.
        y += down ? 252 : -252;
        if (y >= max) { y = max; down = false; }
        sc.scrollTop = Math.max(0, y);
        if (intervals.length < 900 && !(y <= 0 && !down)) requestAnimationFrame(step);
        else {
          const sorted = intervals.slice().sort((a, b) => a - b);
          const pick = (q) => sorted[Math.min(sorted.length - 1, Math.floor(q * sorted.length))];
          resolve({ frames: intervals.length, p50_ms: pick(0.5), p95_ms: pick(0.95),
                    max_ms: sorted[sorted.length - 1], long_tasks: longTasks,
                    scroll_px: max });
        }
      };
      requestAnimationFrame(step);
    })));
  } catch (err) {
    out.errors.push(String(err && err.stack || err));
  }
  await browser.close();
  console.log(JSON.stringify(out));
})();
