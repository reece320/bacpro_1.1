// The panel's network adapter is the one a scan uses, and an untouched
// command box holds the point's value, not a rounded one.
// Usage: node adapter_choice.js <baseUrl> <target> <deviceInstance>
const { chromium } = require("playwright");

const [base, target, inst] = process.argv.slice(2);
const results = [];
const check = (id, ok, detail) =>
  results.push({ id, ok: !!ok, detail: detail === undefined ? "" : String(detail).slice(0, 600) });

const adapter = (ip) => ({
  name: "NIC " + ip, ip, prefix: 24, netmask: "255.255.255.0", up: true, loopback: false,
  network: ip.replace(/\d+$/, "0"), broadcast: ip.replace(/\d+$/, "255"),
});

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1366, height: 768 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  const asked = [];
  let real = false;
  await page.route("**/api/interfaces", (route) => route.fulfill({ json: {
    adapters: [adapter("10.1.1.5"), adapter("10.2.2.5")],
    broadcasts: ["10.1.1.255", "10.2.2.255"], bound_ip: "", local_port: 47808,
  } }));
  await page.route("**/api/settings", async (route) => {
    const reply = await route.fetch();
    await route.fulfill({ response: reply, json: { ...(await reply.json()), adapt_iface: "10.2.2.5" } });
  });
  await page.route("**/api/scan/start", async (route) => {
    asked.push(route.request().postDataJSON().iface);
    if (real) await route.continue();
    else await route.fulfill({ status: 400, json: { error: "not in this test" } });
  });
  // The first writable analog value, as if the controller held 0.004 there.
  await page.route("**/api/device?*", async (route) => {
    const reply = await route.fetch();
    const body = await reply.json();
    (body.objects || []).filter((o) => o.type === 2).forEach((o) => {
      o.present_value = 0.004;
      o.present_value_display = "0.004";
    });
    await route.fulfill({ response: reply, json: body });
  });
  const scan = async () => {
    const before = asked.length;
    await page.click("#scanBtn");
    for (let i = 0; i < 50 && asked.length === before; i += 1) await page.waitForTimeout(100);
    await page.waitForSelector("#scanBtn:not([disabled])", { timeout: 30000 });
    return asked[asked.length - 1];
  };
  try {
    await page.goto(base + "/");
    await page.waitForFunction(() => document.querySelectorAll("#ifaceSelect option").length === 3);
    await page.waitForTimeout(500);
    const shown = await page.inputValue("#ifaceSelect");
    const note = await page.textContent("#ifaceNote");
    check("the panel shows the preferred adapter", shown === "10.2.2.5" && note.includes("10.2.2.255"),
      `${shown} / ${note}`);
    let sent = await scan();
    check("a scan uses the adapter shown", sent === "10.2.2.5", sent);
    await page.selectOption("#ifaceSelect", "");
    sent = await scan();
    check("all adapters is sent as a choice", sent === "all", sent);

    real = true;
    await page.fill("#targetsInput", target);
    await page.click("#scanBtn");
    const row = `.sum-row[data-inst="${inst}"]`;
    await page.waitForSelector(row, { timeout: 30000 });
    await page.click(row);
    await page.waitForSelector('tr.vrow[data-key="2:4"]', { timeout: 30000 });
    await page.click('tr.vrow[data-key="2:4"]');
    await page.waitForSelector("#drawer:not([hidden]) #cmdValue", { timeout: 8000 });
    const value = await page.inputValue("#cmdValue");
    check("the command box starts from the value itself", value === "0.004", value);
  } catch (err) {
    check("script completed", false, err.stack || err);
  }
  check("no page errors", errors.length === 0, errors.join(" | "));
  await browser.close();
  for (const r of results) console.log(JSON.stringify(r));
})();
