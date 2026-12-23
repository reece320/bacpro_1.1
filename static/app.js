/* bacpro — BACnet commissioning console
 * Vanilla JS, no framework. Talks to the local Flask service.
 */
(function () {
  "use strict";

  const $ = (sel, root) => (root || document).querySelector(sel);
  const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));
  const el = (tag, cls, html) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (html !== undefined) node.innerHTML = html;
    return node;
  };
  const esc = (value) =>
    String(value === null || value === undefined ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  // How the RS-485 converter switches its transmitter (bacnet.rs485.DIRECTIONS).
  const DIRECTION_OPTIONS = [
    ["auto", "Automatic"],
    ["rts", "RTS = send"],
    ["rts-inverted", "RTS low = send"],
  ];
  const icon = (name, cls) =>
    `<svg class="ico ${cls || ""}"><use href="#i-${name}"></use></svg>`;

  const OBJ_BADGE = {
    0: "AI", 1: "AO", 2: "AV", 3: "BI", 4: "BO", 5: "BV",
    8: "DEV", 13: "MSI", 14: "MSO", 19: "MSV",
    45: "IV", 46: "LAV", 48: "PIV",
  };
  // Integer (45), Large Analog (46) and Positive Integer (48) Values are
  // commandable when they have a priority array (optional, as on AV/BV/MSV):
  // the priority read tells which, and isDirectWrite() takes the other case.
  const COMMANDABLE = new Set([1, 2, 4, 5, 14, 19, 45, 46, 48]);
  const INTEGER_TYPES = new Set([45, 48]);
  const POLL_MS = 4000;

  // Every tunable lives on the server (settings.py) and arrives in
  // state.settings.  cfg() is the single read path, with the same defaults the
  // server uses, so the UI is correct even before the first /api/settings call
  // returns.
  const CFG_DEFAULTS = {
    net_pace: "balanced",
    poll_ms: POLL_MS,
    poll_pause_hidden: true,
    poll_cov: false,
    disc_timeout: 3,
    disc_global: true,
    disc_networks: "",
    disc_reverify: false,
    disc_report_missing: true,
    write_priority: 8,
    write_confirm: true,
    write_relinquish_all: false,
    disp_units: true,
    disp_decimals: 1,
    disp_description: true,
    disp_density: "comfortable",
    disp_scale: "auto",
    disp_tab: "all",
    disp_sort: "inst",
    route_bbmd: "",
    route_ttl: 300,
    route_foreign: false,
    route_networks: "",
    adapt_iface: "",
    adapt_extra: "",
    cache_hours: 168,
    export_format: "csv",
  };
  function cfg(key) {
    const s = state.settings;
    if (s && s[key] !== undefined && s[key] !== null) return s[key];
    return CFG_DEFAULTS[key];
  }
  function applyDensity() {
    document.body.classList.toggle("dense", cfg("disp_density") === "compact");
    applyScale();
  }

  /* ------------------------------------------------------------------
   * Display scale.  The console is laid out for a ~1440 x 900 window; on a
   * bigger display "auto" zooms the whole UI so text and controls stay a
   * comfortable size instead of shrinking into a corner, and on a small
   * laptop it eases down a little.  A fixed percentage can be chosen in
   * Settings -> Display.  CSS zoom also scales viewport units, so the
   * shell's height comes from --app-h (the window height in zoomed px).
   * ------------------------------------------------------------------ */
  const SCALE_REF_W = 1440;
  const SCALE_REF_H = 900;
  let uiZoom = 1;

  function computeScale() {
    const pref = String(cfg("disp_scale") || "auto");
    if (pref !== "auto") {
      const pct = Number(pref);
      return Number.isFinite(pct) && pct >= 50 && pct <= 300 ? pct / 100 : 1;
    }
    const fit = Math.min(window.innerWidth / SCALE_REF_W, window.innerHeight / SCALE_REF_H);
    // 5 % steps so a window drag does not make the text shimmer.
    return Math.min(2, Math.max(0.9, Math.round(fit * 20) / 20));
  }

  function applyScale() {
    uiZoom = computeScale();
    const root = document.documentElement;
    root.style.zoom = uiZoom === 1 ? "" : String(uiZoom);
    root.style.setProperty("--app-h", (window.innerHeight / uiZoom) + "px");
    root.style.setProperty("--app-w", (window.innerWidth / uiZoom) + "px");
    // For sizes that must hold on screen whatever the zoom (WCAG target size).
    root.style.setProperty("--ui-zoom", String(uiZoom));
    fitPointsTable();
  }

  /** Size the point table to the space left in the main pane, so the table's
   *  own scrollbar is the only one on the points view. */
  function fitPointsTable() {
    const main = document.getElementById("main");
    const wrap = main && main.querySelector(".table-wrap.card");
    if (!wrap) return;
    const mainBox = main.getBoundingClientRect();
    const wrapBox = wrap.getBoundingClientRect();
    // Both rects are in zoomed pixels; convert back to CSS pixels.
    const top = (wrapBox.top - mainBox.top) / uiZoom + main.scrollTop;
    const padBottom = parseFloat(getComputedStyle(main).paddingBottom) || 0;
    const avail = Math.floor(main.clientHeight - top - padBottom);
    wrap.style.height = Math.max(240, avail) + "px";
  }

  const state = {
    binaryText: {},          // "device/type:instance" -> {active, inactive}
    noPriorityArray: {},     // "device/type:instance" -> true: value object, writes are direct
    transport: "ip",
    devices: [],
    selected: null,          // { address, instance, device }
    data: null,              // { objects, stats, loaded_at }
    view: "devices",
    filter: "all",
    search: "",
    sort: { key: null, dir: 1 },   // column sort: type | instance | name | value | status
    typeFilter: "",          // exact object type filter from the points bar
    point: null,             // selected object
    priority: null,          // 16-slot array
    // Whether the open drawer's priority array has been read: "reading",
    // "read" or "failed" (priorityError says why).  Until it is read the
    // slots are unknown, never NULL: NULL means nothing commands the slot.
    priorityRead: "reading",
    priorityError: "",
    prioritySeq: 0,          // the latest priority-array request; older answers are dropped
    settingsError: "",       // why the last settings fetch failed ("" once it worked)
    auditError: "",          // why the last command log fetch failed ("" once it worked)
    auditRead: false,        // the command log has been fetched at least once
    live: true,
    loading: false,
    loadError: null,         // message shown when a device could not be read
    loadFailedAt: 0,         // when the last load failed (poll back-off)
    audit: [],
    status: null,
    history: new Map(),      // "type:instance" -> [numbers]
    bannerDismissed: false,
    lastUpdated: null,
    lastUpdatedLabel: "",    // clock text of the last fresh poll
    deviceStale: false,      // the selected device stopped answering
    modbus: null,
    modbusTimer: null,
    bbmd: null,
    bbmdAddr: "",
    bbmdTtl: 300,
    bbmdTable: null,
    deviceFilter: "",
    instanceQuery: "",
    tab: "points",           // "points" | "info" -- survives polling
    cmdDirty: false,         // true while the operator has typed a value
    adapters: null,          // the PC's adapters, once listed
    iface: null,             // adapter chosen in the panel ("" = all); null = the setting
    scan: null,              // last scan payload (phase, counts, log)
    scanTimer: null,         // setInterval handle while a scan is running
    settings: null,          // /api/settings payload
    ui: null,                // sidebar layout: width, collapsed, visible fields
  };

  /* ------------------------------------------------------------------ api */
  async function api(path, options) {
    const res = await fetch(path, options);
    let body = null;
    try {
      body = await res.json();
    } catch {
      body = null;
    }
    if (!res.ok) {
      const message = (body && (body.error || body.message)) || `HTTP ${res.status}`;
      const error = new Error(message);
      error.body = body;
      throw error;
    }
    return body;
  }

  const postJson = (path, payload) =>
    api(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload || {}),
    });

  /* ---------------------------------------------------------------- toasts */
  let toastHost = null;
  function toast(message, kind, ms) {
    if (!toastHost) {
      toastHost = el("div", "toasts");
      // Toasts are the only feedback for a refused or empty scan: announce them.
      toastHost.setAttribute("aria-live", "polite");
      document.body.appendChild(toastHost);
    }
    const node = el("div", "toast" + (kind ? " " + kind : ""), esc(message));
    if (kind === "error") node.setAttribute("role", "alert");
    toastHost.appendChild(node);
    setTimeout(() => {
      node.style.opacity = "0";
      node.style.transform = "translateY(6px)";
      node.style.transition = "all .18s";
      setTimeout(() => node.remove(), 200);
    }, ms || (kind === "error" ? 5200 : 3200));
  }

  /* ----------------------------------------------------------------- clock */
  function tickClock() {
    const now = new Date();
    const pad = (n) => String(n).padStart(2, "0");
    $("#clock").textContent =
      `${pad(now.getHours())}:${pad(now.getMinutes())}:${pad(now.getSeconds())}`;
  }

  /* ----------------------------------------------------------- transport UI */
  function setTransport(which) {
    state.transport = which;
    $$("#transportTabs button").forEach((btn) =>
      btn.classList.toggle("active", btn.dataset.transport === which)
    );
    $("#panelIp").hidden = which !== "ip";
    $("#panelMstp").hidden = which !== "mstp";
    const badge = $("#transportBadge");
    badge.textContent = which === "mstp" ? "MS/TP · RS-485" : "BACnet/IP";
    badge.classList.toggle("mstp", which === "mstp");
    $("#statusTransport").textContent =
      which === "mstp" ? "Transport: MS/TP RS-485" : "Transport: BACnet/IP";
    $("#statusPort").textContent =
      which === "mstp" ? "Serial" : `UDP ${(state.status && state.status.client_port) || 47808}`;
    if (which === "mstp") loadPorts();
  }

  async function loadPorts(refresh) {
    const select = $("#serialPort");
    try {
      const data = await api("/api/mstp/ports" + (refresh ? "?refresh=1" : ""));
      const ports = data.ports || [];
      state.serialPorts = ports;
      state.serialProblems = data.problems || [];
      if (!ports.length) {
        select.innerHTML = '<option value="">No serial ports found — plug in the USB-i485</option>';
        showPortHint();
        return;
      }
      const current = select.value;
      select.innerHTML = ports
        .map((p) => {
          let label = p.label || (p.description ? `${p.device} — ${p.description}` : p.device);
          if (p.in_use_by && p.in_use_by !== "MS/TP") label += ` (in use: ${p.in_use_by})`;
          return `<option value="${esc(p.device)}">${esc(label)}</option>`;
        })
        .join("");
      if (current && ports.some((p) => p.device === current)) select.value = current;
      else select.value = ports[0].device;   // the server lists NOVUS / FTDI adapters first
      showPortHint();
    } catch {
      select.innerHTML = '<option value="">Port scan failed</option>';
    }
  }

  function showPortHint() {
    const hint = $("#portHint");
    if (!hint) return;
    const device = $("#serialPort").value;
    const port = (state.serialPorts || []).find((p) => p.device === device);
    const lines = [];
    (state.serialProblems || []).forEach((p) => lines.push(`${p.message} ${p.fix || ""}`));
    if (port) {
      (port.problems || []).forEach((p) => lines.push(p));
      if (port.in_use_by && port.in_use_by !== "MS/TP") {
        lines.push(`${port.device} is open in bacpro's ${port.in_use_by} connection; disconnect it first.`);
      }
      if (port.latency_advice) lines.push(port.latency_advice);
      (port.notes || []).forEach((n) => lines.push(n));
      // The Carrier / ALC USB Link is made for 115.2 kbps Local Access ports.
      const baud = $("#baudSelect");
      if (port.default_baud && baud && !baud.dataset.touched) baud.value = String(port.default_baud);
    }
    hint.hidden = !lines.length;
    hint.innerHTML = lines.map((l) => `<div>${esc(l)}</div>`).join("");
  }

  const CHECK_MARK = { pass: "✓", warn: "!", fail: "✕", info: "i", skip: "–" };

  async function testAdapter() {
    const port = $("#serialPort").value;
    if (!port) {
      toast("Select a serial port first", "error");
      return;
    }
    const btn = $("#adapterTest");
    const box = $("#adapterReport");
    btn.disabled = true;
    btn.innerHTML = '<span class="spinner"></span> Testing…';
    box.hidden = false;
    box.innerHTML = '<span class="muted">Identifying the converter and listening to the line…</span>';
    try {
      const baud = $("#baudSelect").value;
      const report = await postJson("/api/mstp/check", {
        port,
        baud: baud === "auto" ? "auto" : Number(baud),
        direction: $("#directionSelect").value,
      });
      renderAdapterReport(report);
      const line = (report.checks || []).find((c) => c.id === "line" && c.baud);
      if (line && $("#baudSelect").value === "auto") {
        $("#baudSelect").value = String(line.baud);
        $("#baudSelect").dataset.touched = "1";
      }
      toast(report.summary, report.verdict === "fail" ? "error" : "info");
    } catch (err) {
      box.innerHTML = `<span class="bad">${esc(err.message)}</span>`;
    } finally {
      btn.disabled = false;
      btn.innerHTML = icon("check") + " Test adapter";
    }
  }

  function renderAdapterReport(report) {
    const box = $("#adapterReport");
    const head = report.verdict === "pass" ? "ok" : report.verdict === "warn" ? "warn" : "bad";
    const rows = (report.checks || [])
      .map((c) => {
        const notes = "";   // product notes are already shown under the port list
        return (
          `<li class="chk ${esc(c.status)}"><span class="chk-mark">${CHECK_MARK[c.status] || "·"}</span>` +
          `<div><b>${esc(c.title)}</b> ${esc(c.detail)}` +
          (c.fix && c.status !== "pass" ? `<div class="chk-fix">Fix: ${esc(c.fix)}</div>` : "") +
          notes + "</div></li>"
        );
      })
      .join("");
    box.hidden = false;
    box.innerHTML =
      `<div class="${head}">${esc(report.summary)}</div>` +
      `<ul class="chk-list">${rows}</ul>`;
  }

  async function connectMstp() {
    const port = $("#serialPort").value;
    if (!port) {
      toast("Select a serial port first", "error");
      return;
    }
    const macText = String($("#macInput").value || "").trim().toLowerCase();
    const autoMac = macText === "" || macText === "auto";
    const mac = autoMac ? "auto" : Number(macText);
    const maxMaster = Number($("#maxMasterInput").value);
    if (!autoMac && (!Number.isInteger(mac) || mac < 0 || mac > 127)) {
      toast("Our MAC must be auto or 0-127 (masters live at 0-127)", "error");
      return;
    }
    if (!Number.isInteger(maxMaster) || maxMaster > 127 || (!autoMac && maxMaster < mac)) {
      toast(`Max Master must be between our MAC (${autoMac ? 0 : mac}) and 127`, "error");
      return;
    }
    const baud = $("#baudSelect").value;
    const btn = $("#mstpBtn");
    btn.disabled = true;
    btn.innerHTML = '<span class="spinner"></span> Connecting…';
    $("#mstpStatus").innerHTML = baud === "auto"
      ? '<span class="muted">Listening for MS/TP traffic at each baud rate…</span>'
      : autoMac
        ? '<span class="muted">Listening to the token ring to pick a free MAC…</span>'
        : '<span class="muted">Opening port and joining the token ring…</span>';
    try {
      const data = await postJson("/api/mstp/connect", {
        port,
        baud: baud === "auto" ? "auto" : Number(baud),
        mac,
        max_master: maxMaster,
        direction: $("#directionSelect").value,
      });
      const st = data.status || {};
      renderMstpStatus({ connected: true, status: st, adapter: data.adapter,
        mac_choice: data.mac_choice });
      if (data.in_ring) {
        toast(`Joined the MS/TP token ring on ${port} at ${data.baud} baud`, "info");
        setConnPill("ok", "MS/TP online");
      } else {
        toast(st.join_hint || "Port open; waiting to be admitted to the token ring", "info");
        setConnPill("warn", "MS/TP joining…");
      }
    } catch (err) {
      $("#mstpStatus").innerHTML = `<span class="bad">${esc(err.message)}</span>`;
      toast(err.message, "error");
      setConnPill("bad", "MS/TP error");
    } finally {
      btn.disabled = false;
      btn.innerHTML = icon("cable") + " Connect to bus";
      refreshStatus();
    }
  }

  async function disconnectMstp() {
    try {
      await postJson("/api/mstp/disconnect");
      $("#mstpStatus").innerHTML = '<span class="muted">Not connected</span>';
      toast("MS/TP disconnected", "info");
      setConnPill("ok", "Ready");
    } catch (err) {
      toast(err.message, "error");
    }
    refreshStatus();
  }

  function syncMstpButton(connected) {
    const btn = $("#mstpBtn");
    if (!btn || btn.disabled) return;
    btn.innerHTML = connected ? icon("close") + " Disconnect" : icon("cable") + " Connect to bus";
    ["#serialPort", "#baudSelect", "#macInput", "#maxMasterInput", "#portRefresh",
      "#directionSelect"].forEach((sel) => {
      const node = $(sel);
      if (node) node.disabled = !!connected;
    });
  }

  /* Summarise an MS/TP link: where it is in the token ring, and why not. */
  function mstpHealth(st) {
    if (!st || !st.running) return { kind: "bad", text: "Stopped" };
    if (st.link && st.link !== "up") return { kind: "bad", text: "Adapter lost — reconnecting" };
    if (st.conflict) return { kind: "bad", text: `MAC ${st.mac} already in use` };
    if (st.state === "garbled-line") return { kind: "bad", text: "Unreadable line — silent" };
    if (st.in_ring) return { kind: "ok", text: st.sole_master ? "Sole master" : "In token ring" };
    if (st.state === "listening") return { kind: "warn", text: "Listening before joining" };
    return { kind: "warn", text: "Waiting for the token" };
  }

  function renderMstpStatus(data) {
    const st = (data && data.status) || {};
    const choice = (data && data.mac_choice) || null;
    const health = mstpHealth(st);
    const adapter = st.adapter || (data && data.adapter && data.adapter.adapter);
    const rows = [
      `<span class="${health.kind}">${esc(health.text)}</span> · ${esc(st.port || $("#serialPort").value)}`,
      `MAC ${esc(st.mac)}${choice && choice.mac === st.mac ? " (auto)" : ""} · ${esc(st.baud)} baud · Max_Master ${esc(st.max_master)}`,
    ];
    if (choice && choice.mac === st.mac && !st.in_ring && choice.reason) {
      rows.push(`<span class="muted">${esc(choice.reason)}` +
        (choice.expected_join_s !== null && choice.expected_join_s !== undefined
          ? ` · expected to join in about ${esc(Math.max(1, Math.round(choice.expected_join_s)))} s` : "") +
        "</span>");
    }
    const hw = [];
    if (adapter) hw.push(esc(adapter));
    if (st.latency_ms !== undefined && st.latency_ms !== null) hw.push(`latency ${esc(st.latency_ms)} ms`);
    if (st.echo === true) hw.push("echo on");
    if (st.direction && st.direction.mode && st.direction.mode !== "auto") hw.push(`RTS direction (${esc(st.direction.method)})`);
    if (hw.length) rows.push(hw.join(" · "));
    if (st.in_ring) {
      const masters = (st.masters || []).length;
      rows.push(
        `${masters} other master${masters === 1 ? "" : "s"}` +
          (st.token_rotation_ms ? ` · token every ${esc(st.token_rotation_ms)} ms` : "") +
          (st.joined_after_s ? ` · joined in ${esc(st.joined_after_s)} s` : "")
      );
    }
    if (st.stats) {
      const s = st.stats;
      rows.push(
        `frames ${esc(s.frames_sent)}/${esc(s.frames_received)} · crc ${esc(s.crc_errors)}` +
          ` · no reply ${esc(s.reply_timeouts)}`
      );
    }
    let html = rows.join("<br>");
    if (!st.in_ring && st.join_hint) html += `<div class="hint">${esc(st.join_hint)}</div>`;
    const warnings = (st.warnings || []).filter((w) => w && w !== st.join_hint);
    if (warnings.length) html += "<ul>" + warnings.map((w) => `<li>${esc(w)}</li>`).join("") + "</ul>";
    $("#mstpStatus").innerHTML = html;
    // While joining, follow progress more closely than the 6 s status poll.
    clearTimeout(state.mstpPollTimer);
    if (st.running && (!st.in_ring || (st.link && st.link !== "up"))) {
      state.mstpPollTimer = setTimeout(pollMstp, 1500);
    }
  }

  async function pollMstp() {
    try {
      const data = await api("/api/mstp/status");
      if (!data.status) return;
      if (state.status) state.status.mstp = data;
      renderMstpStatus(data);
      const health = mstpHealth(data.status);
      setConnPill(health.kind, health.kind === "ok" ? "MS/TP online" : "MS/TP: " + health.text);
    } catch {
      /* the next status poll reports it */
    }
  }

  function setConnPill(kind, text) {
    const pill = $("#connPill");
    pill.classList.remove("warn", "bad");
    if (kind === "warn") pill.classList.add("warn");
    if (kind === "bad") pill.classList.add("bad");
    pill.querySelector("span").textContent = text;
  }

  /* --------------------------------------------------------------- discovery */
  /* Which NIC the Who-Is leaves by.  A site laptop is usually on several
     networks at once, and 255.255.255.255 only reaches the default route's
     subnet -- so the adapter is selectable and every adapter's directed
     broadcast is targeted as well. */
  async function loadInterfaces() {
    try {
      const data = await api("/api/interfaces");
      state.adapters = data.adapters || [];
      state.broadcasts = data.broadcasts || [];
      const sel = $("#ifaceSelect");
      if (!sel) return;
      sel.innerHTML = '<option value="">All adapters</option>' +
        state.adapters.map((a) =>
          `<option value="${esc(a.ip)}">${esc(a.name)} \u2014 ${esc(a.ip)}/${esc(a.prefix)}` +
          (a.up ? "" : " (down)") + "</option>").join("");
      syncIfaceNote();
    } catch {
      /* an interface list is a nicety -- never block a scan on it */
    }
  }

  // The adapter a scan goes out of: the panel's choice, else the "Preferred
  // adapter" setting.  Null is every adapter -- also when the one saved is not
  // on this PC now.
  function chosenAdapter() {
    const ip = state.iface === null ? cfg("adapt_iface") : state.iface;
    return (state.adapters || []).find((a) => a.ip === ip) || null;
  }

  // The panel shows what the scan will do: it said "All adapters" while the
  // saved adapter was the one used.
  function syncIfaceNote() {
    const chosen = chosenAdapter();
    const sel = $("#ifaceSelect");
    if (sel) sel.value = chosen ? chosen.ip : "";
    const note = $("#ifaceNote");
    if (!note) return;
    if (chosen) {
      note.textContent = `Sending from ${chosen.ip} \u00b7 directed broadcast ${chosen.broadcast}`;
      note.classList.add("pinned");
    } else {
      const list = (state.broadcasts || []).join(", ");
      note.textContent = list
        ? `Broadcasting on every local subnet: ${list}`
        : "Broadcasting on every local subnet";
      note.classList.remove("pinned");
    }
  }


  /* --------------------------------------------------------------- scanning
   * Discovery is two-phase.  Phase 1 is Who-Is / I-Am and comes back in a
   * second or two with a row per device; phase 2 reads each Device object in
   * the background and streams into the rows that are already on screen.  The
   * console never waits for the whole site before showing anything.
   */
  const SCAN_POLL_MS = 800;

  function scanParams() {
    const instances = $("#instanceInput") ? $("#instanceInput").value.trim() : "";
    state.instanceQuery = instances;
    const networks = $("#networksInput") ? $("#networksInput").value.trim() : "";
    state.networksQuery = networks;
    const targets = targetsActive() ? $("#targetsInput").value.trim() : "";
    state.targetsQuery = targets;
    return {
      transport: state.transport,
      timeout: Number($("#timeoutSelect").value) || Number(cfg("disc_timeout")) || 3,
      targets,
      instances,
      networks,
      // The global broadcast is what reaches an ARCNET or MS/TP segment behind
      // a router.  It costs one extra datagram and is off only when the
      // operator has explicitly trimmed the panel.
      global: cfg("disc_global") === false ? "0" : "1",
      // "all" is said outright: left out, the server falls back to the saved
      // adapter.  Without an adapter list there is nothing to choose from,
      // and the saved one stands.
      iface: state.adapters ? (chosenAdapter() || { ip: "all" }).ip : "",
    };
  }

  /* Explain, under the Device IP box, what the scan is about to do.  A typed
   * address changes the scan from "broadcast to the whole site" to "ask only
   * these controllers", and that should never be a surprise.  The rules here
   * mirror server.py (_target_chunks / _expand_target / scan_by_ip): anything
   * this accepts the server must accept, or the operator gets a hint that
   * says "ok" followed by a 400. */
  const MAX_TARGET_HOSTS = 1024;

  function ipv4ToInt(text) {
    const parts = String(text).trim().split(".");
    if (parts.length !== 4) return null;
    let n = 0;
    for (const part of parts) {
      // No leading zeros: Python's ipaddress refuses "010.0.0.1" (octal-looking).
      if (!/^(0|[1-9]\d{0,2})$/.test(part) || Number(part) > 255) return null;
      n = n * 256 + Number(part);
    }
    return n;
  }

  function describeTargets(raw) {
    const chunks = String(raw || "").replace(/\s*-\s*/g, "-").split(/[\s,;]+/).filter(Boolean);
    if (!chunks.length) return { ok: true, text: "Leave blank to broadcast to the whole network." };
    const localBroadcasts = state.broadcasts || [];
    let requested = 0;
    let broadcast = false;
    for (const original of chunks) {
      let chunk = original;
      if ((chunk.match(/:/g) || []).length === 1 && !chunk.includes("/")) {
        const port = chunk.split(":")[1];
        if (!/^\d{1,5}$/.test(port) || Number(port) < 1 || Number(port) > 65535) {
          return { ok: false, text: `'${original}' has an invalid port.` };
        }
        chunk = chunk.split(":")[0];
      }
      if (chunk.includes("/")) {
        const [base, bits] = chunk.split("/");
        const b = Number(bits);
        if (ipv4ToInt(base) === null || !/^\d{1,2}$/.test(bits) || b > 32) {
          return { ok: false, text: `'${original}' is not a valid subnet.` };
        }
        requested += b >= 31 ? 2 ** (32 - b) : 2 ** (32 - b) - 2;
      } else if (chunk.includes("-")) {
        const parts = chunk.split("-");
        const [left, right] = parts;
        const lo = ipv4ToInt(left);
        const hi = parts.length !== 2 ? null : right.includes(".")
          ? ipv4ToInt(right)
          : ipv4ToInt(left.split(".").slice(0, 3).concat(right).join("."));
        if (lo === null || hi === null) {
          return { ok: false, text: `'${original}' is not a valid IP range.` };
        }
        requested += Math.abs(hi - lo) + 1;
      } else {
        if (ipv4ToInt(chunk) === null) {
          return { ok: false, text: `'${original}' is not an IP address.` };
        }
        // Only a lone address is a broadcast; x.x.0.255 inside a range is a host.
        if (chunk.endsWith(".255") || localBroadcasts.includes(chunk)) broadcast = true;
        requested += 1;
      }
    }
    if (broadcast) {
      return {
        ok: true,
        text: "Includes a broadcast address — runs a normal scan of the whole network, not only these.",
      };
    }
    if (requested > MAX_TARGET_HOSTS) {
      return {
        ok: true,
        text: `Asks only the first ${MAX_TARGET_HOSTS.toLocaleString()} of ` +
              `${requested.toLocaleString()} addresses, plus anything routed behind them.`,
      };
    }
    return {
      ok: true,
      text: requested === 1
        ? "Asks only this address, plus anything routed behind it."
        : `Asks only these ${requested} addresses, plus anything routed behind them.`,
    };
  }

  /* The customiser can hide the Device IP field.  A hidden value must not keep
   * narrowing every scan to one controller with nothing on screen to say so. */
  function targetsActive() {
    // The field lives on the BACnet/IP tab; the server refuses it for MS/TP.
    if (state.transport === "mstp") return false;
    const wrap = $('.sb-field[data-field="targets"]');
    return !(wrap && wrap.classList.contains("hide"));
  }

  function updateTargetsNote() {
    const input = $("#targetsInput");
    const note = $("#targetsNote");
    if (!input || !note) return true;
    const result = describeTargets(input.value);
    note.textContent = result.text;
    note.classList.toggle("bad", !result.ok);
    note.classList.toggle("pinned", result.ok && !!input.value.trim());
    input.classList.toggle("invalid", !result.ok);
    if (result.ok) input.removeAttribute("aria-invalid");
    else input.setAttribute("aria-invalid", "true");
    return result.ok || !targetsActive();
  }

  function setScanBusy(busy) {
    const btn = $("#scanBtn");
    if (!btn) return;
    btn.disabled = busy;
    btn.innerHTML = busy
      ? '<span class="spinner"></span> Scanning'
      : icon("radar") + " Scan";
    const cancel = $("#scanCancel");
    if (cancel) cancel.hidden = !busy;
  }

  function renderScanStrip(payload) {
    const strip = $("#scanStrip");
    if (!strip) return;
    if (!payload) {
      strip.hidden = true;
      return;
    }
    const counts = payload.counts || {};
    strip.hidden = false;
    $("#scFound").textContent = counts.discovered || 0;
    $("#scRead").textContent = counts.identified || 0;
    $("#scTimeouts").textContent = counts.unreadable || 0;
    $("#scConflicts").textContent = counts.conflict || 0;
    $("#scRefused").textContent = counts.refused || 0;
    const silent = $("#scSilent");
    if (silent) silent.textContent = counts.silent || 0;
    const cancel = $("#scanCancel");
    if (cancel) cancel.hidden = !!payload.done;
  }

  function renderScanLog(payload) {
    const toggle = $("#logToggle");
    const panel = $("#scanLog");
    if (!toggle || !panel) return;
    if (!payload || !(payload.log || []).length) {
      toggle.hidden = true;
      panel.hidden = true;
      return;
    }
    toggle.hidden = false;
    $("#logToggleText").textContent =
      `Activity log \u00b7 ${payload.log.length} event${payload.log.length === 1 ? "" : "s"}` +
      (payload.phase === "reading"
        ? ` \u00b7 ${payload.completed}/${payload.total}`
        : "");
    if (panel.hidden) return;
    const atBottom =
      panel.scrollHeight - panel.scrollTop - panel.clientHeight < 24;
    panel.innerHTML = payload.log
      .slice(-120)
      .map(
        (e) =>
          `<div class="row"><span class="t">${Number(e.t).toFixed(1)}s</span>` +
          `<span class="k ${esc(e.kind)}">${esc(e.kind)}</span>` +
          `<span class="m">${esc(e.message)}</span></div>`
      )
      .join("");
    if (atBottom) panel.scrollTop = panel.scrollHeight;
  }

  function mergeScanDevices(rows, replace) {
    if (replace) {
      state.devices = rows.slice();
      return;
    }
    const byKey = new Map(state.devices.map((d) => [d.key || String(d.instance), d]));
    rows.forEach((row) => {
      const key = row.key || String(row.instance);
      const existing = byKey.get(key);
      if (existing) Object.assign(existing, row);
      else {
        state.devices.push(row);
        byKey.set(key, row);
      }
    });
    state.devices.sort((a, b) => a.instance - b.instance);
  }

  function applyScan(payload, replace) {
    state.scan = payload;
    mergeScanDevices(payload.devices || [], replace);
    // Stable identity: the selection follows the device instance, not the
    // position in the list and not the address, so a re-scan does not throw
    // the operator back to the first row.
    if (state.selected) {
      const match =
        state.devices.find(
          (d) =>
            d.instance === state.selected.instance &&
            (d.key || String(d.instance)) ===
              (state.selected.key || String(state.selected.instance))
        ) || state.devices.find((d) => d.instance === state.selected.instance);
      if (match) {
        // A scan row still reading its Device object has only a placeholder
        // name; keep the one the device load already read.
        if (state.selected.loadedName && match.status === "probing") {
          match.name = state.selected.loadedName;
        }
        state.selected.device = match;
        state.selected.address = deviceAddress(match);
        $("#stationName").textContent = match.name || `Device ${match.instance}`;
        $("#topbarPath").textContent =
          `Device ${match.instance} \u00b7 ${match.vendor || ""}`;
      }
    }
    renderDevices();
    // The summary is the landing page, so it should fill in as devices arrive
    // rather than appear only when the scan finishes.
    if (state.view === "devices" && !state.selected && state.devices.length) {
      if (!document.querySelector(".arch") || payload.done) renderMain();
    }
    renderScanStrip(payload);
    renderScanLog(payload);
    $("#statusUpdated").textContent = payload.done
      ? `Scanned ${payload.elapsed_ms} ms \u00b7 ${new Date().toLocaleTimeString()}`
      : `Scanning\u2026 ${payload.completed}/${payload.total} read`;
  }

  async function pollScan(id) {
    if (!state.scan || state.scan.id !== id) return;
    try {
      const payload = await api("/api/scan/status?id=" + encodeURIComponent(id));
      applyScan(payload, false);
      if (payload.done) {
        setScanBusy(false);
        const counts = payload.counts || {};
        setConnPill("ok", plural(counts.discovered || 0, "device"));
        if (state.scanTimer) clearInterval(state.scanTimer);
        state.scanTimer = null;
        if (payload.phase === "failed") {
          toast(payload.error || "Scan failed", "error");
        } else if (payload.cancelled) {
          toast("Scan cancelled \u2014 completed results kept", "info");
        } else if (!state.devices.length) {
          toast(state.targetsQuery
            ? `Nothing answered at ${state.targetsQuery}. Check the address and port, ` +
              "or clear Device IP to scan the whole network."
            : "No BACnet devices answered the Who-Is", "error");
        } else {
          const unread = (counts.unreadable || 0) + (counts.refused || 0);
          toast(
            `${counts.discovered} device${counts.discovered === 1 ? "" : "s"}` +
              (unread ? ` \u00b7 ${unread} could not be read` : ""),
            unread ? "warn" : "info"
          );
        }
        refreshStatus();
        // A scan always lands on Discovered devices.  Opening a controller is
        // the operator's decision -- on a large site the first device to answer
        // is rarely the one you want, and reading its points costs real time.
        if (state.view === "devices" && !state.selected) {
          renderMain();
        }
        // One automatic second chance for controllers that missed the scan.
        // A busy trunk or a controller mid-reboot usually answers a few
        // seconds later; this saves the operator pressing Retry.  It runs
        // after the scan has finished, so it never delays results.
        const missed = retryable().filter((d) => d.status !== "silent").length;
        if (!payload.cancelled && payload.phase !== "failed" && missed &&
            missed <= 50 && state.autoRetriedScan !== id) {
          state.autoRetriedScan = id;
          setTimeout(() => {
            if (state.scan && state.scan.id === id) retryUnreadable(null, { auto: true });
          }, 1500);
        }
      }
    } catch (err) {
      if (state.scanTimer) clearInterval(state.scanTimer);
      state.scanTimer = null;
      setScanBusy(false);
      toast(err.message, "error");
    }
  }

  async function discover() {
    // Enter in the Device ID / Device IP boxes bypasses the disabled button;
    // a second scan mid-flight would clear the first one's I-Am list.
    const scanBtn = $("#scanBtn");
    if (scanBtn && scanBtn.disabled) return;
    if (!updateTargetsNote()) {
      const input = $("#targetsInput");
      if (input) input.focus();
      toast($("#targetsNote").textContent, "error");
      return;
    }
    setSidebarSheet(false);
    setScanBusy(true);
    setConnPill("warn", "Scanning");
    if (state.scanTimer) clearInterval(state.scanTimer);
    state.scanTimer = null;
    try {
      const params = scanParams();
      // An adapter plugged in since the page opened belongs in the list; the
      // scan itself finds it either way.
      loadInterfaces();
      const payload = await api("/api/scan/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(params),
      });
      state.selected = null;
      state.data = null;
      state.point = null;
      state.history.clear();
      closeDrawer();
      applyScan(payload, true);
      renderMain();
      if (payload.done) {
        setScanBusy(false);
        await pollScan(payload.id);
      } else {
        state.scanTimer = setInterval(() => pollScan(payload.id), SCAN_POLL_MS);
      }
      // The summary is the landing page, always.  Nothing is read from a
      // controller until the operator clicks one.
    } catch (err) {
      setScanBusy(false);
      setConnPill("bad", "Scan failed");
      toast(err.message, "error");
    }
  }

  async function cancelScan() {
    if (!state.scan || state.scan.done) return;
    try {
      const payload = await api("/api/scan/cancel", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: state.scan.id }),
      });
      applyScan(payload, false);
    } catch (err) {
      toast(err.message, "error");
    }
  }

  function deviceAddress(device) {
    const isMstp =
      device.transport === "mstp" ||
      (device.mac !== null && device.mac !== undefined && !device.port);
    return isMstp ? String(device.mac) : `${device.address}:${device.port || bacnetPort()}`;
  }

  /* ---------------------------------------------------------------- devices */
  // Match a device against the sidebar filter. Accepts a bare instance
  // ("1001"), a range ("1001-1050"), a name fragment or an address.
  function deviceMatches(device, term) {
    if (!term) return true;
    const text = term.trim().toLowerCase();
    if (!text) return true;
    const inst = Number(device.instance);
    const range = text.match(/^(\d+)\s*(?:-|\.\.|:)\s*(\d+)$/);
    if (range) {
      const low = Math.min(Number(range[1]), Number(range[2]));
      const high = Math.max(Number(range[1]), Number(range[2]));
      return inst >= low && inst <= high;
    }
    if (/^\d+$/.test(text)) return String(inst).indexOf(text) === 0 || String(inst) === text;
    return (
      String(device.name || "").toLowerCase().includes(text) ||
      String(device.vendor || "").toLowerCase().includes(text) ||
      String(device.model || "").toLowerCase().includes(text) ||
      String(device.location || "").toLowerCase().includes(text) ||
      deviceAddress(device).toLowerCase().includes(text)
    );
  }

  function visibleDevices() {
    return state.devices.filter((d) => deviceMatches(d, state.deviceFilter));
  }

  // On the summary page the architecture view *is* the device list, so the
  // sidebar swaps its full station list for a one-line jump control.  Opening a
  // controller brings the list back, because then you are switching between
  // devices rather than surveying them.
  function applyDeviceListMode() {
    const full = $(".sb-field-devices");
    const slim = $("#sbSwitch");
    if (!full || !slim) return;
    const summary = state.view === "devices" && !state.selected && state.devices.length > 0;
    slim.hidden = !summary;
    full.hidden = summary;
    // A way back to the map, but only while you are inside a controller.
    // On the summary itself there is nowhere to go back to, so it stays out
    // of the way rather than sitting there greyed out.
    const back = $("#sbBack");
    if (back) {
      const show = !!state.selected && state.devices.length > 0;
      back.hidden = !show;
      const count = $("#sbBackCount");
      if (count) count.textContent = show ? `${state.devices.length}` : "";
    }
  }

  function renderSwitch() {
    const select = $("#sbSwitchSelect");
    const count = $("#sbSwitchCount");
    if (!select) return;
    const sig = state.devices.map((d) => d.instance + ":" + (d.name || "")).join("|");
    if (select.dataset.sig !== sig) {
      select.dataset.sig = sig;
      select.innerHTML = state.devices
        .map((d) => {
          const label = `${d.name || "Device " + d.instance} \u00b7 ${d.instance}`;
          const where = d.via_router && d.network != null
            ? ` \u2014 net ${d.network}`
            : d.address ? ` \u2014 ${d.address}` : "";
          return `<option value="${esc(String(d.instance))}">${esc(label + where)}</option>`;
        })
        .join("");
    }
    if (count) count.textContent = state.devices.length;
  }

  function renderDevices() {
    applyDeviceListMode();
    renderSwitch();
    const list = $("#deviceList");
    const shown = visibleDevices();
    $("#deviceCount").textContent = state.deviceFilter
      ? `${shown.length}/${state.devices.length}`
      : state.devices.length;
    $("#statusDevices").textContent =
      `${state.devices.length} device${state.devices.length === 1 ? "" : "s"}`;
    if (!state.devices.length) {
      list.dataset.sig = "";
      list.innerHTML =
        '<div style="padding:18px 10px;text-align:center;color:#8a9aa8;font-size:11.5px;line-height:1.6">' +
        "No devices yet.<br>Run a scan to populate the station.</div>";
      return;
    }
    if (!shown.length) {
      list.dataset.sig = "";
      list.innerHTML =
        '<div style="padding:18px 10px;text-align:center;color:#8a9aa8;font-size:11.5px;line-height:1.6">' +
        `No device matches \u201c${esc(state.deviceFilter)}\u201d.</div>`;
      return;
    }
    // Skip the rebuild entirely when nothing visible has changed, so the
    // station list does not flicker or lose hover state on every poll.
    const sig = shown
      .map((d) => [d.instance, d.name, d.vendor, d.address, d.port, d.mac,
        d.status || "", d.drift || "", d.detail || "",
        state.selected && state.selected.instance === d.instance ? 1 : 0].join("|"))
      .join("~");
    if (list.dataset.sig === sig) return;
    list.dataset.sig = sig;
    const scroll = list.scrollTop;
    list.innerHTML = "";
    shown.forEach((device) => {
      const active =
        state.selected && state.selected.instance === device.instance;
      const card = el("button", "device-card" + (active ? " active" : ""));
      card.type = "button";
      const sub =
        device.transport === "mstp"
          ? `MS/TP MAC ${device.mac}`
          : `${device.address}:${device.port}`;
      // The dot is layered status, not a binary found/not-found: green means
      // identified, amber means still reading, red means the device answered
      // but could not be read or is in conflict, grey means it has gone silent.
      const dotClass =
        { identified: "", probing: "warn", unreadable: "bad", refused: "bad",
          conflict: "bad", silent: "mute" }[device.status] || "";
      const drift = device.drift
        ? `<span class="drift-badge ${esc(device.drift)}">${esc(device.drift)}</span>`
        : "";
      card.title = device.detail || `${device.name} \u2014 ${device.status || "identified"}`;
      card.innerHTML =
        `<span class="device-icon">${icon("building")}</span>` +
        `<span><span class="device-name">${esc(device.name)}` +
        `<span class="online-dot ${dotClass}"></span>${drift}</span>` +
        `<span class="device-sub">${esc(device.vendor)} · ${esc(sub)}` +
        (device.status && device.status !== "identified"
          ? `<span class="device-flag ${esc(device.status)}">${esc(
              { probing: "Reading\u2026", unreadable: "Unreadable", refused: "Refused",
                conflict: "Conflict", silent: "Silent" }[device.status] || device.status
            )}</span>`
          : "") +
        `</span></span>` +
        `<span class="device-inst">#${esc(device.instance)}</span>`;
      card.addEventListener("click", () => selectDevice(device));
      list.appendChild(card);
    });
    list.scrollTop = scroll;
  }

  async function selectDevice(device) {
    setSidebarSheet(false);
    state.selected = {
      address: deviceAddress(device),
      instance: device.instance,
      key: deviceKey(device),
      device,
    };
    state.deviceStale = false;
    state.lastUpdatedLabel = "";    // never show another device's time
    state.point = null;
    state.priority = null;
    state.tab = cfg("disp_tab") === "info" ? "info" : "points";
    try {
      history.pushState({ bacpro: "device", inst: device.instance },
                        "", "#device-" + device.instance);
    } catch { /* ignore */ }
    const savedSort = cfg("disp_sort");
    state.sort = savedSort && savedSort !== "inst"
      ? { key: savedSort === "type" ? "type" : savedSort, dir: 1 }
      : { key: null, dir: 1 };
    state.data = null;
    state.history = new Map();
    closeDrawer();
    renderDevices();
    $("#stationName").textContent = device.name || `Device ${device.instance}`;
    $("#topbarPath").textContent = `Device ${device.instance} · ${device.vendor || ""}`;
    await loadDevice(false);
    schedulePoll();   // this controller's interval, not the last one's
  }

  let loadSeq = 0;
  let loadingTimer = null;

  // The console used to show a static "Loading device..." with no sign of life.
  // On a large controller the first walk genuinely takes a few seconds, so show
  // elapsed time and say what is happening rather than looking frozen.
  function startLoadingClock() {
    stopLoadingClock();
    const started = Date.now();
    loadingTimer = setInterval(() => {
      const node = document.getElementById("loadingElapsed");
      if (!node) return;
      const secs = Math.round((Date.now() - started) / 1000);
      if (secs < 2) {
        node.textContent = "Reading object list and present values over the wire.";
      } else if (secs < 10) {
        node.textContent = `Reading object list and present values\u2026 ${secs}s`;
      } else {
        node.textContent =
          `Still reading \u2014 this controller has a lot of objects. ${secs}s elapsed.`;
      }
    }, 500);
  }

  function stopLoadingClock() {
    if (loadingTimer) {
      clearInterval(loadingTimer);
      loadingTimer = null;
    }
  }

  // A device that answers Who-Is but ignores ReadProperty is the single most
