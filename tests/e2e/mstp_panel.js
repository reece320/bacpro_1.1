// The MS/TP sidebar panel adopted from friendly-bohr: auto baud and MAC,
// converter hints, Test adapter, and the link health line.
// Usage: node mstp_panel.js <baseUrl>
// The serial side is stubbed (page.route): there is no RS-485 converter on a
// test machine.  /api/status is the real server's, with its "mstp" part
// replaced by the stub's state.  Prints one JSON line per check.
const { chromium } = require("playwright");

const [base] = process.argv.slice(2);
const results = [];
const check = (id, ok, detail) =>
  results.push({ id, ok: !!ok, detail: detail === undefined ? "" : String(detail).slice(0, 600) });

const HOSTILE = '<img src=x onerror="window.__pwned=1">';

const stub = {
  connected: false,
  inRing: true,
  connectBodies: [],
  checkBodies: [],
};

function mstpStatus() {
  if (!stub.connected) return { connected: false, error: null };
  return {
    connected: true, port: "/dev/ttyUSB7", baud: 76800, mac: 9, max_master: 127,
    mac_choice: { mac: 9, reason: "master 3 is polling its gap: MAC 9 comes up next",
                  expected_join_s: 1.2 },
    status: {
      running: true, link: "up", port: "/dev/ttyUSB7", baud: 76800, mac: 9,
      max_master: 127, in_ring: stub.inRing, sole_master: false,
      state: stub.inRing ? "idle" : "waiting",
      join_hint: stub.inRing ? null : "Waiting for a master to poll MAC 9 " + HOSTILE,
      adapter: "NOVUS USB-i485", latency_ms: 1, echo: false,
      masters: [3, 12], token_rotation_ms: 58.9, joined_after_s: 0.5,
      stats: { frames_sent: 10, frames_received: 99, crc_errors: 0, reply_timeouts: 0,
               tokens: 4, tokens_passed: 4 },
      stations: [], warnings: [],
    },
  };
}

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1366, height: 768 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  page.on("console", (m) => {
    if (/Content Security Policy/i.test(m.text())) errors.push("CSP: " + m.text());
  });

  await page.route("**/api/mstp/ports**", (route) => route.fulfill({
    contentType: "application/json",
    body: JSON.stringify({
      ports: [
        { device: "/dev/ttyUSB7", label: "/dev/ttyUSB7 — NOVUS USB-i485", adapter: "NOVUS USB-i485",
          latency_advice: null, in_use_by: null, notes: ["Note " + HOSTILE], problems: [] },
        { device: "/dev/ttyUSB8", label: "/dev/ttyUSB8 — FTDI", in_use_by: "Modbus RTU",
          notes: [], problems: [] },
      ],
      baud_rates: [9600, 19200, 38400, 57600, 76800, 115200],
      directions: ["auto", "rts", "rts-inverted"],
      problems: [],
    }),
  }));
  await page.route("**/api/mstp/check", async (route) => {
    stub.checkBodies.push(JSON.parse(route.request().postData() || "{}"));
    await route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({
        verdict: "warn", summary: "Converter works; latency is high",
        adapter: "NOVUS USB-i485",
        checks: [
          { id: "driver", status: "pass", title: "Driver", detail: "ftdi_sio loaded" },
          { id: "latency", status: "warn", title: "Latency", detail: "16 ms " + HOSTILE,
            fix: "Set the latency timer to 1 ms" },
          { id: "line", status: "pass", title: "Line", detail: "MS/TP heard at 76800", baud: 76800 },
        ],
      }),
    });
  });
  await page.route("**/api/mstp/connect", async (route) => {
    stub.connectBodies.push(JSON.parse(route.request().postData() || "{}"));
    stub.connected = true;
    const st = mstpStatus();
    await route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({ connected: true, in_ring: stub.inRing, port: st.port, baud: st.baud,
        mac: st.mac, mac_choice: st.mac_choice, adapter: { adapter: "NOVUS USB-i485" },
        status: st.status }),
    });
  });
  await page.route("**/api/mstp/status", (route) => route.fulfill({
    contentType: "application/json", body: JSON.stringify(mstpStatus()) }));
  await page.route("**/api/mstp/disconnect", (route) => {
    stub.connected = false;
    return route.fulfill({ contentType: "application/json", body: '{"connected": false}' });
  });
  await page.route("**/api/status", async (route) => {
    const real = await route.fetch();
    const data = await real.json();
    data.mstp = mstpStatus();
    data.transport = stub.connected ? "mstp" : data.transport;
    await route.fulfill({ response: real, contentType: "application/json",
                          body: JSON.stringify(data) });
  });

  try {
    await page.goto(base + "/");
    await page.click('[data-transport="mstp"]');
    await page.waitForFunction(() => document.querySelectorAll("#serialPort option").length === 2,
      null, { timeout: 10000 });
    const options = await page.$$eval("#serialPort option", (o) => o.map((x) => x.textContent));
    check("MSTP ports listed with the converter's name", /NOVUS USB-i485/.test(options[0]), options);
    check("MSTP a port held by Modbus RTU says so", /in use: Modbus RTU/.test(options[1]), options[1]);
    const hint = await page.textContent("#portHint");
    check("MSTP converter notes shown as text", hint.includes("Note <img"), hint);
    check("MSTP baud offers Auto-detect and 57600",
      (await page.$$eval("#baudSelect option", (o) => o.map((x) => x.value)))
        .join(",") === "auto,9600,19200,38400,57600,76800,115200");
    check("MSTP our MAC defaults to auto", (await page.inputValue("#macInput")) === "auto");

    // A MAC outside 0-127 is refused in the page, nothing is sent.
    await page.fill("#macInput", "200");
    await page.click("#mstpBtn");
    await page.waitForTimeout(300);
    check("MSTP MAC 200 refused before sending", stub.connectBodies.length === 0,
      JSON.stringify(stub.connectBodies));
    await page.fill("#macInput", "auto");

    // Test adapter.
    await page.selectOption("#baudSelect", "auto");
    await page.click("#adapterTest");
    await page.waitForSelector("#adapterReport .chk-list li", { timeout: 10000 });
    const items = await page.$$eval("#adapterReport li.chk", (l) => l.map((x) => x.className));
    check("MSTP adapter report lists each check with its status",
      items.join("|") === "chk pass|chk warn|chk pass", items);
    const report = await page.textContent("#adapterReport");
    check("MSTP adapter report shows the fix", report.includes("Fix: Set the latency timer"), report);
    check("MSTP adapter test sent the port and auto baud",
      stub.checkBodies.length === 1 && stub.checkBodies[0].port === "/dev/ttyUSB7"
        && stub.checkBodies[0].baud === "auto", JSON.stringify(stub.checkBodies));
    check("MSTP a baud heard by the test fills in the baud",
      (await page.inputValue("#baudSelect")) === "76800");

    // Connect with auto MAC.
    await page.selectOption("#baudSelect", "auto");
    await page.click("#mstpBtn");
    await page.waitForFunction(() => /Disconnect/.test(document.querySelector("#mstpBtn").textContent),
      null, { timeout: 10000 });
    const body = stub.connectBodies[0] || {};
    check("MSTP connect sends auto baud, auto MAC, direction and Max Master",
      body.baud === "auto" && body.mac === "auto" && body.direction === "auto"
        && body.max_master === 127 && body.port === "/dev/ttyUSB7", JSON.stringify(body));
    const status = await page.textContent("#mstpStatus");
    check("MSTP status says in token ring, with the auto MAC",
      /In token ring/.test(status) && /MAC 9 \(auto\)/.test(status), status);
    check("MSTP settings locked while connected",
      await page.isDisabled("#serialPort") && await page.isDisabled("#macInput")
        && await page.isDisabled("#directionSelect"));

    // Not yet admitted: the join hint is shown, escaped.
    stub.inRing = false;
    await page.evaluate(() => fetch("/api/mstp/status"));
    await page.waitForFunction(() => /Waiting for/.test(document.querySelector("#mstpStatus").textContent),
      null, { timeout: 15000 });
    const waiting = await page.textContent("#mstpStatus");
    check("MSTP waiting for the token is shown with the join hint",
      /Waiting for the token/.test(waiting) && waiting.includes("<img"), waiting);
    check("MSTP nothing in the hints ran as HTML",
      !(await page.evaluate(() => window.__pwned)) && !(await page.$("#panelMstp img")));
  } catch (err) {
    check("script completed", false, err && err.stack ? err.stack : err);
  }
  check("no page errors", errors.length === 0, errors.join(" | "));
  await browser.close();
  results.forEach((r) => console.log(JSON.stringify(r)));
})();
