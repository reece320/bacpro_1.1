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
  // A Content-Security-Policy violation is logged, not thrown: it counts as
  // a page error, so a policy that blocks part of the console fails here.
  page.on("console", (m) => {
    if (/Content Security Policy/i.test(m.text())) errors.push("CSP: " + m.text());
  });
  // Writes are confirmed in an inline card (.confirm-card), never a browser
  // dialog.  Any native dialog during a write is itself a failure.
  const dialogs = [];
  page.on("dialog", async (d) => { dialogs.push(d.message()); await d.dismiss(); });
  const confirmCard = () => page.locator(".confirm-card");
  // The Modbus writer renders before the link is up, so wait for the
  // connection itself and, if it never comes, report what the app said.
  async function waitModbusConnected(timeout) {
    try {
      await page.waitForFunction(() => /Disconnect/.test(
        (document.querySelector("#modConnectBtn") || {}).textContent || ""), null, { timeout });
    } catch (err) {
      const toasts = await page.locator(".toast").allInnerTexts().catch(() => []);
      throw new Error(`Modbus connect did not complete in ${timeout} ms; app said: ` +
        (toasts.join(" | ") || "nothing") + ` (${err.message.split("\n")[0]})`);
    }
  }

  async function cardText(slot) {
    const c = page.locator(`[data-confirm-slot="${slot}"] .confirm-card`);
    await c.waitFor({ timeout: 5000 });
    return (await c.innerText()).replace(/\s+/g, " ");
  }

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
    await page.click("#cmdWrite");
    let msg = "";
    try { msg = await cardText("cmd"); } catch { msg = ""; }
    check("UI-01 confirm shown with write_confirm=false", msg.length > 0, msg || "no card");
    for (const [what, re] of [["device name", /AHU-1/], ["device instance", /1001/],
      ["address", /127\.0\.0\.1/], ["object", /AV\s*101|Analog Value 101/],
      ["point", /Static Pressure Setpoint/], ["value", /3\.3/], ["priority", /priority 8|P8|Priority\s*8/i]]) {
      check(`UI-02 confirm names ${what}`, re.test(msg), msg);
    }
    check("UI-02 form locked while confirming", await page.locator("#cmdWrite").isDisabled()
      && await page.locator("#cmdValue").isDisabled(), "buttons/fields enabled");
    await page.waitForTimeout(400);
    let after = (await api("/api/audit")).entries.length;
    check("UI-01 nothing sent before confirm", after === before, `${before} -> ${after}`);
    await page.click(".confirm-cancel");
    await page.waitForTimeout(400);
    after = (await api("/api/audit")).entries.length;
    check("UI-01 cancel sends nothing", after === before && (await confirmCard().count()) === 0, `${before} -> ${after}`);

    // Esc also cancels
    await page.click("#cmdWrite");
    await cardText("cmd");
    await page.keyboard.press("Escape");
    await page.waitForTimeout(300);
    check("UI-01 Esc cancels", (await confirmCard().count()) === 0
      && (await api("/api/audit")).entries.length === before, "card still open or write sent");

    // ---- UI-05: double click opens one card and sends one write
    await page.fill("#cmdValue", "3.4");
    await page.dblclick("#cmdWrite");
    await cardText("cmd");
    check("UI-05 double click opens one confirm", (await confirmCard().count()) === 1, await confirmCard().count());
    await page.click(".confirm-ok");
    await page.waitForTimeout(1500);
    const writes = (await api("/api/audit")).entries.filter((e) => e.action === "write" && e.value == 3.4).length;
    check("UI-05 BACnet double click = one write", writes === 1, writes);

    // ---- UI-03: relinquish confirmation lists slots
    await page.locator("#cmdRelinquish").waitFor();
    await page.click("#cmdRelinquish");
    const rmsg = await cardText("cmd").catch(() => "");
    check("UI-03 relinquish confirm names slot", /P8|priority 8/i.test(rmsg), rmsg);
    await page.click(".confirm-ok");
    await page.waitForTimeout(1000);

    // ---- UI-06: priority 1-2 needs a second, ticked life-safety step
    await page.fill("#cmdValue", "3.5");
    await page.selectOption("#cmdPriority", "2");
    const lsBefore = (await api("/api/audit")).entries.length;
    await page.click("#cmdWrite");
    await cardText("cmd");
    await page.click(".confirm-ok");
    const ls = page.locator('[data-confirm-slot="cmd"] .confirm-card.danger');
    const lsShown = await ls.waitFor({ timeout: 3000 }).then(() => true, () => false);
    const okLocked = lsShown && await ls.locator(".confirm-ok").isDisabled();
    check("UI-06 life-safety second step needs tick", lsShown && okLocked,
      lsShown ? "confirm enabled before tick" : "no life-safety card");
    if (lsShown) await page.click(".confirm-cancel");
    await page.waitForTimeout(400);
    check("UI-06 life-safety cancel sends nothing",
      (await api("/api/audit")).entries.length === lsBefore, "write sent");
    await page.selectOption("#cmdPriority", "8");

    // ---- UI-04: Modbus write confirmation
    await page.click('[data-view="modbus"]');
    await page.locator("#modHost").waitFor();
    await page.fill("#modHost", "127.0.0.1");
    await page.fill("#modPort", String(mbPort));
    await page.click("#modConnectBtn");
    await waitModbusConnected(10000);
    await page.locator("#modWriteBtn").waitFor({ timeout: 10000 });
    await page.waitForTimeout(500);
    await page.fill("#modWriteAddress", "12");
    await page.fill("#modWriteValue", "4321");
    const simBefore = (await api(`/api/modbus/sim/registers?unit=1&start=12&count=1`));
    await page.click("#modWriteBtn");
    const mm = await cardText("mod").catch(() => "");
    await page.waitForTimeout(400);
    const simMid = (await api(`/api/modbus/sim/registers?unit=1&start=12&count=1`));
    check("UI-04 Modbus confirm shown", mm.length > 0, mm || "no card");
    check("UI-04 Modbus confirm names target/unit/address/value",
      /127\.0\.0\.1/.test(mm) && /unit\s*1/i.test(mm) && /12/.test(mm) && /4321/.test(mm), mm);
    if (mm) await page.click(".confirm-cancel");
    await page.waitForTimeout(400);
    const simAfter = (await api(`/api/modbus/sim/registers?unit=1&start=12&count=1`));
    check("UI-04 Modbus cancel sends nothing", simAfter.holding[0] === simBefore.holding[0]
      && simMid.holding[0] === simBefore.holding[0],
      `${simBefore.holding[0]} -> ${simAfter.holding[0]}`);

    // ---- UI-05 Modbus: double click = one write
    const nBefore = (simAfter.writes || []).length;
    await page.fill("#modWriteValue", "4322");
    await page.dblclick("#modWriteBtn");
    await cardText("mod");
    await page.click(".confirm-ok");
    await page.waitForTimeout(1500);
    const simEnd = await api(`/api/modbus/sim/registers?unit=1&start=12&count=1`);
    const newWrites = (simEnd.writes || []).filter((w) => w.address === 12 && w.value === 4322).length;
    check("UI-05 Modbus double click = one write", newWrites === 1, `${newWrites} (log ${nBefore}->${(simEnd.writes || []).length})`);

    // ---- Modbus scaling: the card shows the exact register; inexact is refused
    await page.selectOption("#modWriteFormat", "u16");
    await page.fill("#modWriteAddress", "14");
    await page.fill("#modWriteScale", "0.1");
    await page.fill("#modWriteOffset", "0");
    await page.fill("#modWriteValue", "21.9");
    await page.click("#modWriteBtn");
    const sc = await cardText("mod").catch(() => "");
    check("MB-SCALE confirm shows the register to be sent",
      /Function 6/i.test(sc) && /0x00DB/.test(sc) && /21\.9/.test(sc) && /0\.1/.test(sc), sc);
    if (sc) await page.click(".confirm-ok");
    await page.waitForTimeout(800);
    const s14 = await api(`/api/modbus/sim/registers?unit=1&start=14&count=1`);
    check("MB-SCALE scaled write puts the raw register", s14.holding[0] === 219, JSON.stringify(s14.holding));
    const toastsBefore = await page.locator(".toast").count();
    await page.fill("#modWriteValue", "21.95");
    await page.click("#modWriteBtn");
    await page.waitForTimeout(600);
    const noCard = (await page.locator('[data-confirm-slot="mod"] .confirm-card').count()) === 0;
    const toastText = (await page.locator(".toast").allInnerTexts()).join(" | ");
    const s14b = await api(`/api/modbus/sim/registers?unit=1&start=14&count=1`);
    check("MB-SCALE inexact value refused before any card",
      noCard && /21\.9/.test(toastText) && /22/.test(toastText) && s14b.holding[0] === 219
        && (await page.locator(".toast").count()) >= toastsBefore,
      `${noCard} ${toastText} ${JSON.stringify(s14b.holding)}`);
    await page.fill("#modWriteScale", "1");

    // ---- Modbus scaling on read: a Scaled column beside the raw value
    await page.fill("#modAddress", "14");
    await page.fill("#modCount", "1");
    await page.selectOption("#modFormat", "u16");
    await page.fill("#modScale", "0.1");
    await page.locator("#modScale").dispatchEvent("change");
    await page.click("#modReadBtn");
    await page.waitForTimeout(800);
    const regText = (await page.locator("#modRegWrap").innerText()).replace(/\s+/g, " ");
    check("MB-SCALE read shows raw and scaled", /Scaled/i.test(regText) && /219/.test(regText)
      && /21\.9/.test(regText), regText);
    await page.fill("#modScale", "1");
    await page.locator("#modScale").dispatchEvent("change");

    // ---- A float register holding NaN shows "NaN", not an empty cell
    await page.selectOption("#modWriteKind", "registers");
    await page.waitForTimeout(200);
    await page.selectOption("#modWriteFormat", "hex");
    await page.fill("#modWriteAddress", "16");
    await page.fill("#modWriteValue", "0x7FC0, 0x0000");
    await page.click("#modWriteBtn");
    const nanCard = await cardText("mod").catch(() => "");
    if (nanCard) await page.click(".confirm-ok");
    await page.waitForTimeout(800);
    await page.fill("#modAddress", "16");
    await page.fill("#modCount", "2");
    await page.selectOption("#modFormat", "f32");
    await page.waitForTimeout(300);
    await page.click("#modReadBtn");
    await page.waitForTimeout(800);
    const nanCell = (await page.locator("#modRegWrap td.val").first().innerText()).trim();
    check("MB-NAN float register holding NaN shows NaN", nanCell === "NaN",
      `${JSON.stringify(nanCell)} card: ${nanCard}`);

    // ---- Command log: kept on disk, exported as CSV with the writes above
    await page.click('[data-view="commissioning"]');
    await page.locator("#auditExport").waitFor({ timeout: 10000 });
    const [logDl] = await Promise.all([page.waitForEvent("download"), page.click("#auditExport")]);
    const logCsv = require("fs").readFileSync(await logDl.path(), "utf8");
    const logLines = logCsv.split("\r\n");
    check("LOG export starts with a byte-order mark", logCsv.charCodeAt(0) === 0xfeff,
      logCsv.slice(0, 40));
    check("LOG export lists the BACnet write",
      logLines.some((l) => l.includes('"Static Pressure Setpoint"') && l.includes('"3.4"')
        && l.includes('"8"')), logLines.slice(0, 6).join(" / "));
    check("LOG export lists the Modbus write with its unit",
      logLines.some((l) => l.includes('"modbus-write"') && l.includes('"4322"')
        && l.includes('"1"')), logLines.filter((l) => /modbus/.test(l)).join(" / "));

    check("UI no native dialogs", dialogs.length === 0, JSON.stringify(dialogs));
    check("UI no page errors", errors.length === 0, errors.join(" | "));
  } catch (exc) {
    check("e2e harness", false, exc.stack || exc);
  } finally {
    await api("/api/settings/reset", {});
    await browser.close();
    for (const r of results) console.log(JSON.stringify(r));
  }
})();