// common field failure, and "check the firewall" is usually the wrong answer.
// Ask the transport what it actually tried: direct on the port it answered
// from, routed with DNET/SADR, and back through a BBMD.
// Turn the transport's findings into advice an engineer can act on, instead of
// the same "check the firewall" line for every possible cause.
function diagAdvice(data) {
  const route = data.route || {};
  if (route.via) {
    return "This device was relayed by a BBMD, so it is not on this subnet. " +
      "Register as a foreign device on that BBMD, or check that the BBMD can " +
      "route back to this PC.";
  }
  if (route.snet !== undefined && route.snet !== null) {
    return "This device is on BACnet network " + route.snet + " behind a router. " +
      "The router answered for it but is not forwarding our unicast reply \u2014 " +
      "check its routing table, or add the network number to the BBMD.";
  }
  const ports = [...new Set((data.results || []).map((r) => r.source_port))];
  return "The device answered the broadcast but ignored a read from port" +
    (ports.length > 1 ? "s " : " ") + ports.join(", ") + ". On Windows, allow " +
    "inbound UDP " + bacnetPort() + " for bacpro; on a routed or NAT'd link, check that the " +
    "device can reach this PC directly.";
}

async function diagnoseDevice() {
  const out = $("#diagOut");
  const sel = state.selected;
  if (!out || !sel || !sel.device) return;
  const device = sel.device;
  if (device.transport !== "ip") {
    out.innerHTML = '<p class="diag-note">Diagnose covers BACnet/IP. For MS/TP, ' +
      "check the RS-485 wiring, baud rate and Max_Master.</p>";
    return;
  }
  out.innerHTML = '<p class="diag-note">Trying every route to ' +
    esc(device.address) + "\u2026</p>";
  try {
    // The port it answered from: a controller on 47809 (or behind NAT) was
    // diagnosed on 47808, where nothing answers.
    const url = "/api/diagnose?address=" +
      encodeURIComponent(`${device.address}:${device.port || bacnetPort()}`) +
      "&instance=" + encodeURIComponent(device.instance);
    const res = await fetch(url);
    const data = await res.json();
    if (data.error) {
      out.innerHTML = '<p class="diag-note">' + esc(data.error) + "</p>";
      return;
    }
    const rows = (data.results || []).map((r) => {
      const cls = r.outcome === "ok" ? "ok" : "bad";
      const detail = r.outcome === "ok"
        ? (r.value ? "answered: " + esc(String(r.value)) : "answered")
        : esc(r.outcome);
      return '<tr><td><span class="diag-dot ' + cls + '"></span>' +
        esc(r.strategy) + "</td><td>" + esc(r.destination) +
        (r.source_port ? ' <span class="diag-port">from ' + esc(r.source_port) +
          "</span>" : "") + "</td><td>" + Math.round(r.ms) + " ms</td><td>" +
        detail + "</td></tr>";
    }).join("");
    out.innerHTML =
      '<div class="diag-wrap"><table class="diag-table"><thead><tr>' +
      "<th>Route</th><th>Sent to</th><th>Time</th><th>Result</th>" +
      "</tr></thead><tbody>" + rows + "</tbody></table></div>" +
      (data.working
        ? '<p class="diag-note ok">Working route: <b>' + esc(data.working) +
          "</b>. bacpro will use this from now on \u2014 loading the controller\u2026</p>"
        : '<p class="diag-note bad">No route answered. ' +
          esc(diagAdvice(data)) + "</p>");
    if (data.working && state.selected === sel) {
      // It answers: load it now instead of leaving the operator on a "Could
      // not load device" page with a working route in front of them.
      setTimeout(() => {
        if (state.selected === sel) loadDevice(true);
      }, 600);
    }
  } catch (err) {
    out.innerHTML = '<p class="diag-note bad">' + esc(err.message) + "</p>";
  }
}

