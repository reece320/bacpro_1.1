// The "BACnet/IP UDP port" setting in Chromium: a port outside 1024-65535 is
// refused with the reason and nothing is saved; a good one is saved, the
// receiver moves to it, and the status bar and Network view show it.
// Usage: node settings_port.js <baseUrl> <freeUdpPort>.  One JSON line per check.
const { chromium } = require("playwright");

const [base, rawPort] = process.argv.slice(2);
const port = Number(rawPort);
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
  page.on("console", (m) => {
    if (/Content Security Policy/i.test(m.text())) errors.push("CSP: " + m.text());
  });
  const openSettings = async () => {
    await page.click('.rail-btn[data-view="settings"]');
    await page.waitForSelector('#set_bacnet_port', { timeout: 10000 });
  };
  const save = async (value) => {
    await page.fill("#set_bacnet_port", String(value));
    await page.click("#settingsSave");
    const toast = page.locator(".toast").last();
    await toast.waitFor({ timeout: 10000 });
    const text = await toast.innerText();
    await page.evaluate(() => document.querySelectorAll(".toast").forEach((t) => t.remove()));
    return text;
  };
  try {
    await page.goto(base + "/");
    await openSettings();
    const field = await page.inputValue("#set_bacnet_port");
    const label = await page.textContent('label[for="set_bacnet_port"]');
    check("the Adapters section shows the BACnet/IP UDP port at 47808",
          field === "47808" && /BACnet\/IP UDP port/.test(label), `${field} | ${label}`);

    const refused = await save(80);
    const after = await api("/api/settings");
    check("a port below 1024 is refused with the reason",
          /1024-65535/.test(refused) && /Nothing was saved/i.test(refused), refused);
    check("nothing is saved when the port is refused",
          after.bacnet_port === 47808, JSON.stringify({ bacnet_port: after.bacnet_port }));

    await openSettings();
    const saved = await save(port);
    const status = await api("/api/status");
    check("a good port is saved and the receiver moves to it",
          /Settings saved/.test(saved) && status.client_port === port
            && status.client_port_wanted === port,
          `${saved} | ${status.client_port}/${status.client_port_wanted}`);

    await page.waitForFunction((p) =>
      ((document.querySelector("#statusPort") || {}).textContent || "").includes(String(p)),
    port, { timeout: 10000 }).catch(() => {});
    const bar = await page.textContent("#statusPort");
    check("the status bar shows the port in use", bar.trim() === `UDP ${port}`, bar);

    await page.click('.rail-btn[data-view="network"]');
    await page.waitForSelector(".info-row", { timeout: 10000 });
    const rows = await page.$$eval(".info-row", (els) => els.map((e) => e.innerText.replace(/\s+/g, " ")));
    const udp = rows.find((r) => /^UDP port/i.test(r)) || "";
    check("the Network view shows the port in use", udp.includes(String(port)), udp || rows.join(" / "));

    check("no page errors", errors.length === 0, errors.join(" | "));
  } catch (err) {
    check("script completed", false, err && err.stack ? err.stack : err);
  } finally {
    await api("/api/settings", { bacnet_port: 47808 }).catch(() => {});
    await browser.close();
    for (const r of results) console.log(JSON.stringify(r));
  }
})();
