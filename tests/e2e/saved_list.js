// A point list saved by an earlier session: shown at once, marked until it is
// checked, and never the source of a write confirmation without a check.
// Usage: node saved_list.js <baseUrl> <target> <oldName> <newName>
const { chromium } = require("playwright");

const [base, target, oldName, newName] = process.argv.slice(2);
const results = [];
const check = (id, ok, detail) =>
  results.push({ id, ok: !!ok, detail: detail === undefined ? "" : String(detail).slice(0, 600) });

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1366, height: 768 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  const writes = [];
  let checks = 0;
  let failCheck = false;
  // Hold the values back, and keep the console on the old, unchecked list
  // until the test lets go: the moments being tested are otherwise short.
  let holdValues = true;
  let keepOld = true;
  let release;
  const released = new Promise((r) => { release = r; });
  await page.route("**/api/device?*", async (route) => {
    if (route.request().url().includes("quick=1")) return route.continue();
    if (holdValues) await released;
    const res = await route.fetch();
    const body = await res.json();
    if (keepOld && body.objects) {
      body.stats.list_state = "unchecked";
      body.stats.list_changes = 0;
      body.objects.forEach((o) => { if (o.type === 2 && o.instance === 101) o.name = oldName; });
    }
    return route.fulfill({ response: res, json: body });
  });
  await page.route("**/api/write", (route) => {
    writes.push(route.request().postDataJSON());
    return route.continue();
  });
  await page.route("**/api/point/check", (route) => {
    checks += 1;
    if (failCheck) return route.fulfill({ status: 502, json: { error: "No reply" } });
    return route.continue();
  });
  const text = async (sel) => ((await page.textContent(sel)) || "").trim();
  try {
    await page.goto(base + "/");
    await page.fill("#targetsInput", target);
    await page.click("#scanBtn");
    await page.waitForSelector('.sum-row[data-inst="1001"]', { timeout: 30000 });
    await page.click('.sum-row[data-inst="1001"]');

    await page.waitForSelector('tr.vrow[data-key="2:101"]', { timeout: 10000 });
    check("the saved points are shown before any value is read", holdValues);
    check("the status bar says the values are being read",
      /Reading values/.test(await text("#statusUpdated")), await text("#statusUpdated"));
    const tiles = await text(".stats");
    check("alarms are not counted as 0 before anyone has looked",
      !/Alarms\s*0/.test(tiles) && /Alarms\s*…/.test(tiles), tiles);
    check("the list is marked as not checked yet",
      /Saved list/.test(await text("#deviceChips")), await text("#deviceChips"));
    const downloads = [];
    page.on("download", (d) => downloads.push(d));
    await page.click("#exportCsv");
    await page.waitForTimeout(400);
    check("an export waits for the values", downloads.length === 0);

    holdValues = false;
    release();
    await page.waitForFunction(() =>
      /\d/.test((document.querySelector('tr.vrow[data-key="2:101"] td.pv') || {}).textContent || ""),
      null, { timeout: 10000 });
    check("the values follow by themselves", true);

    // The write: the row still has the old name.
    await page.click('tr.vrow[data-key="2:101"]');
    await page.waitForSelector("#cmdWrite:not([disabled])");
    await page.waitForTimeout(800);
    check("the test starts from the old name", (await text("#drawer")).includes(oldName));
    failCheck = true;
    await page.fill("#cmdValue", "21");
    await page.click("#cmdWrite");
    await page.waitForTimeout(800);
    check("no confirmation when the point cannot be checked",
      checks === 1 && !(await page.$(".confirm-card")), checks);
    failCheck = false;
    await page.click("#cmdWrite");
    await page.waitForFunction((name) =>
      (document.querySelector("#drawer") || {}).textContent.includes(name), newName, { timeout: 8000 });
    await page.waitForTimeout(300);
    check("a renamed point stops the write and shows its new name",
      !(await page.$(".confirm-card")) && writes.length === 0, writes.length);
    // The operator looks again, and asks again.
    keepOld = false;
    await page.waitForFunction(() => !/Saved list/.test(document.querySelector("#deviceChips").textContent),
      null, { timeout: 20000 });
    check("the mark goes once the list has been checked", true);
    await page.fill("#cmdValue", "21");
    await page.click("#cmdWrite");
    await page.waitForSelector(".confirm-card", { timeout: 8000 });
    const card = await text(".confirm-card");
    check("the confirmation names the point as the controller does now",
      card.includes(newName) && !card.includes(oldName), card);
    check("nothing was written without a confirmation", writes.length === 0, writes.length);
  } catch (err) {
    check("script completed", false, err.stack || err);
  }
  check("no page errors", errors.length === 0, errors.join(" | "));
  await browser.close();
  for (const r of results) console.log(JSON.stringify(r));
})();
