// UI safety e2e: drives the real console in headless Chromium against the
// built-in loopback simulators.  Usage: node ui_guards.js <baseUrl> <modbusSimPort>
// Prints one JSON line per check: {"id","ok","detail"} and exits 0.
const { chromium } = require("playwright");

const base = process.argv[2];
const mbPort = Number(process.argv[3]);
const results = [];
const check = (id, ok, detail) => results.push({ id, ok: !!ok, detail: detail === undefined ? "" : String(detail).slice(0, 400) });

async function api(path, body) {
  const res = await fetch(base + path, body === undefined ? {} : {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body),
  });
  return res.json();
}

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1400, height: 900 }, acceptDownloads: true });
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  let dialogs = [];
  let dialogAction = "dismiss";
  page.on("dialog", async (d) => { dialogs.push(d.message()); await (dialogAction === "accept" ? d.accept() : d.dismiss()); });

  try {
    // Try to switch confirmations off through Settings, exactly as an operator could.
    await api("/api/settings", { write_confirm: false });
    await api("/api/simulator/start", {});
    await page.goto(base + "/");
    await page.click("#scanBtn");
    const card = page.locator(".arch-node-main", { hasText: "AHU-1" }).first();
    await card.waitFor({ timeout: 20000 });
    await card.click();
    const row = page.locator('tr[data-key="2:101"]');
    await row.waitFor({ timeout: 20000 });

    // ---- CSV export column accuracy (UI-11)
    if (await page.locator("#exportCsv").count()) {
      const [dl] = await Promise.all([page.waitForEvent("download"), page.click("#exportCsv")]);
      const text = require("fs").readFileSync(await dl.path(), "utf8");
      const lines = text.trim().split(/\r?\n/);
      check("UI-11 header", /type.*instance.*name.*present_value.*units.*status/.test(lines[0]), lines[0]);
      const sp = lines.find((l) => l.includes("Static Pressure Setpoint"));
      check("UI-11 row has units", sp && /in\.? ?w\.?c|Pa|inches/i.test(sp), sp);
    }

    await row.click();
    await page.locator("#cmdWrite").waitFor({ timeout: 10000 });
    const before = (await api("/api/audit")).entries.length;

    // ---- UI-01 / UI-02: confirmation cannot be bypassed and names the target
    await page.fill("#cmdValue", "3.3");
    dialogs = []; dialogAction = "dismiss";
    await page.click("#cmdWrite");
    await page.waitForTimeout(800);
    check("UI-01 confirm shown with write_confirm=false", dialogs.length >= 1, JSON.stringify(dialogs));
    const msg = dialogs.join(" | ");
    for (const [what, re] of [["device name", /AHU-1/], ["device instance", /1001/],
      ["address", /127\.0\.0\.1/], ["object", /AV\s*101|Analog Value 101/],
      ["point", /Static Pressure Setpoint/], ["value", /3\.3/], ["priority", /priority 8|P8/i]]) {
      check(`UI-02 confirm names ${what}`, re.test(msg), msg);
    }
    const after = (await api("/api/audit")).entries.length;
    check("UI-01 cancel sends nothing", after === before, `${before} -> ${after}`);

    // ---- UI-05: double click sends one write
    dialogAction = "accept"; dialogs = [];
    await page.fill("#cmdValue", "3.4");
    await page.dblclick("#cmdWrite");
    await page.waitForTimeout(1500);
    const writes = (await api("/api/audit")).entries.filter((e) => e.action === "write" && e.value == 3.4).length;
    check("UI-05 BACnet double click = one write", writes === 1, writes);

    // ---- UI-03: relinquish confirmation lists slots
    dialogs = []; dialogAction = "dismiss";
    await page.locator("#cmdRelinquish").waitFor();
    await page.click("#cmdRelinquish");
    await page.waitForTimeout(600);
    check("UI-03 relinquish confirm names slot", /P8|priority 8/i.test(dialogs.join(" ")), JSON.stringify(dialogs));
    dialogAction = "accept";
    await page.click("#cmdRelinquish");
    await page.waitForTimeout(1000);

    // ---- UI-04: Modbus write confirmation
    await page.click('[data-view="modbus"]');
    await page.locator("#modHost").waitFor();
    await page.fill("#modHost", "127.0.0.1");
    await page.fill("#modPort", String(mbPort));
    await page.click("#modConnectBtn");
    await page.locator("#modWriteBtn").waitFor({ timeout: 10000 });
    await page.waitForTimeout(500);
    await page.fill("#modWriteAddress", "12");
    await page.fill("#modWriteValue", "4321");
    const simBefore = (await api(`/api/modbus/sim/registers?unit=1&start=12&count=1`));
    dialogs = []; dialogAction = "dismiss";
    await page.click("#modWriteBtn");
    await page.waitForTimeout(800);
    const simAfter = (await api(`/api/modbus/sim/registers?unit=1&start=12&count=1`));
    check("UI-04 Modbus confirm shown", dialogs.length >= 1, JSON.stringify(dialogs));
    const mm = dialogs.join(" ");
    check("UI-04 Modbus confirm names target/unit/address/value",
      /127\.0\.0\.1/.test(mm) && /unit 1/i.test(mm) && /12/.test(mm) && /4321/.test(mm), mm);
    check("UI-04 Modbus cancel sends nothing", simAfter.holding[0] === simBefore.holding[0],
      `${simBefore.holding[0]} -> ${simAfter.holding[0]}`);

    // ---- UI-05 Modbus: double click = one write
    dialogAction = "accept";
    const nBefore = (simAfter.writes || []).length;
    await page.fill("#modWriteValue", "4322");
    await page.dblclick("#modWriteBtn");
    await page.waitForTimeout(1500);
    const simEnd = await api(`/api/modbus/sim/registers?unit=1&start=12&count=1`);
    const newWrites = (simEnd.writes || []).filter((w) => w.address === 12 && w.value === 4322).length;
    check("UI-05 Modbus double click = one write", newWrites === 1, `${newWrites} (log ${nBefore}->${(simEnd.writes || []).length})`);

    check("UI no page errors", errors.length === 0, errors.join(" | "));
  } catch (exc) {
    check("e2e harness", false, exc.stack || exc);
  } finally {
    await api("/api/settings/reset", {});
    await browser.close();
    for (const r of results) console.log(JSON.stringify(r));
  }
})();
