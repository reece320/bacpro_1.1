// Integer Value, Positive Integer Value and Large Analog Value in the console.
// Usage: node value_objects.js <baseUrl> <target> <deviceInstance>.  One JSON line per check.
//
// The device (tests/test_value_objects_ui.py) is bacpypes3:
//   IV 1   Run Hours Offset  -12, priority array
//   PIV 1  Pulse Count       9007199254740993 (2**53 + 1), no priority array
//   LAV 1  Energy Total      123456789.125, priority array
const { chromium } = require("playwright");

const [base, target, inst] = process.argv.slice(2);
const results = [];
const check = (id, ok, detail) =>
  results.push({ id, ok: !!ok, detail: detail === undefined ? "" : String(detail).slice(0, 600) });

async function api(path, body) {
  const res = await fetch(base + path, body === undefined ? {} : {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body),
  });
  return res.json();
}

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1366, height: 768 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
  const cell = async (key) => {
    const td = page.locator(`tr.vrow[data-key="${key}"] td.pv`);
    return ((await td.count()) ? (await td.first().innerText()) : "(no row)").trim();
  };
  const openPoint = async (key) => {
    if (await page.$("#drawer:not([hidden])")) {
      await page.keyboard.press("Escape");
      await page.waitForTimeout(200);
    }
    await page.click(`tr.vrow[data-key="${key}"]`);
    await page.waitForSelector("#drawer:not([hidden]) #drawerBig");
    await page.waitForTimeout(800);            // priority array arrives
  };
  const clearToasts = () => page.evaluate(() =>
    document.querySelectorAll(".toast").forEach((t) => t.remove()));
  const refusal = async (value) => {
    await clearToasts();
    await page.fill("#cmdValue", value);
    await page.click("#cmdWrite");
    await page.waitForTimeout(400);
    const card = await page.locator('[data-confirm-slot="cmd"] .confirm-card').count();
    const toast = (await page.locator(".toast").allInnerTexts()).join(" | ");
    return { card, toast };
  };
  const writeAndConfirm = async (value) => {
    await clearToasts();
    await page.fill("#cmdValue", value);
    await page.click("#cmdWrite");
    const card = page.locator('[data-confirm-slot="cmd"] .confirm-card');
    await card.waitFor({ timeout: 5000 });
    const text = (await card.innerText()).replace(/\s+/g, " ");
    await card.locator(".confirm-ok").click({ timeout: 5000 });
    await page.waitForFunction(() => [...document.querySelectorAll(".toast")]
      .some((t) => /Wrote/.test(t.textContent)), null, { timeout: 8000 });
    return text;
  };

  try {
    await api("/api/settings", { disp_decimals: 1 });
    await page.goto(base + "/");
    await page.fill("#targetsInput", target);
    await page.click("#scanBtn");
    await page.waitForSelector(`.sum-row[data-inst="${inst}"]`, { timeout: 30000 });
    await page.click(`.sum-row[data-inst="${inst}"]`);
    await page.waitForSelector('tr.vrow[data-key="45:1"]', { timeout: 30000 }).catch(() => {});

    const iv = await cell("45:1");
    const piv = await cell("48:1");
    const lav = await cell("46:1");
    check("the three value objects are in the point list",
          iv !== "(no row)" && piv !== "(no row)" && lav !== "(no row)", `${iv} | ${piv} | ${lav}`);
    check("an integer value is shown as a whole number", iv === "-12", iv);
    check("a positive integer beyond a float is shown exactly", piv === "9007199254740993", piv);
    check("a large analog value uses the Decimal places setting", lav === "123456789.1", lav);

    // Each type is named by its own badge (a bare "45" names nothing).
    const badges = {};
    for (const key of ["45:1", "46:1", "48:1"]) {
      const b = page.locator(`tr.vrow[data-key="${key}"] .obj-badge`);
      badges[key] = (await b.count()) ? {
        text: (await b.first().innerText()).trim(),
        bg: await b.first().evaluate((e) => getComputedStyle(e).backgroundColor),
        other: await b.first().evaluate((e) => e.classList.contains("obj-other")),
      } : null;
    }
    check("each value object has its own type badge",
          badges["45:1"] && badges["45:1"].text === "IV" && !badges["45:1"].other &&
          badges["46:1"] && badges["46:1"].text === "LAV" && !badges["46:1"].other &&
          badges["48:1"] && badges["48:1"].text === "PIV" && !badges["48:1"].other,
          JSON.stringify(badges));
    // The Analog filter keeps a Large Analog Value.
    await page.click('.filter-chip[data-filter="analog"]');
    await page.waitForTimeout(300);
    const analogRows = await page.$$eval("tr.vrow", (rows) => rows.map((r) => r.dataset.key));
    check("the Analog filter keeps the large analog value",
          analogRows.includes("46:1") && !analogRows.includes("45:1"), analogRows.join(","));
    await page.click('.filter-chip[data-filter="all"]');
    await page.waitForSelector('tr.vrow[data-key="45:1"]', { timeout: 5000 });

    // Integer Value: commandable, whole numbers only.
    await openPoint("45:1");
    const ivInput = await page.$eval("#cmdValue", (e) => ({ type: e.type, step: e.step, value: e.value }));
    const ivPrio = await page.$("#cmdPriority");
    const ivRel = await page.$("#cmdRelinquish");
    check("an integer value gets a whole-number editor with priority and relinquish",
          ivInput.type === "number" && ivInput.step === "1" && ivPrio && ivRel, JSON.stringify(ivInput));
    let r = await refusal("1.5");
    check("a fraction for an integer value is refused before the confirmation",
          r.card === 0 && /whole number/i.test(r.toast), JSON.stringify(r));
    r = await refusal("2147483648");
    check("an integer value outside 32 bits is refused before the confirmation",
          r.card === 0 && /2147483647/.test(r.toast), JSON.stringify(r));
    let text = await writeAndConfirm("-40");
    check("the integer value confirmation names the value and priority",
          /Value -40\b/i.test(text) && /Priority 8/i.test(text), text);

    // Positive Integer Value: no priority array, so a direct write.
    await openPoint("48:1");
    const pivInput = await page.$eval("#cmdValue", (e) => ({ type: e.type, step: e.step, min: e.min, value: e.value }));
    const heading = await page.textContent("#drawer .drawer-section h4:last-of-type").catch(() => "");
    const direct = await page.$("#directNote");
    check("a positive integer value without a priority array is a direct write",
          direct && !(await page.$("#cmdPriority")), heading);
    check("the positive integer editor starts from the exact value",
          pivInput.value === "9007199254740993" && pivInput.step === "1" && pivInput.min === "0",
          JSON.stringify(pivInput));
    r = await refusal("-1");
    check("a negative positive integer is refused before the confirmation",
          r.card === 0 && /negative/i.test(r.toast), JSON.stringify(r));
    r = await refusal("4294967296");
    check("a positive integer outside 32 bits is refused before the confirmation",
          r.card === 0 && /4294967295/.test(r.toast), JSON.stringify(r));
    text = await writeAndConfirm("4294967295");
    check("the positive integer confirmation names the exact value",
          /Value 4294967295\b/i.test(text) && /direct write/i.test(text), text);

    // Large Analog Value: a Double, commandable.
    await openPoint("46:1");
    const lavInput = await page.$eval("#cmdValue", (e) => ({ type: e.type, step: e.step }));
    check("a large analog value gets a number editor with priority",
          lavInput.type === "number" && lavInput.step === "any" && (await page.$("#cmdPriority")),
          JSON.stringify(lavInput));
    text = await writeAndConfirm("0.1");
    check("the large analog value confirmation names the value", /Value 0\.1\b/i.test(text), text);

    // Settings: the three types are offered, on, and described as what they are.
    if (await page.$("#drawer:not([hidden])")) await page.keyboard.press("Escape");
    await page.click('.rail-btn[data-view="settings"]');
    await page.waitForSelector('.type-row input[data-type="45"]', { timeout: 10000 }).catch(() => {});
    const rows = await page.$$eval(".type-row", (labels) => labels.map((l) => ({
      id: l.querySelector("input").dataset.type,
      on: l.querySelector("input").checked,
      point: l.classList.contains("is-point"),
      tag: l.querySelector(".type-blurb").textContent.trim(),
    })));
    const pick = (id) => rows.find((r) => r.id === id);
    const offered = ["45", "46", "48"].map(pick);
    check("settings offers the three value objects as point types, on",
          offered.every((r) => r && r.on && r.point), JSON.stringify(offered));
    check("settings describes each value object type",
          offered.every((r) => r && r.tag && !/vendor-specific|uncommon/i.test(r.tag)),
          JSON.stringify(offered));

    check("no page errors", errors.length === 0, errors.join(" | "));
  } catch (err) {
    check("script completed", false, err && err.stack ? err.stack : err);
  } finally {
    await browser.close();
    for (const r of results) console.log(JSON.stringify(r));
  }
})();
