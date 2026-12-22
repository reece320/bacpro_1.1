// A view whose data bacpro could not send says so.  The Settings view, opened
// while the settings cannot be fetched, asked for them again every time it
// drew "Reading settings", and drew it again every time the request failed:
// a tight loop of requests for as long as bacpro was not answering.  The
// Command log, when the log could not be fetched, said "No commands issued
// yet".  The browser refuses the two requests here (as it would with bacpro
// stopped) until the script lets them through.
// Usage: node view_load_errors.js <baseUrl> settings|audit
const { chromium } = require("playwright");

const [base, which] = process.argv.slice(2);
const results = [];
const check = (id, ok, detail) =>
  results.push({ id, ok: !!ok, detail: detail === undefined ? "" : String(detail).slice(0, 600) });

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1366, height: 768 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  page.on("console", (m) => {
    // The refused requests are logged by the browser itself.
    if (m.type() === "error" && !/ERR_CONNECTION_REFUSED|Failed to load resource/.test(m.text())) {
      errors.push(m.text());
    }
  });
  let settingsAsked = 0;
  const refuseSettings = (route) => { settingsAsked += 1; route.abort("connectionrefused"); };
  const refuseAudit = (route) => route.abort("connectionrefused");
  const mainText = async () => (await page.textContent("#main")).replace(/\s+/g, " ");
  try {
    if (which === "settings") await page.route(/\/api\/settings$/, refuseSettings);
    await page.goto(base + "/");
    await page.waitForTimeout(1000);
  } catch (err) {
    check("script completed", false, err.stack || err);
  }
  if (which === "settings") try {
    await page.click('.rail-btn[data-view="settings"]');
    const before = settingsAsked;
    await page.waitForTimeout(3000);
    const asked = settingsAsked - before;
    check("the Settings view does not ask again and again", asked <= 2, `${asked} requests in 3 s`);
    let text = await mainText();
    check("the Settings view says the settings could not be read",
      /settings could not be read/i.test(text) && !/Reading settings/.test(text), text);

    await page.unroute(/\/api\/settings$/, refuseSettings);
    const retry = await page.$("#settingsRetry");
    check("a Retry is offered", retry !== null);
    if (retry) await retry.click();
    const form = await page.waitForSelector("#set_poll_ms", { timeout: 8000 }).then(() => true, () => false);
    check("once bacpro answers, Retry shows the settings", form, await mainText());
  } catch (err) {
    check("script completed", false, err.stack || err);
  }
  if (which === "audit") try {
    let text;
    await page.route(/\/api\/audit$/, refuseAudit);
    await page.click('.rail-btn[data-view="commissioning"]');
    await page.waitForTimeout(1500);
    text = await mainText();
    check("the Command log does not say no commands were issued when it could not read the log",
      !/No commands issued yet/.test(text), text);
    check("it says the log could not be read", /command log could not be read/i.test(text), text);

    await page.unroute(/\/api\/audit$/, refuseAudit);
    const auditRetry = await page.$("#auditRetry");
    check("the Command log offers a Retry", auditRetry !== null);
    if (auditRetry) await auditRetry.click();
    const empty = await page.waitForFunction(
      () => /No commands issued yet/.test(document.querySelector("#main").textContent) &&
            !/could not be read/.test(document.querySelector("#main").textContent),
      null, { timeout: 8000 }).then(() => true, () => false);
    check("once read, an empty log says no commands were issued", empty, await mainText());
  } catch (err) {
    check("script completed", false, err.stack || err);
  }
  check("no page errors", errors.length === 0, errors.join(" | "));
  await browser.close();
  for (const r of results) console.log(JSON.stringify(r));
})();
