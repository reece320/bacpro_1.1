// End-to-end UI check: walks every view and action against the demo network
// and the Modbus simulator, failing on any page error or failed API call.
//
//   python run.py --headless --port 5099 --keep-alive   (in another terminal)
//   BACPRO_UI_CHECK=1 node tools/ui_check.js <screenshot-dir>
//
// Needs Node and Playwright (npm i playwright).
//
// Safety: this script writes to points and changes settings, so it refuses to
// run unless BACPRO_UI_CHECK=1 is set.  Its BACnet scan is limited to the
// built-in demo network (127.0.0.1:47809) and its Modbus traffic goes to the
// built-in simulator, so even an instance on a live site network only ever
// writes to simulated equipment.  Settings -> Reset (which wipes the operator's
// configuration) is exercised only when BACPRO_UI_CHECK_RESET=1 is also set.
// Full UI walk: every view and action, recording page errors and failed API calls.
const { chromium } = require('playwright');
const dir = process.argv[2] || '.';
const base = process.env.BACPRO_URL || 'http://localhost:5099/';
const results = [];
const DEMO_TARGET = '127.0.0.1:47809';
if (process.env.BACPRO_UI_CHECK !== '1') {
  console.error('ui_check writes to points and changes settings. It only touches the ' +
    'built-in demo network and Modbus simulator, but set BACPRO_UI_CHECK=1 to confirm ' +
    'you mean to run it against ' + base);
  process.exit(2);
}
function ok(name, cond, detail) { results.push({ name, pass: !!cond, detail: detail || '' }); }
(async () => {
  const b = await chromium.launch();
  const ctx = await b.newContext({ viewport: { width: 1500, height: 900 }, acceptDownloads: true });
  const p = await ctx.newPage();
  const errors = [], badApi = [];
  p.on('pageerror', e => errors.push('pageerror: ' + e.message));
  p.on('console', m => { if (m.type() === 'error') errors.push('console: ' + m.text()); });
  p.on('dialog', d => d.accept());
  p.on('response', r => { if (r.url().includes('/api/') && r.status() >= 400) badApi.push(r.status() + ' ' + r.url()); });
  const shot = async (n) => p.screenshot({ path: `${dir}/${n}.png` });
  const step = async (name, fn) => { try { await fn(); } catch (e) { ok(name, false, 'threw: ' + e.message.split('\n')[0]); } };

  await p.goto(base); await p.waitForTimeout(1500);
  ok('page loads with title', (await p.title()).includes('bacpro'));
  await shot('01-start');

  // ---------- BACnet discovery with the demo network
  await step('demo network starts', async () => {
    // Start the demo network unless it is already running.
    if (!/device/.test(await p.textContent('#simDetail'))) {
      await p.click('#simBtn'); await p.waitForTimeout(1500);
    }
    ok('demo network starts', (await p.textContent('#simDetail')).includes('device'), await p.textContent('#simDetail'));
  });
  await step('scan finds demo devices', async () => {
    // Only the demo network: never discover (and later write to) site equipment.
    await p.fill('#targetsInput', DEMO_TARGET);
    await p.click('#scanBtn');
    await p.waitForFunction(() => !document.querySelector('#scanBtn').disabled && document.querySelector('#scFound').textContent !== '0', null, { timeout: 30000 });
    await p.waitForTimeout(1500);
    const found = +(await p.textContent('#scFound')), read = +(await p.textContent('#scRead'));
    ok('scan finds demo devices', found >= 3, `found ${found}`);
    ok('every demo device is read', read === found, `read ${read}/${found}`);
    ok('summary page shows after scan', await p.isVisible('text=Discovered devices'));
    await shot('02-summary');
  });
  await step('activity log toggles', async () => {
    await p.click('#logToggle'); await p.waitForTimeout(300);
    ok('activity log opens', await p.isVisible('#scanLog'));
    await p.click('#logToggle');
  });
  await step('device filter', async () => {
    await p.locator('main .arch-node').filter({ hasText: 'AHU-1' }).first().click();
    await p.waitForSelector('#deviceTitle', { timeout: 20000 });
    await p.fill('#deviceFilter', 'AHU'); await p.waitForTimeout(300);
    const cards = await p.$$eval('#deviceList > *', els => els.filter(e => e.offsetParent).length);
    ok('device filter narrows the list', cards >= 1, `${cards} cards`);
    await p.fill('#deviceFilter', '');
    await p.click('#sbBack'); await p.waitForTimeout(600);
  });
  await step('inventory export downloads', async () => {
    const [d] = await Promise.all([p.waitForEvent('download', { timeout: 5000 }), p.click('#sumExport')]);
    ok('inventory export downloads a CSV', (await d.suggestedFilename()).endsWith('.csv'), await d.suggestedFilename());
  });

  // ---------- Device page
  await step('open a controller', async () => {
    await p.locator('main .arch-node').filter({ hasText: 'AHU-1' }).first().click();
    await p.waitForSelector('#deviceTitle', { timeout: 20000 });
    await p.waitForTimeout(2500);
    const rows = await p.$$eval('#main table tbody tr', r => r.length);
    ok('points table fills', rows >= 10, `${rows} rows`);
    await shot('03-device');
  });
  await step('point filters', async () => {
    for (const label of ['Analog', 'Binary', 'Multistate', 'Alarms', 'Overridden', 'Commandable', 'All']) {
      await p.locator('#main button', { hasText: new RegExp('^' + label + '$') }).first().click();
      await p.waitForTimeout(250);
    }
    ok('every point filter chip responds', true);
  });
  await step('point search', async () => {
    await p.fill('#pointSearch', 'Supply'); await p.waitForTimeout(400);
    const rows = await p.$$eval('#main table tbody tr', r => r.length);
    ok('point search narrows the table', rows >= 1 && rows < 23, `${rows} rows`);
    await p.fill('#pointSearch', ''); await p.waitForTimeout(300);
  });
  await step('sort select', async () => {
    const opts = await p.$$eval('#sortBy option', o => o.map(x => x.value));
    for (const v of opts) { await p.selectOption('#sortBy', v); await p.waitForTimeout(150); }
    ok('every sort option applies', opts.length > 1, opts.join(','));
  });
  await step('refresh button', async () => {
    await p.click('#refreshDevice'); await p.waitForTimeout(1500);
    ok('refresh keeps the table', (await p.$$eval('#main table tbody tr', r => r.length)) > 5);
  });
  await step('device info tab', async () => {
    await p.click('text=Device info'); await p.waitForTimeout(600);
    await shot('04-device-info');
    ok('device info tab renders', (await p.textContent('#main')).match(/Vendor|Model|Firmware/i));
    await p.click('#main >> text=Points'); await p.waitForTimeout(500);
  });
  await step('points CSV export', async () => {
    const [d] = await Promise.all([p.waitForEvent('download', { timeout: 5000 }), p.click('#exportCsv')]);
    ok('points CSV export downloads', (await d.suggestedFilename()).endsWith('.csv'));
  });

  // ---------- Command drawer: write, priority, relinquish
  await step('write a point', async () => {
    await p.click('#main >> text=Cooling Valve Position'); await p.waitForTimeout(1200);
    ok('point drawer opens', await p.isVisible('#cmdValue'));
    await shot('05-drawer');
    await p.fill('#cmdValue', '42');
    await p.click('#cmdWrite'); await p.waitForTimeout(2000);
    const big = await p.textContent('#drawerBig');
    ok('write updates the value', big.includes('42'), big);
    await shot('06-written');
    await p.click('#cmdRelinquish'); await p.waitForTimeout(2000);
    const after = await p.textContent('#drawerBig');
    ok('relinquish restores the value', !after.includes('42.00'), after);
    await p.click('#drawerClose'); await p.waitForTimeout(300);
  });

  await step('write binary and multistate points', async () => {
    for (const [label, val] of [['BO', '1'], ['BV', '1'], ['AV', '3.5']]) {
      await p.locator('#main button', { hasText: /^All$/ }).first().click();
      // The live poll re-renders the table every few seconds; retry the lookup
      // rather than racing it.
      let idx = -1;
      for (let i = 0; i < 10 && idx < 0; i++) {
        idx = await p.$$eval('#main table tbody tr', (rows, l) => rows.findIndex(r => r.querySelector('td') && r.querySelector('td').textContent.trim() === l), label);
        if (idx < 0) await p.waitForTimeout(300);
      }
      if (idx < 0) { ok(`${label} row exists`, false); continue; }
      const row = p.locator('#main table tbody tr').nth(idx);
      await row.click(); await p.waitForTimeout(1000);
      const input = await p.$('#cmdValue');
      const tag = input ? await input.evaluate(e => e.tagName) : '';
      if (tag === 'SELECT') {
        const opts = await p.$$eval('#cmdValue option', o => o.map(x => x.value));
        await p.selectOption('#cmdValue', opts[opts.length - 1]);
      } else if (input) { await p.fill('#cmdValue', val); }
      await p.click('#cmdWrite'); await p.waitForTimeout(1800);
      const slots = await p.$$eval('#drawer table td, #drawer .prio-cell, #drawer [class*=prio] *', els => els.map(e => e.textContent.trim()));
      const held = await p.evaluate(() => /Overridden|Holding|P8|priority 8/i.test(document.querySelector('#drawer').textContent));
      await p.screenshot({ path: `${dir}/14-${label}.png` });
      ok(`${label} write is accepted`, held, slots.slice(0, 20).join(' '));
      await p.click('#cmdRelinquish'); await p.waitForTimeout(1500);
      await p.click('#drawerClose'); await p.waitForTimeout(300);
    }
  });

  // ---------- Diagnose on a reachable device
  await step('diagnose', async () => {
    const btn = await p.$('#diagnoseLoad');
    ok('diagnose is only shown on failures (none here)', !btn);
  });

  // ---------- Other views
  for (const [view, name, expect] of [
    ['alarms', '07-alarms', /alarm/i], ['commissioning', '08-commands', /write|audit|command/i],
    ['network', '09-network', /adapter|network|BBMD/i], ['settings', '10-settings', /setting/i]]) {
    await step('view ' + view, async () => {
      await p.click(`.rail-btn[data-view="${view}"]`); await p.waitForTimeout(1200);
      await shot(name);
      ok(`${view} view renders`, expect.test(await p.textContent('#main')));
    });
  }
  await step('commands view lists the write', async () => {
    await p.click('.rail-btn[data-view="commissioning"]'); await p.waitForTimeout(800);
    ok('audit log shows the write', /Cooling Valve|42/.test(await p.textContent('#main')));
  });
  await step('settings save', async () => {
    await p.click('.rail-btn[data-view="settings"]'); await p.waitForTimeout(800);
    const save = await p.$('#settingsSave');
    ok('settings has a save button', !!save);
    if (save) { await save.click(); await p.waitForTimeout(800); }
    const reset = await p.$('#settingsReset');
    ok('settings has a reset button', !!reset);
    if (process.env.BACPRO_UI_CHECK_RESET === '1') {
      if (reset) { await reset.click(); await p.waitForTimeout(1000); }
      ok('settings survive a reset', /setting/i.test(await p.textContent('#main')));
    } else {
      console.log('SKIP settings reset (set BACPRO_UI_CHECK_RESET=1 to include it)');
    }
  });
  await step('bbmd panel', async () => {
    await p.click('.rail-btn[data-view="network"]'); await p.waitForTimeout(800);
    ok('BBMD controls present', !!(await p.$('#bbmdInput')));
  });

  // ---------- Modbus
  await step('modbus sim + connect + read + write + scan', async () => {
    await p.click('.rail-btn[data-view="modbus"]'); await p.waitForTimeout(800);
    await p.click('#modSimBtn'); await p.waitForTimeout(1200);
    await p.fill('#modHost', '127.0.0.1'); await p.fill('#modPort', await p.inputValue('#modSimPort'));
    await p.click('#modConnectBtn'); await p.waitForTimeout(1200);
    ok('modbus connects', /Linked to/i.test(await p.textContent('#sidebar')));
    await p.click('#modReadBtn'); await p.waitForTimeout(1200);
    const regs = await p.textContent('#modRegWrap');
    ok('register read shows simulator values', regs.includes('100') && regs.includes('107'), regs.slice(0, 120));
    await p.fill('#modWriteAddress', '5'); await p.fill('#modWriteValue', '777');
    await p.click('#modWriteBtn'); await p.waitForTimeout(1000);
    await p.click('#modReadBtn'); await p.waitForTimeout(1000);
    ok('register write reads back', (await p.textContent('#modRegWrap')).includes('777'));
    await p.fill('#modScanStart', '1'); await p.fill('#modScanEnd', '10');
    await p.click('#modScanBtn'); await p.waitForTimeout(5000);
    const scan = await p.textContent('#modScanList');
    ok('unit scan finds simulator units', scan.includes('#1') && scan.includes('#2') && scan.includes('#3'), scan.slice(0, 160));
    await p.click('#modTrafficRefresh'); await p.waitForTimeout(600);
    ok('traffic panel shows frames', ((await p.textContent('#modTrafficWrap')) || '').length > 40);
    await shot('11-modbus');
    await p.click('#modAuto'); await p.waitForTimeout(2500); await p.click('#modAuto');
    ok('auto-read toggles without error', true);
  });

  // ---------- MS/TP tab
  await step('mstp tab', async () => {
    await p.click('.rail-btn[data-view="devices"]'); await p.waitForTimeout(600);
    await p.click('#transportTabs button[data-transport="mstp"]'); await p.waitForTimeout(800);
    ok('MS/TP panel shows', await p.isVisible('#panelMstp'));
    await shot('12-mstp');
    await p.click('#transportTabs button[data-transport="ip"]'); await p.waitForTimeout(400);
  });

  // ---------- Sidebar collapse / back / browser history
  await step('sidebar collapse', async () => {
    await p.click('#sbCollapseBtn'); await p.waitForTimeout(400);
    await p.click('#sbShowBtn').catch(() => {}); await p.waitForTimeout(400);
    ok('sidebar collapses and returns', await p.isVisible('#scanBtn'));
  });
  await step('back to summary', async () => {
    const back = await p.$('#sbBack');
    if (back && await back.isVisible()) { await back.click(); await p.waitForTimeout(600); }
    ok('All devices returns to the summary', await p.isVisible('text=Discovered devices'));
  });
  await step('phone width', async () => {
    await p.setViewportSize({ width: 1024, height: 700 }); await p.waitForTimeout(600);
    await shot('13-narrow');
    const sw = await p.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    ok('no horizontal page scroll at 1024px', sw <= 1, `overflow ${sw}px`);
  });

  ok('no page errors', errors.length === 0, errors.slice(0, 5).join(' | '));
  ok('no failed API calls', badApi.length === 0, badApi.slice(0, 5).join(' | '));
  for (const r of results) console.log((r.pass ? 'PASS ' : 'FAIL ') + r.name + (r.pass ? '' : '  ' + r.detail));
  console.log(`\n${results.filter(r => r.pass).length} passed, ${results.filter(r => !r.pass).length} failed`);
  process.exitCode = results.some(r => !r.pass) ? 1 : 0;
  await b.close();
})();
