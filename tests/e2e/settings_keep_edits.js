// A change made on the Settings page survives a redraw of the page.
// Usage: node settings_keep_edits.js <baseUrl>.  One JSON line per check.
const { chromium } = require("playwright");

const [base] = process.argv.slice(2);
const results = [];
const check = (id, ok, detail) =>
  results.push({ id, ok: !!ok, detail: detail === undefined ? "" : String(detail).slice(0, 600) });
const saved = async () => (await fetch(base + "/api/settings")).json();

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1366, height: 768 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  // Each reading of the settings is held until the test lets it go.
  let hold = false;
  let release = () => {};
  let answered = 0;
  await page.route("**/api/settings", async (route) => {
    if (route.request().method() === "GET" && hold) {
      await new Promise((r) => { release = r; });
    }
    await route.continue();
  });
  page.on("response", (r) => { if (r.url().endsWith("/api/settings")) answered += 1; });
  const open = (view) => page.click(`.rail-btn[data-view="${view}"]`);
  const pace = () => page.inputValue("#set_net_pace");
  try {
    await page.goto(base + "/");
    await page.waitForTimeout(800);
    hold = true;
    await open("settings");
    await page.waitForSelector("#set_net_pace");
    await page.selectOption("#set_net_pace", "gentle");
    await page.fill("#set_disc_networks", "100");       // typed, not left yet
    const before = answered;
    release();
    while (answered === before) await page.waitForTimeout(20);
    await page.waitForTimeout(300);
    check("a change made before the page has settled is kept", (await pace()) === "gentle",
      await pace());
    check("so is text still being typed",
      (await page.inputValue("#set_disc_networks")) === "100");
    check("the page still says there are unsaved changes",
      /Unsaved changes/.test(await page.textContent("#settingsDirty")));
    hold = false;
    await page.click("#settingsSave");
    await page.waitForTimeout(500);
    check("Save stores what was on screen", (await saved()).net_pace === "gentle",
      (await saved()).net_pace);
    check("after saving nothing is left unsaved",
      /No unsaved changes/.test(await page.textContent("#settingsDirty")));

    // Leaving without saving still drops the change, as before.
    await page.selectOption("#set_net_pace", "fast");
    await open("alarms");
    await open("settings");
    await page.waitForTimeout(500);
    check("leaving the page without saving drops the change", (await pace()) === "gentle",
      await pace());
    check("no page errors", errors.length === 0, errors.join(" | "));
  } catch (err) {
    check("script completed", false, err && err.stack ? err.stack : err);
  } finally {
    await browser.close();
    for (const r of results) process.stdout.write(JSON.stringify(r) + "\n");
  }
})();