async function loadDevice(refresh) {
    if (!state.selected) return;
    // A row that the scan already proved unreachable does not need another
    // multi-second timeout: show its explanation immediately instead.
    const known = state.selected.device && state.selected.device.status;
    if (!refresh && ["silent", "unreadable", "refused", "conflict"].includes(known)) {
      state.loading = false;
      state.loadError =
        state.selected.device.detail ||
        "This device did not answer the last scan. Press Refresh to try again.";
      state.loadFailedAt = Date.now();
      renderMain();
      return;
    }
    // A poll already in flight for the same device is good enough; a request
    // for a different device must not be swallowed, and its reply must win.
    const seq = ++loadSeq;
    state.loading = true;
    // Refresh only the point types the operator is looking at.  On the Analog
    // tab there is no reason to re-read ninety binary values over a slow
    // MS/TP link; the other rows keep the values they already had.
    const refreshTypes = refresh ? filterTypes() : null;
    if (refresh) {
      state.loadFailedAt = 0;
      const label = FILTER_LABELS[state.filter] || "point";
      toast(`Refreshing ${label.toLowerCase()} values\u2026`, null, 1200);
    }
    state.loadError = null;
    renderMain();
    startLoadingClock();
    try {
      const params = new URLSearchParams({
        address: state.selected.address,
        instance: state.selected.instance,
        live: "1",
        refresh: refresh ? "1" : "0",
      });
      if (refreshTypes) params.set("types", refreshTypes.join(","));
      // Opening: a point list saved by an earlier session is shown at once,
      // and the values are asked for straight after.
      if (!refresh && !state.data) params.set("quick", "1");
      const data = await api("/api/device?" + params.toString());
      if (seq !== loadSeq) return;   // superseded by a newer request
      const before = state.data && state.data.stats;
      state.data = data;
      if (data.stats && data.stats.values_pending) {
        adoptDeviceName(data);
        $("#statusUpdated").textContent = "Reading values\u2026";
        renderMain();
        renderDevices();
        setTimeout(() => { if (seq === loadSeq) loadDevice(false); }, 0);
        return;
      }
      if (before && before.list_state === "unchecked" && data.stats.list_state === "checked" &&
          data.stats.list_changes) {
        const n = data.stats.list_changes;
        toast(before.incomplete
          ? "The points that could not be read at first have now been read. The list is complete."
          : `${n} point${n === 1 ? " has" : "s have"} changed on the controller since its ` +
              "list was saved. The list is now up to date.",
              before.incomplete ? "info" : "warn", 9000);
      }
      adoptDeviceName(data);
      // A device that stopped answering comes back in one probe with its last
      // values, flagged stale.  Say so, and keep those repeats out of the
      // trend history, instead of quietly showing old numbers as current.
      const stale = !!(data.stats && data.stats.stale);
      const deviceName = (state.selected.device && state.selected.device.name) ||
        `Device ${state.selected.instance}`;
      if (stale && !state.deviceStale) {
        toast(`${deviceName} is not answering \u2014 showing last values`, "error", 4000);
      } else if (!stale && state.deviceStale) {
        toast(`${deviceName} is answering again`, "ok", 2000);
      }
      state.deviceStale = stale;
      const dev = state.selected.device;
      if (!stale && dev && ["unreadable", "refused", "silent"].includes(dev.status)) {
        // It answered, so it is no longer "unreadable": bring the scan row up
        // to date so the summary, the sidebar and the Retry count agree with
        // what is on screen, then read its Device object for the real name
        // and model the scan could not get.
        dev.status = "identified";
        dev.detail = null;
        syncScanCounts();
        renderDevices();
        refreshDeviceRow(dev);
      }
      if (!stale) {
        recordHistory(data.objects || []);
        state.lastUpdated = new Date();
        // The same clock text both ways, so "last values" matches the
        // "Updated" time the operator saw before the device went quiet.
        state.lastUpdatedLabel = data.loaded_at || state.lastUpdated.toLocaleTimeString();
      }
      const notRead = staleCount(data.objects);
      $("#statusUpdated").textContent = stale
        ? `Not answering \u00b7 last values ${state.lastUpdatedLabel || ""}`.trim()
        : `Updated ${state.lastUpdatedLabel}` +
          (notRead ? ` \u00b7 ${notRead} point${notRead === 1 ? "" : "s"} not read` : "");
      renderMain();
      renderDevices();
      updateAlarmBanner();
      if (refresh && stale) {
        // Handled by the toast above; "Refreshed 300 points" would be untrue.
      } else if (refresh) {
        const all = data.objects || [];
        const n = refreshTypes
          ? all.filter((o) => refreshTypes.includes(o.type)).length
          : all.length;
        toast(`Refreshed ${n} ${refreshTypes ? (FILTER_LABELS[state.filter] || "point").toLowerCase() : "point"}${n === 1 ? "" : "s"}`, "ok", 1600);
      }
      if (state.point) {
        const fresh = findObject(state.point.type, state.point.instance);
        if (fresh) {
          state.point = fresh;
          // Update the drawer in place. Rebuilding it would wipe whatever the
          // operator has typed into the command box every polling cycle.
          syncDrawer();
        }
      }
    } catch (err) {
      if (seq !== loadSeq) return;
      toast(err.message, "error");
      // A failed refresh must not blank a device that is already on screen: a
      // single lost datagram should not throw away the operator's place.  Keep
      // the last good data and let the next poll retry.  Only show the failure
      // page when there is nothing to show.
      if (!state.data) {
        // Clear the loading flag before painting, otherwise renderMain still
        // shows the "Loading device..." panel and the failure never appears.
        state.loading = false;
        stopLoadingClock();
        state.loadError = err.message || "The device did not answer.";
        state.loadFailedAt = Date.now();
        renderMain();
      }
    } finally {
      if (seq === loadSeq) {
        state.loading = false;
        stopLoadingClock();
      }
    }
  }

  // The walk read the controller's own Device object (its row in the point
  // list).  A device opened while the scan was still reading it carries the
  // scan's placeholder ("Device-431001"), and the header and every write
  // confirmation named that, not the controller.  The name the controller
  // gives itself wins; a row named only by bacpro's fallback does not count.
  function adoptDeviceName(data) {
    const sel = state.selected;
    if (!sel || !data) return;
    const row = (data.objects || []).find((o) => o.type === 8 && o.instance === sel.instance);
    const name = row && typeof row.name === "string" ? row.name : "";
    if (!name.trim() || name === `${row.short}-${row.instance}`) return;
    sel.loadedName = name;
    if (sel.device && sel.device.name !== name) {
      sel.device.name = name;
      $("#stationName").textContent = name;
      renderDevices();
    }
  }

  function findObject(type, instance) {
    if (!state.data) return null;
    return (state.data.objects || []).find(
      (o) => o.type === type && o.instance === instance
    );
  }

  function recordHistory(objects) {
    objects.forEach((o) => {
      if (typeof o.present_value !== "number" || o.stale) return;
      const key = `${o.type}:${o.instance}`;
      const arr = state.history.get(key) || [];
      arr.push(o.present_value);
      if (arr.length > 28) arr.shift();
      state.history.set(key, arr);
    });
  }

  /* ------------------------------------------------------------------- main */
  // A device is identified by its instance, not by where it happens to be
  // answering today.  The address is a binding: a DHCP lease change or a
  // controller swap must not create a second row or lose the operator's place.
  function deviceKey(device) {
    return device.key || String(device.instance);
  }

  // The names on screen come from a list saved by an earlier session, and have
  // not all been read from the controller again yet.
  function listUnchecked() {
    return !!(state.data && state.data.stats && state.data.stats.list_state === "unchecked");
  }

  // Part of the list was lost while it was first read: points or names are
  // missing until the background check has read them.
  function listIncomplete() {
    return listUnchecked() && state.data.stats.incomplete === true;
  }

  function deviceChips(device) {
    // Each chip carries its own text as a tooltip: the header cuts chips
    // that do not fit on one line.
    return chipTitles(
      `<span class="chip mono">Device ${esc(device.instance)}</span>` +
      (device.status && device.status !== "identified"
        ? `<span class="chip ${device.status === "probing" ? "" : "red"}">${esc(
            { probing: "Reading\u2026", unreadable: "Unreadable", refused: "Refused",
              conflict: "Conflict", silent: "Silent" }[device.status] || device.status
          )}</span>`
        : "") +
      (listUnchecked()
        ? `<span class="chip amber">${listIncomplete()
            ? "List incomplete \u00b7 reading again" : "Saved list \u00b7 checking names"}</span>` : "") +
      `<span class="chip blue">${esc(device.vendor)}</span>` +
      `<span class="chip">${esc(device.model)}</span>` +
      `<span class="chip ${device.system_status === "Operational" ? "ok" : ""}">${esc(device.system_status)}</span>` +
      `<span class="chip mono">${esc(device.transport === "mstp" ? "MS/TP " + device.mac : device.address + ":" + device.port)}</span>`
    );
  }

  function chipTitles(html) {
    return html.replace(/<span class="chip([^"]*)">([^<]*)<\/span>/g,
      (_m, cls, text) => `<span class="chip${cls}" title="${text}">${text}</span>`);
  }

  function statsTiles(stats) {
    // Not 0 while the values are still being read: nobody has looked yet.
    const count = (n) => (stats.values_pending ? "\u2026" : n || 0);
    return (
      statTile("Objects", stats.objects || 0, "") +
      statTile("Alarms", count(stats.alarms), stats.alarms ? "alarm" : "") +
      statTile("Faults", count(stats.faults), stats.faults ? "fault" : "") +
      statTile("Overridden", count(stats.overrides), stats.overrides ? "override" : "")
    );
  }

  function renderMain() {
    renderMainView();
    // The rail badge counts the open controller's alarms; keep it in step
    // whenever the object list is swapped or dropped (leaving a device, a
    // new scan, a settings change), not only after a fresh read.
    updateAlarmBanner();
    fitPointsTable();
    // Re-mount open confirmations; one whose view has gone is cancelled.
    syncConfirms();
  }

  function renderMainView() {
    const main = $("#main");
    if (state.view === "alarms") return renderAlarmsView();
    if (state.view === "commissioning") return renderAuditView();
    if (state.view === "network") return renderNetworkView();
    if (state.view === "modbus") return renderModbusView();
    if (state.view === "settings") {
      // A redraw builds the form again from the saved settings.  Once the
      // operator has changed something, only Save, Reset or leaving may.
      if (state.settingsEdited && $("#settingsSave")) return;
      return renderSettingsView();
    }

    if (!state.selected) {
      if (state.devices.length) return renderSummary();
      return renderEmpty();
    }
    if (!state.data) {
      main.dataset.deviceKey = "";
      if (state.loading) {
        main.innerHTML =
          '<div class="empty"><div class="empty-mark">' + icon("radar") +
          '</div><h3>Loading device\u2026</h3><p id="loadingElapsed">' +
          "Reading object list and present values over the wire.</p></div>";
        return;
      }
      if (state.loadError) {
        main.innerHTML =
          '<div class="empty"><div class="empty-mark">' + icon("bell") +
          "</div><h3>Could not load device</h3><p>" + esc(state.loadError) +
          '</p><div class="empty-actions"><button class="btn" id="retryLoad">' +
          icon("refresh") + " Try again</button>" +
          '<button class="btn ghost" id="diagnoseLoad">' + icon("radar") +
          " Diagnose</button></div><div id=\"diagOut\"></div></div>";
        const retry = $("#retryLoad");
        if (retry) retry.addEventListener("click", () => loadDevice(true));
        const diag = $("#diagnoseLoad");
        if (diag) diag.addEventListener("click", diagnoseDevice);
        return;
      }
      return renderEmpty();
    }

    const device = state.selected.device;
    const key = deviceKey(device);
    // A poll must never rebuild this page. Rebuilding throws away the active
    // tab, the point search box, the scroll position and any half-typed
    // command. If the chrome for this device is already on screen we patch it
    // in place instead; the full build only happens when the device changes.
    if (main.dataset.deviceKey === key && $("#devicePanel")) {
      syncMain(device);
      return;
    }
    main.dataset.deviceKey = key;
    buildMain(main, device);
  }

  function buildMain(main, device) {
    main.innerHTML = "";
    const crumb = el("div", "breadcrumb");
    crumb.innerHTML =
      `<button type="button" class="crumb-back" id="crumbBack">` +
      `${icon("back")} All devices</button><span class="crumb-sep">/</span>` +
      `<b>${esc(device.name)}</b><span>/</span><span id="crumbTab"></span>` +
      `<span class="grow"></span><span class="muted" id="crumbCount"></span>`;
    main.appendChild(crumb);
    const back = crumb.querySelector("#crumbBack");
    if (back) back.addEventListener("click", backToSummary);

    const header = el("div", "device-header");
    header.innerHTML =
      `<div class="device-title"><h1 id="deviceTitle">${esc(device.name)}</h1>` +
      `<div class="chips" id="deviceChips"></div></div>` +
      `<div class="header-actions">` +
      `<button class="btn" id="refreshDevice">${icon("refresh")} Refresh</button>` +
      `<button class="btn" id="exportCsv">${icon("download")} CSV</button></div>`;
    main.appendChild(header);
    header.querySelector("#refreshDevice").addEventListener("click", () => loadDevice(true));
    header.querySelector("#exportCsv").addEventListener("click", exportCsv);

    const statsRow = el("div", "stats");
    statsRow.id = "deviceStats";
    main.appendChild(statsRow);

    const tabs = el("div", "tabs");
    tabs.id = "deviceTabs";
    tabs.innerHTML =
      '<button data-tab="points">Points</button>' +
      '<button data-tab="info">Device info</button>';
    main.appendChild(tabs);

    const panel = el("div");
    panel.id = "devicePanel";
    main.appendChild(panel);

    tabs.addEventListener("click", (event) => {
      const btn = event.target.closest("button[data-tab]");
      if (!btn) return;
      state.tab = btn.dataset.tab;
      syncTabs();
      renderTab(panel, device);
    });

    syncTabs();
    syncChrome(device);
    renderTab(panel, device);
  }

  function syncTabs() {
    $$("#deviceTabs button").forEach((btn) =>
      btn.classList.toggle("active", btn.dataset.tab === state.tab)
    );
    const crumb = $("#crumbTab");
    if (crumb) crumb.textContent = state.tab === "info" ? "Device info" : "Points";
  }

  function renderTab(panel, device) {
    if (state.tab === "info") renderDeviceInfo(panel, device);
    else renderPoints(panel, (state.data.objects || []).filter((o) => o.type !== 8));
  }

  function syncChrome(device) {
    const objects = state.data.objects || [];
    const stats = state.data.stats || {};
    const title = $("#deviceTitle");
    if (title) title.textContent = device.name;
    const chips = $("#deviceChips");
    if (chips) chips.innerHTML = deviceChips(device);
    const count = $("#crumbCount");
    if (count) count.textContent = plural(objects.length, "object");
    const row = $("#deviceStats");
    if (row) row.innerHTML = statsTiles(stats);
  }

  function syncMain(device) {
    syncChrome(device);
    const panel = $("#devicePanel");
    if (!panel) return;
    if (state.tab === "info") syncInfo(panel, device);
    else syncPoints(panel, (state.data.objects || []).filter((o) => o.type !== 8));
  }

  function statTile(label, value, kind) {
    return (
      `<div class="stat ${kind || ""}"><div class="label">${esc(label)}</div>` +
      `<div class="value">${esc(value)}</div></div>`
    );
  }

  function backToSummary(push) {
    if (push !== false) {
      try {
        history.pushState({ bacpro: "summary" }, "", location.pathname + location.search);
      } catch { /* file:// or blocked history */ }
    }
    state.selected = null;
    state.data = null;
    state.point = null;
    state.loading = false;
    state.loadError = null;
    closeDrawer();
    $("#stationName").textContent = "Local station";
    $("#topbarPath").textContent = "No device selected";
    renderDevices();
    renderMain();
    const main = $("#main");
    if (main) main.scrollTop = 0;
  }

  /* ------------------------------------------------------- summary / plan */
  // The landing page after a scan. It reads nothing from the wire: every field
  // here comes from the I-Am and the device-object reads the scan already did,
  // so opening a controller stays the only thing that costs a round trip.
  const STATUS_LABEL = {
    identified: "Operational", probing: "Reading\u2026", unreadable: "Unreadable",
    refused: "Refused", conflict: "Conflict", silent: "Silent",
  };
  const STATUS_TONE = {
    identified: "ok", probing: "warn", unreadable: "bad", refused: "bad",
    conflict: "bad", silent: "mute",
  };

  function summarySegments() {
    const ip = new Map();
    const mstp = [];
    state.devices.forEach((d) => {
      if (d.transport === "mstp") { mstp.push(d); return; }
      const key = `${d.address}:${d.port || bacnetPort()}`;
      if (!ip.has(key)) ip.set(key, []);
      ip.get(key).push(d);
    });
    const segs = [];
    ip.forEach((list, key) => {
      const parents = list.filter((d) => !d.via_router);
      const children = list.filter((d) => d.via_router);
      segs.push({
        kind: "ip", key,
        address: list[0].address, port: list[0].port || bacnetPort(),
        parents, children,
      });
    });
    if (mstp.length) {
      segs.push({ kind: "mstp", key: "mstp", parents: mstp, children: [] });
    }
    // Segments with the most downstream devices first, then plain IP.
    segs.sort((a, b) => (b.children.length - a.children.length) || a.key.localeCompare(b.key));
    return segs;
  }

  function archNode(device, role) {
    const tone = STATUS_TONE[device.status] || "ok";
    const sub = device.transport === "mstp"
      ? `MAC ${esc(device.mac)}`
      : device.via_router
        ? `net ${esc(device.network)} \u00b7 MAC ${esc(device.remote_mac || "\u2014")}`
        : `${esc(device.address)}:${esc(device.port || bacnetPort())}`;
    return (
      `<button type="button" class="arch-node ${role}" data-inst="${esc(device.instance)}">` +
      `<span class="arch-dot ${tone}"></span>` +
      `<span class="arch-node-main"><span class="arch-name">${esc(device.name)}</span>` +
      `<span class="arch-sub">#${esc(device.instance)} \u00b7 ${esc(device.model || "\u2014")} \u00b7 ${sub}</span></span>` +
      `<span class="arch-state ${tone}">${esc(STATUS_LABEL[device.status] || "Operational")}</span>` +
      `<span class="arch-open">Open \u203a</span>` +
      "</button>"
    );
  }

  function archSegment(seg) {
    const total = seg.parents.length + seg.children.length;
    const head = seg.kind === "mstp"
      ? `<span class="arch-ico">${icon("cable")}</span><b>MS/TP bus</b>` +
        `<span class="chip mono">RS-485</span>`
      : `<span class="arch-ico">${icon("network")}</span>` +
        `<b>${esc(seg.address)}:${esc(seg.port)}</b><span class="chip mono">BACnet/IP</span>` +
        (seg.children.length ? `<span class="chip blue">router</span>` : "");

    let body = "";
    if (seg.kind === "ip" && seg.children.length && !seg.parents.length) {
      body +=
        '<div class="arch-node ghost"><span class="arch-dot warn"></span>' +
        '<span class="arch-node-main"><span class="arch-name">Router at this address</span>' +
        '<span class="arch-sub">forwarding to a downstream network \u00b7 the router itself did not answer Who-Is</span></span></div>';
    }
    seg.parents.forEach((d) => { body += archNode(d, "root"); });

    if (seg.children.length) {
      const nets = new Map();
      seg.children.forEach((d) => {
        const n = d.network === null || d.network === undefined ? "\u2014" : d.network;
        if (!nets.has(n)) nets.set(n, []);
        nets.get(n).push(d);
      });
      body += '<div class="arch-branch">';
      nets.forEach((list, net) => {
        body +=
          `<div class="arch-net"><span class="arch-line"></span>` +
          `<span class="arch-net-label">Network ${esc(net)}</span>` +
          `<span class="arch-net-kind">${seg.kind === "mstp" ? "MS/TP" : "ARCNET / MS-TP"}</span>` +
          `<span class="arch-net-count">${list.length}</span></div>`;
        list.forEach((d) => { body += archNode(d, "child"); });
      });
      body += "</div>";
    }

    return (
      `<section class="arch-seg">` +
      `<header class="arch-seg-head">${head}` +
      `<span class="arch-count">${total} controller${total === 1 ? "" : "s"}</span></header>` +
      `<div class="arch-nodes">${body}</div></section>`
    );
  }

  function summaryRow(device) {
    const tone = STATUS_TONE[device.status] || "ok";
    const addr = device.transport === "mstp"
      ? `MS/TP \u00b7 MAC ${esc(device.mac)}`
      : `${esc(device.address)}:${esc(device.port || bacnetPort())}`;
    const net = device.via_router ? esc(device.network) : "\u2014";
    const mac = device.via_router ? esc(device.remote_mac || "\u2014") : "\u2014";
    return (
      `<tr class="sum-row" data-inst="${esc(device.instance)}" tabindex="0">` +
      `<td class="sum-dev"><span class="arch-dot ${tone}"></span>` +
      `<span><b>${esc(device.name)}</b></span></td>` +
      `<td class="mono sum-id">${esc(device.instance)}</td>` +
      `<td>${esc(device.model || "\u2014")}</td>` +
      `<td>${esc(device.vendor || "\u2014")}</td>` +
      `<td class="mono">${esc(device.firmware || "\u2014")}</td>` +
      `<td class="mono">${addr}</td>` +
      `<td class="mono">${net}</td>` +
      `<td class="mono">${mac}</td>` +
      `<td class="mono">${esc(device.max_apdu || "\u2014")}</td>` +
      `<td>${esc(device.segmentation || "\u2014")}</td>` +
      `<td><span class="arch-state ${tone}">${esc(STATUS_LABEL[device.status] || "Operational")}</span></td>` +
      `<td class="mono">${device.rtt_ms ? esc(device.rtt_ms) + " ms" : "\u2014"}</td>` +
      "</tr>"
    );
  }

  // Controllers worth asking again: they answered Who-Is (or were known from
  // an earlier scan) but their Device object could not be read.
  // (vigilant-pasteur 12256f8, 12ef110.)
  function retryable() {
    return state.devices.filter((d) =>
      ["unreadable", "refused", "silent"].includes(d.status));
  }

  async function retryUnreadable(button, options) {
    const auto = !!(options && options.auto);
    if (state.retrying) return;
    // The automatic pass only re-asks controllers that answered Who-Is in this
    // scan; "silent" ones (known from an earlier scan) wait for the button.
    const targets = retryable().filter((d) => !auto || d.status !== "silent");
    if (!targets.length) return;
    state.retrying = true;
    button = button || $("#sumRetry");
    if (button) {
      button.disabled = true;
      button.innerHTML = `${icon("refresh")} Retrying ${targets.length}\u2026`;
    }
    toast(`${auto ? "Automatically reading" : "Reading"} ${targets.length} ` +
      `unreadable controller${targets.length === 1 ? "" : "s"} again\u2026`,
      "info", 2000);
    try {
      const data = await postJson("/api/devices/recheck", { devices: targets });
      (data.devices || []).forEach((row) => {
        const index = state.devices.findIndex((d) =>
          String(d.instance) === String(row.instance) && d.address === row.address &&
          String(d.port || "") === String(row.port || ""));
        if (index >= 0) state.devices[index] = Object.assign({}, state.devices[index], row);
      });
      const left = data.asked - data.recovered;
      toast(data.recovered
        ? `${data.recovered} of ${data.asked} now readable` +
          (left ? ` \u2014 ${left} still not answering` : "")
        : `Still no answer from ${data.asked} controller${data.asked === 1 ? "" : "s"}. ` +
          "Open one and press Diagnose to see which route fails.",
        data.recovered ? "info" : "error");
    } catch (err) {
      toast(`Retry failed: ${err.message}`, "error");
    } finally {
      state.retrying = false;
    }
    syncScanCounts();
    renderDevices();
    if (state.view === "devices" && !state.selected) renderMain();
  }

  // One controller's Device object, read again for its scan row (name, model,
  // vendor, firmware) after it answered a load the scan had missed.
  async function refreshDeviceRow(dev) {
    try {
      const data = await postJson("/api/devices/recheck", { devices: [dev] });
      const row = (data.devices || [])[0];
      if (!row || row.status !== "identified") return;
      Object.assign(dev, row);
      renderDevices();
      if (state.view === "devices" && !state.selected) renderMain();
      const crumb = document.querySelector(".breadcrumb b");
      if (crumb && state.selected && state.selected.device === dev) crumb.textContent = dev.name;
    } catch {
      // The points are on screen already; the row keeps what the scan had.
    }
  }

  // Keep the sidebar's found / read / timeouts counters in step with the rows.
  function syncScanCounts() {
    if (!state.scan) return;
    const counts = Object.assign({}, state.scan.counts || {});
    ["identified", "unreadable", "refused", "conflict", "silent"].forEach((k) => {
      counts[k] = state.devices.filter((d) => d.status === k).length;
    });
    state.scan.counts = counts;
    renderScanStrip(state.scan);
  }

  function renderSummary() {
    const main = $("#main");
    main.dataset.deviceKey = "";
    main.innerHTML = "";

    const segs = summarySegments();
    const routed = state.devices.filter((d) => d.via_router).length;
    const ipCount = state.devices.filter((d) => d.transport !== "mstp").length;
    const busCount = state.devices.length - ipCount;

    const head = el("div", "device-header");
    head.innerHTML =
      '<div class="device-title"><h1>Discovered devices</h1>' +
      '<div class="chips">' +
      `<span class="chip">${state.devices.length} controller${state.devices.length === 1 ? "" : "s"}</span>` +
      `<span class="chip blue">${ipCount} on IP</span>` +
      (routed ? `<span class="chip blue">${routed} behind a router</span>` : "") +
      (busCount ? `<span class="chip">${busCount} on MS/TP</span>` : "") +
      `<span class="chip">${segs.length} segment${segs.length === 1 ? "" : "s"}</span>` +
      "</div></div>" +
      '<div class="header-actions">' +
      (retryable().length
        ? `<button class="btn" id="sumRetry" title="Read these controllers again without a full scan">` +
          `${icon("refresh")} Retry ${retryable().length} unreadable</button>`
        : "") +
      `<button class="btn" id="sumScan">${icon("radar")} Scan again</button>` +
      `<button class="btn" id="sumExport">${icon("download")} Export inventory</button>` +
      "</div>";
    main.appendChild(head);

    const note = el("div", "sum-note");
    note.innerHTML =
      "Select a controller to read its objects and points. This page only uses what the " +
      "scan already learned, so it opens instantly and costs nothing on the wire.";
    main.appendChild(note);

    /* ---- architecture ---- */
    const archWrap = el("section", "sum-block");
    archWrap.innerHTML =
      '<div class="sum-block-head"><h2>Network architecture</h2>' +
      '<span class="sum-block-sub">How the controllers are physically connected</span></div>' +
      `<div class="arch">${segs.map(archSegment).join("")}</div>`;
    main.appendChild(archWrap);

    /* ---- inventory ---- */
    const tableWrap = el("section", "sum-block");
    tableWrap.innerHTML =
      '<div class="sum-block-head"><h2>Controller inventory</h2>' +
      `<span class="sum-block-sub">${plural(state.devices.length, "device")} \u00b7 every field read from the device object</span></div>` +
      '<div class="sum-table-wrap"><table class="sum-table"><thead><tr>' +
      "<th>Controller</th><th>Device ID</th><th>Model</th><th>Vendor</th><th>Firmware</th>" +
      "<th>Address</th><th>Network</th><th>MAC</th><th>Max APDU</th>" +
      "<th>Segmentation</th><th>Status</th><th>RTT</th>" +
      "</tr></thead><tbody>" +
      state.devices.map(summaryRow).join("") +
      "</tbody></table></div>";
    main.appendChild(tableWrap);

    const open = (inst) => {
      const device = state.devices.find((d) => String(d.instance) === String(inst));
      if (device) selectDevice(device);
    };
    $$("[data-inst]", main).forEach((node) => {
      node.addEventListener("click", () => open(node.dataset.inst));
      if (node.tagName === "TR") {
        node.addEventListener("keydown", (event) => {
          if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            open(node.dataset.inst);
          }
        });
      }
    });
    const retry = $("#sumRetry");
    if (retry) retry.addEventListener("click", () => retryUnreadable(retry));
    const scan = $("#sumScan");
    if (scan) scan.addEventListener("click", () => discover());
    const exp = $("#sumExport");
    if (exp) exp.addEventListener("click", exportInventory);
  }

  function exportInventory() {
    const cols = ["instance", "name", "model", "vendor", "firmware", "software",
      "location", "address", "port", "network", "remote_mac", "transport",
      "max_apdu", "segmentation", "protocol_version", "system_status", "status"];
    const rows = [cols].concat(state.devices.map((d) => cols.map((c) => d[c])));
    const blob = new Blob([window.bacproCsv.text(rows)],
                          { type: "text/csv;charset=utf-8" });
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = `bacpro_inventory_${Date.now()}.csv`;
    link.click();
    URL.revokeObjectURL(link.href);
    toast("Inventory exported", "info");
  }

  function renderEmpty() {
    const main = $("#main");
    main.dataset.deviceKey = "";
    main.innerHTML =
      '<div class="empty"><div class="empty-mark">' + icon("building") + "</div>" +
      "<h3>No device selected</h3>" +
      "<p>Run a Who-Is scan from the connection panel, or start the demo network to " +
      "explore the console with a simulated building. Every read and write goes " +
      "through the same BACnet services used on a live job.</p>" +
      '<button class="btn primary open-panel" type="button">' + icon("menu") +
      " Open connection panel</button></div>";
    const open = main.querySelector(".open-panel");
    if (open) open.addEventListener("click", () => setSidebarSheet(true));
  }

  /* ---------------------------------------------------------------- points */
  // The chip a type belongs to.  Read from FILTER_TYPES, the list a refresh
  // on that chip asks the server for, so the rows shown and the rows
  // refreshed are the same types.
  function pointGroup(type) {
    for (const [group, types] of Object.entries(FILTER_TYPES)) {
      if (types.includes(type)) return group;
    }
    return "other";
  }

  const FILTER_TYPES = {
    analog: [0, 1, 2, 46],
    binary: [3, 4, 5],
    multistate: [13, 14, 19],
  };
  const FILTER_LABELS = {
    analog: "Analog", binary: "Binary", multistate: "Multistate",
    alarm: "Alarm", fault: "Fault", override: "Overridden",
    commandable: "Commandable", all: "All",
  };

  function filterTypes() {
    return FILTER_TYPES[state.filter] || null;
  }

  function filteredPoints(points) {
    const term = state.search.trim().toLowerCase();
    return points.filter((o) => {
      if (state.typeFilter && String(o.type) !== state.typeFilter) return false;
      if (state.filter === "alarm" && o.status !== "Alarm") return false;
      if (state.filter === "fault" && o.status !== "Fault") return false;
      if (state.filter === "override" && o.status !== "Overridden") return false;
      if (state.filter === "commandable" && (!COMMANDABLE.has(o.type) || o.commandable === false)) return false;
      if (["analog", "binary", "multistate"].includes(state.filter) &&
          pointGroup(o.type) !== state.filter) return false;
      if (!term) return true;
      return (
        String(o.name).toLowerCase().includes(term) ||
        String(o.description || "").toLowerCase().includes(term) ||
        String(o.instance).includes(term) ||
        String(o.type_name || "").toLowerCase().includes(term)
      );
    });
  }

  function renderPoints(panel, points) {
    panel.innerHTML = "";
    // The toolbar's handlers outlive this call: every poll hands syncPoints a
    // new point list.  They must redraw from that one, not from ``points``
    // as it was when the device was opened -- a search, sort, type filter,
    // chip or Live toggle used to bring back the first values read (and drop
    // the "last" marks) until the next poll, and for good while paused.
    panel._points = points;
    const latest = () => panel._points || points;
    const toolbar = el("div", "toolbar");
    const chips = [
      ["all", "All"],
      ["analog", "Analog"],
      ["binary", "Binary"],
      ["multistate", "Multistate"],
      ["alarm", "Alarms"],
      ["override", "Overridden"],
      ["commandable", "Commandable"],
    ];
    const typeNames = {};
    points.forEach((o) => { typeNames[o.type] = o.type_name || String(o.type); });
    const typeOpts = '<option value="">All types</option>' +
      Object.keys(typeNames).map(Number).sort((a, b) => a - b).map((t) =>
        `<option value="${t}"${state.typeFilter === String(t) ? " selected" : ""}>` +
        `${esc(typeNames[t])}</option>`).join("");
    const sortOpts = [
      ["", "Sort: default"],
      ["type", "Sort: Type"],
      ["instance", "Sort: Inst"],
      ["name", "Sort: Point name"],
      ["value", "Sort: Present value"],
      ["status", "Sort: Status"],
    ].map(([k, label]) =>
      `<option value="${k}"${(state.sort.key || "") === k ? " selected" : ""}>${label}</option>`
    ).join("");
    toolbar.innerHTML =
      '<div class="filters">' +
      chips
        .map(
          ([key, label]) =>
            `<button class="filter-chip${state.filter === key ? " active" : ""}" data-filter="${key}">${label}</button>`
        )
        .join("") +
      "</div>" +
      '<div class="bar-selects">' +
      `<select id="typeFilter" class="bar-select" title="Filter by object type">${typeOpts}</select>` +
      `<select id="sortBy" class="bar-select" title="Sort the point table">${sortOpts}</select>` +
      "</div>" +
      `<span class="live-pill${state.live ? "" : " paused"}" id="livePill"><i></i>${
        state.live ? "LIVE" : "PAUSED"
      }</span>` +
      '<div class="search-box">' + icon("search") +
      `<input id="pointSearch" placeholder="Search points" value="${esc(state.search)}"></div>`;
    panel.appendChild(toolbar);

    toolbar.addEventListener("change", (event) => {
      if (event.target.id === "typeFilter") {
        state.typeFilter = event.target.value;
        const wrap = panel.querySelector(".table-wrap");
        if (wrap) wrap.replaceWith(buildTable(latest()));
      } else if (event.target.id === "sortBy") {
        const key = event.target.value;
        state.sort = key ? { key, dir: state.sort.key === key ? -state.sort.dir : 1 }
                         : { key: null, dir: 1 };
        const wrap = panel.querySelector(".table-wrap");
        if (wrap) wrap.replaceWith(buildTable(latest()));
      }
    });

    toolbar.addEventListener("click", (event) => {
      const chip = event.target.closest(".filter-chip");
      if (chip) {
        state.filter = chip.dataset.filter;
        renderPoints(panel, latest());
        return;
      }
      if (event.target.closest("#livePill")) {
        state.live = !state.live;
        showPollInterval();
        renderPoints(panel, latest());
      }
    });
    const search = toolbar.querySelector("#pointSearch");
    search.addEventListener("input", () => {
      state.search = search.value;
      const wrap = panel.querySelector(".table-wrap");
      if (wrap) wrap.replaceWith(buildTable(latest()));
    });

    panel.appendChild(buildTable(points));
  }

  // The point table is virtualised: only the rows inside the viewport (plus a
  // small overscan) exist in the DOM.  A 20,000-point controller therefore
  // scrolls at the same cost as a 40-point one, because the browser never has
  // to lay out more than ~40 rows.  Rows are a fixed 42 px so the scrollbar
  // geometry can be computed without measuring anything.
  const ROW_H = 42;
  const ROW_H_DENSE = 34;
  const OVERSCAN = 8;
  const rowH = () => (cfg("disp_density") === "compact" ? ROW_H_DENSE : ROW_H);

  // A row the last poll did not read keeps its last value, marked (server
  // read_live_batch ``stale``): never shown as if it were live.
  const STALE_TITLE = "Not read in the last poll: this is the last value read";
  // Real and Double values: the "Decimal places" setting applies to them.
  const ANALOG = new Set([0, 1, 2, 46]);

  /* An analog value with the operator's "Decimal places", everywhere it is
   * shown (table, drawer, alarms, CSV, the value after a write).  A non-zero
   * value those places would round to zero keeps two significant digits, so
   * 0.004 is never shown as 0.0.  Null for anything that is not a finite
   * number (the server's display text then names it: NaN, +Inf, -Inf). */
  function analogText(value) {
    if (typeof value !== "number" || !Number.isFinite(value)) return null;
    const places = Math.max(0, Math.min(4, Number(cfg("disp_decimals")) || 0));
    const fixed = value.toFixed(places);
    if (value !== 0 && Number(fixed) === 0) return String(Number(value.toPrecision(2)));
    return fixed;
  }

  /* The present value as the table shows it. */
  function valueText(o) {
    if (ANALOG.has(o.type)) {
      const text = analogText(o.present_value);
      if (text !== null) return text;
    }
    return o.present_value_display;
  }
  const staleCount = (objects) =>
    (objects || []).filter((o) => o.type !== 8 && o.stale).length;

  function pointRowHtml(o) {
    const badge = OBJ_BADGE[o.type] || String(o.type);
    const objClass = OBJ_BADGE[o.type] ? `obj-${o.type}` : "obj-other";
    const selected =
      state.point && state.point.type === o.type && state.point.instance === o.instance;
    return (
      // tabindex: rows are keyboard-reachable (Enter/Space opens the point,
      // arrow keys move between rows), like the summary table's rows.
      `<tr class="vrow${selected ? " selected" : ""}" tabindex="0" data-key="${esc(o.type)}:${esc(o.instance)}" ` +
      `style="height:${rowH()}px">` +
      `<td><span class="obj-badge ${objClass}">${esc(badge)}</span></td>` +
      `<td class="inst">${esc(o.instance)}</td>` +
      `<td><div class="point-name"><span>${esc(o.name)}</span>` +
      (o.written
        ? `<span class="written-badge" title="${o.written.unconfirmed ? "The reply was lost: this may have been written" : "Written"} by bacpro${o.written.direct ? " directly (no priority array)" : o.written.priority ? " at priority " + esc(o.written.priority) : ""}${o.written.time ? " at " + esc(o.written.time) : ""}">` +
          `<svg class="ico"><use href="#i-pencil"></use></svg>WRITTEN</span>`
        : "") +
      `</div>` +
      (o.description && cfg("disp_description")
        ? `<div class="point-desc">${esc(o.description)}</div>` : "") +
      "</td>" +
      (o.stale
        ? `<td class="pv stale" title="${esc(STALE_TITLE)}">${esc(valueText(o))}` +
          '<span class="stale-tag">last</span></td>'
        : `<td class="pv">${esc(valueText(o))}</td>`) +
      `<td class="units">${esc(cfg("disp_units") ? (o.units || "") : "")}</td>` +
      `<td class="spark-cell col-trend">${sparkline(o)}</td>` +
      `<td><span class="status-badge ${statusClass(o.status)}">${esc(o.status)}</span></td>` +
      "</tr>"
    );
  }

  function spacerRow(height) {
    return (
      `<tr class="vspacer" aria-hidden="true"><td colspan="7" ` +
      `style="height:${height}px;padding:0;border:0"></td></tr>`
    );
  }

  const SORT_KEYS = {
    type: (o) => o.type,
    instance: (o) => o.instance,
    name: (o) => String(o.name || "").toLowerCase(),
    value: (o) => (typeof o.present_value === "number" ? o.present_value : -Infinity),
    status: (o) => String(o.status || ""),
  };

  function sortRows(rows) {
    const { key, dir } = state.sort;
    const pick = key && SORT_KEYS[key];
    if (!pick) return rows;
    return rows.slice().sort((a, b) => {
      const x = pick(a);
      const y = pick(b);
      if (x < y) return -1 * dir;
      if (x > y) return 1 * dir;
      // Stable tie-break on instance so equal names do not shuffle on a poll.
      return (a.type - b.type) || (a.instance - b.instance);
    });
  }

  function sortHeader(key, label, extra) {
    const active = state.sort.key === key;
    const arrow = active ? (state.sort.dir > 0 ? " \u25b2" : " \u25bc") : "";
    return `<th class="sortable${active ? " sorted" : ""}" data-sort="${key}"${extra || ""}>` +
      `${label}<span class="sort-arrow">${arrow}</span></th>`;
  }

  function buildTable(points) {
    const rows = sortRows(filteredPoints(points));
    const wrap = el("div", "table-wrap card");
    if (!rows.length) {
      wrap.innerHTML =
        '<div style="padding:26px;text-align:center;color:#8a9aa8">No points match this filter.</div>';
      return wrap;
    }
    const table = el("table", "points");
    table.innerHTML =
      "<thead><tr>" +
      sortHeader("type", "Type", " style='width:64px'") +
      sortHeader("instance", "Inst", " style='width:64px'") +
      sortHeader("name", "Point name") +
      sortHeader("value", "Present value", " style='width:110px;text-align:right'") +
      "<th style='width:64px'>Units</th><th class='col-trend' style='width:110px'>Trend</th>" +
      sortHeader("status", "Status", " style='width:104px'") +
      "</tr></thead>";
    const body = el("tbody");
    table.appendChild(body);
    table.querySelector("thead").addEventListener("click", (event) => {
      const th = event.target.closest("th[data-sort]");
      if (!th) return;
      const key = th.dataset.sort;
      if (state.sort.key === key) {
        state.sort.dir = -state.sort.dir;
      } else {
        state.sort = { key, dir: 1 };
      }
      const scroller = wrap.querySelector(".table-scroll");
      const keepTop = scroller ? scroller.scrollTop : 0;
      const fresh = buildTable(wrap._points || points);
      wrap.replaceWith(fresh);
      requestAnimationFrame(() => {
        const sc = fresh.querySelector(".table-scroll");
        if (sc) sc.scrollTop = keepTop;
        if (fresh._paint) fresh._paint(true);
      });
    });
    const scroller = el("div", "table-scroll");
    scroller.appendChild(table);
    wrap.appendChild(scroller);
    const foot = el("div", "table-foot");
    foot.innerHTML =
      `<span>${rows.length} of ${plural(points.length, "point")}</span>` +
      (state.data && state.data.stats && state.data.stats.skipped_types
        ? `<span class="muted">${plural(state.data.stats.skipped_types, "object")} hidden by Settings</span>`
        : "") +
      "<span>Click a row to inspect & command</span>";
    wrap.appendChild(foot);

    let first = -1;
    let last = -1;
    const paint = (force) => {
      // Paint from the *current* row list.  A poll replaces the data every few
      // seconds; closing over the rows captured at build time meant the table
      // kept showing the values it was built with, so a point written at a
      // high priority still displayed its old value until the device was
      // reopened.
      const live = wrap._rows || rows;
      const viewH = scroller.clientHeight || 640;
      const top = scroller.scrollTop;
      let start = Math.max(0, Math.floor(top / rowH()) - OVERSCAN);
      let end = Math.min(live.length, Math.ceil((top + viewH) / rowH()) + OVERSCAN);
      if (end <= start) end = Math.min(live.length, start + 1);
      if (!force && start === first && end === last) return;
      first = start;
      last = end;
      let html = "";
      if (start > 0) html += spacerRow(start * rowH());
      for (let i = start; i < end; i += 1) html += pointRowHtml(live[i]);
      if (end < live.length) html += spacerRow((live.length - end) * rowH());
      // Rows are rebuilt on every poll and scroll; keep keyboard focus on the
      // same point across the rebuild instead of dropping it to <body>.
      const focused = body.contains(document.activeElement)
        ? document.activeElement.closest("tr[data-key]") : null;
      const focusKey = focused ? focused.dataset.key : null;
      body.innerHTML = html;
      if (focusKey) {
        const again = body.querySelector(`tr[data-key="${CSS.escape(focusKey)}"]`);
        if (again) again.focus({ preventScroll: true });
      }
    };

    let ticking = false;
    scroller.addEventListener(
      "scroll",
      () => {
        if (ticking) return;
        ticking = true;
        requestAnimationFrame(() => {
          ticking = false;
          paint(false);
        });
      },
      { passive: true }
    );
    // One delegated listener for the whole table: rows are created and thrown
    // away constantly, so per-row handlers would leak on every scroll.
    const openRow = (tr) => {
      const [type, instance] = tr.dataset.key.split(":");
      const obj = findObject(Number(type), Number(instance));
      if (obj) openDrawer(obj);
    };
    body.addEventListener("click", (event) => {
      const tr = event.target.closest("tr[data-key]");
      if (tr) openRow(tr);
    });
    // Keyboard (vigilant 1.8.8): Enter or Space opens the focused point, the
    // arrow keys move between rows.  The next row may not be drawn yet (the
    // table is virtualised), so move by position in the row list and let the
    // scroll draw it.
    body.addEventListener("keydown", (event) => {
      const tr = event.target.closest("tr[data-key]");
      if (!tr) return;
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        openRow(tr);
        return;
      }
      if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
      event.preventDefault();
      const list = wrap._rows || rows;
      const at = list.findIndex((o) => `${o.type}:${o.instance}` === tr.dataset.key);
      const to = at + (event.key === "ArrowDown" ? 1 : -1);
      if (at < 0 || to < 0 || to >= list.length) return;
      const key = `${list[to].type}:${list[to].instance}`;
      const focusRow = () => {
        const next = body.querySelector(`tr[data-key="${CSS.escape(key)}"]`);
        if (!next) return false;
        next.focus({ preventScroll: true });
        next.scrollIntoView({ block: "nearest" });
        return true;
      };
      if (!focusRow()) {
        // Not drawn: scroll its slot into view, draw, then focus it.
        const rowTop = to * rowH();
        scroller.scrollTop = event.key === "ArrowDown"
          ? Math.max(0, rowTop - scroller.clientHeight + rowH() * 2)
          : rowTop;
        paint(true);
        focusRow();
      }
    });
    wrap._rows = rows;
    wrap._points = points;
    wrap._paint = paint;
    wrap._sig = rows.map((o) => `${o.type}:${o.instance}`).join("\u0000");
    requestAnimationFrame(() => paint(true));
    return wrap;
  }

  function syncPoints(panel, points) {
    const pill = $("#livePill");
    if (pill) {
      pill.classList.toggle("paused", !state.live);
      pill.innerHTML = `<i></i>${state.live ? "LIVE" : "PAUSED"}`;
    }
    // Keep the box and the filter state in step even if the DOM was changed
    // from outside (this never fires while the operator is typing, because the
    // input handler updates state.search on every keystroke).
    const search = $("#pointSearch");
    if (search && search.value !== state.search) search.value = state.search;
    panel._points = points;
    const rows = filteredPoints(points);
    const wrap = panel.querySelector(".table-wrap");
    if (!wrap || !wrap._paint) {
      if (wrap) wrap.replaceWith(buildTable(points));
      else panel.appendChild(buildTable(points));
      return;
    }
    // Only rebuild when the visible row *set* changes.  A value update just
    // repaints the window, which is a few dozen rows regardless of device size.
    const sig = rows.map((o) => `${o.type}:${o.instance}`).join("\u0000");
    if (sig !== wrap._sig) {
      const scroller = wrap.querySelector(".table-scroll");
      const keepTop = scroller ? scroller.scrollTop : 0;
      const fresh = buildTable(points);
      wrap.replaceWith(fresh);
      requestAnimationFrame(() => {
        const sc = fresh.querySelector(".table-scroll");
        if (sc) sc.scrollTop = keepTop;
        if (fresh._paint) fresh._paint(true);
      });
      return;
    }
    wrap._rows = rows;
    wrap._points = points;
    wrap._paint(true);
  }
  function statusClass(status) {
    switch (status) {
      case "Alarm": return "st-alarm";
      case "Fault": return "st-fault";
      case "Out of Service": return "st-oos";
      case "Overridden": return "st-override";
      case "Normal": return "st-normal";
      default: return "st-unknown";
    }
  }

  function sparkline(o) {
    const arr = state.history.get(`${o.type}:${o.instance}`);
    if (!arr || arr.length < 2) return '<span class="muted" style="font-size:10px">—</span>';
    const w = 96, h = 22, pad = 2;
    const min = Math.min(...arr), max = Math.max(...arr);
    const span = max - min || 1;
    const step = (w - pad * 2) / (arr.length - 1);
    const pts = arr.map((v, i) => {
      const x = pad + i * step;
      const y = h - pad - ((v - min) / span) * (h - pad * 2);
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    });
    const cls = o.status === "Alarm" ? "alarm" : "";
    return `<svg class="spark" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none"><path class="${cls}" d="M${pts.join(" L")}"/></svg>`;
  }

  /* ------------------------------------------------------------ device info */
  function infoIdentityRows(device) {
    const rows = [
      ["Device instance", device.instance],
      ["Object name", device.name],
      ["Vendor", `${device.vendor}${device.vendor_id ? " (" + device.vendor_id + ")" : ""}`],
      ["Model", device.model],
      ["Firmware", device.firmware],
      ["Application", device.software],
      ["Location", device.location],
      ["System status", device.system_status],
      ["Protocol", `${device.protocol_version || "?"}.${device.protocol_revision || "?"}`],
      ["Max APDU", device.max_apdu],
      ["Segmentation", device.segmentation],
      ["Database rev", device.database_revision],
      ["Transport", device.transport === "mstp" ? "MS/TP" : "BACnet/IP"],
      ["Address", device.transport === "mstp" ? "MAC " + device.mac : `${device.address}:${device.port}`],
    ];
    return rows
      .map(([k, v]) => {
        const value = v === null || v === undefined || v === "" ? "\u2014" : v;
        return `<div class="info-row"><dt>${esc(k)}</dt><dd>${esc(value)}</dd></div>`;
      })
      .join("");
  }

  // Term and value pairs belong in a <dl> (WCAG 1.3.1; axe "dlitem").
  function infoList(rows) {
    return `<dl class="info-list">${rows}</dl>`;
  }

  function infoInventoryRows() {
    const counts = {};
    (state.data.objects || []).forEach((o) => {
      counts[o.type_name] = (counts[o.type_name] || 0) + 1;
    });
    return Object.keys(counts)
      .sort()
      .map((name) => `<div class="info-row"><dt>${esc(name)}</dt><dd>${esc(counts[name])}</dd></div>`)
      .join("");
  }

  function renderDeviceInfo(panel, device) {
    panel.innerHTML = "";
    const grid = el("div", "info-grid");
    const card = el("div", "info-card");
    card.id = "infoIdentity";
    card.innerHTML = "<h3>Device identity</h3>" + infoList(infoIdentityRows(device));
    grid.appendChild(card);

    const card2 = el("div", "info-card");
    card2.id = "infoInventory";
    card2.innerHTML = "<h3>Object inventory</h3>" + infoList(infoInventoryRows());
    grid.appendChild(card2);
    panel.appendChild(grid);

    const note = el("div", "note");
    note.innerHTML =
      "Present values are read with ReadProperty against each object. Commandable " +
      "outputs (AO, BO, BV, MSO, MSV) can be written with WriteProperty at a chosen " +
      "priority 1\u201316; priority 8 is the typical operator level, and relinquishing " +
      "returns the point to its control program.";
    panel.appendChild(note);
  }

  /* Refresh the device-info tab without rebuilding it, so the tab stays put and
   * the panel does not flash on every poll. */
  function syncInfo(panel, device) {
    const identity = $("#infoIdentity");
    if (identity) identity.innerHTML = "<h3>Device identity</h3>" + infoList(infoIdentityRows(device));
    const inventory = $("#infoInventory");
    if (inventory) inventory.innerHTML = "<h3>Object inventory</h3>" + infoList(infoInventoryRows());
  }

  /* A BACnet REAL is a 32-bit float, so 61.97 arrives as 61.970001220703125.
   * The full IEEE-754 tail is noise in a commissioning console; six significant
   * figures is more precision than any field sensor actually has. */
  function rawValue(value) {
    if (typeof value === "number") {
      if (!Number.isFinite(value)) return String(value);
      if (Number.isInteger(value)) return String(value);
      return String(Number(value.toPrecision(6)));
    }
    if (value === null || value === undefined) return "\u2014";
    return JSON.stringify(value);
  }

  function openDrawer(o) {
    settleConfirm("cmd", false);
    state.point = o;
    state.priority = null;
    state.priorityRead = "reading";
    state.priorityError = "";
    state.cmdDirty = false;
    $(".shell").classList.add("drawer-open");
    $("#drawer").hidden = false;
    renderDrawer();
    $$("table.points tbody tr").forEach((tr) => tr.classList.remove("selected"));
    loadPriority(o);
  }

  function closeDrawer() {
    settleConfirm("cmd", false);
    state.point = null;
    state.priority = null;
    state.cmdDirty = false;
    $(".shell").classList.remove("drawer-open");
    const drawer = $("#drawer");
    drawer.hidden = true;
    drawer.innerHTML = "";
  }

  // What a BACnet object type *is*, in one line.  This is a legend for the
  // type, never a guess about the individual point: a controller that reports
  // no description gets an honest "not reported" instead of an invented one.
  // Short tags for the settings grid: three or four words that say what the
  // type is for, sized to sit on one line beside the name.
  const TYPE_TAG = {
    0: "Sensor input",
    1: "Analogue output",
    2: "Setpoint / value",
    3: "Status input",
    4: "Relay output",
    5: "Binary flag",
    6: "Date pattern",
    9: "Alarm routing",
    10: "File storage",
    13: "Multi-state in",
    14: "Multi-state out",
    15: "Alarm recipients",
    16: "Control program",
    17: "Weekly schedule",
    19: "Mode selector",
    20: "Single-value trend",
    25: "Alarm event log",
    27: "Multi trend",
    42: "Network interface",
    45: "Whole-number value",
    46: "High-precision value",
    48: "Unsigned count",
  };

  const TYPE_UNKNOWN_BLURB = "Vendor-specific or uncommon object type";

  function typeBlurb(type) {
    return TYPE_BLURB[type] || TYPE_UNKNOWN_BLURB;
  }

  // ---- point drawer sizing ------------------------------------------------
  // The drawer is a grid column, so resizing it is a matter of moving one CSS
  // variable. Width is remembered per browser and clamped so the table behind
  // it never disappears.
  const DW_KEY = "bacpro.drawer.v1";
  const DW_DEFAULT = 392;

  function drawerWidth() {
    try {
      const v = parseInt(localStorage.getItem(DW_KEY) || "", 10);
      if (v > 0) return v;
    } catch { /* ignore */ }
    return DW_DEFAULT;
  }

  function applyDrawerWidth(width) {
    const shell = $(".shell");
    if (!shell) return DW_DEFAULT;
    const max = Math.max(320, Math.round((window.innerWidth / uiZoom) * 0.72));
    const value = Math.round(Math.min(Math.max(width, 280), max));
    shell.style.setProperty("--dw", value + "px");
    // A focusable separator states its position (WCAG 4.1.2).
    const handle = document.querySelector(".drawer-resize");
    if (handle) {
      handle.setAttribute("aria-valuemin", "280");
      handle.setAttribute("aria-valuemax", String(max));
      handle.setAttribute("aria-valuenow", String(value));
    }
    return value;
  }

  function saveDrawerWidth() {
    const shell = $(".shell");
    const value = parseInt(shell.style.getPropertyValue("--dw"), 10);
    try {
      if (value > 0) localStorage.setItem(DW_KEY, String(value));
    } catch { /* ignore */ }
  }

  function mountDrawerResize(drawer) {
    const handle = el("div", "drawer-resize");
    handle.title = "Drag to resize \u00b7 double-click to reset";
    handle.setAttribute("role", "separator");
    handle.setAttribute("aria-orientation", "vertical");
    handle.setAttribute("aria-label", "Point panel width");
    handle.setAttribute("aria-valuemin", "280");
    handle.setAttribute("aria-valuemax", String(Math.max(320, Math.round((window.innerWidth / uiZoom) * 0.72))));
    handle.setAttribute("aria-valuenow", String(Math.round(drawer.getBoundingClientRect().width / uiZoom) || DW_DEFAULT));
    handle.tabIndex = 0;

    let startX = 0;
    let startW = 0;
    let dragging = false;

    const move = (event) => {
      if (!dragging) return;
      applyDrawerWidth(startW - (event.clientX - startX) / uiZoom);
    };
    const up = () => {
      if (!dragging) return;
      dragging = false;
      document.body.classList.remove("dw-resizing");
      saveDrawerWidth();
      window.removeEventListener("mousemove", move);
      window.removeEventListener("mouseup", up);
    };

    handle.addEventListener("mousedown", (event) => {
      event.preventDefault();
      dragging = true;
      startX = event.clientX;
      startW = drawer.getBoundingClientRect().width / uiZoom;
      document.body.classList.add("dw-resizing");
      window.addEventListener("mousemove", move);
      window.addEventListener("mouseup", up);
    });

    // Double-click restores the stock width.
    handle.addEventListener("dblclick", (event) => {
      event.preventDefault();
      applyDrawerWidth(DW_DEFAULT);
      try { localStorage.removeItem(DW_KEY); } catch { /* ignore */ }
    });

    // Keyboard: left/right nudge by 24 px, Home resets.
    handle.addEventListener("keydown", (event) => {
      const current = drawer.getBoundingClientRect().width / uiZoom;
      if (event.key === "ArrowLeft") {
        event.preventDefault();
        applyDrawerWidth(current + 24);
        saveDrawerWidth();
      } else if (event.key === "ArrowRight") {
        event.preventDefault();
        applyDrawerWidth(current - 24);
        saveDrawerWidth();
      } else if (event.key === "Home") {
        event.preventDefault();
        applyDrawerWidth(DW_DEFAULT);
        try { localStorage.removeItem(DW_KEY); } catch { /* ignore */ }
      }
    });

    drawer.appendChild(handle);
  }

  async function loadPriority(o) {
    if (!state.selected) return;
    if (!COMMANDABLE.has(o.type)) {
      // A Binary Input has no priority array; its state texts come alone.
      if (o.type === 3) loadBinaryTexts(o);
      return;
    }
    // The answer belongs to the point it was asked for.  Taken now, not after
    // the await: by then the operator may have opened another point, or
    // another device whose point has the same type and instance.
    const key = pointKey(o);
    const seq = ++state.prioritySeq;
    const onScreen = () => !!state.point && pointKey(state.point) === key;
    const current = () => seq === state.prioritySeq && onScreen();
    if (onScreen()) {
      state.priorityRead = "reading";
      state.priorityError = "";
    }
    try {
      const params = new URLSearchParams({
        address: state.selected.address,
        object_type: o.type,
        instance: o.instance,
        // Names the controller: behind a router every device shares one IP.
        device: state.selected.instance,
      });
      const data = await api("/api/priority?" + params.toString());
      // Only the latest answer for the point on screen is drawn.  An earlier
      // one (the operator moved on, or asked again) would put another
      // point's commands, or older ones, in this drawer.
      const mine = current();
      if (mine) {
        state.priority = data.priority_array || null;
        state.priorityRead = "read";
      }
      if (data.commandable === true && (o.commandable === false ||
                                        state.noPriorityArray[key])) {
        // The device has a priority array: whatever the list said before,
        // this point takes priority writes and relinquish, never a direct
        // write at no priority.
        delete state.noPriorityArray[key];
        o.commandable = true;
        if (mine && $("#directNote")) renderDrawer();
      }
      if (data.commandable === false) {
        state.noPriorityArray[key] = true;
        o.commandable = false;
        // The drawer was built with a priority array and a Relinquish button:
        // rebuild it as a direct-write panel (typed values are kept).
        if (mine && $("#prioTable")) renderDrawer();
      }
      // The controller's own words for a binary point (Occupied/Unoccupied,
      // Open/Closed), when it defines them.  Kept by point, not on the row
      // object: the live poll replaces the rows every few seconds.
      if (data.active_text || data.inactive_text) {
        state.binaryText[key] = {
          active: data.active_text || "", inactive: data.inactive_text || "" };
        refreshBinaryOptions(o);
      }
      if (mine) syncDrawer();
    } catch (err) {
      if (current()) {
        state.priority = null;
        state.priorityRead = "failed";
        state.priorityError = (err && err.message) || String(err);
        syncDrawer();
      }
      // A binary value without a priority array still has its texts.
      if (o.type === 4 || o.type === 5) loadBinaryTexts(o);
    }
  }

  // One priority slot as the drawer shows it.  An array that has not been
  // read is unknown, not NULL.
  function prioSlotText(v, o) {
    if (state.priorityRead === "reading") return "\u2026";
    if (state.priorityRead !== "read") return "?";
    return formatPriorityValue(v, o);
  }

  function prioUnreadText() {
    if (state.priorityRead === "reading") return "Reading the priority array\u2026";
    if (state.priorityRead !== "read") {
      return `The priority array could not be read (${state.priorityError || "no answer"}). ` +
        "The slots are not known: a higher priority may be holding this point.";
    }
    return "";
  }

  function syncPrioUnread() {
    const box = $("#prioUnread");
    if (!box) return;
    const text = prioUnreadText();
    box.hidden = !text;
    box.className = state.priorityRead === "failed" ? "warn-note prio-unread" : "muted prio-unread";
    const msg = box.querySelector(".prio-unread-text");
    if (msg) msg.textContent = text;
    const retry = box.querySelector("#prioRetry");
    if (retry) retry.hidden = state.priorityRead !== "failed";
  }

  // The controller's own words for a binary point (Proven/No Flow), for an
  // object whose priority-array read does not carry them.
  async function loadBinaryTexts(o) {
    const key = pointKey(o);
    if (!state.selected || state.binaryText[key]) return;
    try {
      const params = new URLSearchParams({
        address: state.selected.address,
        object_type: o.type,
        instance: o.instance,
        device: state.selected.instance,
      });
      const data = await api("/api/binary_texts?" + params.toString());
      if (!(data.active_text || data.inactive_text)) return;
      state.binaryText[key] = { active: data.active_text || "", inactive: data.inactive_text || "" };
      refreshBinaryOptions(o);
      if (state.point && pointKey(state.point) === key) syncDrawer();
    } catch {
      /* labels are a nicety, never an error */
    }
  }

  function renderDrawer() {
    const drawer = $("#drawer");
    const o = state.point;
    if (!o) return;
    // Keep anything the operator has typed: a rebuild must never discard a
    // half-entered command.
    // An open confirmation also pins the form, so the card and the fields
    // underneath it always agree.
    const keep = state.cmdDirty || pendingConfirms.cmd
      ? {
          value: $("#cmdValue") ? $("#cmdValue").value : null,
          priority: $("#cmdPriority") ? $("#cmdPriority").value : null,
        }
      : null;
    const commandable = COMMANDABLE.has(o.type);
    const direct = isDirectWrite(o);
    const activeSlot = state.priority
      ? state.priority.findIndex((v) => v !== null && v !== undefined)
      : -1;

    drawer.innerHTML = "";
    mountDrawerResize(drawer);
    const head = el("div", "drawer-head");
    head.innerHTML =
      `<div class="drawer-top"><span class="obj-badge ${OBJ_BADGE[o.type] ? "obj-" + o.type : "obj-other"}">${esc(OBJ_BADGE[o.type] || o.type)}</span>` +
      `<h2>${esc(o.name)}</h2>` +
      `<button class="icon-btn" id="drawerClose" title="Close">${icon("close")}</button></div>` +
      `<div class="drawer-sub">${esc(o.type_name)} ${esc(o.instance)}` +
      (o.description
        ? " · " + esc(o.description)
        : ' · <span class="drawer-nodesc">no description on device</span>') +
      "</div>" +
      (o.description ? "" :
        `<div class="drawer-typehint">${icon("info")}${esc(typeBlurb(o.type))}</div>`) +
      `<div class="drawer-value"><span class="big" id="drawerBig">${esc(controlDisplay(o).text)}</span>` +
      `<span class="u">${esc(o.units || "")}</span>` +
      `<span class="status-badge ${statusClass(o.status)}" id="drawerStatus" style="margin-left:auto">${esc(o.status)}</span></div>` +
      `<div class="drawer-stale" id="drawerStale"${o.stale ? "" : " hidden"}>${icon("info")}` +
      "Not read in the last poll: this is the last value read.</div>";
    drawer.appendChild(head);
    head.querySelector("#drawerClose").addEventListener("click", closeDrawer);

    const body = el("div", "drawer-body");

    const kv = el("div", "drawer-section");
    const flags = Array.isArray(o.status_flags) ? o.status_flags : [];
    const flagText = flags.length
      ? [
          flags[0] ? "In alarm" : null,
          flags[1] ? "Fault" : null,
          flags[2] ? "Overridden" : null,
          flags[3] ? "Out of service" : null,
        ].filter(Boolean).join(", ") || "All clear"
      : "—";
    kv.innerHTML =
      "<h4>Point detail</h4><dl class='kv'>" +
      `<dt>Description</dt><dd class="${o.description ? "" : "drawer-nodesc"}">` +
      `${esc(o.description || "Not reported by this controller")}</dd>` +
      `<dt>Object</dt><dd>${esc(o.type_name)}</dd>` +
      `<dt>Instance</dt><dd>${esc(o.instance)}</dd>` +
      `<dt>Status flags</dt><dd>${esc(flagText)}</dd>` +
      `<dt>Units</dt><dd>${esc(o.units || "—")}</dd>` +
      `<dt>Commandable</dt><dd>${direct ? "No priority array: writes are direct"
                                         : commandable ? "Yes" : "No"}</dd>` +
      `<dt>Raw value</dt><dd>${esc(rawValue(o.present_value))}</dd>` +
      "</dl>";
    body.appendChild(kv);

    if (direct) {
      body.appendChild(buildCommandPanel(o, -1));
    } else if (commandable) {
      const prio = el("div", "drawer-section");
      prio.innerHTML = "<h4>Priority array</h4>";
      const table = el("table", "prio-table");
      table.id = "prioTable";
      const values = state.priority || new Array(16).fill(null);
      // Two columns of eight.  Sixteen stacked rows push the command controls
      // below the fold, so the operator has to scroll before they can write a
      // point; side by side, the whole panel fits.
      for (let row = 0; row < 8; row += 1) {
        const tr = el("tr");
        [row, row + 8].forEach((slot) => {
          const v = values[slot];
          const active = v !== null && v !== undefined;
          const num = el("td", "prio-num");
          num.textContent = String(slot + 1);
          const val = el("td", "prio-value");
          // Highlight the slot, not the row: with two columns a row holds two
          // independent priorities, and shading both would imply they share a
          // value.
          const known = state.priorityRead === "read";
          val.classList.add(!known ? "prio-unknown" : active ? "active" : "prio-null");
          val.textContent = prioSlotText(v, o);
          tr.appendChild(num);
          tr.appendChild(val);
        });
        table.appendChild(tr);
      }
      prio.appendChild(table);
      const unread = el("div", "muted prio-unread");
      unread.id = "prioUnread";
      unread.setAttribute("role", "status");
      unread.innerHTML = '<span class="prio-unread-text"></span> ' +
        '<button type="button" class="btn tiny" id="prioRetry" hidden>Retry</button>';
      unread.querySelector("#prioRetry").addEventListener("click", () => {
        state.priorityRead = "reading";
        state.priorityError = "";
        syncDrawer();
        loadPriority(o);
      });
      prio.appendChild(unread);
      if (activeSlot >= 0) {
        const note = el("div", "muted");
        note.id = "prioNote";
        note.style.cssText = "font-size:10.5px;margin-top:6px";
        note.textContent = prioNoteText(o, activeSlot);
        prio.appendChild(note);
      }
      body.appendChild(prio);

      body.appendChild(buildCommandPanel(o, activeSlot));
    } else {
      const note = el("div", "warn-note");
      note.textContent =
        "This object type is not commandable. Inputs and read-only objects cannot " +
        "be written with WriteProperty; command the controller's output instead.";
      body.appendChild(note);
    }

    drawer.appendChild(body);
    syncPrioUnread();

    if (keep) {
      const valueInput = $("#cmdValue");
      const priorityInput = $("#cmdPriority");
      if (valueInput && keep.value !== null) valueInput.value = keep.value;
      if (priorityInput && keep.priority !== null) priorityInput.value = keep.priority;
      markCommandDirty();
    }
    mountConfirm("cmd");
  }

  // Refresh the live parts of the drawer without touching the command form.
  function syncDrawer() {
    const o = state.point;
    if (!o) return;
    const big = $("#drawerBig");
    if (big) big.textContent = controlDisplay(o).text;
    const staleNote = $("#drawerStale");
    if (staleNote) staleNote.hidden = !o.stale;
    const badge = $("#drawerStatus");
    if (badge) {
      badge.textContent = o.status;
      badge.className = "status-badge " + statusClass(o.status);
    }
    const table = $("#prioTable");
    if (table) {
      const values = state.priority || new Array(16).fill(null);
      const rows = table.querySelectorAll("tr");
      // Two priorities per row: cells are [num, value, num, value].
      for (let row = 0; row < 8 && row < rows.length; row += 1) {
        const cells = rows[row].children;
        [0, 8].forEach((offset, column) => {
          const v = values[row + offset];
          const active = v !== null && v !== undefined;
          const cell = cells[column * 2 + 1];
          if (!cell) return;
          const known = state.priorityRead === "read";
          cell.textContent = prioSlotText(v, o);
          cell.classList.toggle("active", known && active);
          cell.classList.toggle("prio-null", known && !active);
          cell.classList.toggle("prio-unknown", !known);
        });
      }
      syncPrioUnread();
      const note = $("#prioNote");
      if (note) {
        const slot = values.findIndex((v) => v !== null && v !== undefined);
        note.hidden = slot < 0;
        if (slot >= 0) note.textContent = prioNoteText(o, slot);
      }
    }
  }

  /* The drawer's main value is Present_Value as the device reports it.  It
   * used to be the value in the highest occupied priority slot, which is what
   * the point is commanded to, not what it is: a point in hand at the panel
   * (Overridden), or one the device clamps, showed a value the device did not
   * have.  The priority table and its note show the command. */
  function controlDisplay(o) {
    const texts = binaryTexts(o);
    if ((o.type === 3 || o.type === 4 || o.type === 5) && typeof o.present_value === "number" &&
        (texts.active || texts.inactive)) {
      return { text: binaryLabel(o, o.present_value), slot: -1 };
    }
    return { text: valueText(o), slot: -1 };
  }

  function prioNoteText(o, slot) {
    const flags = Array.isArray(o.status_flags) ? o.status_flags : [];
    if (flags[2]) {
      return `Priority ${slot + 1} is the highest command, but the device reports the ` +
        "point overridden: its present value does not follow the priority array.";
    }
    return `Currently driven from priority ${slot + 1}.`;
  }

  function formatPriorityValue(value, o) {
    if (value === null || value === undefined) return "NULL";
    if (typeof value === "number") {
      if (o.type === 3 || o.type === 4 || o.type === 5) return binaryLabel(o, value);
      if (o.state_text && o.state_text[value - 1]) return o.state_text[value - 1];
      return Number.isInteger(value) ? String(value) : value.toFixed(2);
    }
    if (typeof value === "boolean") return binaryLabel(o, value);
    return String(value);
  }

  function pointKey(o) {
    return `${state.selected ? state.selected.instance : ""}/${o.type}:${o.instance}`;
  }

  // An Analog, Binary or Multi-state Value without a Priority_Array: a write
  // replaces its value directly, ignores any priority and cannot be
  // relinquished.  The server learns it from the device and refuses a
  // priority write or a relinquish until the operator confirms a direct write.
  function isDirectWrite(o) {
    return COMMANDABLE.has(o.type) &&
      (state.noPriorityArray[pointKey(o)] === true || o.commandable === false);
  }

  // The drawer's texts for a binary point: read when it opened, or carried
  // on the row by the point list (Phase 5 item 7).
  function binaryTexts(o) {
    const row = o.binary_text || {};
    return state.binaryText[pointKey(o)] ||
      { active: row.active || "", inactive: row.inactive || "" };
  }

  function binaryLabel(o, value) {
    const text = value ? binaryTexts(o).active : binaryTexts(o).inactive;
    const word = value ? "Active" : "Inactive";
    return text && text.toLowerCase() !== word.toLowerCase() ? `${word} (${text})` : word;
  }

  function binaryOptions(o) {
    const t = binaryTexts(o);
    return [[1, t.active ? `Active \u2014 ${t.active}` : "Active / On"],
            [0, t.inactive ? `Inactive \u2014 ${t.inactive}` : "Inactive / Off"]];
  }

  // Relabel the command select in place once the texts arrive; the drawer is
  // not rebuilt for this, so a half-entered command is never lost.
  function refreshBinaryOptions(o) {
    const select = $("#cmdValue");
    if (!select || !state.point || pointKey(state.point) !== pointKey(o)) return;
    if (!(o.type === 4 || o.type === 5)) return;
    binaryOptions(o).forEach(([value, label]) => {
      const option = select.querySelector(`option[value="${value}"]`);
      if (option) option.textContent = label;
    });
  }

  function buildCommandPanel(o) {
    const section = el("div", "drawer-section");
    section.innerHTML = "<h4>Command / manual override</h4>";
    const form = el("div", "command");

    let valueControl;
    if (o.type === 3 || o.type === 4 || o.type === 5) {
      valueControl =
        '<select id="cmdValue">' +
        binaryOptions(o).map(([v, label]) => `<option value="${v}">${esc(label)}</option>`).join("") +
        "</select>";
    } else if ((o.type === 14 || o.type === 19) && Array.isArray(o.state_text) && o.state_text.length) {
      // MSO as well as MSV: a Multi-state Output was offered a bare number box.
      valueControl =
        '<select id="cmdValue">' +
        o.state_text
          .map((t, i) => `<option value="${i + 1}">${esc(i + 1)} — ${esc(t)}</option>`)
          .join("") +
        "</select>";
    } else if (INTEGER_TYPES.has(o.type)) {
      // A whole number, started from the device's own digits: a JSON number
      // past 2**53 is rounded by the browser, and writing that back unchanged
      // would send a different value.
      const shown = String(o.present_value_display || "");
      const current = /^-?\d+$/.test(shown) ? shown
        : (Number.isInteger(o.present_value) ? String(o.present_value) : "");
      valueControl =
        `<input id="cmdValue" type="number" step="1"${o.type === 48 ? ' min="0"' : ""} ` +
        `value="${esc(current)}" placeholder="whole number">`;
    } else {
      // The value itself, to the precision its datatype has (REAL: 7 digits,
      // Double: all): two decimals offered 0.00 for 0.004, so pressing Write
      // on an untouched box changed the point.
      const current = typeof o.present_value !== "number" ? ""
        : o.type === 46 ? String(o.present_value)
          : String(Number(o.present_value.toPrecision(7)));
      valueControl =
        `<input id="cmdValue" type="number" step="any" value="${esc(current)}" placeholder="value">`;
    }

    if (isDirectWrite(o)) {
      section.querySelector("h4").textContent = "Command (direct write)";
      form.innerHTML =
        `<div class="row"><label>Value${valueControl}</label></div>` +
        '<div class="command-actions">' +
        `<button class="btn primary" id="cmdWrite">${icon("bolt")} Write</button></div>` +
        '<div class="confirm-slot" data-confirm-slot="cmd"></div>' +
        '<div class="cmd-hold" id="cmdHold" hidden>Holding your entered value — live ' +
        'polling will not overwrite it. <button class="link-btn" id="cmdReset">use live value</button></div>' +
        '<div class="warn-note" id="directNote">This point has no priority array. A write ' +
        "replaces its value directly and the device keeps it until someone writes " +
        "another value: there is no priority and nothing to relinquish.</div>";
    } else {
    form.innerHTML =
      `<div class="row"><label>Value${valueControl}</label>` +
      `<label>Priority<select id="cmdPriority">` +
      Array.from({ length: 16 }, (_, i) => {
        const p = i + 1;
        const sel = p === Number(cfg("write_priority")) ? " selected" : "";
        // Priority 6 is the device's own minimum on/off slot (135 clause
        // 19.2): shown so the list is complete, never selectable.
        if (p === 6) return '<option value="6" disabled>6 — minimum on/off (reserved)</option>';
        const label = p === 8 ? "8 — operator" : String(p);
        return `<option value="${p}"${sel}>${label}</option>`;
      }).join("") +
      "</select></label></div>" +
      '<div class="command-actions">' +
      `<button class="btn primary" id="cmdWrite">${icon("bolt")} Write</button>` +
      `<button class="btn" id="cmdRelinquish">Relinquish</button></div>` +
      '<div class="confirm-slot" data-confirm-slot="cmd"></div>' +
      '<div class="cmd-hold" id="cmdHold" hidden>Holding your entered value — live ' +
      'polling will not overwrite it. <button class="link-btn" id="cmdReset">use live value</button></div>' +
      '<div class="warn-note">Writes go to the live device. Priority 8 is the normal ' +
      "operator level; 1–2 override safety logic; 6 is reserved for the device. " +
      "Relinquish writes NULL to release the slot and return the point to automatic " +
      "control. bacpro only ever releases priorities it wrote itself.</div>";
    }
    section.appendChild(form);

    form.querySelector("#cmdWrite").addEventListener("click", () => submitWrite(o, false));
    const relinquishBtn = form.querySelector("#cmdRelinquish");
    if (relinquishBtn) relinquishBtn.addEventListener("click", () => submitWrite(o, true));

    // Any edit marks the field as operator-owned so polling leaves it alone.
    const valueInput = form.querySelector("#cmdValue");
    if (valueInput) {
      const onEdit = () => {
        state.cmdDirty = true;
        markCommandDirty();
      };
      valueInput.addEventListener("input", onEdit);
      valueInput.addEventListener("change", onEdit);
    }
    const resetBtn = form.querySelector("#cmdReset");
    if (resetBtn) {
      resetBtn.addEventListener("click", () => {
        state.cmdDirty = false;
        renderDrawer();
      });
    }
    if (state.cmdDirty) markCommandDirty();
    return section;
  }

  function markCommandDirty() {
    const hint = $("#cmdHold");
    if (hint) hint.hidden = !state.cmdDirty;
  }

  /* ------------------------------------------------------------------
   * Inline confirmation card.
   *
   * Every write and relinquish is confirmed in a card that opens directly
   * below the buttons that asked for it, instead of a browser pop-up.  The
   * card names the full target, nothing is sent until its confirm button is
   * pressed, and Cancel / Esc / navigating away all resolve to "no".  The
   * request lives in pendingConfirms so a re-render (live polling repaints
   * the drawer and the Modbus view) re-mounts the same card rather than
   * losing it, and the form controls stay locked while it is open so what
   * the card shows is exactly what will be sent.
   * ------------------------------------------------------------------ */
  const pendingConfirms = {};

  function askConfirm(slot, opts) {
    settleConfirm(slot, false);
    return new Promise((resolve) => {
      pendingConfirms[slot] = { opts, resolve, el: null, acked: false };
      mountConfirm(slot);
    });
  }

  function settleConfirm(slot, ok) {
    const p = pendingConfirms[slot];
    if (!p) return;
    delete pendingConfirms[slot];
    if (p.el) p.el.remove();
    for (const sel of p.opts.lock || []) {
      const node = document.querySelector(sel);
      // Only re-enable what the card disabled (a field that was already
      // disabled, e.g. Format for coils, stays disabled).
      if (node && node.dataset.confirmLock === "1") node.disabled = false;
      if (node) delete node.dataset.confirmLock;
    }
    p.resolve(ok);
  }

  function mountConfirm(slot) {
    const p = pendingConfirms[slot];
    if (!p) return;
    const host = document.querySelector(`[data-confirm-slot="${slot}"]`);
    if (!host) {
      // The view that asked is gone: the answer is no.
      settleConfirm(slot, false);
      return;
    }
    for (const sel of p.opts.lock || []) {
      const node = document.querySelector(sel);
      if (node && !node.dataset.confirmLock) {
        node.dataset.confirmLock = node.disabled ? "was" : "1";
        node.disabled = true;
      }
    }
    if (p.el && host.contains(p.el)) return;
    const o = p.opts;
    const card = el("div", `confirm-card${o.tone ? " " + o.tone : ""}`);
    card.setAttribute("role", "alertdialog");
    card.setAttribute("aria-label", o.title);
    card.innerHTML =
      `<div class="confirm-head">${icon(o.tone === "danger" ? "bell" : "bolt")}` +
      `<span>${esc(o.title)}</span></div>` +
      '<dl class="confirm-rows">' +
      o.rows.map(([k, v, cls]) =>
        `<dt>${esc(k)}</dt><dd${cls ? ` class="${cls}"` : ""}>${esc(v)}</dd>`).join("") +
      "</dl>" +
      (o.note ? `<div class="confirm-note">${esc(o.note)}</div>` : "") +
      (o.ack ? `<label class="confirm-ack"><input type="checkbox" class="confirm-ack-box"${p.acked ? " checked" : ""}> ${esc(o.ack)}</label>` : "") +
      '<div class="confirm-actions">' +
      '<button type="button" class="btn confirm-cancel">Cancel</button>' +
      `<button type="button" class="btn ${o.tone === "danger" ? "danger" : "primary"} confirm-ok"` +
      `${o.ack && !p.acked ? " disabled" : ""}>${esc(o.confirmLabel)}</button></div>`;
    const ok = card.querySelector(".confirm-ok");
    card.querySelector(".confirm-cancel").addEventListener("click", () => settleConfirm(slot, false));
    ok.addEventListener("click", () => settleConfirm(slot, true));
    const box = card.querySelector(".confirm-ack-box");
    if (box) box.addEventListener("change", () => { p.acked = box.checked; ok.disabled = !box.checked; });
    card.addEventListener("keydown", (e) => {
      if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); settleConfirm(slot, false); }
    });
    host.innerHTML = "";
    host.appendChild(card);
    p.el = card;
    // Focus Cancel, not confirm: a stray Enter must never send a command.
    card.querySelector(".confirm-cancel").focus({ preventScroll: true });
    card.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }

  /** Re-mount (or cancel, if their view has gone) every open confirmation. */
  function syncConfirms() {
    Object.keys(pendingConfirms).forEach(mountConfirm);
  }

  // The server's rules for a typed value (bacnet/encoding.write_value_problem),
  // checked before the confirmation so a value that cannot be sent is never
  // offered.  Integers stay text (BigInt for the range), never a float.
  const INT_RANGE = { 45: [-(2n ** 31n), 2n ** 31n - 1n], 48: [0n, 2n ** 32n - 1n] };
  function valueProblem(type, raw) {
    const text = String(raw).trim();
    if (INTEGER_TYPES.has(type)) {
      const m = /^([+-]?\d+)(?:\.0*)?$/.exec(text);
      if (!m) return `Integer values must be a whole number, got "${text}"`;
      const n = BigInt(m[1]);
      if (type === 48 && n < 0n) return "Positive integer values cannot be negative";
      const [low, high] = INT_RANGE[type];
      if (n < low || n > high) {
        return `${type === 45 ? "Integer Value" : "Positive Integer Value"} writes are ` +
          `limited to ${low}..${high} (32 bits): a controller may not hold a wider value as sent`;
      }
      return null;
    }
    if (type === 46) {
      const n = Number(text);
      if (text === "" || !Number.isFinite(n)) {
        return "Large analog values must be a finite number (no NaN or infinity)";
      }
    }
    return null;
  }

  async function submitWrite(o, relinquish) {
    if (!state.selected) return;
    // One write at a time: a double-click or a key repeat must never send the
    // same command twice.
    if (state.writeInFlight) return;
    state.writeInFlight = true;
    try {
      await submitWriteOnce(o, relinquish);
    } finally {
      state.writeInFlight = false;
    }
  }

  // Before a confirmation names a point from a list that has not been checked:
  // read its name and state labels again.  False (nothing is written) when
  // they differ, so that the operator looks at the point again, or when they
  // could not be read.
  async function pointIsAsListed(o) {
    let live;
    try {
      live = (await postJson("/api/point/check", {
        address: state.selected.address,
        device_instance: state.selected.instance,
        object_type: o.type,
        instance: o.instance,
      })).point;
    } catch (err) {
      toast(`${o.name} could not be checked against the controller, so nothing was written: ` +
            err.message, "error", 9000);
      return false;
    }
    // Compared with what is on screen, not with the server's list: that may
    // have been corrected since this row was drawn.
    const fields = ["name", "description", "state_text", "binary_text"];
    const same = (a, b) => JSON.stringify(a || null) === JSON.stringify(b || null);
    if (fields.every((f) => same(o[f], live[f]))) return true;
    const old = o.name;
    const row = findObject(o.type, o.instance) || o;
    fields.forEach((f) => { row[f] = live[f]; o[f] = live[f]; });
    renderMain();
    if (state.point && state.point.type === o.type && state.point.instance === o.instance) {
      openDrawer(row);
    }
    toast(old === live.name
      ? `The labels of ${old} have changed on the controller. Nothing was written: check the ` +
        "point, then write again."
      : `The controller now calls this point ${live.name}, not ${old}. Nothing was written: ` +
        "check that it is the one you want, then write again.", "warn", 12000);
    return false;
  }

  async function submitWriteOnce(o, relinquish) {
    const direct = isDirectWrite(o);
    if (direct && relinquish) {
      toast("This point has no priority array: there is nothing to relinquish", "error");
      return;
    }
    const priority = direct ? null : Number($("#cmdPriority").value);
    let value = null;
    if (!relinquish) {
      const raw = $("#cmdValue").value;
      if (raw === "" || raw === null) {
        toast("Enter a value to write", "error");
        return;
      }
      value = raw;
      const problem = valueProblem(o.type, raw);
      if (problem) {
        toast(problem + ". Nothing was written.", "error");
        return;
      }
      if (o.type === 3 || o.type === 4 || o.type === 5) value = raw === "1" || raw === "true";
      else if (o.type === 19) value = Number(raw);
      else if (o.type === 0 || o.type === 1 || o.type === 2) value = Number(raw);
    }
    if (listUnchecked() && !(await pointIsAsListed(o))) return;
    // The confirmation is not optional: a write changes real plant.  It names
    // everything the operator needs to catch a wrong target -- controller,
    // instance, address, object, point, value and priority.
    const sel = state.selected;
    const objLabel = `${o.type_name || "object type " + o.type} ${o.instance}`;
    const lock = ["#cmdWrite", "#cmdRelinquish", "#cmdValue", "#cmdPriority"];
    const rows = [
      ["Device", `${sel.device.name || "device"} · instance ${sel.instance}`],
      ["Address", String(sel.address), "mono"],
      ["Point", `${o.name}`],
      ["Object", objLabel],
    ];
    let confirmed;
    if (relinquish) {
      const occupied = (state.priority || [])
        .map((v, i) => (v !== null && v !== undefined ? i + 1 : null))
        .filter((p) => p !== null);
      // Exactly what the server will release: the chosen slot, plus (with
      // "relinquish all") the lower slots bacpro itself wrote this session.
      // Never another system's command, whatever the array shows.
      const owned = (o.written && Array.isArray(o.written.priorities)) ? o.written.priorities : [];
      const slots = cfg("write_relinquish_all") === true
        ? [...new Set([priority, ...owned.filter((p) => p >= priority)])].sort((a, b) => a - b)
        : [priority];
      const others = occupied.filter((p) => !slots.includes(p));
      const slotText = slots.map((p) => "P" + p).join(", ");
      confirmed = await askConfirm("cmd", {
        title: "Confirm relinquish",
        rows: rows.concat([["Release", `${slotText} (write NULL)`, "strong"]].concat(
          state.priorityRead !== "read"
            ? [["Other slots", "Not known: the priority array was not read"]]
            : others.length ? [["Left in place", others.map((p) => "P" + p).join(", ") +
                                " (not written by bacpro)"]] : [])),
        note: "The point returns to the next active priority or its relinquish default.",
        confirmLabel: "Relinquish",
        lock,
      });
    } else {
      const shown = formatPriorityValue(value, o);
      // Show the raw value too only when the display form differs from it
      // (e.g. a state name or a rounded number), never "3.30 (3.3)".
      const same = String(shown) === String(value) || (typeof value === "number" && Number(shown) === value);
      // A middle dot, not brackets: a binary label already carries its own
      // ("Inactive (Stop)"), and "Inactive (Stop) (false)" reads as a typo.
      const valueText = `${shown}${same ? "" : ` \u00b7 ${value}`}`;
      confirmed = await askConfirm("cmd", {
        title: direct ? "Confirm direct write" : "Confirm write",
        rows: rows.concat([["Value", valueText, "strong"],
                           direct
                             ? ["Priority", "None — no priority array (direct write)", "strong"]
                             : ["Priority", `${priority}${priority === 8 ? " — operator" : ""}`, "strong"]]
          .concat(!direct && state.priorityRead !== "read"
            ? [["Priority array", "Not read: a higher priority may be holding this point"]] : [])),
        note: direct
          ? "This writes to the live device. The point has no priority array: the value " +
            "replaces the current one and stays until someone writes another. It cannot " +
            "be relinquished."
          : "This writes to the live device.",
        confirmLabel: "Write",
        lock,
      });
    }
    if (!confirmed) return;
    // ASHRAE 135 Table 19-1: 1-2 are life-safety slots.  Always a second,
    // explicit step, and the server refuses without it.
    const lifeSafety = !direct && priority <= 2;
    if (lifeSafety && !(await askConfirm("cmd", {
      title: `Priority ${priority} is a life-safety level`,
      tone: "danger",
      rows: [["Point", `${o.name} [${objLabel}]`],
             ["Device", `${sel.device.name || "device"} · instance ${sel.instance}`],
             ["Action", relinquish ? `Release P${priority}` : `Write at P${priority}`, "strong"]],
      note: `${relinquish ? "Releasing" : "Writing"} this slot overrides fire / smoke control.`,
      ack: "This is a life-safety action agreed with the site",
      confirmLabel: relinquish ? "Release" : "Write",
      lock,
    }))) return;
    const btn = $("#cmdWrite");
    const relBtn = $("#cmdRelinquish");
    btn.disabled = true;
    if (relBtn) relBtn.disabled = true;
    const original = btn.innerHTML;
    btn.innerHTML = '<span class="spinner"></span> Writing';
    try {
      const payload = {
        address: state.selected.address,
        object_type: o.type,
        instance: o.instance,
        property: 85,
        value,
        priority,
        relinquish,
        // Relinquish clears every priority that is actually driving the point,
        // not just the one selected in the box (unless the operator turned
        // that behaviour off in Settings).
        relinquish_all: relinquish && cfg("write_relinquish_all") === true,
        confirm_life_safety: lifeSafety,
        confirm_no_priority_array: direct,
        point_name: o.name,
        device_name: state.selected.device.name,
        device_instance: state.selected.instance,
      };
      const res = await postJson("/api/write", payload);
      // A poll that was already in flight when the write landed would paint
      // the pre-write value over the one we are about to show.  Bump the
      // sequence so that reply is discarded.
      loadSeq++;
      const cleared = res.audit && res.audit.priorities_cleared;
      let said = relinquish
        ? `Relinquished ${o.name}${cleared && cleared.length ? ` (P${cleared.join(", P")})` : " on all priorities"}`
        : direct ? `Wrote ${value} to ${o.name} (direct: no priority array)`
          : `Wrote ${value} to ${o.name} @ P${priority}`;
      // Which priority is in control now, from the array read back with the
      // value: a write held off by a higher priority must not read as done.
      const nowShown = res.present_value !== undefined && res.present_value !== null
        ? formatDisplay(o, res.present_value) : null;
      const active = res.active_priority;
      let held = false;
      if (!relinquish && !direct && active && active < priority) {
        held = true;
        said += `, but P${active} is in control` +
          (nowShown !== null ? `: the present value is ${nowShown}` : "");
      } else if (relinquish && Array.isArray(res.priority_array)) {
        said += active
          ? `; P${active} is now in control` + (nowShown !== null ? ` (${nowShown})` : "")
          : "; no priority commands it now (relinquish default" +
            (nowShown !== null ? `, ${nowShown}` : "") + ")";
      }
      toast(said, held ? "warn" : "info", held ? 9000 : undefined);
      // The server says which priorities bacpro now holds on this point
      // (none after a relinquish of all of them).
      o.written = res.written || null;
      if (res.present_value !== undefined && res.present_value !== null) {
        o.present_value = res.present_value;
        o.present_value_display = formatDisplay(o, res.present_value);
      }
      if (res.status_flags) o.status_flags = res.status_flags;
      if (res.status) o.status = res.status;
      const fresh = findObject(o.type, o.instance);
      if (fresh && res.present_value !== undefined) {
        fresh.present_value = o.present_value;
        fresh.present_value_display = o.present_value_display;
        fresh.status = o.status;
        fresh.written = o.written;
      }
      state.cmdDirty = false;
      await loadPriority(o);
      renderDrawer();
      renderMain();
      loadAudit();
    } catch (err) {
      if (err.body && err.body.no_priority_array) {
        // The device has no priority array (learnt only now): show the
        // direct-write panel; nothing was sent.
        state.noPriorityArray[pointKey(o)] = true;
        o.commandable = false;
        state.priority = null;
        renderDrawer();
      }
      const lost = err.body && err.body.audit && err.body.audit.outcome === "unconfirmed";
      if (lost) {
        // The reply was lost: the device may have carried it out.  Show what
        // bacpro may now hold, and read the priority array again.
        o.written = err.body.written || null;
        const fresh = findObject(o.type, o.instance);
        if (fresh) fresh.written = o.written;
        loadSeq++;                 // a poll begun before the write is out of date
        renderMain();
        if (state.point && pointKey(state.point) === pointKey(o)) loadPriority(state.point);
      }
      toast(err.message, lost ? "warn" : "error", lost ? 12000 : undefined);
      loadAudit();
    } finally {
      btn.disabled = false;
      if (relBtn) relBtn.disabled = false;
      btn.innerHTML = original;
    }
  }

  /* The display text for a value the write reply carried, as the server
   * would format it on the next poll (multi-state outputs included: they
   * showed the bare number until then). */
  function formatDisplay(o, value) {
    if (value === null || value === undefined) return "—";
    if (o.type === 3 || o.type === 4 || o.type === 5) {
      // As the server's format_value: the controller's word next to On/Off.
      const word = value ? "On" : "Off";
      const text = binaryTexts(o)[value ? "active" : "inactive"];
      const plain = [word.toLowerCase(), value ? "active" : "inactive"];
      return text && !plain.includes(text.toLowerCase()) ? `${word} (${text})` : word;
    }
    if ((o.type === 13 || o.type === 14 || o.type === 19) && o.state_text &&
        o.state_text[value - 1]) return o.state_text[value - 1];
    if (ANALOG.has(o.type)) {
      const text = analogText(value);
      return text === null ? String(value) : text;
    }
    return String(value);
  }

  /* ----------------------------------------------------------------- alarms */
  function collectAlarms() {
    const objects = (state.data && state.data.objects) || [];
    return objects.filter((o) => o.status === "Alarm" || o.status === "Fault");
  }

  function updateAlarmBanner() {
    // The top banner is gone: alarms live in the rail badge and the Alarms
    // view, where they belong.  This keeps the badge count in step.
    const count = collectAlarms().length;
    const railBadge = $("#railAlarmCount");
    if (railBadge) {
      railBadge.hidden = count === 0;
      railBadge.textContent = count;
    }
  }

  function renderAlarmsView() {
    const main = $("#main");
    const alarms = collectAlarms();
    main.innerHTML = "";
    const head = el("div", "device-header");
    head.innerHTML =
      '<div class="device-title"><h1>Alarms &amp; faults</h1>' +
      `<div class="chips"><span class="chip ${alarms.length ? "red" : "ok"}">${alarms.length} active</span>` +
      `<span class="chip">${state.selected ? esc(state.selected.device.name) : "No device"}</span></div></div>`;
    main.appendChild(head);

    if (!state.selected) {
      main.appendChild(
        el("div", "note", "Select a device first to review its alarm state.")
      );
      return;
    }
    if (!alarms.length) {
      main.appendChild(
        el("div", "note", "No active alarms or faults reported by status-flags on this device.")
      );
      return;
    }
    // Each alarm opens its point in the controller view, drawer and all, so
    // the operator goes from "what is wrong" to the priority array in a click.
    const list = el("div", "audit-list");
    alarms.forEach((alarm) => {
      const row = el("button", "audit-row alarm-row");
      row.type = "button";
      row.title = "Open this point";
      const badge = OBJ_BADGE[alarm.type] || String(alarm.type);
      const objClass = OBJ_BADGE[alarm.type] ? `obj-${alarm.type}` : "obj-other";
      row.innerHTML =
        `<span><span class="obj-badge ${objClass}">${esc(badge)}</span></span>` +
        `<div><div class="audit-main"><b>${esc(alarm.name)}</b> \u00b7 ` +
        `${esc(alarm.type_name)} ${esc(alarm.instance)}</div>` +
        `<div class="audit-sub">${esc(alarm.description || "No description")} \u00b7 ` +
        `present value ${esc(valueText(alarm))}</div></div>` +
        `<span class="status-badge ${statusClass(alarm.status)}">${esc(alarm.status)}</span>`;
      row.addEventListener("click", () => {
        setView("devices");
        const o = findObject(alarm.type, alarm.instance);
        if (o) openDrawer(o);
      });
      list.appendChild(row);
    });
    main.appendChild(list);
  }

  /* ------------------------------------------------------------------ audit */
  async function loadAudit() {
    try {
      const data = await api("/api/audit");
      state.audit = data.entries || [];
      state.auditUnsaved = Number(data.unsaved) || 0;
      state.auditDiskError = data.disk_error || "";
      state.auditError = "";
      state.auditRead = true;
      if (state.view === "commissioning") renderAuditView();
    } catch (err) {
      // Not "No commands issued yet": that is a claim about the plant, and
      // without the log nobody knows.
      state.auditError = (err && err.message) || String(err);
      if (state.view === "commissioning") renderAuditView();
    }
  }

  // The log survives a restart, so an entry may be from another day: give it
  // its date then, or "10:42" from last week reads as this morning.
  function auditStamp(entry) {
    const secs = typeof entry.timestamp === "number" ? entry.timestamp
      : typeof entry.time === "number" ? entry.time : null;
    if (secs === null) return entry.time || "";
    const when = new Date(secs * 1000);
    return when.toDateString() === new Date().toDateString()
      ? when.toLocaleTimeString()
      : when.toLocaleDateString() + " " + when.toLocaleTimeString();
  }

  // The outcome the CSV export gives an entry (audit_log._row): its own
  // outcome, else failed when it carries an error or ok: false.
  function auditOutcome(entry) {
    if (entry.outcome) return String(entry.outcome);
    return entry.error || entry.ok === false ? "failed" : "ok";
  }

  // [name, what was done, detail parts] for one Command log entry.
  function auditDescription(entry) {
    const action = String(entry.action || entry.type || "");
    switch (action) {
      case "write":
      case "relinquish": {
        const value = action === "relinquish" ? "RELINQUISH" : JSON.stringify(entry.value);
        return [entry.point || entry.object || "Point",
          `${action} ${value}` + (entry.priority ? ` @ P${entry.priority}` : ""),
          [entry.device, entry.address, entry.object]];
      }
      case "modbus-write":
        return ["Modbus", `write ${(entry.values || []).join(", ")} @ ${entry.address}`,
          [entry.target, `unit ${entry.unit}`, entry.kind]];
      case "modbus-connect":
        return ["Modbus", "connect",
          [entry.target, entry.unit === undefined || entry.unit === null ? "" : `unit ${entry.unit}`]];
      case "modbus-detect":
        return ["Modbus", "line search", [entry.target, entry.result]];
      case "settings": {
        const changed = Array.isArray(entry.changed) ? entry.changed : [];
        return ["Settings changed", changed.length ? changed.join(", ") : "nothing changed", []];
      }
      case "settings-reset":
        return ["Settings reset", "back to the defaults", []];
      case "cache-clear":
        return ["Cache cleared", entry.what || "",
          [entry.removed === undefined ? "" : `${entry.removed} removed`]];
      case "bbmd-register":
        return ["BBMD registration", entry.target || "",
          [entry.ttl ? `TTL ${entry.ttl} s` : "", entry.automatic ? "automatic" : "", entry.message]];
      case "bbmd-unregister":
        return ["BBMD unregistration", entry.target || "", [entry.message]];
      case "mstp-connect":
        return ["MS/TP connected", entry.port || "",
          [entry.baud ? `${entry.baud} baud` : "",
            entry.mac === undefined ? "" : `MAC ${entry.mac}`,
            entry.max_master === undefined ? "" : `Max_Master ${entry.max_master}`,
            entry.adapter]];
      case "adapter-check":
        return ["Adapter check", entry.port || "",
          [entry.adapter, entry.verdict ? `verdict ${entry.verdict}` : ""]];
      default:
        return [action || "Command", "", [entry.target, entry.message]];
    }
  }

  function renderAuditView() {
    const main = $("#main");
    main.innerHTML = "";
    const head = el("div", "device-header");
    const ok = state.audit.filter((e) => auditOutcome(e) === "ok").length;
    const failed = state.audit.filter((e) => auditOutcome(e) === "failed").length;
    const unsure = state.audit.filter((e) => auditOutcome(e) === "unconfirmed").length;
    head.innerHTML =
      '<div class="device-title"><h1>Command log</h1>' +
      (state.auditRead
        ? `<div class="chips"><span class="chip">${plural(state.audit.length, "operation")}</span>` +
          `<span class="chip ok">${ok} ok</span>` +
          (unsure ? `<span class="chip amber">${unsure} unconfirmed</span>` : "") +
          `<span class="chip red">${failed} failed</span></div>`
        : "") +
      "</div>" +
      '<div class="header-actions">' +
      `<a class="btn" id="auditExport" href="/api/audit/export" download>${icon("download")} Export CSV</a>` +
      `<button class="btn" id="auditRefresh">${icon("refresh")} Refresh</button></div>`;
    main.appendChild(head);
    head.querySelector("#auditRefresh").addEventListener("click", loadAudit);
    if (state.auditError) {
      const warn = el("div", "warn-note audit-unread");
      warn.setAttribute("role", "status");
      warn.appendChild(document.createTextNode(
        `The command log could not be read from bacpro (${state.auditError}). ` +
        (state.auditRead ? "What is listed here may be out of date. "
                         : "Nothing is listed until it can be read. ")));
      const retry = el("button", "btn tiny");
      retry.type = "button";
      retry.id = "auditRetry";
      retry.textContent = "Retry";
      retry.addEventListener("click", loadAudit);
      warn.appendChild(retry);
      main.appendChild(warn);
    }
    if (state.auditUnsaved > 0) {
      // The disk refused these entries: they are not on record yet.
      const n = state.auditUnsaved;
      const warn = el("div", "warn-note audit-unsaved",
        `${n} ${n === 1 ? "entry" : "entries"} could not be saved to the log file` +
        (state.auditDiskError ? ` (${esc(state.auditDiskError)})` : "") +
        `. ${n === 1 ? "It is" : "They are"} listed here and in the CSV export, ` +
        "but will be lost when bacpro stops. Export the CSV now to keep a record.");
      warn.setAttribute("role", "status");
      main.appendChild(warn);
    }

    if (!state.audit.length) {
      // "No commands issued yet" only from a log that was just read.
      if (!state.auditRead || state.auditError) return;
      main.appendChild(
        el("div", "note", "No commands issued yet. Writes and relinquishes appear here with time, point, value, priority and outcome.")
      );
      return;
    }
    const list = el("div", "audit-list");
    state.audit.forEach((entry) => {
      const row = el("div", "audit-row");
      const [name, what, detail] = auditDescription(entry);
      const outcome = auditOutcome(entry);
      const sub = detail.filter((part) => part !== "" && part !== null && part !== undefined);
      if (entry.error) sub.push(entry.error);
      if (entry.saved === false) sub.push("not saved to the log file");
      row.innerHTML =
        `<span class="audit-time">${esc(auditStamp(entry))}</span>` +
        `<div><div class="audit-main"><b>${esc(name)}</b>` +
        (what ? ` \u00b7 ${esc(what)}` : "") + "</div>" +
        (sub.length ? `<div class="audit-sub">${sub.map(esc).join(" \u00b7 ")}</div>` : "") +
        "</div>" +
        `<span class="outcome ${["ok", "unconfirmed"].includes(outcome) ? outcome : "failed"}">${esc(outcome)}</span>`;
      list.appendChild(row);
    });
    main.appendChild(list);
  }

  /* ---------------------------------------------------------------- network */
  function renderNetworkView() {
    const main = $("#main");
    // This view is refreshed every few seconds by the status poll. Carry the
    // operator's BBMD entry across the rebuild so it is never wiped mid-typing.
    const liveInput = $("#bbmdInput");
    if (liveInput) state.bbmdAddr = liveInput.value;
    const liveTtl = $("#bbmdTtl");
    if (liveTtl) state.bbmdTtl = liveTtl.value;
    // Fall back to the saved BBMD / TTL so a site's registration details are
    // already filled in the first time this view is opened.
    if (!state.bbmdAddr && cfg("route_bbmd")) state.bbmdAddr = cfg("route_bbmd");
    if (!state.bbmdTtl || state.bbmdTtl === 300) {
      const savedTtl = Number(cfg("route_ttl"));
      if (savedTtl) state.bbmdTtl = savedTtl;
    }
    const scroll = main.scrollTop;
    main.innerHTML = "";
    const head = el("div", "device-header");
    head.innerHTML =
      '<div class="device-title"><h1>Network</h1><div class="chips">' +
      `<span class="chip blue">${state.transport === "mstp" ? "MS/TP RS-485" : "BACnet/IP"}</span>` +
      `<span class="chip">${plural(state.devices.length, "device")}</span></div></div>`;
    main.appendChild(head);

    const grid = el("div", "info-grid");
    const st = state.status || {};
    const card1 = el("div", "info-card");
    card1.innerHTML = "<h3>Transport</h3>";
    const transportRows =
      state.transport === "mstp"
        ? [
            ["Mode", "MS/TP master"],
            ["Serial port", (st.mstp && st.mstp.port) || "—"],
            ["Adapter", (st.mstp && st.mstp.status && st.mstp.status.adapter) || "—"],
            ["Latency timer", st.mstp && st.mstp.status && st.mstp.status.latency_ms != null
              ? st.mstp.status.latency_ms + " ms" : "—"],
            ["Baud", (st.mstp && st.mstp.baud) || "—"],
            ["Our MAC", st.mstp && st.mstp.mac != null ? st.mstp.mac : "—"],
            ["Max master", (st.mstp && st.mstp.max_master) || "—"],
            ["Link", st.mstp && st.mstp.connected ? mstpHealth(st.mstp.status).text : "Not connected"],
          ]
        : [
            ["Mode", "BACnet/IP"],
            ["UDP port", String(bacnetPort())],
            ["Local port", st.client_port || "—"],
            ["Simulator", st.simulator && st.simulator.running ? "Running" : "Stopped"],
            ["Demo devices", st.simulator && st.simulator.devices ? st.simulator.devices.length : 0],
          ];
    const list1 = card1.appendChild(el("dl", "info-list"));
    transportRows.forEach(([k, v]) => {
      const row = el("div", "info-row");
      row.innerHTML = `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`;
      list1.appendChild(row);
    });
    grid.appendChild(card1);

    const card2 = el("div", "info-card");
    card2.innerHTML = "<h3>MS/TP link statistics</h3>";
    const mstpStatus = (st.mstp && st.mstp.status) || {};
    const stats = mstpStatus.stats || {};
    const statRows = [
      ["Tokens received", stats.tokens],
      ["Tokens passed", stats.tokens_passed],
      ["Token rotation", mstpStatus.token_rotation_ms != null ? mstpStatus.token_rotation_ms + " ms" : null],
      ["Next station", mstpStatus.next_station],
      ["Frames sent / received", stats.frames_sent != null ? `${stats.frames_sent} / ${stats.frames_received}` : null],
      ["CRC errors", stats.crc_errors],
      ["Frame aborts", stats.frame_aborts],
      ["No reply (timeouts)", stats.reply_timeouts],
      ["Reply postponed", stats.postponed],
      ["Polls answered", stats.poll_replies],
      ["Adapter echo", mstpStatus.echo === true ? "Yes (filtered)" : mstpStatus.echo === false ? "No" : null],
      ["Token state", mstpStatus.sole_master ? "Sole master" : mstpStatus.state],
    ];
    const list2 = card2.appendChild(el("dl", "info-list"));
    statRows.forEach(([k, v]) => {
      const row = el("div", "info-row");
      row.innerHTML = `<dt>${esc(k)}</dt><dd>${esc(v === undefined || v === null ? "—" : v)}</dd>`;
      list2.appendChild(row);
    });
    grid.appendChild(card2);
    main.appendChild(grid);

    const stations = mstpStatus.stations || [];
    const warnings = mstpStatus.warnings || [];
    if (state.transport === "mstp" && (stations.length || warnings.length || mstpStatus.join_hint)) {
      const card3 = el("div", "mod-card");
      card3.style.marginTop = "12px";
      const rows = stations
        .map((stn) =>
          "<tr>" +
          `<td class="mono">${esc(stn.mac)}</td>` +
          `<td>${stn.master ? "Master" : "Slave"}${stn.router
            ? ` · router to network ${esc((stn.networks || []).join(", "))}` : ""}</td>` +
          `<td class="mono">${stn.next_station == null ? "—" : esc(stn.next_station)}</td>` +
          `<td class="mono">${stn.device_instance == null ? "—" : esc(stn.device_instance)}</td>` +
          `<td class="mono">${esc(stn.frames)}</td>` +
          `<td class="mono">${esc(stn.age_s)} s</td>` +
          "</tr>"
        )
        .join("");
      card3.innerHTML =
        "<h3>Stations heard on the trunk</h3>" +
        (mstpStatus.join_hint && !mstpStatus.in_ring
          ? `<div class="mstp-status" style="margin-bottom:8px">${esc(mstpStatus.join_hint)}</div>` : "") +
        (warnings.length
          ? `<div class="mstp-status" style="margin-bottom:8px"><ul>${warnings.map((w) => `<li>${esc(w)}</li>`).join("")}</ul></div>` : "") +
        (stations.length
          ? '<table class="reg"><thead><tr><th>MAC</th><th>Role</th><th>Passes token to</th>' +
            "<th>Device</th><th>Frames</th><th>Last heard</th></tr></thead>" +
            `<tbody>${rows}</tbody></table>`
          : '<div class="muted">No other station heard yet.</div>');
      main.appendChild(card3);
    }

    /* ---- BBMD / foreign device ---- */
    const bbmdCard = el("div", "mod-card");
    bbmdCard.style.marginTop = "12px";
    const foreign = (state.bbmd && state.bbmd.foreign) || null;
    bbmdCard.innerHTML =
      "<h3>BBMD / foreign device</h3>" +
      '<div class="row">' +
      '<label class="field grow"><span>BBMD address</span>' +
      `<input id="bbmdInput" value="${esc(state.bbmdAddr || "")}" ` +
      'placeholder="10.0.0.5 or 10.0.0.5:47808" autocomplete="off"></label>' +
      '<label class="field"><span>TTL s</span>' +
      `<input id="bbmdTtl" type="number" min="30" max="65535" value="${esc(state.bbmdTtl || 300)}"></label>` +
      `<button class="btn ${foreign ? "" : "primary"}" id="bbmdBtn">` +
      `${foreign ? icon("close") + " Unregister" : icon("cable") + " Register"}</button>` +
      '<button class="btn" id="bbmdBdtBtn">' + icon("clipboard") + " Read BDT</button>" +
      '<button class="btn" id="bbmdFdtBtn">' + icon("clipboard") + " Read FDT</button>" +
      "</div>" +
      '<div class="mod-status" style="margin-top:10px">' +
      `<i class="dot ${foreign && foreign.ok !== false ? "on" : ""}"></i>` +
      "<span>" +
      (foreign
        ? (foreign.ok === false
          // A renewal failed: say so, with the time left before the BBMD
          // drops this PC, instead of "Registered" until long after.
          ? `Renewal with ${esc(foreign.bbmd)} failing: ${esc(foreign.last_error)} \u00b7 ` +
            `the BBMD drops this PC in ${esc(Math.round(foreign.expires_in))} s`
          : `Registered with ${esc(foreign.bbmd)} \u00b7 TTL ${esc(foreign.ttl)} s \u00b7 ` +
            `renewed ${esc(Math.round(foreign.renewed_age != null ? foreign.renewed_age : foreign.age))} s ago`)
        : "Not registered \u2014 broadcasts from other subnets will not reach this tool") +
      "</span></div>" +
      '<div class="mod-note">A BBMD forwards BACnet/IP broadcasts between IP subnets. ' +
      "Registering as a foreign device asks that BBMD to relay its broadcast traffic to this " +
      "machine, and Who-Is / I-Am then works across routers. BDT lists the peer BBMDs the " +
      "device knows; FDT lists the foreign devices currently registered with it.</div>" +
      '<div id="bbmdList" style="margin-top:10px"></div>';
    main.appendChild(bbmdCard);
    bbmdCard.querySelector("#bbmdBtn").addEventListener("click", () =>
      foreign ? bbmdUnregister() : bbmdRegister()
    );
    bbmdCard.querySelector("#bbmdBdtBtn").addEventListener("click", () => bbmdTable("bdt"));
    bbmdCard.querySelector("#bbmdFdtBtn").addEventListener("click", () => bbmdTable("fdt"));
    renderBbmdList();

    const note = el("div", "note");
    note.innerHTML =
      "MS/TP runs at 9600–115200 baud over RS-485. Wire A→A, B→B, GND→GND, add 120 Ω " +
      "termination at both physical ends of the trunk, and bias the master. This tool " +
      "acts as a master node: it passes the token, polls for masters and issues " +
      "ReadProperty / WriteProperty to the MAC addresses it discovers.";
    main.appendChild(note);

    if (state.devices.length) {
      const card3 = el("div", "info-card");
      card3.style.marginTop = "12px";
      card3.innerHTML = "<h3>Discovered stations</h3>";
      const list3 = card3.appendChild(el("dl", "info-list"));
      state.devices.forEach((d) => {
        const row = el("div", "info-row");
        row.innerHTML =
          `<dt>${esc(d.name)}</dt><dd>#${esc(d.instance)} · ` +
          `${esc(d.transport === "mstp" ? "MAC " + d.mac : d.address + ":" + d.port)}</dd>`;
        list3.appendChild(row);
      });
      main.appendChild(card3);
    }
    main.scrollTop = scroll;
  }

  /* ----------------------------------------------------------------- modbus */
  const MOD_FUNCTIONS = [
    { value: 3, label: "Holding registers (03)" },
    { value: 4, label: "Input registers (04)" },
    { value: 1, label: "Coils (01)" },
    { value: 2, label: "Discrete inputs (02)" },
  ];
  // The byte order is spelt out: the same four bytes read as four different
  // numbers, and a wrong guess shows a plausible wrong value.
  const MOD_ORDERS = {
    32: [["", "ABCD"], ["s", "CDAB, word swap"], ["b", "BADC, byte swap"], ["r", "DCBA"]],
    64: [["", "ABCDEFGH"], ["s", "GHEFCDAB, word swap"], ["b", "BADCFEHG, byte swap"],
         ["r", "HGFEDCBA"]],
  };
  const MOD_FORMATS = [
    { value: "u16", label: "Unsigned 16-bit", group: "16-bit" },
    { value: "i16", label: "Signed 16-bit", group: "16-bit" },
  ];
  [32, 64].forEach((bits) => {
    [["u", "Unsigned"], ["i", "Signed"], ["f", "Float"]].forEach(([kind, name]) => {
      MOD_ORDERS[bits].forEach(([suffix, order]) => {
        MOD_FORMATS.push({ value: `${kind}${bits}${suffix}`,
                           label: `${name} ${bits}-bit (${order})`, group: `${bits}-bit` });
      });
    });
  });
  MOD_FORMATS.push({ value: "hex", label: "Hex", group: "Raw" },
                   { value: "bin", label: "Binary", group: "Raw" });

  function modFormatLabel(fmt) {
    const item = MOD_FORMATS.find((f) => f.value === fmt);
    return item ? item.label : fmt;
  }

  /* Scale and offset only mean something for a number: not for hex or binary. */
  function modScalable(fmt) {
    return fmt !== "hex" && fmt !== "bin";
  }

  /* " x0.1 + 0" style suffix, empty for the identity. */
  function modScalingText(scale, offset) {
    const s = String(scale).trim() || "1";
    const o = String(offset).trim() || "0";
    if (Number(s) === 1 && Number(o) === 0) return "";
    return ` \u00d7 ${s}${Number(o) ? ` ${Number(o) < 0 ? "\u2212" : "+"} ${o.replace(/^-/, "")}` : ""}`;
  }

  /* Registers one value of a format takes (the server's format_width). */
  function modFormatWidth(fmt) {
    if (/64/.test(fmt)) return 4;
    if (/32/.test(fmt)) return 2;
    return 1;
  }

  function modFraming(m) {
    return `${m.parity || "N"}${m.stopbits || 1}`;
  }

  function modDefaults() {
    return {
      mode: "tcp",
      host: "127.0.0.1",
      port: 502,
      serial_port: "",
      baudrate: 9600,
      parity: "N",
      stopbits: 1,
      direction: "auto",
      unit: 1,
      timeout: 2,
      connected: false,
      kind: null,
      target: null,
      error: null,
      // read form
      function: 3,
      address: 0,
      count: 10,
      format: "u16",
      scale: "1",
      offset: "0",
      bit: "",
      auto: false,
      // write form
      writeKind: "register",
      writeAddress: 0,
      writeValue: "",
      writeFormat: "u16",
      writeScale: "1",
      writeOffset: "0",
      // scan form
      scanStart: 1,
      scanEnd: 32,
      scanFunction: 3,
      scanAddress: 0,
      // results
      rows: [],
      readMeta: null,
      scan: null,
      busy: false,
      // simulator
      sim: null,
      simPort: 5020,
      simUnits: "1,2,3",
      ports: [],
    };
  }

  function mod() {
    if (!state.modbus) state.modbus = modDefaults();
    return state.modbus;
  }

  function modCapture() {
    const m = mod();
    const val = (sel, fallback) => {
      const node = $(sel);
      return node ? node.value : fallback;
    };
    if (!state.modbus) return;
    m.mode = val("#modMode", m.mode) || m.mode;
    m.host = val("#modHost", m.host);
    m.port = Number(val("#modPort", m.port)) || m.port;
    m.serial_port = val("#modSerial", m.serial_port);
    m.baudrate = Number(val("#modBaud", m.baudrate)) || m.baudrate;
    const framing = val("#modParity", modFraming(m)) || "N1";
    m.parity = framing.charAt(0);
    m.stopbits = Number(framing.charAt(1)) || 1;
    m.direction = val("#modDirection", m.direction) || "auto";
    m.unit = Number(val("#modUnit", m.unit)) || m.unit;
    m.timeout = Number(val("#modTimeout", m.timeout)) || m.timeout;
    m.function = Number(val("#modFunction", m.function));
    m.address = Number(val("#modAddress", m.address));
    m.count = Number(val("#modCount", m.count));
    m.format = val("#modFormat", m.format);
    m.scale = val("#modScale", m.scale);
    m.offset = val("#modOffset", m.offset);
    m.bit = val("#modBit", m.bit);
    m.writeKind = val("#modWriteKind", m.writeKind);
    m.writeAddress = Number(val("#modWriteAddress", m.writeAddress));
    m.writeValue = val("#modWriteValue", m.writeValue);
    m.writeFormat = val("#modWriteFormat", m.writeFormat);
    m.writeScale = val("#modWriteScale", m.writeScale);
    m.writeOffset = val("#modWriteOffset", m.writeOffset);
    m.scanStart = Number(val("#modScanStart", m.scanStart));
    m.scanEnd = Number(val("#modScanEnd", m.scanEnd));
    m.scanFunction = Number(val("#modScanFunction", m.scanFunction));
    m.scanAddress = Number(val("#modScanAddress", m.scanAddress));
    m.simPort = Number(val("#modSimPort", m.simPort)) || m.simPort;
    m.simUnits = val("#modSimUnits", m.simUnits);
  }

  function modOption(list, selected) {
    let html = "";
    let group = null;
    list.forEach((item) => {
      if (item.group !== group) {
        if (group) html += "</optgroup>";
        group = item.group || null;
        if (group) html += `<optgroup label="${esc(group)}">`;
      }
      html += `<option value="${item.value}"${String(item.value) === String(selected) ? " selected" : ""}>${esc(item.label)}</option>`;
    });
    if (group) html += "</optgroup>";
    return html;
  }

  function renderModbusPanel() {
    const host = $("#sbModbusBody");
    if (!host) return;
    const m = mod();
    const tcp = m.mode === "tcp";
    host.innerHTML =
      '<div class="sb-field" data-field="transport">' +
      '<div class="segmented" id="modModeTabs">' +
      `<button data-mode="tcp" class="${tcp ? "active" : ""}">Modbus TCP</button>` +
      `<button data-mode="rtu" class="${!tcp ? "active" : ""}">RTU \u00b7 RS-485</button>` +
      "</div></div>" +
      '<div class="sb-field" data-field="iface">' +
      '<div class="field-row">' +
      (tcp
        ? '<label class="field grow"><span>Host</span>' +
          `<input id="modHost" value="${esc(m.host)}" placeholder="192.168.1.20" autocomplete="off"></label>` +
          '<label class="field" style="flex:0 0 74px"><span>Port</span>' +
          `<input id="modPort" type="number" min="1" max="65535" value="${esc(m.port)}"></label>`
        : '<label class="field grow"><span>Serial port</span><select id="modSerial">' +
          modPortOptions(m) +
          "</select></label>" +
          '<label class="field" style="flex:0 0 92px"><span>Baud</span><select id="modBaud">' +
          [1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200]
            .map((b) => `<option${b === m.baudrate ? " selected" : ""}>${b}</option>`)
            .join("") +
          "</select></label>") +
      "</div>" +
      (!tcp
        ? '<div class="field-row" style="margin-top:8px">' +
          '<label class="field" style="flex:0 0 92px"><span>Framing</span><select id="modParity" ' +
          'title="Modbus serial line: even parity is the usual default; with no parity, use 2 stop bits">' +
          // value = parity + stop bits; 8N2 is the standard's no-parity mode,
          // 8N1 the common field variant.
          [["N1", "8N1"], ["E1", "8E1"], ["O1", "8O1"], ["N2", "8N2"]]
            .map(([p, label]) => `<option value="${p}"${p === modFraming(m) ? " selected" : ""}>${label}</option>`)
            .join("") +
          "</select></label>" +
          '<label class="field grow"><span>Unit ID</span>' +
          `<input id="modUnit" type="number" min="1" max="247" value="${esc(m.unit)}"></label>` +
          "</div>"
        : "") +
      "</div>" +
      (tcp
        ? '<div class="sb-field" data-field="instance">' +
          '<div class="field-row">' +
          '<label class="field grow"><span>Unit ID</span>' +
          `<input id="modUnit" type="number" min="1" max="255" value="${esc(m.unit)}" ` +
          'title="1-247 for a device behind a gateway; 255 for a Modbus/TCP device addressed by its IP alone"></label>' +
          '<label class="field" style="flex:0 0 92px"><span>Timeout s</span>' +
          `<input id="modTimeout" type="number" min="0.2" max="10" step="0.1" value="${esc(m.timeout)}"></label>` +
          "</div></div>"
        : '<div class="sb-field" data-field="instance">' +
          '<div class="field-row">' +
          '<label class="field grow" title="How the converter switches between sending and ' +
          'receiving"><span>Direction</span><select id="modDirection">' +
          DIRECTION_OPTIONS
            .map(([d, label]) => `<option value="${d}"${d === (m.direction || "auto") ? " selected" : ""}>${label}</option>`)
            .join("") +
          "</select></label>" +
          '<label class="field" style="flex:0 0 92px"><span>Timeout s</span>' +
          `<input id="modTimeout" type="number" min="0.2" max="10" step="0.1" value="${esc(m.timeout)}"></label>` +
          "</div></div>") +
      '<div class="sb-field" data-field="timeout">' +
      `<button class="btn ${m.connected ? "" : "primary"} block" id="modConnectBtn">` +
      `${m.connected ? icon("close") + " Disconnect" : icon("cable") + " Connect"}</button>` +
      (!tcp && !m.connected
        ? `<button class="btn block" id="modFindBtn" style="margin-top:6px"${m.finding ? " disabled" : ""}` +
          ' title="Listen to the line, then try common baud rates and parities until the unit answers">' +
          `${icon("search")} ${m.finding ? "Finding line settings\u2026" : "Find line settings"}</button>`
        : "") +
      (!tcp && m.findResult
        ? `<div class="mstp-status"><span class="${m.findResult.found ? "ok" : "bad"}">` +
          `${esc(m.findResult.message)}</span>` +
          (m.findResult.note ? `<br><span class="muted">${esc(m.findResult.note)}</span>` : "") +
          "</div>"
        : "") +
      "</div>" +
      (m.error ? `<div class="mstp-status"><span class="bad">${esc(m.error)}</span></div>` : "") +
      '<div class="sb-field" data-field="log">' +
      '<div class="mod-note">' +
      (m.connected
        ? `Linked to <b>${esc(m.target || "device")}</b> as unit ${esc(m.unit)}.`
        : "Enter the device address and unit ID, then Connect. The scan, register and " +
          "simulator tools stay in the main pane.") +
      "</div></div>";

    $$("#modModeTabs button", host).forEach((btn) =>
      btn.addEventListener("click", () => {
        modCapture();
        m.mode = btn.dataset.mode;
        renderModbusView();
      })
    );
    const connectBtn = $("#modConnectBtn", host);
    if (connectBtn) {
      connectBtn.addEventListener("click", () => {
        if (m.connected) modDisconnect();
        else modConnect();
      });
    }
    const findBtn = $("#modFindBtn", host);
    if (findBtn) findBtn.addEventListener("click", () => modFindSettings());
    // Respect the field customiser here too.
    const ui = uiState();
    $$(".sb-field", host).forEach((node) => {
      const key = node.dataset.field;
      if (key && ui.fields[key] === false) node.classList.add("hide");
    });
  }

  function renderModbusView() {
    const main = $("#main");
    const m = mod();
    main.innerHTML = "";

    const head = el("div", "device-header");
    head.innerHTML =
      '<div class="device-title"><h1>Modbus master</h1><div class="chips">' +
      `<span class="chip blue">${m.kind === "rtu" ? "RTU · RS-485" : "Modbus TCP"}</span>` +
      `<span class="chip ${m.connected ? "ok" : ""}">${m.connected ? esc(m.target || "connected") : "Disconnected"}</span>` +
      `<span class="chip mono">Unit ${esc(m.unit)}</span></div></div>`;
    main.appendChild(head);

    // The connection controls live in the sidebar, so the main pane starts at
    // the scan / simulator / register cards.
    renderModbusPanel();

    /* ---- scan + simulator ---- */
    const grid = el("div", "mod-grid");

    const scanCard = el("div", "mod-card");
    scanCard.innerHTML =
      "<h3>Unit scan — what is online</h3>" +
      '<div class="row">' +
      '<label class="field"><span>From</span>' +
      `<input id="modScanStart" type="number" min="1" max="247" value="${esc(m.scanStart)}"></label>` +
      '<label class="field"><span>To</span>' +
      `<input id="modScanEnd" type="number" min="1" max="247" value="${esc(m.scanEnd)}"></label>` +
      '<label class="field"><span>Probe</span><select id="modScanFunction">' +
      modOption(MOD_FUNCTIONS, m.scanFunction) +
      "</select></label>" +
      '<label class="field" title="Modbus PDU address, counted from 0. Register 40001 / coil 00001 in Modicon notation is address 0."><span>Address (0-based)</span>' +
      `<input id="modScanAddress" type="number" min="0" max="65535" value="${esc(m.scanAddress)}"></label>` +
      '<button class="btn" id="modScanBtn">' + icon("radar") + " Scan</button>" +
      "</div>" +
      '<div class="mod-note">Each unit ID is asked for one register. A slave that answers — ' +
      "even with an exception — is online; silence means nothing is at that address.</div>" +
      '<div class="scan-list" id="modScanList"></div>';
    grid.appendChild(scanCard);

    const simCard = el("div", "mod-card");
    const simRunning = !!(m.sim && m.sim.running);
    simCard.innerHTML =
      "<h3>Built-in slave simulator</h3>" +
      '<div class="row">' +
      '<label class="field"><span>Listen port</span>' +
      `<input id="modSimPort" type="number" min="1" max="65535" value="${esc(m.simPort)}"></label>` +
      '<label class="field grow"><span>Unit IDs</span>' +
      `<input id="modSimUnits" value="${esc(m.simUnits)}" placeholder="1,2,3"></label>` +
      `<button class="btn ${simRunning ? "" : "primary"}" id="modSimBtn">` +
      `${simRunning ? icon("stop") + " Stop" : icon("play") + " Start"}</button>` +
      "</div>" +
      '<div class="mod-status" style="margin-top:10px">' +
      `<i class="dot ${simRunning ? "on" : ""}"></i>` +
      `<span>${simRunning ? `Serving units ${esc((m.sim.units || []).join(", "))} on port ${esc(m.sim.port)}` : "Stopped"}</span>` +
      "</div>" +
      '<div class="mod-note">A real Modbus TCP slave on your machine: holding registers 0–19 hold ' +
      "100 + 7·n, a float 21.5 sits at addresses 100–101 (40101/40102), a 32-bit counter 123456 at " +
      "110–111 (40111/40112). Addresses here are 0-based: Modicon 40001 is address 0. " +
      "Point the master at 127.0.0.1 and the simulator port to try every screen without hardware.</div>";
    grid.appendChild(simCard);
    main.appendChild(grid);

    scanCard.querySelector("#modScanBtn").addEventListener("click", modScan);
    simCard.querySelector("#modSimBtn").addEventListener("click", modSimToggle);

    /* ---- register viewer ---- */
    const viewer = el("div", "mod-card");
    viewer.style.marginBottom = "12px";
    const bits = m.function === 1 || m.function === 2;
    viewer.innerHTML =
      '<div class="row" style="margin-bottom:10px">' +
      "<h3 style='margin:0;flex:1 1 auto'>Register viewer</h3>" +
      '<label class="field"><span>Function</span><select id="modFunction">' +
      modOption(MOD_FUNCTIONS, m.function) +
      "</select></label>" +
      '<label class="field" title="Modbus PDU address, counted from 0. Register 40001 / coil 00001 in Modicon notation is address 0."><span>Start address (0-based)</span>' +
      `<input id="modAddress" type="number" min="0" max="65535" value="${esc(m.address)}"></label>` +
      '<label class="field"><span>Quantity</span>' +
      `<input id="modCount" type="number" min="1" max="125" value="${esc(m.count)}"></label>` +
      '<label class="field"><span>Format</span><select id="modFormat"' + (bits ? " disabled" : "") + ">" +
      modOption(MOD_FORMATS, m.format) +
      "</select></label>" +
      '<label class="field narrow" title="Engineering value = value \u00d7 scale + offset"><span>Scale</span>' +
      `<input id="modScale" inputmode="decimal" value="${esc(m.scale)}"` +
      (bits || !modScalable(m.format) ? " disabled" : "") + "></label>" +
      '<label class="field narrow"><span>Offset</span>' +
      `<input id="modOffset" inputmode="decimal" value="${esc(m.offset)}"` +
      (bits || !modScalable(m.format) ? " disabled" : "") + "></label>" +
      '<label class="field narrow" title="Show one bit of each register; bit 0 is the least significant"><span>Bit</span>' +
      '<select id="modBit"' + (bits || modFormatWidth(m.format) !== 1 ? " disabled" : "") + ">" +
      '<option value="">\u2014</option>' +
      Array.from({ length: 16 }, (_, n) =>
        `<option value="${n}"${String(m.bit) === String(n) ? " selected" : ""}>${n}</option>`).join("") +
      "</select></label>" +
      '<button class="btn primary" id="modReadBtn">' + icon("refresh") + " Read</button>" +
      '<label class="field" style="min-width:auto"><span>Auto 2 s</span>' +
      `<input id="modAuto" type="checkbox"${m.auto ? " checked" : ""} style="width:auto"></label>` +
      "</div>" +
      `<div class="mod-note" id="modReadMeta" style="margin:0 0 8px">${esc(m.readMeta || "")}</div>` +
      '<div class="table-wrap" id="modRegWrap"></div>';
    main.appendChild(viewer);

    viewer.querySelector("#modReadBtn").addEventListener("click", modRead);
    viewer.querySelector("#modFunction").addEventListener("change", () => {
      modCapture();
      m.rows = [];
      m.readMeta = null;
      renderModbusView();
    });
    viewer.querySelector("#modFormat").addEventListener("change", () => {
      modCapture();
      // The scale, offset and bit fields depend on the format.
      renderModbusView();
      if (m.rows.length) modRead();
    });
    ["#modScale", "#modOffset", "#modBit"].forEach((sel) => {
      viewer.querySelector(sel).addEventListener("change", () => {
        modCapture();
        if (m.rows.length) modRead();
      });
    });
    viewer.querySelector("#modAuto").addEventListener("change", (event) => {
      m.auto = event.target.checked;
      modSchedule();
    });

    /* ---- write panel ---- */
    const writer = el("div", "mod-card");
    const wKind = m.writeKind;
    const wIsBits = wKind === "coil" || wKind === "coils";
    writer.innerHTML =
      "<h3>Write</h3>" +
      '<div class="row">' +
      '<label class="field"><span>Target</span><select id="modWriteKind">' +
      [
        ["register", "Single register (06)"],
        ["registers", "Multiple registers (16)"],
        ["coil", "Single coil (05)"],
        ["coils", "Multiple coils (15)"],
      ]
        .map(
          ([v, label]) =>
            `<option value="${v}"${v === wKind ? " selected" : ""}>${label}</option>`
        )
        .join("") +
      "</select></label>" +
      '<label class="field" title="Modbus PDU address, counted from 0. Register 40001 / coil 00001 in Modicon notation is address 0."><span>Address (0-based)</span>' +
      `<input id="modWriteAddress" type="number" min="0" max="65535" value="${esc(m.writeAddress)}"></label>` +
      '<label class="field grow"><span>Value' +
      (wKind === "registers" ? " (comma separated)" : wKind === "coils" ? " (1/0, comma separated)" : "") +
      "</span>" +
      `<input id="modWriteValue" value="${esc(m.writeValue)}" placeholder="${
        wIsBits ? "1" : wKind === "registers" ? "100, 200" : "1234"
      }" autocomplete="off"></label>` +
      '<label class="field"><span>Format</span><select id="modWriteFormat"' +
      (wIsBits ? " disabled" : "") +
      ">" +
      modOption(MOD_FORMATS, m.writeFormat) +
      "</select></label>" +
      '<label class="field narrow" title="The value is in engineering units: the register gets (value \u2212 offset) \u00f7 scale, and only if that is exact"><span>Scale</span>' +
      `<input id="modWriteScale" inputmode="decimal" value="${esc(m.writeScale)}"` +
      (wIsBits || !modScalable(m.writeFormat) ? " disabled" : "") + "></label>" +
      '<label class="field narrow"><span>Offset</span>' +
      `<input id="modWriteOffset" inputmode="decimal" value="${esc(m.writeOffset)}"` +
      (wIsBits || !modScalable(m.writeFormat) ? " disabled" : "") + "></label>" +
      '<button class="btn" id="modWriteBtn">' + icon("bolt") + " Write</button>" +
      "</div>" +
      '<div class="confirm-slot" data-confirm-slot="mod"></div>' +
      '<div class="mod-note">Writes go out immediately on the wire and are recorded in the ' +
      "Commissioning log. 32-bit formats occupy two registers and 64-bit formats four. " +
      "The confirmation shows the registers that will be sent.</div>";
    main.appendChild(writer);

    writer.querySelector("#modWriteKind").addEventListener("change", () => {
      modCapture();
      renderModbusView();
    });
    writer.querySelector("#modWriteFormat").addEventListener("change", () => {
      modCapture();
      renderModbusView();
    });
    writer.querySelector("#modWriteBtn").addEventListener("click", modWrite);

    /* ---- traffic log ---- */
    const traffic = el("div", "mod-card");
    traffic.style.marginBottom = "12px";
    traffic.innerHTML =
      '<div class="row" style="margin-bottom:8px">' +
      "<h3 style='margin:0;flex:1 1 auto'>Traffic \u2014 raw frames</h3>" +
      '<button class="btn" id="modTrafficRefresh">' + icon("refresh") + " Refresh</button>" +
      '<button class="btn" id="modTrafficClear">' + icon("close") + " Clear</button>" +
      "</div>" +
      '<div class="mod-note" style="margin:0 0 8px">Every request and response this master ' +
      "put on the wire, newest first, as hex. On TCP the MBAP header comes first; on RTU the " +
      "unit id and CRC are included.</div>" +
      '<div class="table-wrap" id="modTrafficWrap"></div>';
    main.appendChild(traffic);
    traffic.querySelector("#modTrafficRefresh").addEventListener("click", refreshTraffic);
    traffic.querySelector("#modTrafficClear").addEventListener("click", async () => {
      try {
        await postJson("/api/modbus/traffic/clear", {});
      } catch {
        /* nothing to clear */
      }
      refreshTraffic();
    });

    renderModScanList();
    renderModRegisters();
    refreshTraffic();    mountConfirm("mod");
  }

  async function refreshTraffic() {
    const wrap = $("#modTrafficWrap");
    if (!wrap) return;
    try {
      const data = await api("/api/modbus/traffic?limit=40");
      const items = data.traffic || [];
      if (!items.length) {
        wrap.innerHTML =
          '<div class="mod-empty">No traffic yet \u2014 connect to a device and read a register.</div>';
        return;
      }
      const rows = items
        .slice()
        .reverse()
        .map((t) => {
          const fc =
            t.function === null || t.function === undefined
              ? "\u2014"
              : String(t.function).padStart(2, "0");
          const resp = t.error
            ? `<td class="err">${esc(t.error)}</td>`
            : `<td>${esc(t.response)}</td>`;
          return (
            `<tr><td>${esc(t.time)}</td><td class="num">${esc(t.unit)}</td>` +
            `<td>${esc(fc)}</td><td>${esc(t.request)}</td>${resp}` +
            `<td class="num">${esc(t.ms)}</td></tr>`
          );
        })
        .join("");
      wrap.innerHTML =
        '<table class="reg traffic"><thead><tr><th>Time</th><th>Unit</th><th>FC</th>' +
        "<th>Request</th><th>Response</th><th>ms</th></tr></thead>" +
        `<tbody>${rows}</tbody></table>`;
    } catch {
      /* the panel simply stays as it was */
    }
  }

  function modPortOptions(m) {
    if (!m.ports.length) {
      return `<option value="${esc(m.serial_port)}">${m.serial_port ? esc(m.serial_port) : "No ports found"}</option>`;
    }
    return m.ports
      .map(
        (p) =>
          `<option value="${esc(p.device)}"${p.device === m.serial_port ? " selected" : ""}>` +
          `${esc(p.label || (p.device + (p.description ? " — " + p.description : "")))}` +
          `${p.in_use_by && p.in_use_by !== "Modbus RTU" ? " (in use: " + esc(p.in_use_by) + ")" : ""}</option>`
      )
      .join("");
  }

  function renderModScanList() {
    const list = $("#modScanList");
    if (!list) return;
    const m = mod();
    if (!m.scan) {
      list.innerHTML = '<div class="mod-empty">No scan run yet.</div>';
      return;
    }
    const { online, offline_count, elapsed, scanned } = m.scan;
    // Units that answered with a frame that failed its check twice: there,
    // but not heard.  They are not "silent" and not "nothing answered".
    const garbled = Array.isArray(m.scan.garbled) ? m.scan.garbled : [];
    if (!online.length && !garbled.length) {
      list.innerHTML =
        `<div class="mod-empty">Scanned ${esc(scanned)} unit IDs in ${esc(elapsed)} s — nothing answered.</div>`;
      return;
    }
    const identified = online.filter((i) => i.identification).length;
    const garbledRows = garbled
      .map((item) => {
        const text =
          `reply garbled twice (${item.error || "bad frame"}): ` +
          "check the baud rate, parity and wiring";
        return (
          `<div class="scan-item garbled" title="${esc(text)}"><i class="dot"></i>` +
          `<span class="unit">#${esc(item.unit)}</span>` +
          `<span class="scan-name">${esc(text)}<span class="mod-flag garbled">garbled</span></span>` +
          `<span class="meta">${esc(item.ms)} ms</span></div>`
        );
      })
      .join("");
    list.innerHTML =
      `<div class="mod-note" style="margin:0 0 6px">${online.length} online \u00b7 ` +
      `${identified} identified \u00b7 ` +
      (garbled.length ? `${garbled.length} garbled \u00b7 ` : "") +
      `${esc(offline_count)} silent \u00b7 ${esc(elapsed)} s</div>` +
      online
        .map((item) => {
          const id = item.identification || {};
          const name =
            [id.ProductName || id.ModelName, id.VendorName, id.MajorMinorRevision]
              .filter(Boolean)
              .join(" \u00b7 ") ||
            (item.response === "exception" ? "answered with exception" : "answered with data");
          const flag =
            item.status && item.status !== "online"
              ? `<span class="mod-flag ${esc(item.status)}">${esc(
                  { "gateway-fault": "gateway fault", busy: "busy", exception: "exception",
                    absent: "absent" }[item.status] || item.status
                )}</span>`
              : "";
          return (
            `<div class="scan-item"><i class="dot"></i>` +
            `<span class="unit">#${esc(item.unit)}</span>` +
            `<span class="scan-name">${esc(name)}${flag}</span>` +
            `<span class="meta">${esc(item.ms)} ms</span></div>`
          );
        })
        .join("") +
      garbledRows;
  }

  function renderModRegisters() {
    const wrap = $("#modRegWrap");
    if (!wrap) return;
    const m = mod();
    if (!m.rows.length) {
      wrap.innerHTML = m.connected
        ? '<div class="mod-empty">Connected \u2014 press <b>Read</b> to pull registers from the slave.</div>'
        : '<div class="mod-empty">Connect to a device and press Read to see live registers.</div>';
      return;
    }
    const bits = m.function === 1 || m.function === 2;
    // The server's text for each value: NaN and the infinities are not JSON
    // numbers and would otherwise show as an empty cell.
    const formatted = m.valueText || m.formatted || [];
    const scaled = !bits && Array.isArray(m.scaled) ? (m.scaledText || m.scaled) : null;
    const bitList = !bits && Array.isArray(m.bits) ? m.bits : null;
    const width = modFormatWidth(m.readFormat || m.format);
    const rows = m.rows
      .map((row, index) => {
        if (bits) {
          return (
            `<tr><td>${esc(row.address)}</td><td>${esc(row.raw)}</td><td>—</td>` +
            `<td class="${row.value ? "bool-on" : "bool-off"}">${row.value ? "ON" : "OFF"}</td></tr>`
          );
        }
        const slot = Math.floor(index / width);
        const first = index % width === 0;
        const value = first && formatted[slot] !== undefined ? formatted[slot] : "\u2026";
        const eng = scaled ? (first && scaled[slot] !== undefined ? scaled[slot] : "\u2026") : null;
        return (
          `<tr><td>${esc(row.address)}</td><td>${esc(row.raw)}</td>` +
          `<td>${esc(row.hex || "")}</td><td class="val">${esc(value)}</td>` +
          (scaled ? `<td class="val">${esc(eng)}</td>` : "") +
          (bitList ? `<td class="${bitList[index] ? "bool-on" : "bool-off"}">${bitList[index] ? "1" : "0"}</td>` : "") +
          "</tr>"
        );
      })
      .join("");
    const extra =
      (scaled ? `<th>Scaled${esc(modScalingText(m.readScale, m.readOffset))}</th>` : "") +
      (bitList ? `<th>Bit ${esc(m.readBit)}</th>` : "");
    wrap.innerHTML =
      '<table class="reg"><thead><tr><th>Address</th><th>Raw</th><th>Hex</th><th>Value</th>' +
      `${extra}</tr></thead><tbody>${rows}</tbody></table>`;
  }

  /* ------------------------------------------------------- modbus actions */
  async function modRefreshStatus() {
    try {
      const data = await api("/api/modbus/status");
      const m = mod();
      m.connected = !!data.connected;
      m.kind = data.kind || m.kind;
      m.target = data.target || m.target;
      m.unit = data.unit || m.unit;
      m.error = data.error || null;
      // Keep the connection bar honest: if the link was opened elsewhere (or
      // restored after a reload) show the host/port that is actually in use.
      if (data.connected && data.target) {
        const parts = String(data.target).split(":");
        if (parts.length === 2) {
          m.host = parts[0];
          m.port = Number(parts[1]) || m.port;
        }
      }
      if (data.connected && data.kind) m.mode = data.kind === "rtu" ? "rtu" : "tcp";
      m.sim = data.simulator || null;
      if (state.view === "modbus") renderModbusView();
    } catch {
      /* service offline — leave the view as-is */
    }
  }

  async function modConnect() {
    modCapture();
    const m = mod();
    const body =
      m.mode === "rtu"
        ? {
            mode: "rtu",
            serial_port: m.serial_port,
            baudrate: m.baudrate,
            parity: m.parity,
            stopbits: m.stopbits || 1,
            direction: m.direction || "auto",
            unit: m.unit,
            timeout: m.timeout,
          }
        : { mode: "tcp", host: m.host, port: m.port, unit: m.unit, timeout: m.timeout };
    try {
      const data = await postJson("/api/modbus/connect", body);
      m.connected = !!data.connected;
      m.kind = data.kind;
      m.target = data.target;
      toast(`Connected to ${data.target} (unit ${data.unit})`, "info");
      renderModbusView();
      modRead();
    } catch (err) {
      m.error = err.message;
      toast(err.message, "error");
      renderModbusView();
    }
  }

  // Find line settings (friendly-bohr 5d09943): the server listens first and
  // only probes a silent line.
  async function modFindSettings() {
    modCapture();
    const m = mod();
    if (!m.serial_port) {
      toast("Choose the serial port of the RS-485 converter first", "error");
      return;
    }
    m.finding = true;
    m.findResult = null;
    renderModbusView();
    toast("Listening to the line, then trying common settings (up to about 15 s)\u2026", "info");
    try {
      const data = await postJson("/api/modbus/detect", {
        serial_port: m.serial_port,
        units: String(m.unit || 1),
        direction: m.direction || "auto",
      });
      m.findResult = data;
      if (data.found) {
        m.baudrate = data.baudrate;
        m.parity = data.parity;
        m.stopbits = data.stopbits || 1;
        // Only a unit that answered bacpro's own probe is taken.  Units
        // heard from another master's polling belong to that master's
        // devices: the unit typed here stays as the operator set it.
        if (data.method === "probed" && data.unit) m.unit = data.unit;
        toast(data.message, "info");
      } else {
        toast(data.message, "error");
      }
    } catch (err) {
      m.findResult = { found: false, message: err.message };
      toast(err.message, "error");
    } finally {
      m.finding = false;
      renderModbusView();
    }
  }

  async function modDisconnect() {
    try {
      await postJson("/api/modbus/disconnect", {});
      const m = mod();
      m.connected = false;
      m.rows = [];
      m.readMeta = null;
      m.auto = false;
      toast("Modbus link closed", "info");
      renderModbusView();
    } catch (err) {
      toast(err.message, "error");
    }
  }

  async function modRead() {
    const m = mod();
    if (!m.connected) {
      toast("Connect to a Modbus device first", "error");
      return;
    }
    // Never stack a read on one still in flight: on a slow RTU line a 2 s
    // auto-poll would otherwise queue requests faster than the bus drains.
    if (m.reading) return;
    m.reading = true;
    try {
      await modReadOnce(m);
    } finally {
      m.reading = false;
    }
  }

  async function modReadOnce(m) {
    modCapture();
    try {
      const registers = !(m.function === 1 || m.function === 2);
      const body = {
        function: m.function,
        address: m.address,
        count: m.count,
        format: m.format,
        unit: m.unit,
      };
      if (registers && modScalable(m.format)) {
        body.scale = String(m.scale).trim() || "1";
        body.offset = String(m.offset).trim() || "0";
      }
      if (registers && modFormatWidth(m.format) === 1 && String(m.bit) !== "") body.bit = Number(m.bit);
      const data = await postJson("/api/modbus/read", body);
      m.rows = data.rows || [];
      m.formatted = data.formatted || [];
      m.valueText = data.text || null;
      m.scaledText = data.scaled_text || null;
      // What this reply was decoded with, so the table never mixes a new
      // format or scale with an old reply.
      m.readFormat = data.format || m.format;
      m.scaled = data.scaled || null;
      m.readScale = data.scale;
      m.readOffset = data.offset;
      m.bits = data.bits || null;
      m.readBit = data.bit;
      m.readMeta =
        `${data.function_name} · ${data.count} value${data.count === 1 ? "" : "s"} from ` +
        `${data.address} · unit ${data.unit} · ${data.ms} ms` +
        (data.format_label ? ` · ${data.format_label}` : "");
      renderModRegisters();
      refreshTraffic();
      const meta = $("#modReadMeta");
      if (meta) meta.textContent = m.readMeta;
    } catch (err) {
      toast(err.message, "error");
      m.readMeta = err.message;
      const meta = $("#modReadMeta");
      if (meta) meta.textContent = m.readMeta;
    }
  }

  /** Modicon reference for a 0-based PDU address, e.g. holding 0 -> 40001. */
  function modiconRef(kind, address) {
    const base = kind === "coil" || kind === "coils" ? 0 : 4;
    const n = Number(address) + 1;
    return n <= 9999 ? `${base}${String(n).padStart(4, "0")}`
                     : `${base}${String(n).padStart(5, "0")}`;
  }

  async function modWrite() {
    const m = mod();
    // One write at a time: a double-click must never send the command twice.
    if (m.writing) return;
    m.writing = true;
    try {
      await modWriteOnce();
    } finally {
      m.writing = false;
    }
  }

  async function modWriteOnce() {
    modCapture();
    const m = mod();
    if (!m.connected) {
      toast("Connect to a Modbus device first", "error");
      return;
    }
    const raw = String(m.writeValue).trim();
    if (!raw) {
      toast("Enter a value to write", "error");
      return;
    }
    const body = { kind: m.writeKind, address: m.writeAddress, unit: m.unit, format: m.writeFormat };
    const scalable = !(m.writeKind === "coil" || m.writeKind === "coils") && modScalable(m.writeFormat);
    if (scalable) {
      body.scale = String(m.writeScale).trim() || "1";
      body.offset = String(m.writeOffset).trim() || "0";
    }
    if (m.writeKind === "coil") {
      body.value = /^(1|true|on)$/i.test(raw);
    } else if (m.writeKind === "coils") {
      body.values = raw.split(/[\s,]+/).filter(Boolean).map((tok) => /^(1|true|on)$/i.test(tok));
    } else if (m.writeKind === "register") {
      // Sent as typed: the server parses it in the chosen format (a 64-bit
      // integer would lose digits as a JavaScript number).
      body.value = raw;
    } else {
      body.values = raw.split(/[\s,]+/).filter(Boolean);
      // Every token is validated and encoded by the server in the chosen format.
    }
    // A Modbus write has no priority and no relinquish: it changes the
    // device immediately.  Always confirm, naming every part of the target.
    const target = m.mode === "rtu" ? (m.serial_port || "serial port") : `${m.host}:${m.port}`;
    const what = { coil: "Coil", coils: "Coils", register: "Holding register",
                   registers: "Holding registers" }[m.writeKind] || m.writeKind;
    const bits = m.writeKind === "coil" || m.writeKind === "coils";
    // Ask the server what it would send, without sending it, so the card
    // shows the exact registers (no masking of the value).
    let plan;
    try {
      plan = await postJson("/api/modbus/write", { ...body, dry_run: true });
    } catch (err) {
      toast(err.message, "error");
      return;
    }
    const span = plan.last_address > plan.first_address
      ? `addresses ${plan.first_address}\u2013${plan.last_address} (${modiconRef(m.writeKind, plan.first_address)}\u2013${modiconRef(m.writeKind, plan.last_address)})`
      : `address ${plan.first_address} (${modiconRef(m.writeKind, plan.first_address)})`;
    const wire = bits
      ? plan.values.map((v) => (v ? "ON" : "OFF")).join(", ")
      : plan.hex.join(" ");
    const ok = await askConfirm("mod", {
      title: "Confirm Modbus write",
      rows: [
        ["Target", target, "mono"],
        ["Unit", String(plan.unit)],
        [what, span],
        ["Value", `${raw}${bits ? "" : ` \u00b7 ${modFormatLabel(m.writeFormat)}` +
          (scalable ? modScalingText(body.scale, body.offset) : "")}`, "strong"],
        [`Function ${plan.function}`, wire, "mono"],
      ],
      note: "Modbus has no priority or relinquish: this changes the device immediately.",
      confirmLabel: "Write",
      lock: ["#modWriteBtn", "#modWriteKind", "#modWriteAddress", "#modWriteValue", "#modWriteFormat"],
    });
    if (!ok) return;
    const btn = $("#modWriteBtn");
    if (btn) btn.disabled = true;
    try {
      // The server refuses (409) if what it would send now differs from the
      // registers shown on the card.
      const data = await postJson("/api/modbus/write", { ...body, expect: plan.values });
      toast(`Wrote ${data.values.join(", ")} to ${data.address} (unit ${data.unit})`, "info");
      await modRead();
      loadAudit();
    } catch (err) {
      // The server says whether the device may have applied it; the failure
      // is in the command log either way.
      toast(err.message, "error");
      loadAudit();
    } finally {
      const again = $("#modWriteBtn");
      if (again) again.disabled = false;
    }
  }

  async function modScan() {
    modCapture();
    const m = mod();
    if (!m.connected) {
      toast("Connect to a Modbus device first", "error");
      return;
    }
    const btn = $("#modScanBtn");
    if (btn) {
      btn.disabled = true;
      btn.textContent = "Scanning…";
    }
    try {
      const data = await postJson("/api/modbus/scan", {
        start: m.scanStart,
        end: m.scanEnd,
        function: m.scanFunction,
        address: m.scanAddress,
        count: 1,
        timeout: 0.3,
      });
      m.scan = data;
      const garbledCount = Array.isArray(data.garbled) ? data.garbled.length : 0;
      toast(
        `${data.online.length} unit(s) online` +
          (garbledCount ? `, ${garbledCount} with garbled replies,` : "") +
          ` of ${data.scanned} probed`,
        garbledCount ? "warn" : "info",
      );
    } catch (err) {
      toast(err.message, "error");
    } finally {
      renderModbusView();
    }
  }

  async function modSimToggle() {
    modCapture();
    const m = mod();
    try {
      if (m.sim && m.sim.running) {
        await postJson("/api/modbus/sim/stop", {});
        m.sim = null;
        toast("Modbus simulator stopped", "info");
      } else {
        const units = String(m.simUnits)
          .split(/[\s,]+/)
          .filter(Boolean)
          .map((tok) => parseInt(tok, 10))
          .filter((n) => n >= 1 && n <= 247);
        const data = await postJson("/api/modbus/sim/start", {
          host: "127.0.0.1",
          port: m.simPort,
          units: units.length ? units : [1],
        });
        m.sim = data.simulator;
        m.host = "127.0.0.1";
        m.port = m.simPort;
        m.mode = "tcp";
        toast(`Simulator serving units ${(data.simulator.units || []).join(", ")} on ${m.simPort}`, "info");
      }
    } catch (err) {
      toast(err.message, "error");
    } finally {
      renderModbusView();
    }
  }

  function modSchedule() {
    if (state.modbusTimer) {
      clearInterval(state.modbusTimer);
      state.modbusTimer = null;
    }
    const m = mod();
    if (m.auto && m.connected) {
      state.modbusTimer = setInterval(() => {
        if (state.view === "modbus" && mod().connected) modRead();
      }, 2000);
    }
  }

  async function loadModbusPorts() {
    try {
      const data = await api("/api/modbus/ports");
      const m = mod();
      m.ports = data.ports || [];
      if (!m.serial_port && m.ports.length) m.serial_port = m.ports[0].device;
      if (state.view === "modbus") renderModbusView();
    } catch {
      /* ignore */
    }
  }

  /* ------------------------------------------------------------------- bbmd */
  async function refreshBbmd() {
    try {
      const data = await api("/api/bbmd/status");
      state.bbmd = data;
      if (state.view === "network") renderNetworkView();
    } catch {
      /* ignore */
    }
  }

  async function bbmdRegister() {
    const raw = ($("#bbmdInput") || {}).value || "";
    const ttl = Number(($("#bbmdTtl") || {}).value) || 300;
    if (!raw.trim()) {
      toast("Enter the BBMD address first", "error");
      return;
    }
    try {
      const data = await postJson("/api/bbmd/register", { bbmd: raw.trim(), ttl });
      if (data.ok === false) toast(data.error || "BBMD refused the registration", "error");
      else toast(`Registered as foreign device with ${raw.trim()}`, "info");
      await refreshBbmd();
    } catch (err) {
      toast(err.message, "error");
    }
  }

  async function bbmdUnregister() {
    try {
      const res = await postJson("/api/bbmd/unregister", {});
      const deleted = res && res.deleted;
      toast(deleted && deleted.ok === false
        ? `Registration stopped; the BBMD did not confirm removal (${deleted.message})`
        : "Foreign device registration stopped and removed from the BBMD", "info");
      await refreshBbmd();
    } catch (err) {
      toast(err.message, "error");
    }
  }

  async function bbmdTable(kind) {
    const raw = (($("#bbmdInput") || {}).value || "").trim();
    if (!raw) {
      toast("Enter the BBMD address first", "error");
      return;
    }
    try {
      const data = await api(`/api/bbmd/${kind}?bbmd=${encodeURIComponent(raw)}`);
      state.bbmdTable = { kind, target: raw, entries: data.entries || [] };
      renderBbmdList();
    } catch (err) {
      toast(err.message, "error");
    }
  }

  function renderBbmdList() {
    const list = $("#bbmdList");
    if (!list) return;
    const table = state.bbmdTable;
    if (!table) {
      const sim = (state.bbmd && state.bbmd.simulator) || {};
      const bdt = (sim.bdt || []).length;
      const fdt = (sim.fdt || []).length;
      list.innerHTML =
        '<div class="mod-empty">Read the BDT (peer BBMDs) or FDT (registered foreign devices) ' +
        `from a BBMD. Local simulator: ${bdt} BDT entr${bdt === 1 ? "y" : "ies"}, ` +
        `${fdt} FDT entr${fdt === 1 ? "y" : "ies"}.</div>`;
      return;
    }
    const label = table.kind === "bdt" ? "BDT" : "FDT";
    if (!table.entries.length) {
      list.innerHTML = `<div class="mod-empty">${label} on ${esc(table.target)} is empty.</div>`;
      return;
    }
    list.innerHTML =
      `<div class="mod-note" style="margin:0 0 6px">${label} \u00b7 ${table.entries.length} ` +
      `entr${table.entries.length === 1 ? "y" : "ies"} \u00b7 ${esc(table.target)}</div>` +
      table.entries
        .map((entry) => {
          const ttl = entry.ttl !== undefined ? `TTL ${entry.ttl} s` : "";
          const remaining = entry.remaining !== undefined ? `${entry.remaining} s left` : "";
          return (
            '<div class="scan-item"><i class="dot"></i>' +
            `<span class="unit">${esc(entry.address)}</span>` +
            `<span>:${esc(entry.port)}</span>` +
            `<span class="meta">${esc([ttl, remaining].filter(Boolean).join(" \u00b7 "))}</span></div>`
          );
        })
        .join("");
  }

  /* ---------------------------------------------------------------- settings */
  async function loadSettings() {
    try {
      state.settings = await api("/api/settings");
      state.settingsError = "";
    } catch (err) {
      // Keep the last settings bacpro sent, if any: they are still what it
      // runs on.  The Settings view says the fetch failed instead of asking
      // again on every draw (which, with bacpro not answering, was a tight
      // loop of requests).
      state.settingsError = (err && err.message) || String(err);
    }
    if (state.settings && state.settings.load_error && !state.loadErrorShown) {
      // bacpro started on the defaults: say so once, whichever view is open.
      state.loadErrorShown = true;
      toast(state.settings.load_error, "warn", 20000);
    }
    applyDensity();
    syncIfaceNote();
    showPollInterval();
    if (state.view === "settings") renderMain();
  }

  // The Settings view is generated from this schema.  Adding a setting means
  // adding one line here plus one cleaner in settings.py -- nothing else.
  const SET_SECTIONS = [
    {
      id: "discovery",
      title: "Discovery",
      note: "How a scan looks for controllers. A scan sends Who-Is and reads "
        + "each device's details; points are read when you open a device.",
      fields: [
        { key: "disc_timeout", label: "Listen for replies", type: "number",
          min: 1, max: 30, step: 0.5, unit: "s",
          hint: "3 s suits most sites. Raise it for large MS/TP trunks behind routers." },
        { key: "disc_global", label: "Include devices behind routers", type: "toggle",
          hint: "Adds a global broadcast, which reaches MS/TP and ARCNET networks. "
            + "Off: the local subnet only." },
        // Same name as the connection panel's field, which the help refers to.
        { key: "disc_networks", label: "Routed networks", type: "text",
          placeholder: "100, 200",
          hint: "Network numbers to ask directly; only for routers that do not "
            + "forward a global broadcast." },
        { key: "disc_reverify", label: "Also ask known devices directly", type: "toggle",
          hint: "Sends one Who-Is to each address already in the inventory. Finds "
            + "devices whose broadcast reply was lost." },
        { key: "disc_report_missing", label: "Flag known devices that did not answer", type: "toggle" },
      ],
    },
    {
      id: "load",
      title: "Network load",
      note: "How hard bacpro may push a live site. Every BACnet/IP read, write, "
        + "walk and scan obeys this, and so does the Modbus TCP unit sweep.",
      fields: [
        { key: "net_pace", label: "Pace", type: "select",
          options: [["gentle", "Gentle"], ["balanced", "Balanced (recommended)"],
                    ["fast", "Fast"]],
          hint: "Gentle for fragile or busy sites, Fast only on a quiet network. "
            + "Requests in flight per controller: 1 / 4, rising to 8 while it keeps up / 8; "
            + "per BACnet router: "
            + "1 / 2 / 4; per controller behind a router: 1 / 1 / 2. "
            + "Connections a Modbus TCP unit sweep holds: 1 / 4 / 8." },
      ],
    },
    {
      id: "polling",
      title: "Polling",
      note: "How often the open device is re-read. The interval stretches "
        + "automatically for large or slow devices so polling never keeps one busy.",
      fields: [
        { key: "poll_ms", label: "Refresh interval", type: "number", scale: 1000,
          min: 1, max: 60, step: 1, unit: "s" },
        { key: "poll_pause_hidden", label: "Pause while the window is in the background", type: "toggle" },
        { key: "poll_cov", label: "Update by change of value (COV)", type: "toggle",
          hint: "BACnet/IP controllers that support it report changes of the points on screen "
            + "(32 at most) as they happen, and the full poll runs five times less often. "
            + "Each point takes a place in the controller's own subscription table, which the "
            + "BMS front end uses too: leave it off where that table may be nearly full. "
            + "Changes smaller than a point's COV increment show at the next poll." },
      ],
    },
    {
      id: "writes",
      title: "Writes & overrides",
      note: "Defaults for the Command drawer. Nothing here changes what the "
        + "device accepts.",
      fields: [
        { key: "write_priority", label: "Default priority", type: "select",
          options: Array.from({ length: 14 }, (_, i) => [String(i + 3),
            i + 3 === 8 ? "8 — operator" : String(i + 3)]) },
        { key: "write_relinquish_all", label: "Relinquish also releases bacpro's own lower priorities", type: "toggle",
          hint: "On also releases the lower slots (down to 16) that bacpro wrote to this "
            + "point in this session. A slot bacpro did not write, or one above the "
            + "selected priority, is never released. Off releases only the selected slot." },
      ],
    },
    {
      id: "display",
      title: "Display",
      note: "How points are presented. Per-install only; nothing touches the "
        + "device.",
      fields: [
        { key: "disp_units", label: "Show engineering units", type: "toggle" },
        { key: "disp_decimals", label: "Decimal places", type: "number", min: 0, max: 4, step: 1 },
        { key: "disp_description", label: "Show point descriptions", type: "toggle" },
        { key: "disp_density", label: "Row density", type: "select",
          options: [["comfortable", "Comfortable"], ["compact", "Compact"]] },
        { key: "disp_scale", label: "Display scale", type: "select",
          hint: "Auto fits the console to your screen",
          options: [["auto", "Auto (fit screen)"], ["80", "80 %"], ["90", "90 %"],
                    ["100", "100 %"], ["110", "110 %"], ["125", "125 %"],
                    ["150", "150 %"], ["175", "175 %"], ["200", "200 %"]] },
        { key: "disp_tab", label: "Open device on", type: "select",
          options: [["points", "Points"], ["info", "Device info"]] },
        { key: "disp_sort", label: "Default point sort", type: "select",
          options: [["inst", "Instance"], ["type", "Type"], ["name", "Point name"],
                    ["value", "Present value"]] },
      ],
    },
    {
      id: "routing",
      title: "Routing & BBMD",
      note: "For sites the local broadcast cannot reach: register with the site "
        + "BBMD, or name the networks a router hides.",
      fields: [
        { key: "route_bbmd", label: "BBMD address", type: "text",
          placeholder: "10.0.0.5 or 10.0.0.5:47808" },
        { key: "route_ttl", label: "Foreign-device TTL", type: "number",
          min: 30, max: 3600, step: 30, unit: "s" },
        { key: "route_foreign", label: "Register as a foreign device automatically", type: "toggle",
          hint: "Before each broadcast scan, with the BBMD above." },
        { key: "route_networks", label: "Networks behind the router", type: "text",
          placeholder: "100, 200" },
      ],
    },
    {
      id: "adapters",
      title: "Adapters",
      note: "Pin the socket to one network card, add a directed broadcast "
        + "address, or use the site's own BACnet/IP UDP port.",
      fields: [
        { key: "bacnet_port", label: "BACnet/IP UDP port", type: "number",
          min: 1024, max: 65535, step: 1,
          hint: "47808 unless the site runs BACnet on another port. Scans and "
            + "addresses typed without a port use it; devices already found keep "
            + "their own." },
        { key: "adapt_iface", label: "Preferred adapter", type: "iface" },
        { key: "adapt_extra", label: "Extra broadcast addresses", type: "text",
          placeholder: "10.0.10.255, 10.0.20.255" },
      ],
    },
    {
      id: "cache",
      title: "Cache & export",
      note: "The on-disk cache remembers each controller's object list so a " +
        "second visit costs one count read instead of a full walk.",
      fields: [
        { key: "cache_hours", label: "Trust cached object lists for", type: "number",
          min: 0, max: 720, step: 1, unit: "h",
          hint: "A saved list is shown at once and its names are checked again in the "
            + "background. 0 disables the disk cache entirely." },
        { key: "export_format", label: "Export format", type: "select",
          options: [["csv", "CSV"], ["json", "JSON"]] },
      ],
    },
  ];

  function setFieldHtml(f) {
    const value = cfg(f.key);
    const id = "set_" + f.key;
    if (f.type === "toggle") {
      return (
        '<label class="set-row set-toggle" for="' + id + '">' +
        '<span class="set-label">' + esc(f.label) +
        (f.hint ? '<span class="set-hint">' + esc(f.hint) + "</span>" : "") +
        "</span>" +
        '<span class="switch"><input type="checkbox" id="' + id + '" data-key="' + f.key + '"' +
        (value ? " checked" : "") + '><span class="switch-track"></span></span></label>'
      );
    }
    let control;
    if (f.type === "select") {
      control = '<select id="' + id + '" data-key="' + f.key + '">' +
        f.options.map(([v, label]) =>
          '<option value="' + esc(v) + '"' + (String(value) === String(v) ? " selected" : "") +
          ">" + esc(label) + "</option>").join("") + "</select>";
    } else if (f.type === "iface") {
      const adapters = state.adapters || [];
      control = '<select id="' + id + '" data-key="' + f.key + '"><option value="">All adapters</option>' +
        adapters.map((a) =>
          '<option value="' + esc(a.ip) + '"' + (value === a.ip ? " selected" : "") + ">" +
          esc(a.name) + " — " + esc(a.ip) + "/" + esc(a.prefix) + (a.up ? "" : " (down)") +
          "</option>").join("") + "</select>";
    } else if (f.type === "number") {
      const shown = f.scale ? Math.round(Number(value) / f.scale) : value;
      control = '<span class="set-num"><input type="number" id="' + id + '" data-key="' + f.key +
        '" data-scale="' + (f.scale || 1) + '" min="' + f.min + '" max="' + f.max +
        '" step="' + (f.step || 1) + '" value="' + esc(shown) + '">' +
        (f.unit ? '<span class="set-unit">' + esc(f.unit) + "</span>" : "") + "</span>";
    } else {
      control = '<input type="text" id="' + id + '" data-key="' + f.key + '" value="' +
        esc(value || "") + '" placeholder="' + esc(f.placeholder || "") + '">';
    }
    return (
      '<div class="set-row"><label class="set-label" for="' + id + '">' + esc(f.label) +
      (f.hint ? '<span class="set-hint">' + esc(f.hint) + "</span>" : "") +
      "</label>" + control + "</div>"
    );
  }

  const TYPE_BLURB = {
    0: "Sensor reading \u2014 temperature, pressure, flow",
    1: "Driven analogue output \u2014 valve or damper position",
    2: "Analogue setpoint or calculated value",
    3: "Voltage-free status input \u2014 run, alarm, proof",
    4: "Relay or digital output \u2014 start/stop, enable",
    5: "Binary setpoint or software flag",
    6: "Date pattern used by schedules",
    9: "Links a detector to its notification routing",
    10: "File object \u2014 trends, graphics, configuration",
    13: "Multi-state status input \u2014 mode, stage",
    14: "Multi-state output \u2014 fan speed, valve position",
    15: "Alarm distribution list and priority",
    16: "Controller program block",
    17: "Weekly schedule driving a setpoint or output",
    19: "Multi-state setpoint or mode selector",
    45: "Whole-number setpoint or count, can be negative",
    46: "High-precision analogue value \u2014 energy totals, meters",
    48: "Whole-number count or setpoint, never negative",
    20: "Logged trend of one value",
    25: "Logged record of alarm events",
    27: "Logged trend of several values at once",
    42: "Network interface and its IP settings",
  };

  function renderSettingsView() {
    state.settingsEdited = false;
    const main = $("#main");
    const s = state.settings;
    if (!s && state.settingsError) {
      main.innerHTML =
        '<div class="empty"><div class="empty-mark">' + icon("gear") +
        "</div><h3>Settings</h3><p></p>" +
        '<button type="button" class="btn" id="settingsRetry">Retry</button></div>';
      main.querySelector("p").textContent =
        `The settings could not be read from bacpro (${state.settingsError}).`;
      $("#settingsRetry").addEventListener("click", () => {
        state.settingsError = "";
        renderSettingsView();
      });
      return;
    }
    if (!s) {
      main.innerHTML =
        '<div class="empty"><div class="empty-mark">' + icon("gear") +
        "</div><h3>Settings</h3><p>Reading settings\u2026</p></div>";
      loadSettings();
      return;
    }
    const on = new Set(s.enabled_types || []);
    const rows = (s.types || []).map((t) => {
      const checked = on.has(t.id);
      const isPoint = (s.point_types || []).includes(t.id);
      return (
        '<label class="type-row' + (isPoint ? " is-point" : "") + '">' +
        '<input type="checkbox" data-type="' + t.id + '"' +
        (checked ? " checked" : "") + ">" +
        '<span class="type-name" title="' + esc(t.name + " \u00b7 object type " + t.id) +
        '">' + esc(t.name) + "</span>" +
        '<span class="type-blurb" title="' + esc(typeBlurb(t.id)) + '">' +
        esc(TYPE_TAG[t.id] || TYPE_UNKNOWN_BLURB) + "</span>" +
        "</label>"
      );
    }).join("");

    const sections = SET_SECTIONS.map((sec) =>
      '<section class="card settings-card" id="set-' + sec.id + '">' +
      '<div class="card-head"><h3>' + esc(sec.title) + "</h3></div>" +
      (sec.note ? '<p class="settings-note">' + esc(sec.note) + "</p>" : "") +
      '<div class="set-grid">' + sec.fields.map(setFieldHtml).join("") + "</div>" +
      (sec.id === "cache"
        ? '<div class="settings-actions cache-actions">' +
          '<button class="btn ghost" id="cacheMemory">Clear memory cache</button>' +
          '<button class="btn ghost" id="cacheDisk">Clear device cache</button>' +
          '<button class="btn ghost" id="cacheLearned">Forget learned batches</button>' +
          '<span class="muted" id="cacheCount">' + inMemoryLabel(s.cache_entries) + "</span>" +
          "</div>"
        : "") +
      "</section>"
    ).join("");

    main.innerHTML =
      '<div class="view-head"><div><h2>Settings</h2>' +
      '<p class="muted">Everything bacpro does, tuned to the site. Changes are ' +
      "saved to this machine and survive a restart.</p></div>" +
      '<div class="head-actions">' +
      '<span class="settings-dirty" id="settingsDirty">No unsaved changes</span>' +
      '<button class="btn ghost" id="settingsReset">' + icon("refresh") + " Reset to defaults</button>" +
      '<button class="btn primary" id="settingsSave">' + icon("check") + " Save settings</button>" +
      "</div></div>" +
      '<div class="confirm-slot" data-confirm-slot="reset"></div>' +
      (s.load_error
        ? '<div class="warn-note settings-unreadable" role="status">' + esc(s.load_error) +
          " Check the settings below and save them.</div>"
        : "") +
      (s.save_error
        ? '<div class="warn-note settings-unsaved" role="status">The settings in use could not be ' +
          "saved to this machine (" + esc(s.save_error) + "). They apply until bacpro stops, " +
          "then go back to the last saved ones.</div>"
        : "") +
      '<div class="settings-wrap">' + sections +
      '<section class="card settings-card" id="set-types">' +
      '<div class="card-head"><h3>Object types to discover</h3>' +
      '<span class="muted" id="settingsCount"></span></div>' +
      '<p class="settings-note">Choose which object types bacpro reads from a ' +
      "controller. Types a controller does not use can be switched off to keep " +
      "the load short.</p>" +
      '<div class="type-grid">' + rows + "</div>" +
      "</section></div>" +
      "";

    const count = $("#settingsCount");
    const updateCount = () => {
      const n = main.querySelectorAll("input[data-type]:checked").length;
      count.textContent = n + " of " + (s.types || []).length + " enabled";
    };
    updateCount();
    const markDirty = () => {
      state.settingsEdited = true;
      const flag = $("#settingsDirty");
      if (flag) flag.textContent = "Unsaved changes";
    };
    main.querySelectorAll("input[data-type]").forEach((box) =>
      box.addEventListener("change", () => { updateCount(); markDirty(); })
    );
    // "input" as well: "change" comes only when a text box is left.
    main.querySelectorAll("[data-key]").forEach((input) => {
      input.addEventListener("input", markDirty);
      input.addEventListener("change", markDirty);
    });

    $("#settingsReset").addEventListener("click", resetSettings);
    $("#settingsSave").addEventListener("click", saveSettings);

    const clear = (what, label) => async () => {
      try {
        const res = await postJson("/api/cache/clear", { what });
        toast(label + " cleared" + (res.removed ? " (" + plural(res.removed, "file") + ")" : ""), "info");
        const c = $("#cacheCount");
        if (c) c.textContent = inMemoryLabel(res.cache_entries);
        state.data = null;
      } catch (err) {
        toast(err.message, "error");
      }
    };
    const cm = $("#cacheMemory"); if (cm) cm.addEventListener("click", clear("memory", "Memory cache"));
    const cd = $("#cacheDisk"); if (cd) cd.addEventListener("click", clear("disk", "Device cache"));
    const cl = $("#cacheLearned"); if (cl) cl.addEventListener("click", clear("learned", "Learned batches"));
  }

  function collectSettings() {
    const main = $("#main");
    const body = {};
    main.querySelectorAll("[data-key]").forEach((input) => {
      const key = input.dataset.key;
      if (input.type === "checkbox") {
        body[key] = input.checked;
      } else if (input.type === "number") {
        const scale = Number(input.dataset.scale) || 1;
        body[key] = Number(input.value) * scale;
      } else {
        body[key] = input.value;
      }
    });
    const enabled = [];
    main.querySelectorAll("input[data-type]:checked").forEach((box) =>
      enabled.push(Number(box.dataset.type))
    );
    body.enabled_types = enabled;
    return body;
  }

  // The server applies settings even when the disk refuses them; then they
  // last only until bacpro stops, and the toast must not say "saved".
  function settingsSavedToast(done) {
    const problem = state.settings && state.settings.save_error;
    if (!problem) {
      toast(done, "ok");
      return;
    }
    toast(`Settings applied for this session only: they could not be saved (${problem}) ` +
      "and will go back when bacpro stops.", "warn");
  }

  async function saveSettings() {
    const body = collectSettings();
    const buttons = $$("#settingsSave");
    buttons.forEach((b) => (b.disabled = true));
    try {
      const adapter = cfg("adapt_iface");
      state.settings = await postJson("/api/settings", body);
      // A new preferred adapter replaces the one picked in the panel.
      if (cfg("adapt_iface") !== adapter) state.iface = null;
      syncIfaceNote();
      // The cached object list was built under the old filter, so the open
      // device must be re-walked for the change to show.
      state.data = null;
      applyDensity();
      schedulePoll();
      settingsSavedToast("Settings saved");
      renderSettingsView();
      if (state.view === "devices" && state.selected) loadDevice(true);
    } catch (err) {
      toast(err.message, "error");
      buttons.forEach((b) => (b.disabled = false));
    }
  }

  // The BACnet/IP UDP port in use (Settings): what an address without a port
  // means.  The server's status is the truth; the saved setting comes next.
  function bacnetPort() {
    const st = state.status || {};
    return Number(st.bacnet_port)
      || Number(state.settings && state.settings.bacnet_port) || 47808;
  }

  // "1 device", "3 devices": every count label goes through here.
  function plural(n, word) {
    n = Number(n) || 0;
    return `${n} ${word}${n === 1 ? "" : "s"}`;
  }

  function inMemoryLabel(n) {
    n = n || 0;
    return plural(n, "device") + " in memory";
  }

  async function resetSettings() {
    // bacpro's own confirmation card, like every write: it says what goes
    // and what stays, Cancel has the focus, and Cancel or Esc answer no.
    const ok = await askConfirm("reset", {
      title: "Reset settings to defaults",
      rows: [
        ["Settings", "Every setting returns to its factory default, BACnet port included"],
        ["Also cleared", "Point lists held in memory: open devices are read again"],
        ["Kept", "The command log and the devices saved on this machine"],
      ],
      note: "Unsaved changes on this page are lost too.",
      confirmLabel: "Reset settings",
      tone: "danger",
      lock: ["#settingsReset", "#settingsSave"],
    });
    if (!ok) return;
    try {
      state.settings = await postJson("/api/settings/reset", {});
      state.iface = null;
      syncIfaceNote();
      state.data = null;
      applyDensity();
      schedulePoll();
      settingsSavedToast("Settings reset to defaults");
      renderSettingsView();
    } catch (err) {
      toast(err.message, "error");
    }
  }


  /* --------------------------------------------------------------- sidebar
   * The connection panel is a tool, not furniture.  It is shown only on the
   * two views that connect to something (Devices -> BACnet, Modbus -> Modbus),
   * it can be collapsed, dragged wider, and trimmed to the fields an operator
   * actually uses.  All of that is remembered per browser so the console opens
   * the way it was left.
   */
  const SB_KEY = "bacpro.sidebar.v1";
  const SB_FIELDS = [
    ["transport", "Protocol tabs (IP / MS-TP)"],
    ["iface", "Network adapter"],
    ["instance", "Device ID / range"],
    ["networks", "Routed networks (ARCNET)"],
    ["targets", "Device IP"],
    ["timeout", "Who-Is timeout"],
    ["demo", "Demo network"],
    ["serial", "Serial port"],
    ["baud", "Baud / our MAC"],
    ["maxmaster", "Max master / direction"],
    ["adaptertest", "Test adapter"],
    ["mstpbtn", "Connect to bus"],
    ["scanstrip", "Scan progress"],
    ["log", "Activity log"],
    ["devices", "Device list"],
  ];
  const SB_DEFAULT = {
    width: 320,
    collapsed: false,
    fields: Object.fromEntries(SB_FIELDS.map(([k]) => [k, true])),
  };

  function uiState() {
    if (state.ui) return state.ui;
    let saved = null;
    try {
      saved = JSON.parse(localStorage.getItem(SB_KEY) || "null");
    } catch {
      saved = null;
    }
    const merged = {
      width: Number(saved && saved.width) || SB_DEFAULT.width,
      collapsed: !!(saved && saved.collapsed),
      fields: Object.assign({}, SB_DEFAULT.fields,
                            (saved && saved.fields) || {}),
    };
    merged.width = Math.min(Math.max(merged.width, 240), 560);
    state.ui = merged;
    return merged;
  }

  function saveUi() {
    try {
      localStorage.setItem(SB_KEY, JSON.stringify(uiState()));
    } catch {
      /* private mode / quota -- layout just will not persist */
    }
  }

  const SIDEBAR_VIEWS = { devices: "bacnet", modbus: "modbus" };

  function applySidebar() {
    const ui = uiState();
    const shell = $(".shell");
    const sidebar = $("#sidebar");
    const show = $("#sbShowBtn");
    if (!shell || !sidebar) return;
    const panel = SIDEBAR_VIEWS[state.view] || null;

    shell.classList.toggle("no-sidebar", !panel);
    shell.classList.toggle("sb-hidden", !!panel && ui.collapsed);
    shell.style.setProperty("--sb-w", ui.width + "px");

    $$(".sb-panel", sidebar).forEach((node) => {
      node.hidden = node.dataset.panel !== panel;
    });

    if (show) show.hidden = !(panel && ui.collapsed);
    const sheetBtn = $("#sbMobileBtn");
    if (sheetBtn) sheetBtn.hidden = !panel;
    if (!panel) setSidebarSheet(false);

    $$(".sb-field", sidebar).forEach((node) => {
      const key = node.dataset.field;
      node.classList.toggle("hide", key ? ui.fields[key] === false : false);
    });

    // The Advanced routing disclosure is pointless once its field is hidden by
    // the customiser.
    const adv = $("#sbAdv");
    if (adv) {
      adv.hidden = ui.fields.networks === false;
    }

    // The transport panels inside the BACnet view follow the protocol tabs.
    const ipPanel = $("#panelIp");
    const mstpPanel = $("#panelMstp");
    if (ipPanel && mstpPanel) {
      const mstp = state.transport === "mstp";
      ipPanel.hidden = mstp;
      mstpPanel.hidden = !mstp;
    }
  }

  /* Tablet portrait and phones: the connection panel is a sheet over the page,
   * opened from the top bar.  It closes when a scan starts or a device is
   * picked, so the result is the next thing the operator sees. */
  const SMALL_SCREEN = window.matchMedia("(max-width: 820px)");

  function setSidebarSheet(open) {
    const shell = $(".shell");
    const sidebar = $("#sidebar");
    if (!shell || !sidebar) return;
    const btn = $("#sbMobileBtn");
    const backdrop = $("#sbBackdrop");
    const on = !!open && SMALL_SCREEN.matches;
    const was = shell.classList.contains("sb-mobile-open");
    if (on === was) return;
    shell.classList.toggle("sb-mobile-open", on);
    if (btn) btn.setAttribute("aria-expanded", String(on));
    if (backdrop) backdrop.hidden = !on;
    if (on) {
      // Land on the form, not the panel's header buttons.
      const panel = $(".sb-panel:not([hidden]) .sb-body", sidebar);
      const first = panel && Array.from(panel.querySelectorAll("button, input, select, textarea"))
        .find((node) => !node.disabled && node.offsetParent !== null);
      if (first) requestAnimationFrame(() => first.focus());
    } else if (btn && sidebar.contains(document.activeElement)) {
      btn.focus();
    }
  }

  function setSidebarCollapsed(collapsed) {
    uiState().collapsed = !!collapsed;
    saveUi();
    applySidebar();
  }

  function initSidebar() {
    const ui = uiState();
    const resize = $("#sbResize");
    const collapse = $("#sbCollapseBtn");
    const collapseMod = $("#sbModCollapseBtn");
    const show = $("#sbShowBtn");
    const customBtn = $("#sbCustomBtn");

    if (collapse) collapse.addEventListener("click", () => setSidebarCollapsed(true));
    const sheetBtn = $("#sbMobileBtn");
    if (sheetBtn) sheetBtn.addEventListener("click", () =>
      setSidebarSheet(sheetBtn.getAttribute("aria-expanded") !== "true"));
    const backdrop = $("#sbBackdrop");
    if (backdrop) backdrop.addEventListener("click", () => setSidebarSheet(false));
    // Rotating a tablet to landscape brings the docked sidebar back.
    SMALL_SCREEN.addEventListener("change", () => setSidebarSheet(false));
    if (collapseMod) collapseMod.addEventListener("click", () => setSidebarCollapsed(true));
    if (show) show.addEventListener("click", () => setSidebarCollapsed(false));

    // Advanced routing disclosure: remember whether it was left open, and open
    // it automatically when a routed network is configured (otherwise the user
    // would never see the value that is driving their scan).
    const adv = $("#sbAdv");
    if (adv) {
      try {
        const open = localStorage.getItem("bacpro.sbadv.v1");
        if (open === "1") adv.open = true;
        if (open === null && String(cfg("disc_networks") || "").trim()) adv.open = true;
      } catch { /* ignore */ }
      adv.addEventListener("toggle", () => {
        try { localStorage.setItem("bacpro.sbadv.v1", adv.open ? "1" : "0"); } catch { /* ignore */ }
      });
    }

    if (customBtn) {
      customBtn.addEventListener("click", (event) => {
        event.stopPropagation();
        toggleFieldCustomiser();
      });
    }

    if (resize) {
      let startX = 0;
      let startW = 0;
      let dragging = false;
      const move = (event) => {
        if (!dragging) return;
        const next = Math.min(Math.max(startW + (event.clientX - startX) / uiZoom, 240), 560);
        uiState().width = Math.round(next);
        $(".shell").style.setProperty("--sb-w", uiState().width + "px");
      };
      const up = () => {
        if (!dragging) return;
        dragging = false;
        document.body.classList.remove("sb-resizing");
        saveUi();
        window.removeEventListener("mousemove", move);
        window.removeEventListener("mouseup", up);
      };
      resize.addEventListener("mousedown", (event) => {
        event.preventDefault();
        dragging = true;
        startX = event.clientX;
        startW = ui.width;
        document.body.classList.add("sb-resizing");
        window.addEventListener("mousemove", move);
        window.addEventListener("mouseup", up);
      });
      // Double-click the handle to snap back to the default width.
      resize.addEventListener("dblclick", () => {
        uiState().width = SB_DEFAULT.width;
        saveUi();
        applySidebar();
      });
    }

    document.addEventListener("click", (event) => {
      const pop = $("#sbCustom");
      if (pop && !pop.hidden && !pop.contains(event.target)) pop.hidden = true;
    });
  }

  function toggleFieldCustomiser() {
    let pop = $("#sbCustom");
    if (!pop) {
      pop = el("div", "sb-custom");
      pop.id = "sbCustom";
      pop.hidden = true;
      const sidebar = $("#sidebar");
      if (!sidebar) return;
      sidebar.appendChild(pop);
    }
    if (!pop.hidden) {
      pop.hidden = true;
      return;
    }
    const ui = uiState();
    pop.innerHTML =
      "<h3>Show in the panel</h3>" +
      SB_FIELDS.map(
        ([key, label]) =>
          `<label><input type="checkbox" data-field="${key}"` +
          `${ui.fields[key] === false ? "" : " checked"}> ${esc(label)}</label>`
      ).join("") +
      '<div class="sb-custom-foot">' +
      '<button class="link-btn" id="sbCustomAll">Show all</button>' +
      '<button class="link-btn" id="sbCustomReset">Reset layout</button>' +
      "</div>";
    pop.hidden = false;
    $$("input[data-field]", pop).forEach((box) => {
      box.addEventListener("change", () => {
        uiState().fields[box.dataset.field] = box.checked;
        saveUi();
        applySidebar();
      });
    });
    const all = $("#sbCustomAll", pop);
    if (all) {
      all.addEventListener("click", () => {
        SB_FIELDS.forEach(([key]) => { uiState().fields[key] = true; });
        saveUi();
        applySidebar();
        toggleFieldCustomiser();
        toggleFieldCustomiser();
      });
    }
    const reset = $("#sbCustomReset", pop);
    if (reset) {
      reset.addEventListener("click", () => {
        state.ui = null;
        try { localStorage.removeItem(SB_KEY); } catch { /* ignore */ }
        applySidebar();
        pop.hidden = true;
      });
    }
  }

  /* ------------------------------------------------------------------- view */
  function setView(view) {
    state.view = view;
    if (view !== "settings") state.settingsEdited = false;
    $$(".rail-btn").forEach((btn) =>
      btn.classList.toggle("active", btn.dataset.view === view)
    );
    if (view !== "devices") closeDrawer();
    if (view === "commissioning") loadAudit();
    if (view === "modbus") {
      loadModbusPorts();
      modRefreshStatus();
    }
    if (view === "network") refreshBbmd();
    if (view === "settings") loadSettings();
    applySidebar();
    if (view === "modbus") renderModbusPanel();
    // Saving settings drops the point list, which may have been read under
    // the old ones: read it again on the way back, not at the next poll.
    if (view === "devices" && state.selected && !state.data && !state.loading &&
        !state.loadError) {
      loadDevice(false);
    } else {
      renderMain();
    }
    if (view === "modbus") modSchedule();
  }

  /* ------------------------------------------------------------------- csv */
  // The rows the point table is showing: same filter chip, type filter,
  // search and sort, and no Device object (friendly-bohr 248c89b).  Exports
  // use this, so "CSV" is the table on screen, as the README says.
  function tablePoints() {
    const points = ((state.data && state.data.objects) || []).filter((o) => o.type !== 8);
    return { rows: sortRows(filteredPoints(points)), total: points.length };
  }

  function exportedNote(kind, rows, total) {
    return rows.length === total
      ? `${kind} exported: ${plural(total, "point")}`
      : `${kind} exported: ${rows.length} of ${plural(total, "point")} (the filtered table)`;
  }

  /* What the screen says about a value besides the value: every row of a
   * device that stopped answering, and a row the last poll did not read,
   * shows its last value, marked.  The exports carry the same mark, so a
   * CSV taken on site never passes an old value off as a fresh reading. */
  function valueNote(o) {
    if (state.deviceStale) {
      return "last value: device not answering" +
        (state.lastUpdatedLabel ? ` (last read ${state.lastUpdatedLabel})` : "");
    }
    return o.stale ? "last value: not read in the last poll" : "";
  }

  function exportCsv() {
    if (!state.data) return;
    if (state.data.stats && state.data.stats.values_pending) {
      toast("The values are still being read. Export again in a moment.", "warn");
      return;
    }
    if (listUnchecked()) {
      toast(listIncomplete()
        ? "Exported from an incomplete list: some points or names could not be read yet."
        : "Exported from a saved list: its point names have not all been checked against " +
            "the controller yet.", "warn", 7000);
    }
    const name = state.selected ? state.selected.device.name.replace(/[^\w-]+/g, "_") : "device";
    const table = tablePoints();
    if (cfg("export_format") === "json") {
      const payload = {
        device: state.selected
          ? { instance: state.selected.instance, name: state.selected.device.name,
              address: state.selected.address }
          : null,
        exported: new Date().toISOString(),
        device_answering: !state.deviceStale,
        values_read_at: state.lastUpdatedLabel || null,
        objects: table.rows.map((o) => ({
          type: o.type, type_name: o.type_name, instance: o.instance,
          name: o.name, description: o.description || "",
          present_value: o.present_value, display: valueText(o),
          units: o.units || "", status: o.status,
          stale: !!(state.deviceStale || o.stale), value_note: valueNote(o),
        })),
      };
      const blob = new Blob([JSON.stringify(payload, null, 2)],
                            { type: "application/json;charset=utf-8" });
      const link = document.createElement("a");
      link.href = URL.createObjectURL(blob);
      link.download = `bacpro_${name}_${Date.now()}.json`;
      link.click();
      URL.revokeObjectURL(link.href);
      toast(exportedNote("JSON", table.rows, table.total), "info");
      return;
    }
    const rows = [["type", "instance", "name", "description", "present_value", "units", "status",
                   "value_note"]];
    table.rows.forEach((o) => {
      rows.push([
        o.type_name,
        o.instance,
        o.name,
        o.description || "",
        valueText(o),
        o.units || "",
        o.status,
        valueNote(o),
      ]);
    });
    const blob = new Blob([window.bacproCsv.text(rows)],
                          { type: "text/csv;charset=utf-8" });
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = `bacpro_${name}_${Date.now()}.csv`;
    link.click();
    URL.revokeObjectURL(link.href);
    toast(exportedNote("CSV", table.rows, table.total), "info");
  }

  /* ------------------------------------------------------------ simulator */
  async function toggleSimulator() {
    const btn = $("#simBtn");
    const running = btn.textContent.trim().toLowerCase() === "stop";
    btn.disabled = true;
    try {
      const data = running
        ? await postJson("/api/simulator/stop")
        : await postJson("/api/simulator/start");
      const isRunning = !!data.running;
      btn.textContent = isRunning ? "Stop" : "Start";
      $("#simDot").classList.toggle("on", isRunning);
      const devices = data.devices || [];
      $("#simDetail").textContent = isRunning
        ? `${devices.length} device${devices.length === 1 ? "" : "s"}`
        : "Stopped";
      toast(isRunning ? "Demo network started" : "Demo network stopped", "info");
      if (isRunning) {
        setTransport("ip");
        await discover();
      }
    } catch (err) {
      toast(err.message, "error");
    } finally {
      btn.disabled = false;
      refreshStatus();
    }
  }

  /* ----------------------------------------------------------------- status */
  async function refreshStatus() {
    try {
      const data = await api("/api/status");
      state.status = data;
      // The version comes from the service (VERSION file), not a copy in
      // index.html that a release could leave behind.
      const rail = $(".rail-foot");
      if (rail && data.version) rail.textContent = "v" + data.version;
      const mstp = data.mstp || {};
      syncMstpButton(!!mstp.connected);
      if (mstp.connected) {
        renderMstpStatus(mstp);
        const health = mstpHealth(mstp.status || {});
        setConnPill(health.kind, health.kind === "ok" ? "MS/TP online" : "MS/TP: " + health.text);
      } else if (state.transport === "mstp") {
        $("#mstpStatus").innerHTML = mstp.error
          ? `<span class="bad">${esc(mstp.error)}</span>`
          : '<span class="muted">Not connected</span>';
      }
      const sim = data.simulator || {};
      $("#simDot").classList.toggle("on", !!sim.running);
      $("#simBtn").textContent = sim.running ? "Stop" : "Start";
      $("#simDetail").textContent = sim.running && sim.devices
        ? `${sim.devices.length} device${sim.devices.length === 1 ? "" : "s"}`
        : "Stopped";
      if (state.transport === "ip" && !mstp.connected) {
        setConnPill("ok", "Ready");
      }
      // A client that does not own 47808 can send but cannot hear a broadcast
      // I-Am.  That looks exactly like "no devices on the network", so it gets
      // a persistent, dismissible warning rather than a silent fallback.
      if (state.transport === "ip" && !mstp.connected) {
        $("#statusPort").textContent = `UDP ${data.client_port || 47808}`;
      }
      // Informational, not an error: discovery still works from an ephemeral
      // port, and on a BMS host it is the normal state of affairs.
      renderPortBanner(data);
      if (state.view === "network") renderNetworkView();
    } catch {
      setConnPill("bad", "Service offline");
    }
  }

  // While another program holds UDP 47808 a banner says which one and what
  // it costs; the service takes the port back by itself once it is free,
  // and the banner then clears with a short confirmation.  (Ported from
  // claude/vigilant-pasteur-20dy6u, 041569a.)
  function renderPortBanner(data) {
    const banner = $("#portBanner");
    if (!banner) return;
    const warning = data.client_port_warning;
    const port = data.client_port_wanted || 47808;
    if (warning) {
      const owners = data.client_port_owners || [];
      const names = [...new Set(owners.map((o) => o.name))].join(", ");
      $("#portBannerTitle").textContent = names
        ? `UDP ${port} is in use by ${names}`
        : `UDP ${port} is in use by another program`;
      $("#portBannerText").textContent = warning;
      banner.hidden = false;
      state.portWarned = true;
    } else {
      if (state.portWarned) {
        toast(`UDP ${port} is free again \u2014 bacpro is now listening on it, ` +
          "so broadcast I-Am replies are heard.", null, 5000);
      }
      state.portWarned = false;
      banner.hidden = true;
    }
  }

  /* ------------------------------------------------------------------- wire */
  function wire() {
    $$("#transportTabs button").forEach((btn) =>
      btn.addEventListener("click", () => setTransport(btn.dataset.transport))
    );
    $("#scanBtn").addEventListener("click", discover);
    const targetsInput = $("#targetsInput");
    if (targetsInput) {
      targetsInput.addEventListener("input", updateTargetsNote);
      updateTargetsNote();
    }
    const cancelBtn = $("#scanCancel");
    if (cancelBtn) cancelBtn.addEventListener("click", cancelScan);
    const logToggle = $("#logToggle");
    if (logToggle) {
      logToggle.addEventListener("click", () => {
        const panel = $("#scanLog");
        if (!panel) return;
        panel.hidden = !panel.hidden;
        if (!panel.hidden && state.scan) renderScanLog(state.scan);
      });
    }
    const filter = $("#deviceFilter");
    if (filter) {
      filter.value = state.deviceFilter;
      filter.addEventListener("input", () => {
        state.deviceFilter = filter.value;
        renderDevices();
      });
    }
    const switcher = $("#sbSwitchSelect");
    if (switcher) {
      switcher.addEventListener("change", () => {
        const device = state.devices.find((d) => String(d.instance) === switcher.value);
        if (device) selectDevice(device);
      });
    }
    const back = $("#sbBack");
    if (back) {
      back.addEventListener("click", () => {
        if (state.selected) backToSummary(true);
      });
    }
    $("#simBtn").addEventListener("click", toggleSimulator);
    $("#refreshAll").addEventListener("click", () => {
      if (state.selected) loadDevice(true);
      else discover();
    });
    const ifaceSel = $("#ifaceSelect");
    if (ifaceSel) {
      ifaceSel.addEventListener("change", () => {
        state.iface = ifaceSel.value;
        syncIfaceNote();
      });
    }
    $("#mstpBtn").addEventListener("click", () => {
      const connected = state.status && state.status.mstp && state.status.mstp.connected;
      if (connected) disconnectMstp();
      else connectMstp();
    });
    $("#portRefresh").addEventListener("click", () => loadPorts(true));
    $("#serialPort").addEventListener("change", () => {
      $("#adapterReport").hidden = true;
      showPortHint();
    });
    $("#baudSelect").addEventListener("change", (e) => { e.target.dataset.touched = "1"; });
    $("#adapterTest").addEventListener("click", testAdapter);
    $$(".rail-btn").forEach((btn) =>
      btn.addEventListener("click", () => setView(btn.dataset.view))
    );
    $$("[data-action]").forEach((btn) =>
      btn.addEventListener("click", () => {
        const action = btn.dataset.action;
        if (action === "show-alarms") setView("alarms");
        if (action === "dismiss-banner") {
          state.bannerDismissed = true;
          updateAlarmBanner();
        }
      })
    );
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape") onEscape(event);
      if (event.key === "Enter" && !event.isComposing &&
          (event.target.id === "targetsInput" ||
           event.target.id === "instanceInput")) discover();
    });
  }

  /* ------------------------------------------------------------------- boot */
  // A bookmarked or reloaded #device-<instance> link reopens that controller.
  // The device list lives in memory, so fall back to the persisted inventory
  // registry to recover the address the controller last answered from.
  // One Escape press takes exactly one step back: close the mobile sidebar
  // sheet, else the point drawer, else leave the controller for the summary.
  // Escape typed into a field (search, value box, select) belongs to that
  // field, and a confirm dialog that handled it has already cancelled it.
  function onEscape(event) {
    if (event.defaultPrevented) return;
    const shell = $(".shell");
    if (shell && shell.classList.contains("sb-mobile-open")) { setSidebarSheet(false); return; }
    const drawer = $("#drawer");
    if (drawer && !drawer.hidden) { closeDrawer(); return; }
    const t = event.target;
    if (t && (t.isContentEditable || /^(INPUT|SELECT|TEXTAREA)$/.test(t.tagName))) return;
    if (state.selected && state.view === "devices") backToSummary();
  }

  async function restoreFromHash() {
    const match = /^#device-(\d+)$/.exec(location.hash || "");
    if (!match) return false;
    const instance = Number(match[1]);
    let device = state.devices.find((d) => Number(d.instance) === instance) || null;
    if (!device) {
      try {
        const data = await api("/api/inventory");
        const record = (data.devices || []).find((d) => Number(d.instance) === instance);
        if (record) {
          const binding = (record.bindings || []).slice(-1)[0] || {};
          device = {
            instance: record.instance,
            name: record.name,
            model: record.model,
            vendor: record.vendor,
            address: binding.address,
            port: binding.port,
            transport: binding.transport || "ip",
            network: record.network,
            mac: record.mac,
            status: "unknown",
            detail: "Restored from the device inventory",
          };
        }
      } catch { /* offline -- just show the empty state */ }
    }
    if (!device || !device.address) return false;
    if (!state.devices.some((d) => Number(d.instance) === instance)) state.devices.push(device);
    await selectDevice(device);
    return true;
  }

  // The interval the live poll really runs at: the Refresh interval setting,
  // plus a second per 250 objects, and at least four sweep-times.
  function pollDelayMs() {
    const count = (state.data && state.data.objects)
      ? state.data.objects.length : 0;
    const base = (state.settings && state.settings.poll_ms) || POLL_MS;
    const bySize = base + Math.floor(count / 250) * 1000;
    // Duty-cycle cap: wait at least four sweep-times between sweeps, so a
    // slow device (an MS/TP trunk behind a router, an old controller) is
    // never kept more than ~20% busy by polling, whatever the interval.
    const sweep = (state.data && state.data.stats && state.data.stats.sweep_ms) || 0;
    // While the controller reports the points on screen itself, the full poll
    // is only the safety net.
    return Math.min(60000, Math.max(bySize, sweep * 4) * (covOn() ? 5 : 1));
  }

  // The live poll's timer.  Each tick arms the next from the open
  // controller's size.  Opening another controller, or saving settings,
  // re-arms it at once: otherwise, after a 5,000-object controller (~24 s),
  // the timer already set ran out first and a small controller that went
  // quiet kept showing "Updated" for up to a minute.
  let pollTimer = null;
  let pollTick = null;

  function schedulePoll() {
    if (!pollTick) return;
    clearTimeout(pollTimer);
    const delay = pollDelayMs();
    showPollInterval(delay);
    pollTimer = setTimeout(pollTick, delay);
  }

  // The status bar said "Live polling 4 s" whatever the setting and the
  // poll really used (friendly-bohr 6741c55).
  function showPollInterval(delay) {
    const bar = $("#statusPoll");
    if (!bar) return;
    const ms = delay == null ? pollDelayMs() : delay;
    const secs = Math.round(ms / 100) / 10;
    bar.textContent = !state.live ? "Live polling paused"
      : covOn() ? `Change of value \u00b7 polling ${secs} s` : `Live polling ${secs} s`;
  }

  /* --------------------------------------------------- change of value (COV) */
  const COV_ASK_MS = 1000;
  const cov = { key: "", state: "off", seq: 0, busy: false, told: "" };

  function covOn() {
    return cov.state === "on" && !!state.selected && cov.key === String(state.selected.key);
  }

  // The open point first, then the rows in view.
  function pointsOnScreen() {
    const keys = state.point ? [`${state.point.type}:${state.point.instance}`] : [];
    const rows = $$("table.points tr.vrow");
    if (rows.length) {
      const view = (rows[0].closest(".table-wrap") || $("#main")).getBoundingClientRect();
      rows.forEach((tr) => {
        const r = tr.getBoundingClientRect();
        if (r.bottom > view.top && r.top < view.bottom) keys.push(tr.dataset.key);
      });
    }
    return [...new Set(keys)].map((k) => k.split(":").map(Number));
  }

  function setCovState(next, detail) {
    if (cov.state === next) return;
    cov.state = next;
    if (next === "refused" && cov.told !== cov.key) {
      cov.told = cov.key;             // once per controller, not at every retry
      toast(`This controller does not report changes of value${detail ? ` (${detail})` : ""}. ` +
            "Polling goes on as usual.", "warn", 7000);
    }
    schedulePoll();
  }

  async function covTick() {
    const sel = state.selected;
    const reading = state.data && state.data.stats && state.data.stats.values_pending;
    if (cfg("poll_cov") !== true || !state.live || !sel || state.view !== "devices" ||
        !state.data || reading || (cfg("poll_pause_hidden") && document.hidden)) {
      setCovState("off");
      return;
    }
    if (cov.busy) return;
    if (cov.key !== String(sel.key)) {
      Object.assign(cov, { key: String(sel.key), state: "off", seq: 0 });
    }
    // A write bumps loadSeq: an answer from before it must not repaint the
    // point with its old value.  A poll bumps it too; nothing is lost then,
    // because cov.seq has not moved and the next answer has the same changes.
    const seq = loadSeq;
    cov.busy = true;
    try {
      const res = await postJson("/api/cov", {
        address: sel.address, instance: sel.instance, points: pointsOnScreen(), since: cov.seq,
      });
      if (state.selected !== sel || !state.data) return;
      setCovState(res.state, res.detail);
      if (seq !== loadSeq) return;
      cov.seq = res.seq;
      if (res.rows.length) applyChanges(res.rows);
    } catch {
      setCovState("off");             // polling says what is wrong
    } finally {
      cov.busy = false;
    }
  }

  function applyChanges(rows) {
    const byKey = new Map(rows.map((r) => [`${r.type}:${r.instance}`, r]));
    (state.data.objects || []).forEach((o) => {
      const r = byKey.get(`${o.type}:${o.instance}`);
      if (!r) return;
      ["present_value", "present_value_display", "status_flags", "status", "stale"]
        .forEach((f) => { o[f] = r[f]; });
    });
    recordHistory(rows);
    renderMain();
    if (!state.point) return;
    const fresh = findObject(state.point.type, state.point.instance);
    if (fresh) {
      state.point = fresh;
      syncDrawer();
    }
  }

  function boot() {
    tickClock();
    setInterval(tickClock, 1000);
    wire();
    initSidebar();
    applySidebar();
    // Restore the point-drawer width, and keep it legal if the window shrinks.
    applyDrawerWidth(drawerWidth());
    // The point table is sized to the main pane; refit whenever the pane
    // changes shape (drawer or sidebar opening, filter bar wrapping).
    if (window.ResizeObserver) {
      let fitQueued = false;
      const refit = () => {
        if (fitQueued) return;
        fitQueued = true;
        requestAnimationFrame(() => { fitQueued = false; fitPointsTable(); });
      };
      const ro = new ResizeObserver(refit);
      ro.observe(document.getElementById("main"));
      new MutationObserver(() => {
        const bar = document.querySelector("#main .filters, #main .toolbar");
        if (bar && !bar.dataset.fitObserved) { bar.dataset.fitObserved = "1"; ro.observe(bar); }
      }).observe(document.getElementById("main"), { childList: true });
    }
    window.addEventListener("resize", () => {
      applyScale();
      applyDrawerWidth(parseInt($(".shell").style.getPropertyValue("--dw"), 10) || drawerWidth());
    });
    // Fluid back/forward: the browser buttons walk between the summary and the
    // controller you were reading, exactly like a normal page stack.
    window.addEventListener("popstate", (event) => {
      const st = event.state || {};
      if (st.bacpro === "device") {
        const device = state.devices.find((d) => String(d.instance) === String(st.inst));
        if (device) { selectDevice(device); return; }
      }
      if (state.selected) backToSummary(false);
    });
    renderEmpty();
    restoreFromHash();
    refreshStatus();
    loadAudit();
    loadPorts();
    loadInterfaces();
    loadSettings();
    // Poll with a self-scheduling timer rather than a fixed interval: a
    // 3,000-point controller needs ~94 RPM batches per sweep, and asking for
    // that every four seconds keeps the device too busy to answer the
    // operator's writes.  The delay grows with the object count.
    pollTick = () => {
      // Never stack polls.  A device with thousands of objects can take longer
      // than the interval to answer, and queueing a second sweep on top of the
      // first is what makes older controllers stop responding altogether.
      if (!state.loading && !(cfg("poll_pause_hidden") && document.hidden)) {
        // After a failed load, leave the failure page up for a while instead
        // of retrying every four seconds: a device that cannot answer would
        // make the console flicker between "Loading" and an error forever.
        const backingOff = !state.data && state.loadFailedAt &&
          Date.now() - state.loadFailedAt < 20000;
        if (!backingOff && state.live && state.selected && state.view === "devices") {
          loadDevice(false);
        }
      }
      schedulePoll();
    };
    schedulePoll();
    setInterval(covTick, COV_ASK_MS);
    setInterval(refreshStatus, 6000);
    // Heartbeat: the desktop launcher uses this to notice the page has gone
    // away when it could not track its own app-window process.
    const beat = () => {
      // Hidden too: a minimised window or a tab in the background is still
      // open, and bacpro must not close under it.
      fetch("/api/ping").catch(() => {});
    };
    beat();
    setInterval(beat, 5000);
  }

  document.addEventListener("DOMContentLoaded", boot);
})();
