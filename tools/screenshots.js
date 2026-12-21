// Retake the README screenshots and the Phase 5 "after" shots from the code
// as built.  Run by tools/screenshots.py, which starts the app and a BACnet
// simulator on loopback.  Usage: node screenshots.js <baseUrl> <target> <repo>
const path = require("path");
const { chromium } = require("playwright");

const [base, target, repo] = process.argv.slice(2);
const docs = path.join(repo, "docs");
const phase5 = path.join(docs, "audit", "phase5");
const SIZES = [
  { id: "1280x720", width: 1280, height: 720, scale: 1, drawer: true },
  { id: "1920x1080", width: 1920, height: 1080, scale: 1 },
  { id: "150pct", width: 1280, height: 720, scale: 1.5, drawer: true },
];

async function openDevice(page) {
  await page.goto(base + "/");
  await page.fill("#targetsInput", target);
  await page.click("#scanBtn");
  await page.waitForSelector('.sum-row[data-inst="1001"]', { timeout: 30000 });
  // Let the scan's toast fade, so it covers nothing.
  await page.waitForTimeout(4000);
}

async function openPoints(page) {
  await page.click('.sum-row[data-inst="1001"]');
  await page.waitForSelector("tr.vrow", { timeout: 30000 });
  await page.waitForTimeout(1500);
}

async function openCommandable(page) {
  // An Analog Output: the drawer shows the priority array and the command panel.
  const row = page.locator('tr.vrow[data-key^="1:"]').first();
  await ((await row.count()) ? row : page.locator("tr.vrow").first()).click();
  await page.waitForSelector("#drawer:not([hidden]) #drawerBig", { timeout: 15000 });
  await page.waitForTimeout(1500);
}

(async () => {
  const browser = await chromium.launch();
  const shot = async (page, file) => {
    await page.screenshot({ path: file });
    console.log(file);
  };

  // README: one size, as before (1600 x 812 CSS pixels).
  {
    const context = await browser.newContext({ viewport: { width: 1600, height: 812 },
      reducedMotion: "reduce" });
    const page = await context.newPage();
    await openDevice(page);
    await shot(page, path.join(docs, "screenshot-summary.png"));
    await openPoints(page);
    await shot(page, path.join(docs, "screenshot-points.png"));
    await openCommandable(page);
    await shot(page, path.join(docs, "screenshot-command.png"));

    // Modbus: the built-in simulator, a few reads, the traffic card.
    await page.keyboard.press("Escape");
    await page.click('.rail-btn[data-view="modbus"]');
    await page.waitForSelector("#modSimBtn", { timeout: 10000 });
    const simPort = String(15000 + Math.floor(Math.random() * 2000));
    await page.fill("#modSimPort", simPort);
    await page.click("#modSimBtn");
    await page.waitForTimeout(800);
    await page.fill("#modHost", "127.0.0.1");
    await page.fill("#modPort", simPort);
    await page.click("#modConnectBtn");
    await page.waitForTimeout(1000);
    for (let i = 0; i < 4; i++) {
      await page.click("#modReadBtn");
      await page.waitForTimeout(500);
    }
    await page.click("#modTrafficRefresh").catch(() => {});
    await page.waitForTimeout(500);
    await page.locator("#modTrafficWrap").scrollIntoViewIfNeeded();
    await page.waitForTimeout(3500);
    await shot(page, path.join(docs, "screenshot-traffic.png"));
    await page.click("#modSimBtn").catch(() => {});
    await context.close();
  }

  // Phase 5, as built.
  for (const size of SIZES) {
    const context = await browser.newContext({
      viewport: { width: size.width, height: size.height }, deviceScaleFactor: size.scale,
      reducedMotion: "reduce" });
    const page = await context.newPage();
    await openDevice(page);
    await openPoints(page);
    await shot(page, path.join(phase5, `points_after_${size.id}.png`));
    if (size.drawer) {
      await page.locator("tr.vrow").first().click();
      await page.waitForSelector("#drawer:not([hidden]) #drawerBig", { timeout: 15000 });
      await page.waitForTimeout(1500);
      await shot(page, path.join(phase5, `drawer_after_${size.id}.png`));
    }
    await context.close();
  }
  await browser.close();
})().catch((err) => { console.error(err); process.exit(1); });
