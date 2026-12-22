// The Modbus RTU sidebar adopted from friendly-bohr: converter names and
// port holders, transmitter direction, and Find line settings.
// Usage: node modbus_rtu_panel.js <baseUrl>
// The serial routes are stubbed (page.route): there is no RS-485 converter
// on a test machine.  Prints one JSON line per check.
const { chromium } = require("playwright");

const [base] = process.argv.slice(2);
const results = [];
const check = (id, ok, detail) =>
  results.push({ id, ok: !!ok, detail: detail === undefined ? "" : String(detail).slice(0, 600) });

const HOSTILE = '<img src=x onerror="window.__pwned=1">';

const stub = { detectBodies: [], connectBodies: [], detect: null };

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1366, height: 768 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  page.on("console", (m) => {
    if (/Content Security Policy/i.test(m.text())) errors.push("CSP: " + m.text());
  });

  await page.route("**/api/modbus/ports", (route) => route.fulfill({
    contentType: "application/json",
    body: JSON.stringify({ ports: [
      { device: "/dev/ttyUSB3", label: "/dev/ttyUSB3 — NOVUS USB-i485 " + HOSTILE,
        adapter: "NOVUS USB-i485", in_use_by: null },
      { device: "/dev/ttyUSB4", label: "/dev/ttyUSB4 — FTDI", in_use_by: "MS/TP" },
    ] }),
  }));
  await page.route("**/api/modbus/detect", async (route) => {
    stub.detectBodies.push(JSON.parse(route.request().postData() || "{}"));
    await route.fulfill({ contentType: "application/json", body: JSON.stringify(stub.detect) });
  });
  await page.route("**/api/modbus/connect", async (route) => {
    stub.connectBodies.push(JSON.parse(route.request().postData() || "{}"));
    await route.fulfill({ status: 502, contentType: "application/json",
                          body: JSON.stringify({ error: "stubbed: no converter" }) });
  });

  try {
    await page.goto(base + "/");
    await page.click('.rail-btn[data-view="modbus"]');
    await page.click('#modModeTabs button[data-mode="rtu"]');
    await page.waitForFunction(() => document.querySelectorAll("#modSerial option").length === 2,
      null, { timeout: 10000 });
    const options = await page.$$eval("#modSerial option", (o) => o.map((x) => x.textContent));
    check("RTU ports listed with the converter's name", /NOVUS USB-i485/.test(options[0]), options);
    check("RTU a port held by MS/TP says so", /in use: MS\/TP/.test(options[1]), options[1]);
    check("RTU framing offers 8N1 8E1 8O1 8N2",
      (await page.$$eval("#modParity option", (o) => o.map((x) => x.textContent))).join(",")
        === "8N1,8E1,8O1,8N2");
    check("RTU direction offers automatic and both RTS levels",
      (await page.$$eval("#modDirection option", (o) => o.map((x) => x.value))).join(",")
        === "auto,rts,rts-inverted");

    // Probing finds a meter at 19200 8E1.
    stub.detect = { found: true, method: "probed", baudrate: 19200, parity: "E", stopbits: 1,
                    unit: 9, message: "Unit 9 answered at 19200 8E1 " + HOSTILE };
    await page.fill("#modUnit", "9");
    await page.selectOption("#modDirection", "rts");
    await page.click("#modFindBtn");
    await page.waitForFunction(() => /answered at 19200/.test(
      (document.querySelector("#sbModbusBody .mstp-status") || {}).textContent || ""),
      null, { timeout: 10000 });
    const sent = stub.detectBodies[0] || {};
    check("Find line settings sends the port, unit and direction",
      sent.serial_port === "/dev/ttyUSB3" && sent.units === "9" && sent.direction === "rts",
      JSON.stringify(sent));
    check("settings found fill in baud and framing",
      (await page.inputValue("#modBaud")) === "19200"
        && (await page.inputValue("#modParity")) === "E1",
      `${await page.inputValue("#modBaud")} ${await page.inputValue("#modParity")}`);
    const shown = await page.textContent("#sbModbusBody .mstp-status");
    check("the finder's message is shown as text", shown.includes("<img"), shown);

    // Listening hears another master polling units 4 and 5: bacpro did not
    // transmit, and the operator's own unit id stays as typed.
    stub.detect = { found: true, method: "listened", baudrate: 9600, parity: "N", stopbits: 1,
                    units: [4, 5], parity_certain: true,
                    message: "Another master is polling this line at 9600 8N1 (units 4, 5). " +
                             "bacpro did not transmit." };
    await page.click("#modFindBtn");
    await page.waitForFunction(() => /Another master/.test(
      (document.querySelector("#sbModbusBody .mstp-status") || {}).textContent || ""),
      null, { timeout: 10000 });
    check("a unit heard from another master does not replace the unit typed",
      (await page.inputValue("#modUnit")) === "9", await page.inputValue("#modUnit"));

    // Connect carries the direction.
    await page.click("#modConnectBtn");
    await page.waitForFunction(() => /stubbed/.test(
      (document.querySelector("#sbModbusBody") || {}).textContent || ""), null, { timeout: 10000 });
    const body = stub.connectBodies[0] || {};
    check("connect sends baud, framing, unit and direction",
      body.mode === "rtu" && body.serial_port === "/dev/ttyUSB3" && body.baudrate === 9600
        && body.parity === "N" && body.stopbits === 1 && body.unit === 9
        && body.direction === "rts", JSON.stringify(body));
    check("nothing from the stubs ran as HTML",
      !(await page.evaluate(() => window.__pwned)) && !(await page.$("#sbModbusBody img")));
  } catch (err) {
    check("script completed", false, err && err.stack ? err.stack : err);
  }
  check("no page errors", errors.length === 0, errors.join(" | "));
  await browser.close();
  results.forEach((r) => console.log(JSON.stringify(r)));
})();
