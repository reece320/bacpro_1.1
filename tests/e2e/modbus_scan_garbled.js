// The Modbus unit scan lists units whose reply came back garbled apart from
// silent ones, and never says "nothing answered" when one of them did.
// Usage: node modbus_scan_garbled.js <baseUrl>
// The serial routes are stubbed (page.route): there is no RS-485 converter
// on a test machine; the server side is tested in
// tests/test_modbus_rtu_sweep_garbled.py.  Prints one JSON line per check.
const { chromium } = require("playwright");

const [base] = process.argv.slice(2);
const results = [];
const check = (id, ok, detail) =>
  results.push({ id, ok: !!ok, detail: detail === undefined ? "" : String(detail).slice(0, 600) });

const HOSTILE = '<img src=x onerror="window.__pwned=1">';
const json = (body) => ({ contentType: "application/json", body: JSON.stringify(body) });

const garbled = { unit: 6, online: false, response: "garbled", status: "garbled",
                  error: "RTU CRC mismatch " + HOSTILE, ms: 212, retried: true };
const meter = { unit: 4, online: true, response: "data", status: "online", values: [42],
                ms: 31, identification: null };
const scans = [
  { start: 1, end: 8, scanned: 8, online: [meter], garbled: [garbled],
    offline_count: 6, elapsed: 1.1 },
  { start: 1, end: 8, scanned: 8, online: [], garbled: [garbled],
    offline_count: 7, elapsed: 1.0 },
];

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1366, height: 768 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  page.on("console", (m) => {
    if (/Content Security Policy/i.test(m.text())) errors.push("CSP: " + m.text());
  });
  let connected = false;
  await page.route("**/api/modbus/ports", (route) => route.fulfill(json({ ports: [
    { device: "/dev/ttyUSB3", label: "/dev/ttyUSB3", in_use_by: null }] })));
  await page.route("**/api/modbus/connect", (route) => {
    connected = true;
    return route.fulfill(json({ connected: true, kind: "rtu", unit: 1,
                                target: "/dev/ttyUSB3 19200 8E1" }));
  });
  await page.route("**/api/modbus/status", (route) => route.fulfill(json(connected
    ? { connected: true, kind: "rtu", unit: 1, target: "/dev/ttyUSB3 19200 8E1" }
    : { connected: false })));
  await page.route("**/api/modbus/read", (route) => route.fulfill(json({
    function: 3, address: 0, count: 1, unit: 1, values: [0], rows: [] })));
  await page.route("**/api/modbus/scan", (route) => route.fulfill(json(scans.shift())));

  const listText = () => page.$eval("#modScanList", (el) => el.textContent);
  try {
    await page.goto(base + "/");
    await page.click('.rail-btn[data-view="modbus"]');
    await page.click('#modModeTabs button[data-mode="rtu"]');
    await page.waitForFunction(() => document.querySelectorAll("#modSerial option").length === 1,
      null, { timeout: 10000 });
    await page.click("#modConnectBtn");
    await page.waitForSelector("#modScanBtn", { timeout: 10000 });

    await page.click("#modScanBtn");
    await page.waitForFunction(() => /#4/.test(document.querySelector("#modScanList").textContent),
      null, { timeout: 10000 });
    const rows = await page.$$eval("#modScanList .scan-item", (els) =>
      els.map((el) => ({ cls: el.className, text: el.textContent, title: el.title })));
    const row6 = rows.find((r) => /#6(?!\d)/.test(r.text));
    check("a unit whose reply was garbled is listed", row6 && /garbled/i.test(row6.cls),
      JSON.stringify(rows));
    const text = await listText();
    check("the summary counts garbled units apart from silent ones",
      /1 garbled/.test(text) && /6 silent/.test(text), text);
    check("the garbled row says what to check",
      row6 && /baud/i.test(row6.text + row6.title) && /parity/i.test(row6.text + row6.title),
      row6 && row6.text + " | " + row6.title);
    check("the reply error is shown as text",
      row6 && (row6.text + row6.title).includes("<img") &&
      !(await page.evaluate(() => window.__pwned)), row6 && row6.text);

    await page.click("#modScanBtn");
    await page.waitForFunction(() => !/#4/.test(document.querySelector("#modScanList").textContent),
      null, { timeout: 10000 });
    const only = await listText();
    check("a scan where only a garbled unit answered does not say nothing answered",
      !/nothing answered/i.test(only) && /#6(?!\d)/.test(only), only);
    check("no page errors", errors.length === 0, errors.join(" | "));
  } catch (err) {
    check("script completed", false, err.stack || String(err));
  } finally {
    await browser.close();
    for (const r of results) console.log(JSON.stringify(r));
  }
})();
