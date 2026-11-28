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
      .replace(/"/g, "&quot;");
  const icon = (name, cls) =>
    `<svg class="ico ${cls || ""}"><use href="#i-${name}"></use></svg>`;

  const OBJ_BADGE = {
    0: "AI", 1: "AO", 2: "AV", 3: "BI", 4: "BO", 5: "BV",
    8: "DEV", 13: "MSI", 14: "MSO", 19: "MSV",
  };
  const COMMANDABLE = new Set([1, 2, 4, 5, 14, 19]);
  const POLL_MS = 4000;

  // Every tunable lives on the server (settings.py) and arrives in
  // state.settings.  cfg() is the single read path, with the same defaults the
  // server uses, so the UI is correct even before the first /api/settings call
  // returns.
  const CFG_DEFAULTS = {
    poll_ms: POLL_MS,
    poll_pause_hidden: true,
    disc_timeout: 3,
    disc_global: true,
    disc_networks: "",
    disc_auto_select: true,
    disc_reverify: false,
    disc_report_missing: true,
    write_priority: 8,
    write_confirm: true,
    write_relinquish_all: true,
    disp_units: true,
    disp_decimals: 1,
    disp_description: true,
    disp_density: "comfortable",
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
  }

  const state = {
    iface: "",               // local adapter IP to bind the Who-Is socket to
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
    live: true,
    loading: false,
    loadError: null,         // message shown when a device could not be read
    loadFailedAt: 0,         // when the last load failed (poll back-off)
    audit: [],
    status: null,
    history: new Map(),      // "type:instance" -> [numbers]
    bannerDismissed: false,
    lastUpdated: null,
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
    } catch (err) {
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
      document.body.appendChild(toastHost);
    }
    const node = el("div", "toast" + (kind ? " " + kind : ""), esc(message));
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

  async function loadPorts() {
    const select = $("#serialPort");
    try {
      const data = await api("/api/mstp/ports");
      const ports = data.ports || [];
      if (!ports.length) {
        select.innerHTML = '<option value="">No serial ports found</option>';
        return;
      }
      const current = select.value;
      select.innerHTML = ports
        .map((p) => {
          const label = p.description ? `${p.device} — ${p.description}` : p.device;
          return `<option value="${esc(p.device)}">${esc(label)}</option>`;
        })
        .join("");
      if (current && ports.some((p) => p.device === current)) select.value = current;
    } catch (err) {
      select.innerHTML = '<option value="">Port scan failed</option>';
    }
  }

  async function connectMstp() {
    const port = $("#serialPort").value;
    if (!port) {
      toast("Select a serial port first", "error");
      return;
    }
    const btn = $("#mstpBtn");
    btn.disabled = true;
    btn.innerHTML = '<span class="spinner"></span> Connecting…';
    $("#mstpStatus").innerHTML = '<span class="muted">Opening port…</span>';
    try {
      const data = await postJson("/api/mstp/connect", {
        port,
        baud: Number($("#baudSelect").value),
        mac: Number($("#macInput").value),
        max_master: Number($("#maxMasterInput").value),
      });
      renderMstpStatus(data);
      toast(`MS/TP master online on ${port}`, "info");
      setConnPill("ok", "MS/TP online");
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

  function renderMstpStatus(data) {
    const st = (data && data.status) || {};
    const rows = [
      `<span class="ok">Connected</span> · ${esc(st.port || $("#serialPort").value)}`,
      `MAC ${esc(st.mac)} · ${esc(st.baud)} baud · max ${esc(st.max_master)}`,
    ];
    if (st.stats) {
      const s = st.stats;
      rows.push(
        `tokens ${esc(s.tokens)} · frames ${esc(s.frames_sent)}/${esc(s.frames_received)}` +
          ` · crc ${esc(s.crc_errors)} · timeouts ${esc(s.timeouts)}`
      );
    }
    $("#mstpStatus").innerHTML = rows.join("<br>");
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
      const current = state.iface || "";
      sel.innerHTML = '<option value="">All adapters</option>' +
        state.adapters.map((a) =>
          `<option value="${esc(a.ip)}">${esc(a.name)} \u2014 ${esc(a.ip)}/${a.prefix}` +
          (a.up ? "" : " (down)") + "</option>").join("");
      sel.value = state.adapters.some((a) => a.ip === current) ? current : "";
      state.iface = sel.value;
      syncIfaceNote();
    } catch (err) {
      /* an interface list is a nicety -- never block a scan on it */
    }
  }

  function syncIfaceNote() {
    const note = $("#ifaceNote");
    if (!note) return;
    const chosen = (state.adapters || []).find((a) => a.ip === state.iface);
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
    return {
      transport: state.transport,
      timeout: Number($("#timeoutSelect").value) || Number(cfg("disc_timeout")) || 3,
      targets: $("#targetsInput").value.trim(),
      instances,
      networks,
      // The global broadcast is what reaches an ARCNET or MS/TP segment behind
      // a router.  It costs one extra datagram and is off only when the
      // operator has explicitly trimmed the panel.
      global: cfg("disc_global") === false ? "0" : "1",
      iface: state.iface || cfg("adapt_iface") || "",
    };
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
        state.selected.device = match;
        state.selected.address = deviceAddress(match);
        $("#stationName").textContent = match.name || `Device ${match.instance}`;
        $("#topbarPath").textContent =
          `Device ${match.instance} \u00b7 ${match.vendor || ""}`;
      }
    }
    renderDevices();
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
        setConnPill("ok", `${counts.discovered || 0} devices`);
        if (state.scanTimer) clearInterval(state.scanTimer);
        state.scanTimer = null;
        if (payload.phase === "failed") {
          toast(payload.error || "Scan failed", "error");
        } else if (payload.cancelled) {
          toast("Scan cancelled \u2014 completed results kept", "info");
        } else if (!state.devices.length) {
          toast("No BACnet devices answered the Who-Is", "error");
        } else {
          const unread = (counts.unreadable || 0) + (counts.refused || 0);
          toast(
            `${counts.discovered} device${counts.discovered === 1 ? "" : "s"}` +
              (unread ? ` \u00b7 ${unread} could not be read` : ""),
            unread ? "warn" : "info"
          );
        }
        refreshStatus();
        // Opening the first device automatically is what an operator expects
        // after a scan on a small site; on a large one it is a nuisance, so it
        // is a setting.  Only ever fires when nothing is selected yet.
        if (!state.selected && cfg("disc_auto_select") && state.devices.length
            && payload.phase !== "failed" && !payload.cancelled) {
          selectDevice(state.devices[0]);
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
    setScanBusy(true);
    setConnPill("warn", "Scanning");
    if (state.scanTimer) clearInterval(state.scanTimer);
    state.scanTimer = null;
    try {
      const params = scanParams();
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
      // Prefer a device we can actually read: auto-selecting a silent row
      // would drop the operator on a failure page for no reason.
      const firstReadable =
        state.devices.find((d) => d.status === "identified") ||
        state.devices.find((d) => d.status === "probing");
      if (firstReadable) selectDevice(firstReadable);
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
    return isMstp ? String(device.mac) : `${device.address}:${device.port || 47808}`;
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

  function renderDevices() {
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
    state.selected = {
      address: deviceAddress(device),
      instance: device.instance,
      key: deviceKey(device),
      device,
    };
    state.point = null;
    state.priority = null;
    state.tab = cfg("disp_tab") === "info" ? "info" : "points";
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
// from, direct on 47808, routed with DNET/SADR, and back through a BBMD.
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
    "inbound UDP 47808 for bacpro; on a routed or NAT'd link, check that the " +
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
    const url = "/api/diagnose?address=" + encodeURIComponent(device.address) +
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
        (r.source_port ? ' <span class="diag-port">from ' + r.source_port +
          "</span>" : "") + "</td><td>" + Math.round(r.ms) + " ms</td><td>" +
        detail + "</td></tr>";
    }).join("");
    out.innerHTML =
      '<div class="diag-wrap"><table class="diag-table"><thead><tr>' +
      "<th>Route</th><th>Sent to</th><th>Time</th><th>Result</th>" +
      "</tr></thead><tbody>" + rows + "</tbody></table></div>" +
      (data.working
        ? '<p class="diag-note ok">Working route: <b>' + esc(data.working) +
          "</b>. bacpro will use this from now on.</p>"
        : '<p class="diag-note bad">No route answered. ' +
          esc(diagAdvice(data)) + "</p>");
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
      const data = await api("/api/device?" + params.toString());
      if (seq !== loadSeq) return;   // superseded by a newer request
      state.data = data;
      recordHistory(data.objects || []);
      state.lastUpdated = new Date();
      $("#statusUpdated").textContent =
        `Updated ${data.loaded_at || state.lastUpdated.toLocaleTimeString()}`;
      renderMain();
      renderDevices();
      updateAlarmBanner();
      if (refresh) {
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

  function findObject(type, instance) {
    if (!state.data) return null;
    return (state.data.objects || []).find(
      (o) => o.type === type && o.instance === instance
    );
  }

  function recordHistory(objects) {
    objects.forEach((o) => {
      if (typeof o.present_value !== "number") return;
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

  function deviceChips(device) {
    return (
      `<span class="chip mono">Device ${esc(device.instance)}</span>` +
      (device.status && device.status !== "identified"
        ? `<span class="chip ${device.status === "probing" ? "" : "red"}">${esc(
            { probing: "Reading\u2026", unreadable: "Unreadable", refused: "Refused",
              conflict: "Conflict", silent: "Silent" }[device.status] || device.status
          )}</span>`
        : "") +
      `<span class="chip blue">${esc(device.vendor)}</span>` +
      `<span class="chip">${esc(device.model)}</span>` +
      `<span class="chip ${device.system_status === "Operational" ? "ok" : ""}">${esc(device.system_status)}</span>` +
      `<span class="chip mono">${esc(device.transport === "mstp" ? "MS/TP " + device.mac : device.address + ":" + device.port)}</span>`
    );
  }

  function statsTiles(stats) {
    return (
      statTile("Objects", stats.objects || 0, "") +
      statTile("Alarms", stats.alarms || 0, stats.alarms ? "alarm" : "") +
      statTile("Faults", stats.faults || 0, stats.faults ? "fault" : "") +
      statTile("Overridden", stats.overrides || 0, stats.overrides ? "override" : "")
    );
  }

  function renderMain() {
    const main = $("#main");
    if (state.view === "alarms") return renderAlarmsView();
    if (state.view === "commissioning") return renderAuditView();
    if (state.view === "network") return renderNetworkView();
    if (state.view === "modbus") return renderModbusView();
    if (state.view === "settings") return renderSettingsView();

    if (!state.selected) return renderEmpty();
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
      `<b>${esc(device.name)}</b><span>/</span><span id="crumbTab"></span>` +
      `<span class="grow"></span><span class="muted" id="crumbCount"></span>`;
    main.appendChild(crumb);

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
    if (count) count.textContent = `${objects.length} objects`;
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

  function renderEmpty() {
    const main = $("#main");
    main.dataset.deviceKey = "";
    main.innerHTML =
      '<div class="empty"><div class="empty-mark">' + icon("building") + "</div>" +
      "<h3>No device selected</h3>" +
      "<p>Run a Who-Is scan from the sidebar, or start the demo network to explore " +
      "the console with a simulated building. Every read and write goes through the " +
      "same BACnet services used on a live job.</p></div>";
  }

  /* ---------------------------------------------------------------- points */
  function pointGroup(type) {
    if (type === 0 || type === 1 || type === 2) return "analog";
    if (type === 3 || type === 4 || type === 5) return "binary";
    if (type === 13 || type === 14 || type === 19) return "multistate";
    return "other";
  }

  const FILTER_TYPES = {
    analog: [0, 1, 2],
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
      if (state.filter === "commandable" && !COMMANDABLE.has(o.type)) return false;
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
        if (wrap) wrap.replaceWith(buildTable(points));
      } else if (event.target.id === "sortBy") {
        const key = event.target.value;
        state.sort = key ? { key, dir: state.sort.key === key ? -state.sort.dir : 1 }
                         : { key: null, dir: 1 };
        const wrap = panel.querySelector(".table-wrap");
        if (wrap) wrap.replaceWith(buildTable(points));
      }
    });

    toolbar.addEventListener("click", (event) => {
      const chip = event.target.closest(".filter-chip");
      if (chip) {
        state.filter = chip.dataset.filter;
        renderPoints(panel, points);
        return;
      }
      if (event.target.closest("#livePill")) {
        state.live = !state.live;
        $("#statusPoll").textContent = state.live ? "Live polling 4 s" : "Live polling paused";
        renderPoints(panel, points);
      }
    });
    const search = toolbar.querySelector("#pointSearch");
    search.addEventListener("input", () => {
      state.search = search.value;
      const wrap = panel.querySelector(".table-wrap");
      if (wrap) wrap.replaceWith(buildTable(points));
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

  function pointRowHtml(o) {
    const badge = OBJ_BADGE[o.type] || String(o.type);
    const objClass = OBJ_BADGE[o.type] ? `obj-${o.type}` : "obj-other";
    const selected =
      state.point && state.point.type === o.type && state.point.instance === o.instance;
    return (
      `<tr class="vrow${selected ? " selected" : ""}" data-key="${o.type}:${o.instance}" ` +
      `style="height:${rowH()}px">` +
      `<td><span class="obj-badge ${objClass}">${esc(badge)}</span></td>` +
      `<td class="inst">${esc(o.instance)}</td>` +
      `<td><div class="point-name"><span>${esc(o.name)}</span>` +
      (o.written
        ? `<span class="written-badge" title="Written by bacpro${o.written.priority ? " at priority " + esc(o.written.priority) : ""}${o.written.time ? " at " + esc(o.written.time) : ""}">` +
          `<svg class="ico"><use href="#i-pencil"></use></svg>WRITTEN</span>`
        : "") +
      `</div>` +
      (o.description && cfg("disp_description")
        ? `<div class="point-desc">${esc(o.description)}</div>` : "") +
      "</td>" +
      `<td class="pv">${esc(o.present_value_display)}</td>` +
      `<td class="units">${esc(cfg("disp_units") ? (o.units || "") : "")}</td>` +
      `<td class="spark-cell">${sparkline(o)}</td>` +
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
      "<th style='width:64px'>Units</th><th style='width:110px'>Trend</th>" +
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
      const fresh = buildTable(points);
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
      `<span>${rows.length} of ${points.length} points</span>` +
      (state.data && state.data.stats && state.data.stats.skipped_types
        ? `<span class="muted">${state.data.stats.skipped_types} objects hidden by Settings</span>`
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
      body.innerHTML = html;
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
    body.addEventListener("click", (event) => {
      const tr = event.target.closest("tr[data-key]");
      if (!tr) return;
      const [type, instance] = tr.dataset.key.split(":");
      const obj = findObject(Number(type), Number(instance));
      if (obj) openDrawer(obj);
    });
    wrap._rows = rows;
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

  function infoInventoryRows() {
    const counts = {};
    (state.data.objects || []).forEach((o) => {
      counts[o.type_name] = (counts[o.type_name] || 0) + 1;
    });
    return Object.keys(counts)
      .sort()
      .map((name) => `<div class="info-row"><dt>${esc(name)}</dt><dd>${counts[name]}</dd></div>`)
      .join("");
  }

  function renderDeviceInfo(panel, device) {
    panel.innerHTML = "";
    const grid = el("div", "info-grid");
    const card = el("div", "info-card");
    card.id = "infoIdentity";
    card.innerHTML = "<h3>Device identity</h3>" + infoIdentityRows(device);
    grid.appendChild(card);

    const card2 = el("div", "info-card");
    card2.id = "infoInventory";
    card2.innerHTML = "<h3>Object inventory</h3>" + infoInventoryRows();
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
    if (identity) identity.innerHTML = "<h3>Device identity</h3>" + infoIdentityRows(device);
    const inventory = $("#infoInventory");
    if (inventory) inventory.innerHTML = "<h3>Object inventory</h3>" + infoInventoryRows();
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
    state.point = o;
    state.priority = null;
    state.cmdDirty = false;
    $(".shell").classList.add("drawer-open");
    $("#drawer").hidden = false;
    renderDrawer();
    $$("table.points tbody tr").forEach((tr) => tr.classList.remove("selected"));
    loadPriority(o);
  }

  function closeDrawer() {
    state.point = null;
    state.priority = null;
    state.cmdDirty = false;
    $(".shell").classList.remove("drawer-open");
    const drawer = $("#drawer");
    drawer.hidden = true;
    drawer.innerHTML = "";
  }

  async function loadPriority(o) {
    if (!state.selected || !COMMANDABLE.has(o.type)) return;
    try {
      const params = new URLSearchParams({
        address: state.selected.address,
        object_type: o.type,
        instance: o.instance,
      });
      const data = await api("/api/priority?" + params.toString());
      state.priority = data.priority_array || null;
      if (state.point && state.point.type === o.type && state.point.instance === o.instance) {
        syncDrawer();
      }
    } catch (err) {
      state.priority = null;
    }
  }

  function renderDrawer() {
    const drawer = $("#drawer");
    const o = state.point;
    if (!o) return;
    // Keep anything the operator has typed: a rebuild must never discard a
    // half-entered command.
    const keep = state.cmdDirty
      ? {
          value: $("#cmdValue") ? $("#cmdValue").value : null,
          priority: $("#cmdPriority") ? $("#cmdPriority").value : null,
        }
      : null;
    const commandable = COMMANDABLE.has(o.type);
    const activeSlot = state.priority
      ? state.priority.findIndex((v) => v !== null && v !== undefined)
      : -1;

    drawer.innerHTML = "";
    const head = el("div", "drawer-head");
    head.innerHTML =
      `<div class="drawer-top"><span class="obj-badge ${OBJ_BADGE[o.type] ? "obj-" + o.type : "obj-other"}">${esc(OBJ_BADGE[o.type] || o.type)}</span>` +
      `<h2>${esc(o.name)}</h2>` +
      `<button class="icon-btn" id="drawerClose" title="Close">${icon("close")}</button></div>` +
      `<div class="drawer-sub">${esc(o.type_name)} ${esc(o.instance)}` +
      (o.description ? " · " + esc(o.description) : "") + "</div>" +
      `<div class="drawer-value"><span class="big" id="drawerBig">${esc(controlDisplay(o).text)}</span>` +
      `<span class="u">${esc(o.units || "")}</span>` +
      `<span class="status-badge ${statusClass(o.status)}" id="drawerStatus" style="margin-left:auto">${esc(o.status)}</span></div>`;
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
      `<dt>Object</dt><dd>${esc(o.type_name)}</dd>` +
      `<dt>Instance</dt><dd>${esc(o.instance)}</dd>` +
      `<dt>Status flags</dt><dd>${esc(flagText)}</dd>` +
      `<dt>Units</dt><dd>${esc(o.units || "—")}</dd>` +
      `<dt>Commandable</dt><dd>${commandable ? "Yes" : "No"}</dd>` +
      `<dt>Raw value</dt><dd>${esc(rawValue(o.present_value))}</dd>` +
      "</dl>";
    body.appendChild(kv);

    if (commandable) {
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
          val.classList.add(active ? "active" : "prio-null");
          val.textContent = formatPriorityValue(v, o);
          tr.appendChild(num);
          tr.appendChild(val);
        });
        table.appendChild(tr);
      }
      prio.appendChild(table);
      if (activeSlot >= 0) {
        const note = el("div", "muted");
        note.id = "prioNote";
        note.style.cssText = "font-size:10.5px;margin-top:6px";
        note.textContent = `Currently driven from priority ${activeSlot + 1}.`;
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

    if (keep) {
      const valueInput = $("#cmdValue");
      const priorityInput = $("#cmdPriority");
      if (valueInput && keep.value !== null) valueInput.value = keep.value;
      if (priorityInput && keep.priority !== null) priorityInput.value = keep.priority;
      markCommandDirty();
    }
  }

  // Refresh the live parts of the drawer without touching the command form.
  function syncDrawer() {
    const o = state.point;
    if (!o) return;
    const big = $("#drawerBig");
    if (big) big.textContent = controlDisplay(o).text;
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
          cell.textContent = formatPriorityValue(v, o);
          cell.classList.toggle("active", active);
          cell.classList.toggle("prio-null", !active);
        });
      }
      const note = $("#prioNote");
      if (note) {
        const slot = values.findIndex((v) => v !== null && v !== undefined);
        note.hidden = slot < 0;
        if (slot >= 0) note.textContent = `Currently driven from priority ${slot + 1}.`;
      }
    }
  }

  /* The control value of a commandable point is the value at the lowest
   * occupied priority slot -- priority 1 beats priority 16.  The controller
   * normally computes this into present-value, but showing the driving slot
   * explicitly means the drawer can never disagree with the priority array
   * underneath it. */
  function controlDisplay(o) {
    if (state.priority && COMMANDABLE.has(o.type)) {
      const slot = state.priority.findIndex((v) => v !== null && v !== undefined);
      if (slot >= 0) {
        return { text: formatPriorityValue(state.priority[slot], o), slot };
      }
    }
    return { text: o.present_value_display, slot: -1 };
  }

  function formatPriorityValue(value, o) {
    if (value === null || value === undefined) return "NULL";
    if (typeof value === "number") {
      if (o.type === 3 || o.type === 4 || o.type === 5) return value ? "Active" : "Inactive";
      if (o.state_text && o.state_text[value - 1]) return o.state_text[value - 1];
      return Number.isInteger(value) ? String(value) : value.toFixed(2);
    }
    if (typeof value === "boolean") return value ? "Active" : "Inactive";
    return String(value);
  }

  function buildCommandPanel(o) {
    const section = el("div", "drawer-section");
    section.innerHTML = "<h4>Command / manual override</h4>";
    const form = el("div", "command");

    let valueControl;
    if (o.type === 3 || o.type === 4 || o.type === 5) {
      valueControl =
        '<select id="cmdValue"><option value="1">Active / On</option>' +
        '<option value="0">Inactive / Off</option></select>';
    } else if (o.type === 19 && Array.isArray(o.state_text) && o.state_text.length) {
      valueControl =
        '<select id="cmdValue">' +
        o.state_text
          .map((t, i) => `<option value="${i + 1}">${esc(i + 1)} — ${esc(t)}</option>`)
          .join("") +
        "</select>";
    } else {
      const current = typeof o.present_value === "number"
        ? (Number.isInteger(o.present_value) ? o.present_value : o.present_value.toFixed(2))
        : "";
      valueControl =
        `<input id="cmdValue" type="number" step="any" value="${esc(current)}" placeholder="value">`;
    }

    form.innerHTML =
      `<div class="row"><label>Value${valueControl}</label>` +
      `<label>Priority<select id="cmdPriority">` +
      Array.from({ length: 16 }, (_, i) => {
        const p = i + 1;
        const sel = p === Number(cfg("write_priority")) ? " selected" : "";
        const label = p === 8 ? "8 — operator" : String(p);
        return `<option value="${p}"${sel}>${label}</option>`;
      }).join("") +
      "</select></label></div>" +
      '<div class="command-actions">' +
      `<button class="btn primary" id="cmdWrite">${icon("bolt")} Write</button>` +
      `<button class="btn" id="cmdRelinquish">Relinquish</button></div>` +
      '<div class="cmd-hold" id="cmdHold" hidden>Holding your entered value — live ' +
      'polling will not overwrite it. <button class="link-btn" id="cmdReset">use live value</button></div>' +
      '<div class="warn-note">Writes go to the live device. Priority 8 is the normal ' +
      "operator level; 1–2 override safety logic. Relinquish writes NULL to release " +
      "the slot and return the point to automatic control.</div>";
    section.appendChild(form);

    form.querySelector("#cmdWrite").addEventListener("click", () => submitWrite(o, false));
    form.querySelector("#cmdRelinquish").addEventListener("click", () => submitWrite(o, true));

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

  async function submitWrite(o, relinquish) {
    if (!state.selected) return;
    const priority = Number($("#cmdPriority").value);
    let value = null;
    if (!relinquish) {
      const raw = $("#cmdValue").value;
      if (raw === "" || raw === null) {
        toast("Enter a value to write", "error");
        return;
      }
      value = raw;
      if (o.type === 3 || o.type === 4 || o.type === 5) value = raw === "1" || raw === "true";
      else if (o.type === 19) value = Number(raw);
      else if (o.type === 0 || o.type === 1 || o.type === 2) value = Number(raw);
    }
    if (cfg("write_confirm")) {
      const what = relinquish
        ? `Relinquish ${o.name}? The point returns to automatic control.`
        : `Write ${value} to ${o.name} at priority ${priority}?`;
      if (!window.confirm(what)) return;
    }
    const btn = $("#cmdWrite");
    const relBtn = $("#cmdRelinquish");
    btn.disabled = relBtn.disabled = true;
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
        relinquish_all: relinquish && cfg("write_relinquish_all") !== false,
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
      toast(
        relinquish
          ? `Relinquished ${o.name}${cleared && cleared.length ? ` (P${cleared.join(", P")})` : " on all priorities"}`
          : `Wrote ${value} to ${o.name} @ P${priority}`,
        "info"
      );
      // A write makes the point "written by the user"; a full relinquish
      // clears that badge again.
      o.written = relinquish ? null : { priority, value, time: "just now" };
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
      toast(err.message, "error");
      loadAudit();
    } finally {
      btn.disabled = relBtn.disabled = false;
      btn.innerHTML = original;
    }
  }

  function formatDisplay(o, value) {
    if (value === null || value === undefined) return "—";
    if (o.type === 3 || o.type === 4 || o.type === 5) return value ? "On" : "Off";
    if (o.type === 19 && o.state_text && o.state_text[value - 1]) return o.state_text[value - 1];
    if (o.type === 0 || o.type === 1 || o.type === 2) {
      if (typeof value !== "number") return String(value);
      const places = Math.max(0, Math.min(4, Number(cfg("disp_decimals")) || 0));
      return value.toFixed(places);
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
    const list = el("div", "audit-list");
    alarms.forEach((alarm) => {
      const row = el("div", "audit-row");
      row.innerHTML =
        `<span class="audit-time">${esc(alarm.status)}</span>` +
        `<div><div class="audit-main"><b>${esc(alarm.name)}</b> \u00b7 ` +
        `${esc(alarm.type_name)} ${esc(alarm.instance)}</div>` +
        `<div class="audit-sub">${esc(alarm.description || "No description")} \u00b7 ` +
        `present value ${esc(alarm.present_value_display)}</div></div>` +
        `<span class="outcome ${alarm.status === "Fault" ? "failed" : ""}">${esc(alarm.status)}</span>`;
      list.appendChild(row);
    });
    main.appendChild(list);
  }

  /* ------------------------------------------------------------------ audit */
  async function loadAudit() {
    try {
      const data = await api("/api/audit");
      state.audit = data.entries || [];
      if (state.view === "commissioning") renderAuditView();
    } catch (err) {
      /* ignore */
    }
  }

  function renderAuditView() {
    const main = $("#main");
    main.innerHTML = "";
    const head = el("div", "device-header");
    const ok = state.audit.filter((e) => e.outcome === "ok" || (!e.outcome && !e.error)).length;
    const failed = state.audit.filter((e) => e.outcome === "failed" || (!e.outcome && e.error)).length;
    head.innerHTML =
      '<div class="device-title"><h1>Command log</h1>' +
      `<div class="chips"><span class="chip">${state.audit.length} operations</span>` +
      `<span class="chip ok">${ok} ok</span>` +
      `<span class="chip red">${failed} failed</span></div></div>` +
      `<div class="header-actions"><button class="btn" id="auditRefresh">${icon("refresh")} Refresh</button></div>`;
    main.appendChild(head);
    head.querySelector("#auditRefresh").addEventListener("click", loadAudit);

    if (!state.audit.length) {
      main.appendChild(
        el("div", "note", "No commands issued yet. Writes and relinquishes appear here with time, point, value, priority and outcome.")
      );
      return;
    }
    const list = el("div", "audit-list");
    state.audit.forEach((entry) => {
      const row = el("div", "audit-row");
      const isModbus = String(entry.type || "").startsWith("modbus");
      const stamp =
        typeof entry.time === "number"
          ? new Date(entry.time * 1000).toLocaleTimeString()
          : entry.time;
      if (isModbus) {
        const verb =
          entry.type === "modbus-connect"
            ? "connect"
            : entry.type === "modbus-write"
            ? `write ${(entry.values || []).join(", ")}`
            : String(entry.type);
        row.innerHTML =
          `<span class="audit-time">${esc(stamp)}</span>` +
          `<div><div class="audit-main"><b>Modbus</b> \u00b7 ${esc(verb)}` +
          (entry.type === "modbus-write" ? ` @ ${esc(entry.address)}` : "") +
          "</div>" +
          `<div class="audit-sub">${esc(entry.target || "")} \u00b7 unit ${esc(entry.unit)}` +
          (entry.kind ? ` \u00b7 ${esc(entry.kind)}` : "") +
          (entry.error ? " \u00b7 " + esc(entry.error) : "") +
          "</div></div>" +
          `<span class="outcome ${entry.error ? "failed" : "ok"}">${entry.error ? "failed" : "ok"}</span>`;
        list.appendChild(row);
        return;
      }
      const valueText =
        entry.action === "relinquish" ? "RELINQUISH" : JSON.stringify(entry.value);
      row.innerHTML =
        `<span class="audit-time">${esc(stamp)}</span>` +
        `<div><div class="audit-main"><b>${esc(entry.point || entry.object)}</b> \u00b7 ` +
        `${esc(entry.action)} ${esc(valueText)}` +
        (entry.priority ? ` @ P${esc(entry.priority)}` : "") + "</div>" +
        `<div class="audit-sub">${esc(entry.device || "")} \u00b7 ${esc(entry.address)} \u00b7 ${esc(entry.object)}` +
        (entry.error ? " \u00b7 " + esc(entry.error) : "") + "</div></div>" +
        `<span class="outcome ${entry.outcome === "ok" ? "ok" : "failed"}">${esc(entry.outcome)}</span>`;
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
      `<span class="chip">${state.devices.length} devices</span></div></div>`;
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
            ["Baud", (st.mstp && st.mstp.baud) || "—"],
            ["Our MAC", (st.mstp && st.mstp.mac) || "—"],
            ["Max master", (st.mstp && st.mstp.max_master) || "—"],
            ["Connected", st.mstp && st.mstp.connected ? "Yes" : "No"],
          ]
        : [
            ["Mode", "BACnet/IP"],
            ["UDP port", "47808"],
            ["Local port", st.client_port || "—"],
            ["Simulator", st.simulator && st.simulator.running ? "Running" : "Stopped"],
            ["Demo devices", st.simulator && st.simulator.devices ? st.simulator.devices.length : 0],
          ];
    transportRows.forEach(([k, v]) => {
      const row = el("div", "info-row");
      row.innerHTML = `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`;
      card1.appendChild(row);
    });
    grid.appendChild(card1);

    const card2 = el("div", "info-card");
    card2.innerHTML = "<h3>MS/TP link statistics</h3>";
    const mstpStatus = (st.mstp && st.mstp.status) || {};
    const stats = mstpStatus.stats || {};
    const statRows = [
      ["Tokens passed", stats.tokens],
      ["Frames sent", stats.frames_sent],
      ["Frames received", stats.frames_received],
      ["CRC errors", stats.crc_errors],
      ["Timeouts", stats.timeouts],
      ["Polls", stats.polls],
      ["Next station", mstpStatus.ns],
    ];
    statRows.forEach(([k, v]) => {
      const row = el("div", "info-row");
      row.innerHTML = `<dt>${esc(k)}</dt><dd>${esc(v === undefined || v === null ? "—" : v)}</dd>`;
      card2.appendChild(row);
    });
    grid.appendChild(card2);
    main.appendChild(grid);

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
      `<i class="dot ${foreign ? "on" : ""}"></i>` +
      "<span>" +
      (foreign
        ? `Registered with ${esc(foreign.bbmd)} \u00b7 TTL ${esc(foreign.ttl)} s \u00b7 ` +
          `${esc(foreign.age)} s ago`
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
      state.devices.forEach((d) => {
        const row = el("div", "info-row");
        row.innerHTML =
          `<dt>${esc(d.name)}</dt><dd>#${esc(d.instance)} · ` +
          `${esc(d.transport === "mstp" ? "MAC " + d.mac : d.address + ":" + d.port)}</dd>`;
        card3.appendChild(row);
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
  const MOD_FORMATS = [
    { value: "u16", label: "Unsigned 16-bit" },
    { value: "i16", label: "Signed 16-bit" },
    { value: "u32", label: "Unsigned 32-bit" },
    { value: "i32", label: "Signed 32-bit" },
    { value: "f32", label: "Float 32-bit" },
    { value: "f32s", label: "Float 32-bit (word swap)" },
    { value: "hex", label: "Hex" },
    { value: "bin", label: "Binary" },
  ];

  function modDefaults() {
    return {
      mode: "tcp",
      host: "127.0.0.1",
      port: 502,
      serial_port: "",
      baudrate: 9600,
      parity: "N",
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
      auto: false,
      // write form
      writeKind: "register",
      writeAddress: 0,
      writeValue: "",
      writeFormat: "u16",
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
    m.parity = val("#modParity", m.parity);
    m.unit = Number(val("#modUnit", m.unit)) || m.unit;
    m.timeout = Number(val("#modTimeout", m.timeout)) || m.timeout;
    m.function = Number(val("#modFunction", m.function));
    m.address = Number(val("#modAddress", m.address));
    m.count = Number(val("#modCount", m.count));
    m.format = val("#modFormat", m.format);
    m.writeKind = val("#modWriteKind", m.writeKind);
    m.writeAddress = Number(val("#modWriteAddress", m.writeAddress));
    m.writeValue = val("#modWriteValue", m.writeValue);
    m.writeFormat = val("#modWriteFormat", m.writeFormat);
    m.scanStart = Number(val("#modScanStart", m.scanStart));
    m.scanEnd = Number(val("#modScanEnd", m.scanEnd));
    m.scanFunction = Number(val("#modScanFunction", m.scanFunction));
    m.scanAddress = Number(val("#modScanAddress", m.scanAddress));
    m.simPort = Number(val("#modSimPort", m.simPort)) || m.simPort;
    m.simUnits = val("#modSimUnits", m.simUnits);
  }

  function modOption(list, selected) {
    return list
      .map(
        (item) =>
          `<option value="${item.value}"${String(item.value) === String(selected) ? " selected" : ""}>${esc(item.label)}</option>`
      )
      .join("");
  }

  function renderModbusPanel() {
    const host = $("#sbModbusBody");
    if (!host) return;
    const m = mod();
    host.innerHTML =
      '<div class="sb-field" data-field="transport">' +
      '<div class="segmented" id="modModeTabs">' +
      `<button data-mode="tcp" class="${m.mode === "tcp" ? "active" : ""}">Modbus TCP</button>` +
      `<button data-mode="rtu" class="${m.mode === "rtu" ? "active" : ""}">RTU \u00b7 RS-485</button>` +
      "</div></div>" +
      '<div class="sb-field" data-field="iface">' +
      (m.mode === "tcp"
        ? '<label class="field"><span>Host</span>' +
          `<input id="modHost" value="${esc(m.host)}" placeholder="192.168.1.20" autocomplete="off"></label>` +
          '<label class="field"><span>Port</span>' +
          `<input id="modPort" type="number" min="1" max="65535" value="${esc(m.port)}"></label>`
        : '<label class="field"><span>Serial port</span><select id="modSerial">' +
          modPortOptions(m) +
          "</select></label>" +
          '<label class="field"><span>Baud</span><select id="modBaud">' +
          [1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200]
            .map((b) => `<option${b === m.baudrate ? " selected" : ""}>${b}</option>`)
            .join("") +
          "</select></label>" +
          '<label class="field"><span>Parity</span><select id="modParity">' +
          ["N", "E", "O"]
            .map((p) => `<option${p === m.parity ? " selected" : ""}>${p}</option>`)
            .join("") +
          "</select></label>") +
      "</div>" +
      '<div class="sb-field" data-field="instance">' +
      '<div class="field-row">' +
      '<label class="field"><span>Unit ID</span>' +
      `<input id="modUnit" type="number" min="1" max="247" value="${esc(m.unit)}"></label>` +
      '<label class="field"><span>Timeout s</span>' +
      `<input id="modTimeout" type="number" min="0.2" max="10" step="0.1" value="${esc(m.timeout)}"></label>` +
      "</div></div>" +
      '<div class="sb-field" data-field="timeout">' +
      `<button class="btn ${m.connected ? "" : "primary"} block" id="modConnectBtn">` +
      `${m.connected ? icon("close") + " Disconnect" : icon("cable") + " Connect"}</button>` +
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
      '<label class="field"><span>Address</span>' +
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
      "100 + 7·n, a float 21.5 sits at 40001/2 (address 100), a 32-bit counter 123456 at 110/111. " +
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
      '<label class="field"><span>Start address</span>' +
      `<input id="modAddress" type="number" min="0" max="65535" value="${esc(m.address)}"></label>` +
      '<label class="field"><span>Quantity</span>' +
      `<input id="modCount" type="number" min="1" max="125" value="${esc(m.count)}"></label>` +
      '<label class="field"><span>Format</span><select id="modFormat"' + (bits ? " disabled" : "") + ">" +
      modOption(MOD_FORMATS, m.format) +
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
      if (m.rows.length) modRead();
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
      '<label class="field"><span>Address</span>' +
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
      '<button class="btn" id="modWriteBtn">' + icon("bolt") + " Write</button>" +
      "</div>" +
      '<div class="mod-note">Writes go out immediately on the wire and are recorded in the ' +
      "Commissioning log. Float and 32-bit formats occupy two registers.</div>";
    main.appendChild(writer);

    writer.querySelector("#modWriteKind").addEventListener("change", () => {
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
      } catch (err) {
        /* nothing to clear */
      }
      refreshTraffic();
    });

    renderModScanList();
    renderModRegisters();
    refreshTraffic();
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
            `<td>${fc}</td><td>${esc(t.request)}</td>${resp}` +
            `<td class="num">${esc(t.ms)}</td></tr>`
          );
        })
        .join("");
      wrap.innerHTML =
        '<table class="reg traffic"><thead><tr><th>Time</th><th>Unit</th><th>FC</th>' +
        "<th>Request</th><th>Response</th><th>ms</th></tr></thead>" +
        `<tbody>${rows}</tbody></table>`;
    } catch (err) {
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
          `${esc(p.device)}${p.description ? " — " + esc(p.description) : ""}</option>`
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
    if (!online.length) {
      list.innerHTML =
        `<div class="mod-empty">Scanned ${esc(scanned)} unit IDs in ${esc(elapsed)} s — nothing answered.</div>`;
      return;
    }
    const identified = online.filter((i) => i.identification).length;
    list.innerHTML =
      `<div class="mod-note" style="margin:0 0 6px">${online.length} online \u00b7 ` +
      `${identified} identified \u00b7 ${offline_count} silent \u00b7 ${esc(elapsed)} s</div>` +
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
        .join("");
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
    const formatted = m.formatted || [];
    const wide = ["u32", "i32", "f32", "u32s", "i32s", "f32s"].includes(m.format);
    const width = wide ? 2 : 1;
    const rows = m.rows
      .map((row, index) => {
        if (bits) {
          return (
            `<tr><td>${esc(row.address)}</td><td>${esc(row.raw)}</td><td>—</td>` +
            `<td class="${row.value ? "bool-on" : "bool-off"}">${row.value ? "ON" : "OFF"}</td></tr>`
          );
        }
        const slot = Math.floor(index / width);
        const value =
          index % width === 0 && formatted[slot] !== undefined ? formatted[slot] : "\u2026";
        return (
          `<tr><td>${esc(row.address)}</td><td>${esc(row.raw)}</td>` +
          `<td>${esc(row.hex || "")}</td><td class="val">${esc(value)}</td></tr>`
        );
      })
      .join("");
    wrap.innerHTML =
      '<table class="reg"><thead><tr><th>Address</th><th>Raw</th><th>Hex</th><th>Value</th></tr></thead>' +
      `<tbody>${rows}</tbody></table>`;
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
    } catch (err) {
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
    modCapture();
    try {
      const data = await postJson("/api/modbus/read", {
        function: m.function,
        address: m.address,
        count: m.count,
        format: m.format,
        unit: m.unit,
      });
      m.rows = data.rows || [];
      m.formatted = data.formatted || [];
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

  async function modWrite() {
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
    if (m.writeKind === "coil") {
      body.value = /^(1|true|on)$/i.test(raw);
    } else if (m.writeKind === "coils") {
      body.values = raw.split(/[\s,]+/).filter(Boolean).map((tok) => /^(1|true|on)$/i.test(tok));
    } else if (m.writeKind === "register") {
      body.value = m.writeFormat === "f32" || m.writeFormat === "f32s" ? Number(raw) : raw;
    } else {
      body.values = raw.split(/[\s,]+/).filter(Boolean);
      if (m.writeFormat === "f32" || m.writeFormat === "f32s" ||
          m.writeFormat === "u32" || m.writeFormat === "i32" ||
          m.writeFormat === "f32s") {
        body.values = [Number(raw)];
      }
    }
    try {
      const data = await postJson("/api/modbus/write", body);
      toast(`Wrote ${data.values.join(", ")} to ${data.address} (unit ${data.unit})`, "info");
      await modRead();
      loadAudit();
    } catch (err) {
      toast(err.message, "error");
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
      toast(`${data.online.length} unit(s) online of ${data.scanned} probed`, "info");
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
    } catch (err) {
      /* ignore */
    }
  }

  /* ------------------------------------------------------------------- bbmd */
  async function refreshBbmd() {
    try {
      const data = await api("/api/bbmd/status");
      state.bbmd = data;
      if (state.view === "network") renderNetworkView();
    } catch (err) {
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
      await postJson("/api/bbmd/unregister", {});
      toast("Foreign device registration stopped", "info");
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
    } catch (err) {
      state.settings = null;
    }
    applyDensity();
    if (state.view === "settings") renderMain();
  }

  // The Settings view is generated from this schema.  Adding a setting means
  // adding one line here plus one cleaner in settings.py -- nothing else.
  const SET_SECTIONS = [
    {
      id: "discovery",
      title: "Discovery",
      note: "How bacpro looks for controllers. The global broadcast is what " +
        "reaches an ARCNET or MS/TP segment behind a BACnet router; routed " +
        "networks let you name those segments directly.",
      fields: [
        { key: "disc_timeout", label: "Who-Is wait", type: "number",
          min: 1, max: 30, step: 0.5, unit: "s",
          hint: "How long to listen for I-Am replies. 3 s suits most sites." },
        { key: "disc_global", label: "Global broadcast", type: "toggle",
          hint: "Send DNET 0xFFFF so routers forward the Who-Is downstream." },
        { key: "disc_networks", label: "Routed networks", type: "text",
          placeholder: "100, 200", hint: "ARCNET / MS-TP network numbers behind a router." },
        { key: "disc_auto_select", label: "Open first device after a scan", type: "toggle" },
        { key: "disc_reverify", label: "Re-verify known devices", type: "toggle",
          hint: "Re-read a device that was already in the inventory." },
        { key: "disc_report_missing", label: "Report devices that stopped answering", type: "toggle" },
      ],
    },
    {
      id: "polling",
      title: "Polling",
      note: "How often the open device is re-read. The real interval also grows " +
        "with the object count, so a 3,000-point controller is never asked for " +
        "more than it can answer.",
      fields: [
        { key: "poll_ms", label: "Refresh interval", type: "number", scale: 1000,
          min: 1, max: 60, step: 1, unit: "s" },
        { key: "poll_pause_hidden", label: "Pause while the window is in the background", type: "toggle" },
      ],
    },
    {
      id: "writes",
      title: "Writes & overrides",
      note: "Defaults for the Command drawer. Nothing here changes what the " +
        "device accepts -- only what bacpro pre-fills and asks first.",
      fields: [
        { key: "write_priority", label: "Default priority", type: "select",
          options: Array.from({ length: 16 }, (_, i) => [String(i + 1),
            i + 1 === 8 ? "8 — operator" : String(i + 1)]) },
        { key: "write_confirm", label: "Ask before writing", type: "toggle" },
        { key: "write_relinquish_all", label: "Relinquish clears every priority", type: "toggle",
          hint: "Off releases only the slot selected in the drawer." },
      ],
    },
    {
      id: "display",
      title: "Display",
      note: "How points are presented. These are per-install preferences and do " +
        "not touch the device.",
      fields: [
        { key: "disp_units", label: "Show engineering units", type: "toggle" },
        { key: "disp_decimals", label: "Decimal places", type: "number", min: 0, max: 4, step: 1 },
        { key: "disp_description", label: "Show point descriptions", type: "toggle" },
        { key: "disp_density", label: "Row density", type: "select",
          options: [["comfortable", "Comfortable"], ["compact", "Compact"]] },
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
      note: "For sites where the BACnet/IP broadcast domain does not reach the " +
        "controllers: register as a foreign device with the site BBMD, or list " +
        "the networks a router is hiding.",
      fields: [
        { key: "route_bbmd", label: "BBMD address", type: "text",
          placeholder: "10.0.0.5 or 10.0.0.5:47808" },
        { key: "route_ttl", label: "Foreign-device TTL", type: "number",
          min: 30, max: 3600, step: 30, unit: "s" },
        { key: "route_foreign", label: "Register as a foreign device automatically", type: "toggle" },
        { key: "route_networks", label: "Networks behind the router", type: "text",
          placeholder: "100, 200" },
      ],
    },
    {
      id: "adapters",
      title: "Adapters",
      note: "Pin the socket to one network card, or add a directed broadcast " +
        "address for a subnet that does not answer 255.255.255.255.",
      fields: [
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
          hint: "0 disables the disk cache entirely." },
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
          esc(a.name) + " — " + esc(a.ip) + "/" + a.prefix + (a.up ? "" : " (down)") +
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

  function renderSettingsView() {
    const main = $("#main");
    const s = state.settings;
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
        '<span class="type-name">' + esc(t.name) + "</span>" +
        '<span class="type-id">' + t.id + "</span>" +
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
          '<span class="muted" id="cacheCount">' + (s.cache_entries || 0) + " devices in memory</span>" +
          "</div>"
        : "") +
      "</section>"
    ).join("");

    main.innerHTML =
      '<div class="view-head"><div><h2>Settings</h2>' +
      '<p class="muted">Everything bacpro does, tuned to the site. Changes are ' +
      "saved to this machine and survive a restart.</p></div>" +
      '<div class="head-actions">' +
      '<button class="btn ghost" id="settingsReset">' + icon("refresh") + " Reset to defaults</button>" +
      '<button class="btn primary" id="settingsSave">' + icon("check") + " Save settings</button>" +
      "</div></div>" +
      '<div class="settings-wrap">' + sections +
      '<section class="card settings-card" id="set-types">' +
      '<div class="card-head"><h3>Object types to discover</h3>' +
      '<span class="muted" id="settingsCount"></span></div>' +
      '<p class="settings-note">A controller often carries dozens of Files, ' +
      "Trend Logs and Programs that this tool never reads. Leaving them off " +
      "stops bacpro asking for them at all \u2014 on a site controller with 64 " +
      "Files and 79 Trend Logs that is 162 objects and, on some controllers, " +
      "over a minute of timeouts.</p>" +
      '<div class="type-grid">' + rows + "</div>" +
      "</section></div>" +
      '<div class="settings-bar"><span class="muted" id="settingsDirty">No unsaved changes</span>' +
      '<button class="btn primary" id="settingsSave2">' + icon("check") + " Save settings</button></div>";

    const count = $("#settingsCount");
    const updateCount = () => {
      const n = main.querySelectorAll("input[data-type]:checked").length;
      count.textContent = n + " of " + (s.types || []).length + " enabled";
    };
    updateCount();
    const markDirty = () => {
      const flag = $("#settingsDirty");
      if (flag) flag.textContent = "Unsaved changes";
    };
    main.querySelectorAll("input[data-type]").forEach((box) =>
      box.addEventListener("change", () => { updateCount(); markDirty(); })
    );
    main.querySelectorAll("[data-key]").forEach((input) =>
      input.addEventListener("change", markDirty)
    );

    $("#settingsReset").addEventListener("click", resetSettings);
    $("#settingsSave").addEventListener("click", saveSettings);
    $("#settingsSave2").addEventListener("click", saveSettings);

    const clear = (what, label) => async () => {
      try {
        const res = await postJson("/api/cache/clear", { what });
        toast(label + " cleared" + (res.removed ? " (" + res.removed + " files)" : ""), "info");
        const c = $("#cacheCount");
        if (c) c.textContent = (res.cache_entries || 0) + " devices in memory";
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

  async function saveSettings() {
    const body = collectSettings();
    const buttons = $$("#settingsSave, #settingsSave2");
    buttons.forEach((b) => (b.disabled = true));
    try {
      state.settings = await postJson("/api/settings", body);
      // The cached object list was built under the old filter, so the open
      // device must be re-walked for the change to show.
      state.data = null;
      applyDensity();
      toast("Settings saved", "ok");
      renderSettingsView();
      if (state.view === "devices" && state.selected) loadDevice(true);
    } catch (err) {
      toast(err.message, "error");
      buttons.forEach((b) => (b.disabled = false));
    }
  }

  async function resetSettings() {
    if (!window.confirm("Reset every setting to its factory default?")) return;
    try {
      state.settings = await postJson("/api/settings/reset", {});
      state.data = null;
      applyDensity();
      toast("Settings reset to defaults", "ok");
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
    ["targets", "Directed targets"],
    ["timeout", "Who-Is timeout"],
    ["demo", "Demo network"],
    ["serial", "Serial port"],
    ["baud", "Baud / our MAC"],
    ["maxmaster", "Max master"],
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
    } catch (err) {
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
    } catch (err) {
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

    $$(".sb-field", sidebar).forEach((node) => {
      const key = node.dataset.field;
      node.classList.toggle("hide", key ? ui.fields[key] === false : false);
    });

    // The Advanced routing disclosure is pointless once both of its fields are
    // hidden by the customiser.
    const adv = $("#sbAdv");
    if (adv) {
      const both = ui.fields.networks === false && ui.fields.targets === false;
      adv.hidden = both;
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
      } catch (err) { /* ignore */ }
      adv.addEventListener("toggle", () => {
        try { localStorage.setItem("bacpro.sbadv.v1", adv.open ? "1" : "0"); } catch (err) { /* ignore */ }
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
        const next = Math.min(Math.max(startW + (event.clientX - startX), 240), 560);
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
        try { localStorage.removeItem(SB_KEY); } catch (err) { /* ignore */ }
        applySidebar();
        pop.hidden = true;
      });
    }
  }

  /* ------------------------------------------------------------------- view */
  function setView(view) {
    state.view = view;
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
    renderMain();
    if (view === "modbus") modSchedule();
  }

  /* ------------------------------------------------------------------- csv */
  function exportCsv() {
    if (!state.data) return;
    const name = state.selected ? state.selected.device.name.replace(/[^\w-]+/g, "_") : "device";
    if (cfg("export_format") === "json") {
      const payload = {
        device: state.selected
          ? { instance: state.selected.instance, name: state.selected.device.name,
              address: state.selected.address }
          : null,
        exported: new Date().toISOString(),
        objects: (state.data.objects || []).map((o) => ({
          type: o.type, type_name: o.type_name, instance: o.instance,
          name: o.name, description: o.description || "",
          present_value: o.present_value, display: o.present_value_display,
          units: o.units || "", status: o.status,
        })),
      };
      const blob = new Blob([JSON.stringify(payload, null, 2)],
                            { type: "application/json;charset=utf-8" });
      const link = document.createElement("a");
      link.href = URL.createObjectURL(blob);
      link.download = `bacpro_${name}_${Date.now()}.json`;
      link.click();
      URL.revokeObjectURL(link.href);
      toast("JSON exported", "info");
      return;
    }
    const rows = [["type", "instance", "name", "description", "present_value", "units", "status"]];
    (state.data.objects || []).forEach((o) => {
      rows.push([
        o.type_name,
        o.instance,
        o.name,
        o.description || "",
        o.present_value_display,
        o.units || "",
        o.status,
      ]);
    });
    const csv = rows
      .map((r) => r.map((cell) => `"${String(cell).replace(/"/g, '""')}"`).join(","))
      .join("\r\n");
    const blob = new Blob([csv], { type: "text/csv;charset=utf-8" });
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = `bacpro_${name}_${Date.now()}.csv`;
    link.click();
    URL.revokeObjectURL(link.href);
    toast("CSV exported", "info");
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
      const mstp = data.mstp || {};
      if (mstp.connected) {
        renderMstpStatus({ status: mstp.status || {} });
        setConnPill("ok", "MS/TP online");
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
      if (data.client_port_warning && !state.portWarned) {
        state.portWarned = true;
        toast(data.client_port_warning, "info", 9000);
      }
      if (state.view === "network") renderNetworkView();
    } catch (err) {
      setConnPill("bad", "Service offline");
    }
  }

  /* ------------------------------------------------------------------- wire */
  function wire() {
    $$("#transportTabs button").forEach((btn) =>
      btn.addEventListener("click", () => setTransport(btn.dataset.transport))
    );
    $("#scanBtn").addEventListener("click", discover);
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
      if (event.key === "Escape") closeDrawer();
      if (event.key === "Enter" && (event.target.id === "targetsInput" ||
                                    event.target.id === "instanceInput")) discover();
    });
  }

  /* ------------------------------------------------------------------- boot */
  function boot() {
    tickClock();
    setInterval(tickClock, 1000);
    wire();
    initSidebar();
    applySidebar();
    renderEmpty();
    refreshStatus();
    loadAudit();
    loadPorts();
    loadInterfaces();
    loadSettings();
    // Poll with a self-scheduling timer rather than a fixed interval: a
    // 3,000-point controller needs ~94 RPM batches per sweep, and asking for
    // that every four seconds keeps the device too busy to answer the
    // operator's writes.  The delay grows with the object count.
    const pollDelay = () => {
      const count = (state.data && state.data.objects)
        ? state.data.objects.length : 0;
      const base = (state.settings && state.settings.poll_ms) || POLL_MS;
      return Math.min(30000, base + Math.floor(count / 250) * 1000);
    };
    const poll = () => {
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
      setTimeout(poll, pollDelay());
    };
    setTimeout(poll, pollDelay());
    setInterval(refreshStatus, 6000);
    // Heartbeat: the desktop launcher uses this to notice the page has gone
    // away when it could not track its own app-window process.
    const beat = () => {
      if (document.visibilityState === "visible") fetch("/api/ping").catch(() => {});
    };
    beat();
    setInterval(beat, 5000);
  }

  document.addEventListener("DOMContentLoaded", boot);
})();
