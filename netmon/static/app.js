/* NetMon dashboard */
(() => {
  "use strict";

  // ------------------------------------------------------------------ state
  const S = {
    devices: new Map(),       // name -> device
    links: [],
    alarms: new Map(),        // id -> active alarm
    events: [],
    panels: [],
    thresholds: {},
    demo: false,
    me: { username: "", role: "admin", auth_enabled: false },
    view: "command",
    openDev: null,            // switch name, or "panel:<name>"
    selPort: null,
    portFilter: "all",
    chartRange: "day",
    swVlans: null,            // {dev, vlans, byId} for the open switch, from /api/devices/<name>/vlans
    vlanFilter: null,         // VLAN id: the port table shows only that VLAN's ports
  };
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const store = {
    get(k, d) { try { const v = localStorage.getItem(k); return v === null ? d : v; } catch { return d; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch { /* private mode */ } },
  };
  const isAdmin = () => S.me.role === "admin";

  async function api(path, opts = {}) {
    const o = { ...opts, headers: { ...(opts.headers || {}) } };
    if (o.method && o.method !== "GET") o.headers["X-Requested-With"] = "netmon";
    const r = await fetch(path, o);
    if (r.status === 401) { location.href = "/login"; throw new Error("login required"); }
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
    return r.json();
  }

  // ------------------------------------------------------------------ formatters
  const fmtBps = (b) => {
    if (!b) return "0";
    const u = ["bps", "Kbps", "Mbps", "Gbps"]; let i = 0;
    while (b >= 1000 && i < u.length - 1) { b /= 1000; i++; }
    return `${b < 10 ? b.toFixed(1) : Math.round(b)} ${u[i]}`;
  };
  const fmtSpeed = (m) => !m ? "—" : m >= 1000 ? `${m / 1000}G` : `${m}M`;
  const fmtTime = (ts) => {
    if (!ts) return "—";
    const d = new Date(ts * 1000), now = new Date();
    const t = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
    return d.toDateString() === now.toDateString() ? t : `${d.toLocaleDateString([], { month: "short", day: "numeric" })} ${t.slice(0, 5)}`;
  };
  const fmtDur = (sec) => {
    sec = Math.max(0, Math.floor(sec));
    const d = Math.floor(sec / 86400), h = Math.floor(sec % 86400 / 3600), m = Math.floor(sec % 3600 / 60), s = sec % 60;
    if (d) return `${d}d ${h}h`;
    if (h) return `${h}h ${m}m`;
    if (m) return `${m}m ${String(s).padStart(2, "0")}s`;
    return `${s}s`;
  };
  const ago = (ts) => ts ? `${fmtDur(Date.now() / 1000 - ts)} ago` : "—";
  const model = (d) => { const m = (d.sysdescr || "").match(/\(([^)]+)\)/); return m ? m[1] : ""; };
  const patchText = (p) => p.patch ? `${p.patch.panel}/${p.patch.panel_port}${p.patch.location ? ", " + p.patch.location : ""}` : "";

  // ------------------------------------------------------------------ helpers
  const linkPortSet = () => {
    const s = new Set();
    for (const l of S.links) { s.add(`${l.a_device}|${l.a_port}`); s.add(`${l.b_device}|${l.b_port}`); }
    return s;
  };
  const alarmKeys = () => new Set([...S.alarms.values()].filter((a) => a.severity === "critical").flatMap((a) => [a.key, ...(a.also || [])]));
  const portClass = (dev, p, akeys) => {
    if (p.admin !== "up") return "admin";
    if (akeys.has(`${dev.name}|${p.name}`)) return "alarm";
    if (p.oper === "up") return "up";
    return ["down", "lowerLayerDown", "notPresent"].includes(p.oper) ? "down" : "unk";   // unknown: not read
  };
  const physical = (p) => !/^(Po|Vl|Lo|Tu|Nu)/i.test(p.name);
  const envState = { 1: "ok", 2: "warn", 3: "bad", 4: "bad", 5: "na", 6: "bad" };
  const healthSummary = (d) => {
    const h = d.health || {};
    const temps = h.temps || [];
    const maxT = temps.reduce((m, t) => Math.max(m, t.value ?? -1), -1);
    const worst = (arr) => arr.reduce((w, x) => Math.max(w, x.state === 5 ? 1 : x.state), 1);
    return {
      cpu: h.cpu, mem: h.mem_pct, temp: maxT >= 0 ? maxT : null,
      tempState: envState[worst(temps)], fanState: envState[worst(h.fans || [])], psuState: envState[worst(h.psus || [])],
      fans: (h.fans || []).length, psus: (h.psus || []).length,
      poe: d.poe,
    };
  };

  // ------------------------------------------------------------------ severity (same levels as the Problems page)
  const LEVELS = ["disaster", "high", "average", "warning", "information"];
  const LEVEL_LABEL = { disaster: "Disaster", high: "High", average: "Average", warning: "Warning", information: "Info" };
  const levelOf = (a) => {       // mirrors netmon/ops.py problem_level()
    const key = a.key || "", sev = a.severity;
    if (sev === "info") return "information";
    if (key.endsWith("|*")) return sev === "critical" ? "disaster" : "average";
    if (key.includes("|#")) {
      const kind = key.split("|#")[1].split(":")[0];
      if (sev === "critical") return "high";
      return ["temp", "fan", "psu", "loss"].includes(kind) ? "average" : "warning";
    }
    return sev === "critical" ? "high" : "warning";
  };
  const shell = window.NetMonShell || { icon: () => "", setPage() {}, setStatus() {}, setConn() {}, slot: () => null };
  const I = shell.icon;

  // ------------------------------------------------------------------ topology
  const css = (n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
  let COLORS = {};
  const readColors = () => {
    COLORS = {
      surface: css("--surface"), surface2: css("--surface-2"), line: css("--line-2"), line3: css("--line-3"),
      text: css("--text"), text2: css("--text-2"), text3: css("--text-3"), text4: css("--text-4"),
      ok: css("--ok"), warn: css("--warn"), crit: css("--crit"), unk: css("--unk"), accent: css("--accent"),
      critFill: css("--crit-fill"), onCrit: css("--on-crit"), cool: css("--cool"),
      font: css("--font"), mono: css("--mono"), light: document.documentElement.dataset.theme === "light",
    };
  };
  readColors();
  const statusColor = (s) => ({ up: COLORS.ok, warning: COLORS.warn, down: COLORS.crit }[s] || COLORS.unk);
  const alpha = (hex, a) => {            // "#rrggbb" + alpha -> rgba()
    const m = /^#([0-9a-f]{6})$/i.exec(hex || "");
    if (!m) return hex;
    const n = parseInt(m[1], 16);
    return `rgba(${n >> 16},${(n >> 8) & 255},${n & 255},${a})`;
  };
  const rrect = (ctx, x, y, w, h, r) => { ctx.beginPath(); ctx.moveTo(x + r, y); ctx.arcTo(x + w, y, x + w, y + h, r); ctx.arcTo(x + w, y + h, x, y + h, r); ctx.arcTo(x, y + h, x, y, r); ctx.arcTo(x, y, x + w, y, r); ctx.closePath(); };

  // a switch on the map: name, IP, a status rail and a ports-up gauge
  function switchRenderer({ ctx, id, x, y, state: { selected, hover } }) {
    const d = S.devices.get(id);
    if (!d) return { drawNode() {}, nodeDimensions: { width: 10, height: 10 } };
    const core = d.role === "core";
    ctx.font = `600 ${core ? 13 : 12}px ${COLORS.font}`;
    const nameW = ctx.measureText(d.name).width;
    ctx.font = `400 10.5px ${COLORS.mono}`;
    const ipW = ctx.measureText(d.host).width;
    const w = Math.max(nameW, ipW) + 34, h = core ? 46 : 42;
    const c = statusColor(d.status), down = d.status === "down";
    const nAl = [...S.alarms.values()].filter((a) => a.device === id && a.severity !== "info").length;
    return {
      drawNode() {
        const x0 = x - w / 2, y0 = y - h / 2;
        ctx.save();
        rrect(ctx, x0, y0, w, h, 6);
        ctx.fillStyle = down ? COLORS.critFill : COLORS.surface2;
        ctx.fill();
        ctx.lineWidth = selected || down ? 2 : 1;
        ctx.strokeStyle = selected ? COLORS.accent : down ? COLORS.crit : hover ? COLORS.line3 : COLORS.line;
        ctx.stroke();
        // status rail
        ctx.fillStyle = c;
        rrect(ctx, x0 + 6, y0 + 8, 3, h - 16, 1.5); ctx.fill();
        // text
        ctx.textBaseline = "alphabetic"; ctx.textAlign = "left";
        ctx.fillStyle = COLORS.text; ctx.font = `600 ${core ? 13 : 12}px ${COLORS.font}`;
        ctx.fillText(d.name, x0 + 17, y0 + (core ? 20 : 18));
        ctx.fillStyle = COLORS.cool; ctx.font = `400 10.5px ${COLORS.mono}`;
        ctx.fillText(d.host, x0 + 17, y0 + (core ? 35 : 32));
        // ports-up gauge along the bottom edge
        if (d.ports_total && d.last_poll) {
          const gw = w - 23, pct = d.ports_up / d.ports_total;
          ctx.fillStyle = alpha(COLORS.text3, .18); ctx.fillRect(x0 + 17, y0 + h - 6, gw, 2);
          ctx.fillStyle = alpha(c, .9); ctx.fillRect(x0 + 17, y0 + h - 6, gw * pct, 2);
        }
        // alarm badge
        if (nAl) {
          ctx.fillStyle = COLORS.crit; ctx.beginPath(); ctx.arc(x0 + w - 2, y0 + 2, 8, 0, Math.PI * 2); ctx.fill();
          ctx.fillStyle = COLORS.onCrit; ctx.font = `600 10px ${COLORS.mono}`; ctx.textAlign = "center"; ctx.fillText(String(nAl), x0 + w - 2, y0 + 5.5);
        }
        ctx.restore();
      },
      nodeDimensions: { width: w, height: h },
    };
  }
  function panelRenderer({ ctx, id, x, y, state: { hover } }) {
    const name = id.slice(6);
    ctx.font = `500 10.5px ${COLORS.mono}`;
    const w = ctx.measureText(name).width + 18, h = 22;
    return {
      drawNode() {
        ctx.save();
        rrect(ctx, x - w / 2, y - h / 2, w, h, 4);
        ctx.fillStyle = COLORS.surface; ctx.fill();
        ctx.setLineDash([3, 3]); ctx.strokeStyle = hover ? COLORS.text3 : COLORS.line3; ctx.lineWidth = 1; ctx.stroke(); ctx.setLineDash([]);
        ctx.fillStyle = COLORS.text3; ctx.textAlign = "center"; ctx.textBaseline = "middle"; ctx.font = `500 10.5px ${COLORS.mono}`;
        ctx.fillText(name, x, y + .5);
        ctx.restore();
      },
      nodeDimensions: { width: w, height: h },
    };
  }

  const nodes = new vis.DataSet();
  const edges = new vis.DataSet();
  let floorLabels = [];
  let showPanels = store.get("netmon.panels", "0") === "1";
  $("showPanels").checked = showPanels;
  const network = new vis.Network($("topo"), { nodes, edges }, {
    physics: false,
    interaction: { hover: true, tooltipDelay: 150, zoomSpeed: 0.6, keyboard: false },
    nodes: { shape: "custom", ctxRenderer: switchRenderer },
    edges: { smooth: { type: "cubicBezier", forceDirection: "horizontal", roundness: 0.55 }, selectionWidth: 0.5, hoverWidth: 0.5 },
  });

  // "Spine" layout: the core in the middle, floors stacked in columns to its left and right.
  // It keeps every switch label readable on a normal screen, unlike one long row of floors.
  function layoutPositions(devs) {
    const pos = {};
    floorLabels = [];
    const cores = devs.filter((d) => d.role === "core").sort((a, b) => a.name.localeCompare(b.name));
    const dists = devs.filter((d) => d.role === "distribution").sort((a, b) => a.name.localeCompare(b.name));
    const acc = devs.filter((d) => d.role !== "core" && d.role !== "distribution");
    const ROW = 56, FLOOR_GAP = 50, COL = 330, SUBCOL = 190, MAX_ROWS = 10;
    cores.forEach((d, i) => { pos[d.name] = { x: 0, y: (i - (cores.length - 1) / 2) * 76 }; });
    if (cores.length) floorLabels.push({ text: "Core", x: 0, y: -((cores.length - 1) / 2) * 76 - 40, align: "center" });
    const half = Math.ceil(dists.length / 2);
    [dists.slice(0, half), dists.slice(half)].forEach((list, side) => list.forEach((d, i) => {
      pos[d.name] = { x: (side ? 1 : -1) * 170, y: (i - (list.length - 1) / 2) * 76 };
    }));
    const floors = [...new Set(acc.map((d) => d.floor))].sort((a, b) => a - b);
    const groups = floors.map((f) => ({ f, list: acc.filter((d) => d.floor === f).sort((a, b) => a.name.localeCompare(b.name)) }));
    // split the floors into a left and a right half with about the same number of switches
    const total = acc.length;
    let run = 0;
    const sides = [[], []];
    for (const g of groups) { (run < total / 2 ? sides[0] : sides[1]).push(g); run += g.list.length; }
    if (!sides[1].length && sides[0].length > 1) sides[1].push(sides[0].pop());
    const base = (dists.length ? COL + 60 : COL);
    sides.forEach((gs, side) => {
      const dir = side ? 1 : -1;
      // wrap into extra columns when a side is very tall
      const cols = [[]];
      let rows = 0;
      for (const g of gs) {
        if (rows && rows + g.list.length > MAX_ROWS) { cols.push([]); rows = 0; }
        cols[cols.length - 1].push(g); rows += g.list.length;
      }
      cols.forEach((col, ci) => {
        const h = col.reduce((t, g) => t + g.list.length * ROW, 0) + FLOOR_GAP * (col.length - 1);
        let y = -h / 2 + ROW / 2;
        const x = dir * (base + ci * SUBCOL);
        col.forEach((g) => {
          const y0 = y;
          g.list.forEach((d) => { pos[d.name] = { x, y }; y += ROW; });
          floorLabels.push({ text: `Floor ${g.f}`, x, y: y0 - 33, align: "center" });
          y += FLOOR_GAP;
        });
      });
    });
    return pos;
  }

  function devTitle(d) {
    const alarms = [...S.alarms.values()].filter((a) => a.device === d.name).length;
    const h = healthSummary(d);
    return [
      `${d.name}, ${d.host}`,
      model(d) && `Model ${model(d)}`,
      `Status: ${d.status}`,
      `Ports up ${d.ports_up}/${d.ports_total}`,
      h.cpu != null && `CPU ${Math.round(h.cpu)}%, Temp ${h.temp ?? "—"}°C`,
      alarms && `Active alarms ${alarms}`,
      d.uptime && `Uptime ${fmtDur(d.uptime)}`,
      "Click to inspect",
    ].filter(Boolean).join("\n");
  }

  let needFit = true;
  function renderTopology() {
    const devs = [...S.devices.values()];
    const pos = layoutPositions(devs);
    const existing = new Set(nodes.getIds());
    const upd = devs.map((d) => {
      // drawn by switchRenderer from the live state; any update redraws the canvas
      const n = { id: d.name, title: devTitle(d) };
      if (!existing.has(d.name)) Object.assign(n, pos[d.name]);
      return n;
    });
    // patch panels sit under the switch(es) they serve
    const pUpd = [], pEdges = [];
    if (showPanels) {
      for (const p of S.panels) {
        const sws = p.switches.filter((s) => pos[s]);
        if (!sws.length) continue;
        const id = `panel:${p.name}`;
        const core = sws.every((s) => S.devices.get(s) && S.devices.get(s).role === "core");
        const ax = sws.reduce((t, s) => t + pos[s].x, 0) / sws.length, ay = sws.reduce((t, s) => t + pos[s].y, 0) / sws.length;
        const x = core ? 0 : ax + Math.sign(ax || 1) * 150, y = core ? Math.max(...sws.map((s) => pos[s].y)) + 70 : ay;
        const n = { id, shape: "custom", ctxRenderer: panelRenderer, title: `${p.name}\n${p.entries.length} cabled ports\nClick for the panel view` };
        if (!existing.has(id)) Object.assign(n, { x, y });
        pUpd.push(n);
        sws.forEach((s) => pEdges.push({ id: `pe:${p.name}:${s}`, from: s, to: id, dashes: [2, 4], width: 1,
          color: { color: COLORS.line3, opacity: 0.9 }, smooth: false, _down: false }));
      }
    }
    nodes.update([...upd, ...pUpd]);
    const keep = new Set([...devs.map((d) => d.name), ...pUpd.map((n) => n.id)]);
    nodes.remove(nodes.getIds().filter((id) => !keep.has(id)));

    const eu = S.links.filter((l) => keep.has(l.a_device) && keep.has(l.b_device)).map((l) => {
      const down = l.status === "down", unk = l.status === "unknown";
      return {
        id: l.id, from: l.a_device, to: l.b_device,
        color: { color: down ? COLORS.crit : unk ? COLORS.unk : COLORS.ok, opacity: down ? 1 : unk ? 0.5 : 0.38, highlight: COLORS.accent, hover: COLORS.accent },
        width: down ? 3.5 : l.speed >= 10000 ? 1.8 : 1.1,
        dashes: unk ? [4, 4] : false,
        title: `${l.a_device} ${l.a_port}  ⇄  ${l.b_device} ${l.b_port}\nSpeed ${fmtSpeed(l.speed)}\nStatus: ${l.status}`,
        _down: down,
      };
    });
    edges.update([...eu, ...pEdges]);
    const ekeep = new Set([...eu.map((e) => e.id), ...pEdges.map((e) => e.id)]);
    edges.remove(edges.getIds().filter((id) => !ekeep.has(id)));
    if (needFit && devs.length) { needFit = false; setTimeout(() => network.fit({ animation: false }), 50); }
  }

  network.on("afterDrawing", (ctx) => {
    ctx.save();
    ctx.font = `500 12px ${COLORS.font}`;
    ctx.fillStyle = COLORS.text3;
    ctx.textBaseline = "middle";
    for (const f of floorLabels) { ctx.textAlign = f.align || "center"; ctx.fillText(f.text, f.x, f.y); }
    ctx.restore();
  });
  network.on("click", (p) => { if (p.nodes.length) openDrawer(p.nodes[0]); });
  network.on("hoverNode", () => { $("topo").style.cursor = "pointer"; });
  network.on("blurNode", () => { $("topo").style.cursor = "default"; });
  let fitT = null;
  new ResizeObserver(() => { clearTimeout(fitT); fitT = setTimeout(() => network.fit({ animation: false }), 200); }).observe($("topo"));
  $("fitBtn").onclick = () => network.fit({ animation: { duration: 400, easingFunction: "easeInOutQuad" } });
  $("showPanels").onchange = (e) => {
    showPanels = e.target.checked; store.set("netmon.panels", showPanels ? "1" : "0");
    nodes.clear(); edges.clear(); needFit = true; renderTopology();
  };

  let blinkOn = false;
  setInterval(() => {
    blinkOn = !blinkOn;
    const down = edges.get({ filter: (e) => e._down });
    if (down.length) edges.update(down.map((e) => ({ id: e.id, color: { ...e.color, opacity: blinkOn ? 1 : 0.25 } })));
  }, 600);

  // ------------------------------------------------------------------ status strip
  let brandName = "NetMon";
  function renderStats() {
    const devs = [...S.devices.values()];
    const alarms = [...S.alarms.values()];
    const levels = alarms.map(levelOf);
    const waiting = devs.filter((d) => !d.last_poll && d.status === "unknown").length;
    shell.setStatus(!S.loaded || (waiting && !levels.length) ? null : levels);
    const n = S.alarms.size;
    const crit = alarms.filter((a) => a.severity === "critical").length;
    $("stAlarms").textContent = n;
    $("stAlarmBox").classList.toggle("on", crit > 0);
    $("stAlarmBox").classList.toggle("warnonly", n > 0 && crit === 0);
    $("ladder").innerHTML = LEVELS.map((l) => { const c = levels.filter((x) => x === l).length;
      return `<span class="${c ? "on" : ""}" style="--c:var(--sev-${l})" title="${LEVEL_LABEL[l]}: ${c}"></span>`; }).join("");
    $("ladderTxt").textContent = n ? LEVELS.map((l) => [l, levels.filter((x) => x === l).length]).filter(([, c]) => c).map(([l, c]) => `${c} ${LEVEL_LABEL[l].toLowerCase()}`).join(", ") : "none open";
    $("alarmCount").textContent = n;
    $("alarmCount").classList.toggle("hot", crit > 0);
    document.title = n ? `(${n}) ${crit ? "● " : ""}${brandName}` : brandName;
    $("demoFail").hidden = !S.demo || !isAdmin();
    renderSources();

    // before the first SNMP reading the counts would show a misleading 0/0
    const verdict = $("verdict");
    if (!S.loaded || waiting) {
      ["stSw", "stLinks", "stPorts"].forEach((id) => { $(id).textContent = "…"; });
      verdict.className = "verdict";
      $("vTitle").textContent = "Reading switches…";
      $("vSub").textContent = waiting ? `Waiting for the first reading of ${waiting} switch${waiting > 1 ? "es" : ""}.` : "Loading…";
      return;
    }
    const up = devs.filter((d) => d.status === "up" || d.status === "warning").length;
    const lu = S.links.filter((l) => l.status === "up").length;
    const ldown = S.links.filter((l) => l.status === "down").length;
    let pu = 0, pt = 0;
    devs.filter((d) => d.last_poll).forEach((d) => { pu += d.ports_up; pt += d.ports_total; });
    $("stSw").innerHTML = `${up}<small>/${devs.length}</small>`;
    $("stLinks").innerHTML = `${lu}<small>/${S.links.length}</small>`;
    $("stPorts").innerHTML = `${pu}<small>/${pt}</small>`;
    $("kSw").classList.toggle("bad", up < devs.length);
    $("kLinks").classList.toggle("bad", ldown > 0);
    const downSw = devs.filter((d) => d.status === "down");
    $("stSwD").textContent = downSw.length ? `${downSw.map((d) => d.name).slice(0, 2).join(", ")}${downSw.length > 2 ? ` +${downSw.length - 2}` : ""} down` : "all answering";
    $("stLinksD").textContent = ldown ? `${ldown} link${ldown > 1 ? "s" : ""} down` : S.links.length ? "all links up" : "none learned yet";
    $("stPortsBar").firstElementChild.style.width = pt ? `${(100 * pu / pt).toFixed(1)}%` : "0";
    const stale = devs.filter((d) => d.stale).length;
    const oldest = Math.min(...devs.map((d) => d.last_verified || Infinity));
    const worst = LEVELS.find((l) => levels.includes(l));
    const hard = worst === "disaster" || worst === "high";
    const incidents = levels.filter((l) => l === "disaster" || l === "high").length;
    verdict.className = `verdict ${hard ? "crit" : n && worst !== "information" ? "warn" : "ok"}`;
    $("vEyebrow").textContent = hard ? "Incident" : n && worst !== "information" ? "Degraded" : "Operational";
    $("vTitle").textContent = hard ? `${incidents} incident${incidents > 1 ? "s" : ""} need${incidents > 1 ? "" : "s"} attention`
      : n && worst !== "information" ? `Operational, ${n} warning${n > 1 ? "s" : ""}` : "All systems operational";
    $("vSub").textContent = `${devs.length} switches, ${S.links.length} uplinks, oldest reading ${isFinite(oldest) ? ago(oldest) : "—"}${stale ? `, ${stale} without fresh data` : ""}`;
  }
  const every = (s) => (s % 3600 === 0 ? `${s / 3600} h` : s % 60 === 0 ? `${s / 60} min` : `${s} s`);
  function renderSources() {
    const p = S.polling || {};
    const src = [
      ["ok", "SNMPv3", p.interval ? every(p.interval) : "on"],
      [p.ping ? "ok" : "off", "Ping", p.ping ? every(p.ping) : "off"],
      ["off", "Zabbix", "planned"],
    ];
    $("sources").innerHTML = src.map(([c, k, v, tip, href]) => {
      const title = tip || (v === "planned" ? "Read-only integration, not connected yet. No data is shown until it is." : `${k}: every ${v}`);
      const inner = `<span class="dot ${c === "ok" ? "up" : c === "bad" ? "crit" : ""}"></span>${k}<em>${esc(v)}</em>`;
      return `<li class="${c === "off" ? "off" : ""}" title="${esc(title)}">${href ? `<a href="${href}">${inner}</a>` : inner}</li>`;
    }).join("");
  }
  function applyRole() {
    document.body.classList.toggle("viewer", !isAdmin());
  }

  // ------------------------------------------------------------------ theme, wall display, branding
  if (window.NetMonBrand) window.NetMonBrand.then((b) => { brandName = b.name || "NetMon"; readColors(); renderStats(); network.redraw(); });
  window.addEventListener("nm:theme", () => {
    setTimeout(() => { readColors(); nodes.clear(); edges.clear(); needFit = true; renderTopology(); }, 30);
  });
  window.addEventListener("nm:wall", () => { needFit = true; setTimeout(() => network.fit({ animation: false }), 250); });
  // bar tools (sound, demo failure) live in the shell's top bar
  if (shell.slot()) shell.slot().prepend($("cmdTools"));
  shell.switchSource = () => [...S.devices.values()].map((d) => ({ name: d.name, host: d.host, status: d.status }));
  shell.openSwitch = (name) => { if (S.view !== "command") setView("command"); openDrawer(name); };
  // ------------------------------------------------------------------ incidents
  function renderAlarms() {
    const rank = (a) => LEVELS.indexOf(levelOf(a));
    const list = [...S.alarms.values()].sort((a, b) => (!!a.acked_by - !!b.acked_by) || rank(a) - rank(b) || b.raised_ts - a.raised_ts);
    const el = $("alarmList");
    if (!list.length) {
      el.innerHTML = `<div class="all-clear"><span class="ring">${I("check")}</span><b>No active incidents</b><span>Everything NetMon monitors is answering and within limits.</span></div>`;
    } else {
      el.innerHTML = list.map((a) => {
        const l = levelOf(a);
        return `
        <div class="inc ${a.acked_by ? "acked" : ""}" style="--c:var(--sev-${l})" data-dev="${esc(a.device)}" data-port="${esc(a.port || "")}" tabindex="0">
          <div class="inc-top"><span class="sev ${l}">${LEVEL_LABEL[l]}</span><span class="inc-dev">${esc(a.device)}${a.port ? `, ${esc(a.port)}` : ""}</span>${a.maint ? `<span class="tag" title="Raised during a maintenance window: no sound, no email/Teams">Maintenance</span>` : ""}</div>
          <div class="dur" data-since="${a.raised_ts}" title="Open for">${fmtDur(Date.now() / 1000 - a.raised_ts)}</div>
          <div class="inc-msg">${esc(a.message)}</div>
          <div class="inc-meta">Since ${fmtTime(a.raised_ts)}${a._acking ? ", acknowledging…" : a.acked_by ? `, acknowledged by <b>${esc(a.acked_by)}</b>` : ""}</div>
          ${a.acked_by || !isAdmin() ? "" : `<div class="inc-act"><button class="btn sm" data-ack="${a.id}">${I("check", "sm")}Acknowledge</button></div>`}
        </div>`;
      }).join("");
    }
    renderBanner();
  }
  const openInc = (it) => { if (S.devices.has(it.dataset.dev)) openDrawer(it.dataset.dev, it.dataset.port || null); };
  $("alarmList").addEventListener("click", (e) => {
    const ack = e.target.closest("[data-ack]");
    if (ack) { e.stopPropagation(); doAck([+ack.dataset.ack], ack); return; }
    if (e.target.closest("a")) return;
    const it = e.target.closest(".inc");
    if (it) openInc(it);
  });
  $("alarmList").addEventListener("keydown", (e) => { const it = e.target.closest(".inc"); if (it && e.key === "Enter") openInc(it); });
  async function doAck(ids, btn) {
    // instant feedback: the server confirms through the websocket a moment later
    ids.forEach((id) => { const a = S.alarms.get(id); if (a && !a.acked_by) S.alarms.set(id, { ...a, acked_by: "…", _acking: true }); });
    if (btn) { btn.disabled = true; btn.textContent = "Acknowledging…"; }
    render();
    for (const id of ids) {
      await api(`/api/alarms/${id}/ack`, { method: "POST" }).catch((e) => {
        const a = S.alarms.get(id); if (a && a._acking) S.alarms.set(id, { ...a, acked_by: null, _acking: false });
        alert(e.message);
      });
    }
    if (btn) btn.disabled = false;
    render();
  }
  function renderBanner() {
    const un = [...S.alarms.values()].filter((a) => !a.acked_by && !a.maint && a.severity === "critical").sort((a, b) => b.raised_ts - a.raised_ts);
    $("banner").hidden = !un.length;
    if (un.length) {
      $("bannerText").textContent = `${un[0].message}${un.length > 1 ? `, +${un.length - 1} more` : ""}`;
      $("bannerAck").textContent = un.length > 1 ? "Acknowledge all" : "Acknowledge";
      $("bannerAck").disabled = false;
      $("bannerAck").onclick = (e) => doAck(un.map((a) => a.id), e.currentTarget);
    }
  }
  setInterval(() => {
    document.querySelectorAll(".dur[data-since]").forEach((el) => { el.textContent = fmtDur(Date.now() / 1000 - +el.dataset.since); });
  }, 1000);
  // ------------------------------------------------------------------ sound
  let audio = null;
  let soundOn = store.get("netmon.sound", "0") === "1";
  const soundBtn = $("soundBtn");
  const paintSound = () => {
    soundBtn.innerHTML = I(soundOn ? "bell" : "belloff");
    soundBtn.classList.toggle("on", soundOn);
    soundBtn.title = soundOn ? "Alarm sound is on" : "Alarm sound is off";
  };
  paintSound();
  soundBtn.onclick = () => { soundOn = !soundOn; store.set("netmon.sound", soundOn ? "1" : "0"); paintSound(); if (soundOn) { ensureAudio(); beep(); } };
  function ensureAudio() {
    if (!audio) { try { audio = new (window.AudioContext || window.webkitAudioContext)(); } catch { audio = null; } }
    if (audio && audio.state === "suspended") audio.resume();
  }
  function beep(soft = false) {
    if (!soundOn) return;
    ensureAudio();
    if (!audio) return;
    const t0 = audio.currentTime;
    const seq = soft ? [[660, 0], [660, 0.25]] : [[880, 0], [660, 0.22], [880, 0.44], [660, 0.66]];
    seq.forEach(([f, t]) => {
      const o = audio.createOscillator(), g = audio.createGain();
      o.type = soft ? "sine" : "square"; o.frequency.value = f;
      g.gain.setValueAtTime(0.0001, t0 + t);
      g.gain.exponentialRampToValueAtTime(soft ? 0.08 : 0.12, t0 + t + 0.02);
      g.gain.exponentialRampToValueAtTime(0.0001, t0 + t + 0.2);
      o.connect(g).connect(audio.destination);
      o.start(t0 + t); o.stop(t0 + t + 0.21);
    });
  }
  document.addEventListener("click", () => { if (soundOn) ensureAudio(); }, { once: true });
  setInterval(() => { if ([...S.alarms.values()].some((a) => !a.acked_by && !a.maint && a.severity === "critical")) beep(); }, 20000);

  // ------------------------------------------------------------------ activity
  let newEventIds = new Set();
  function renderEvents() {
    const q = $("eventFilter").value.trim().toLowerCase();
    const list = S.events.filter((e) => !q || `${e.device} ${e.port} ${e.message}`.toLowerCase().includes(q)).slice(0, 300);
    $("eventList").innerHTML = list.length ? list.map((e) => `
      <div class="ev ${esc(e.severity)} ${newEventIds.has(e.id) ? "new" : ""}">
        <div class="t">${fmtTime(e.ts)}</div><i class="k"></i>
        <div class="m"><b>${esc(e.device || "")}</b>${esc(e.message)}</div>
      </div>`).join("") : `<div class="empty">No events${q ? " match" : " yet"}.</div>`;
    newEventIds = new Set();
  }
  $("eventFilter").addEventListener("input", renderEvents);
  document.querySelectorAll(".tab").forEach((t) => t.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((x) => { x.classList.toggle("active", x === t); x.setAttribute("aria-selected", x === t); });
    $("tab-alarms").hidden = t.dataset.tab !== "alarms";
    $("tab-events").hidden = t.dataset.tab !== "events";
  }));

  // ------------------------------------------------------------------ fleet matrix
  let fleetFilter = store.get("netmon.fleet", "all");
  // why SSH did not take over a switch whose SNMP is silent
  const SSH_NOTE = { hostkey: "accept its SSH key to read over SSH", login: "SSH account rejected", account: "no SSH account saved",
    algorithms: "no common SSH algorithm", output: "SSH output not understood" };
  const stateLine = (d) => {
    if (d.reachable === false && SSH_NOTE[d.ssh_note]) return { cls: d.status === "down" ? "bad" : "warn", t: `${d.error_kind === "auth" ? "SNMP login rejected" : "No SNMP"}, ${SSH_NOTE[d.ssh_note]}` };
    if (d.reachable === false && d.status === "warning") return { cls: "warn", t: "SNMP not answering (ping OK)" };
    if (d.status === "down") return { cls: "bad", t: d.blocked_by ? `Unreachable behind ${d.blocked_by}` : d.error_kind === "auth" ? "SNMP login rejected" : d.error_kind === "snmp" ? "SNMP not answering (ping OK)" : d.ping ? "Down: no ping, no SNMP" : "Unreachable" };
    if (d.stale) return { cls: "warn", t: `No fresh reading for ${fmtDur(Date.now() / 1000 - d.last_verified)}` };
    if (d.status === "unknown") return { cls: "", t: "Waiting for first poll" };
    return { cls: "", t: `${d.ports_up}/${d.ports_total} ports up${d.source === "ssh" ? ", over SSH" : ""}` };
  };
  function renderFloors() {
    const q = $("swFilter").value.trim().toLowerCase();
    const akeys = alarmKeys();
    const all = [...S.devices.values()];
    const devs = all.filter((d) => (!q || `${d.name} ${d.host}`.toLowerCase().includes(q) ||
      d.ports.some((p) => `${p.name} ${p.alias} ${patchText(p)}`.toLowerCase().includes(q)))
      && (fleetFilter !== "issues" || d.status !== "up" || d.stale || [...S.alarms.values()].some((a) => a.device === d.name)));
    $("fleetCount").textContent = `${devs.length} of ${all.length} switches`;
    const groups = new Map();
    for (const d of devs) {
      const k = d.role === "core" ? "Core, server room" : d.role === "distribution" ? "Distribution" : `Floor ${d.floor}`;
      const order = d.role === "core" ? -2 : d.role === "distribution" ? -1 : d.floor;
      if (!groups.has(k)) groups.set(k, { order, list: [] });
      groups.get(k).list.push(d);
    }
    const t = S.thresholds;
    $("floors").innerHTML = [...groups.entries()].sort((a, b) => a[1].order - b[1].order).map(([k, g]) => {
      const up = g.list.filter((d) => d.status === "up" || d.status === "warning").length;
      return `
      <div class="fl-floor">${esc(k)}<em>${up}/${g.list.length} up</em></div>
      ${g.list.sort((a, b) => a.name.localeCompare(b.name)).map((d) => {
        const al = [...S.alarms.values()].filter((a) => a.device === d.name).length;
        const ports = d.ports.filter(physical);
        const h = healthSummary(d);
        const st = stateLine(d);
        const extra = [d.pending ? `confirming ${d.pending} change${d.pending > 1 ? "s" : ""}` : "", al ? `${al} alarm${al > 1 ? "s" : ""}` : "",
          h.fanState !== "ok" && h.fans ? "fan" : "", h.psuState !== "ok" && h.psus ? "power supply" : "", model(d)].filter(Boolean);
        const poePct = h.poe && h.poe.budget_w ? 100 * h.poe.used_w / h.poe.budget_w : null;
        return `
        <div class="fl-row ${d.status}" data-dev="${esc(d.name)}" tabindex="0" role="button" aria-label="${esc(d.name)}: ${esc(st.t)}">
          <div class="fl-name"><span class="sdot ${d.stale ? "unknown" : d.status}"></span><span class="names"><b>${esc(d.name)}</b><span>${esc(d.host)}</span></span></div>
          <div class="fl-state"><span class="s ${st.cls === "bad" ? "bad" : st.cls === "warn" ? "stale" : ""}">${esc(st.t)}</span><span class="x ${al || h.fanState !== "ok" || h.psuState !== "ok" ? "hot" : ""}">${esc(extra.join(", ") || " ")}</span></div>
          <div class="mini" title="${ports.length} ports">${ports.map((p) => `<i class="${portClass(d, p, akeys)}"></i>`).join("")}</div>
          <div class="fl-metric">${h.cpu != null ? meter(h.cpu, t.cpu_percent || 90) : "—"}</div>
          <div class="fl-metric ${h.temp != null && h.tempState !== "ok" ? "hot" : ""}">${h.temp != null ? `${h.temp}°C` : "—"}</div>
          <div class="fl-metric">${poePct != null ? meter(poePct, t.poe_budget_percent || 90, `${Math.round(h.poe.used_w)}W`) : "—"}</div>
          <div class="fl-metric muted">${d.uptime ? fmtDur(d.uptime) : "—"}</div>
        </div>`;
      }).join("")}`;
    }).join("") || `<div class="fl-empty">No switches match.</div>`;
  }
  const meter = (pct, limit, label) => `<span class="meter"><span class="track"><i style="width:${Math.min(100, Math.max(0, pct)).toFixed(0)}%" class="${pct >= limit ? "hot" : pct >= limit * 0.8 ? "warm" : ""}"></i></span><span class="val">${label || Math.round(pct) + "%"}</span></span>`;
  $("swFilter").addEventListener("input", renderFloors);
  $("fleetSeg").querySelectorAll("button").forEach((b) => b.classList.toggle("on", b.dataset.f === fleetFilter));
  $("fleetSeg").addEventListener("click", (e) => {
    const b = e.target.closest("button"); if (!b) return;
    fleetFilter = b.dataset.f; store.set("netmon.fleet", fleetFilter);
    $("fleetSeg").querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === b));
    renderFloors();
  });
  $("floors").addEventListener("click", (e) => { const c = e.target.closest(".fl-row"); if (c) openDrawer(c.dataset.dev); });
  $("floors").addEventListener("keydown", (e) => { const c = e.target.closest(".fl-row"); if (c && e.key === "Enter") openDrawer(c.dataset.dev); });
  // ------------------------------------------------------------------ drawer
  function openDrawer(name, port = null) {
    if (!name.startsWith("panel:") && !S.devices.has(name)) return;
    S.openDev = name;
    S.selPort = port;
    $("pFilter").value = "";
    $("drawer").hidden = false;
    $("chartBox").hidden = true;
    if (!name.startsWith("panel:")) {
      $("dProblems").href = `/problems?device=${encodeURIComponent(name)}`;
      $("dLatest").href = `/latest?device=${encodeURIComponent(name)}`;
      $("dTerm").href = `/terminal?switch=${encodeURIComponent(name)}`;
    }
    $("dProblems").hidden = $("dLatest").hidden = $("dTerm").hidden = name.startsWith("panel:");
    S.vlanFilter = null;
    if (S.swVlans && S.swVlans.dev !== name) S.swVlans = null;
    if (!name.startsWith("panel:")) loadSwitchVlans(name);
    S.ssh = null; $("dSsh").hidden = true; $("sshFilter").value = "";
    if (!name.startsWith("panel:") && isAdmin()) loadSsh(name);
    renderDrawer(true);
    if (port && !name.startsWith("panel:")) { $("pvEvents").innerHTML = ""; loadChart(); loadPortEvents(); }
  }
  function closeDrawer() {
    S.openDev = null; $("drawer").hidden = true; tip.hidden = true;
    if (/^#switch=/.test(location.hash)) history.replaceState(null, "", location.pathname);
  }
  $("drawer").addEventListener("click", (e) => { if (e.target.closest("[data-close]")) closeDrawer(); });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (S.selPort && S.openDev && !S.openDev.startsWith("panel:")) backToPorts(); else closeDrawer();
  });
  $("dPoll").onclick = async () => {
    if (!S.openDev || S.openDev.startsWith("panel:")) return;
    const lbl = $("dPoll").querySelector("span");
    $("dPoll").disabled = true; lbl.textContent = "Polling…";
    await api(`/api/devices/${encodeURIComponent(S.openDev)}/poll`, { method: "POST" }).catch(() => {});
    setTimeout(() => { $("dPoll").disabled = false; lbl.textContent = "Poll now"; }, 1500);
  };
  $("pFilter").addEventListener("input", () => renderDrawer());
  $("pSeg").addEventListener("click", (e) => {
    const b = e.target.closest("button"); if (!b) return;
    S.portFilter = b.dataset.f;
    $("pSeg").querySelectorAll("button").forEach((x) => x.classList.toggle("active", x === b));
    renderDrawer();
  });

  // ------------------------------------------------------------------ VLANs of the open switch
  async function loadSwitchVlans(name) {
    const r = await api(`/api/devices/${encodeURIComponent(name)}/vlans`).catch(() => null);
    if (!r || S.openDev !== name) return;
    S.swVlans = { dev: name, ...r, byId: new Map(r.vlans.map((v) => [v.vlan_id, v])) };
    renderDrawer();
  }
  // ------------------------------------------------------------------ information read over SSH
  const sshUrl = (name, rest = "") => `/api/devices/${encodeURIComponent(name)}/ssh${rest}`;
  async function loadSsh(name) {
    const r = await api(sshUrl(name)).catch(() => null);
    if (!r || S.openDev !== name) return;
    const was = S.ssh;
    S.ssh = { dev: name, text: was && was.dev === name ? was.text : "", ...r };
    paintSsh();
    if (r.running) setTimeout(() => { if (S.openDev === name) loadSsh(name); }, 1500);
    else if (!was || was.running || was.dev !== name) loadSshOutput();
  }
  function paintSsh() {
    const s = S.ssh, last = s.last;
    $("dSsh").hidden = !!S.selPort;
    const ready = s.enabled && s.account;
    $("dSshSub").textContent = !s.enabled ? "off" : !s.account ? "no switch account saved" : s.running ? "reading the switch…"
      : !last ? "not read yet" : last.code ? (last.ok_ts ? `last good reading ${ago(last.ok_ts)}` : "not read yet") : `read ${ago(last.ts)}, every ${s.hours} hours`;
    const note = !s.enabled ? "Set ssh.collect: true in config.yaml and restart NetMon to read logs, inventory and tables over SSH."
      : !s.account ? "Save a read-only switch account on the NetMon PC with the ssh-credentials command, then restart NetMon."
      : s.running || s.key ? "" : last ? last.message : "";
    $("sshNote").hidden = !note; $("sshNote").textContent = note;
    $("sshKey").hidden = !s.key || s.running;
    if (s.key) {
      if (!s.running) $("dSsh").open = true;          // it waits for a person
      $("sshKeyText").textContent = s.key.changed
        ? "The SSH key of this switch has changed. That is normal after a replacement or a new key; otherwise another device may be answering. Nothing was sent to it."
        : "NetMon has not seen this switch's SSH key before. Compare it with the switch if you can, then accept it.";
      $("sshKeyFp").textContent = s.key.changed ? `${s.key.fingerprint} (before: ${s.key.previous})` : s.key.fingerprint;
    }
    const have = s.commands.filter((c) => c.state !== "none"), pick = $("sshCmd").value;
    $("sshCmd").innerHTML = s.commands.map((c) => `<option value="${esc(c.id)}" ${c.state === "none" ? "disabled" : ""}>${esc(c.label)}${c.state === "refused" ? " (not available)" : ""}</option>`).join("");
    if (have.length) $("sshCmd").value = have.some((c) => c.id === pick) ? pick : have[0].id;
    $("sshCmd").closest(".field").hidden = $("sshFilter").closest(".search").hidden = $("sshOut").hidden = !have.length;
    $("sshRead").hidden = !ready; $("sshRead").disabled = s.running; $("sshRead").textContent = s.running ? "Reading…" : "Read now";
    $("sshRead").parentElement.hidden = !ready && !have.length;
  }
  async function loadSshOutput() {
    const s = S.ssh, id = $("sshCmd").value;
    if (!s || !id || !s.commands.some((c) => c.id === id && c.state !== "none")) return;
    const r = await api(sshUrl(s.dev, `/${id}`)).catch(() => null);
    if (!S.ssh || S.ssh.dev !== s.dev || $("sshCmd").value !== id) return;
    S.ssh.text = !r ? "" : r.state === "refused" ? "This switch, or this account, does not have this command." : r.output;
    $("sshAge").textContent = r ? `${s.commands.find((c) => c.id === id).command}, ${ago(r.ts)}` : "";
    paintSshText();
  }
  function paintSshText() {
    const q = $("sshFilter").value.trim().toLowerCase(), text = S.ssh ? S.ssh.text : "";
    const lines = q ? text.split("\n").filter((l) => l.toLowerCase().includes(q)).join("\n") : text;
    $("sshOut").textContent = lines || (q ? "No line has that." : "The switch answered with nothing.");
  }
  $("sshCmd").addEventListener("change", loadSshOutput);
  $("sshFilter").addEventListener("input", paintSshText);
  const sshStart = async (url, body) => {
    const name = S.openDev;
    try { await api(url, { method: "POST", ...(body ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {}) }); }
    catch { /* the summary below says what is wrong */ }
    if (S.openDev === name) loadSsh(name);
  };
  $("sshRead").onclick = () => sshStart(sshUrl(S.openDev));
  $("sshAccept").onclick = () => sshStart(`/api/devices/${encodeURIComponent(S.openDev)}/ssh-key`, { fingerprint: S.ssh.key.fingerprint });
  const vlanInfo = (vid) => (S.swVlans && S.swVlans.dev === S.openDev && vid != null ? S.swVlans.byId.get(Number(vid)) : null);
  const vlanName = (vid) => { const v = vlanInfo(vid); return v && v.name ? v.name : ""; };
  function vlanCell(p) {
    if (p.trunk) return "trunk";
    if (p.vlan == null) return "—";
    const n = vlanName(p.vlan);
    return `${esc(p.vlan)}${n ? `<span class="vname">${esc(n)}</span>` : ""}`;
  }
  function renderSwitchVlans(d, hide) {
    const box = $("dVlans");
    const sv = S.swVlans && S.swVlans.dev === d.name ? S.swVlans : null;
    box.hidden = hide || !sv || !sv.vlans.length;
    if (box.hidden) return;
    const live = new Map(d.ports.map((p) => [p.name, p]));
    $("dVlansSub").textContent = `${sv.vlans.length} VLAN${sv.vlans.length > 1 ? "s" : ""}` +
      (sv.undescribed ? `, ${sv.undescribed} not in the VLAN list` : "") +
      (S.vlanFilter != null ? `, port list below: VLAN ${S.vlanFilter} only (click it again for all)` : ", click a VLAN to list its ports");
    $("dVlansBody").innerHTML = sv.vlans.map((v) => {
      const ps = v.ports.map((n) => live.get(n)).filter(Boolean);
      const up = ps.filter((p) => p.oper === "up").length;
      return `<tr data-vlan="${v.vlan_id}" class="${S.vlanFilter === v.vlan_id ? "sel" : ""}">
        <td class="mono"><b>${v.vlan_id}</b></td>
        <td>${v.mark ? `<span class="mark ${esc(v.mark)}"></span>` : ""}${v.described
          ? esc(v.name || "(no name)")
          : `<span class="nodesc">No description: add VLAN ${v.vlan_id} on the <a href="/vlans">VLANs page</a></span>`}</td>
        <td class="mono">${esc(v.network || "—")}</td><td class="mono">${esc(v.gateway || "—")}</td>
        <td>${ps.length ? `${ps.length} <span class="muted small">(${up} up)</span>` : `<span class="muted">none${v.on_switch ? " (trunks only)" : ""}</span>`}</td>
        <td class="muted small">${esc(v.notes || "")}</td></tr>`;
    }).join("");
  }
  $("dVlansBody").addEventListener("click", (e) => {
    if (e.target.closest("a")) return;
    const tr = e.target.closest("tr[data-vlan]"); if (!tr) return;
    const vid = Number(tr.dataset.vlan);
    S.vlanFilter = S.vlanFilter === vid ? null : vid;
    renderDrawer();
  });

  function renderDrawer(scroll = false) {
    if (!S.openDev) return;
    if (S.openDev.startsWith("panel:")) return renderPanelDrawer();
    const d = S.devices.get(S.openDev);
    if (!d) return;
    const akeys = alarmKeys(), lp = linkPortSet();
    $("dStatus").className = `sdot ${d.status}`;
    $("dName").textContent = d.name;
    $("dSub").textContent = [d.host, model(d), d.role === "core" ? "Core" : d.role === "distribution" ? "Distribution" : `Floor ${d.floor}`, d.sysdescr && d.sysdescr.split(",")[0]].filter(Boolean).join(", ") || "Waiting for first poll…";
    $("dPoll").hidden = !isAdmin();
    const focus = S.selPort ? d.ports.find((p) => p.name === S.selPort) : null;
    // a selected port gets its own view: only that port, no table of every port
    $("pTools").hidden = !!focus; $("pTable").hidden = !!focus;
    $("portView").hidden = !focus; $("pvEvents").hidden = !focus;
    if (focus) renderPortView(d, focus, alarmKeys());
    renderSwitchVlans(d, !!focus);
    $("dSsh").hidden = !!focus || !S.ssh || S.ssh.dev !== d.name;
    const h = healthSummary(d);
    const chip = (k, v, cls = "") => `<div class="vital ${cls}" title="${esc(k)}: ${esc(v)}"><span>${k}</span><b>${esc(v)}</b></div>`;
    const stTxt = { ok: "OK", warn: "Warning", bad: "Failed", na: "—" };
    $("dInfo").innerHTML = [
      chip("IP", d.host), chip("Floor", d.role === "core" ? "Core" : d.floor),
      chip("Ports up", `${d.ports_up}/${d.ports_total}`), chip("Uptime", d.uptime ? fmtDur(d.uptime) : "—"),
      h.cpu != null ? chip("CPU", `${Math.round(h.cpu)}%`, h.cpu >= (S.thresholds.cpu_percent || 90) ? "err" : "") : "",
      h.mem != null ? chip("Memory", `${Math.round(h.mem)}%`, h.mem >= (S.thresholds.memory_percent || 90) ? "err" : "") : "",
      h.temp != null ? chip("Temp", `${h.temp}°C ${h.tempState !== "ok" ? stTxt[h.tempState] : ""}`, h.tempState !== "ok" ? "err" : "") : "",
      h.fans ? chip("Fans", stTxt[h.fanState], h.fanState !== "ok" ? "err" : "") : "",
      h.psus ? chip("Power", stTxt[h.psuState], h.psuState !== "ok" ? "err" : "") : "",
      h.poe ? chip("PoE", `${Math.round(h.poe.used_w)} / ${Math.round(h.poe.budget_w)} W`, 100 * h.poe.used_w / h.poe.budget_w >= (S.thresholds.poe_budget_percent || 90) ? "err" : "") : "",
      d.info && d.info.location ? chip("Location", d.info.location) : "",
      d.ping ? chip("Ping", d.ping.loss >= 100 ? "no reply" : `${d.ping.rtt != null ? d.ping.rtt + " ms" : "OK"}${d.ping.loss ? `, ${d.ping.loss}% loss` : ""}`, d.ping.loss ? "err" : "") : "",
      chip("Verified", ago(d.last_verified), d.stale ? "err" : ""),
      chip("Full refresh", ago(d.last_poll)),
      d.pending ? chip("Confirming", `${d.pending} port change${d.pending > 1 ? "s" : ""}`) : "",
      d.maintenance ? chip("Maintenance", `until ${fmtTime(d.maintenance.end_ts)}${d.maintenance.reason ? `, ${d.maintenance.reason}` : ""}`, "wide") : "",
      d.config && d.config.changed_ts ? chip("Config changed", `${ago(d.config.changed_ts)}${d.config.by ? ` by ${d.config.by}` : ""}${d.config.unsaved ? ", not saved" : ""}`, d.config.unsaved ? "err" : "") : "",
      d.stp ? chip("STP changes", `${d.stp.changes}${d.stp.since_s != null ? `, last ${fmtDur(d.stp.since_s)} ago` : ""}`) : "",
      d.source === "ssh" && d.reachable ? chip("Read over", `SSH, because SNMP failed: ${d.snmp_error}`, "wide") : "",
      d.last_error ? chip("Error", d.last_error, "err wide") : "",
    ].join("");

    const groups = new Map();
    for (const p of d.ports.filter(physical)) {
      const m = p.name.match(/^(.*?)(\d+)$/);
      const k = m ? m[1] : p.name;
      if (!groups.has(k)) groups.set(k, []);
      groups.get(k).push({ p, n: m ? m[2] : "" });
    }
    $("dFace").innerHTML = [...groups.entries()].map(([k, list]) => {
      const sfp = /^(Te|Twe|Fo|Hu|Tw)/.test(k);
      return `<div class="fp-unit"><span class="fp-label">${esc(k)}</span><div class="fp-group ${list.length <= 4 ? "single" : ""}">${list.map(({ p, n }) =>
        `<div class="fp ${portClass(d, p, akeys)} ${sfp ? "sfp" : ""} ${p.poe_w ? "poe" : ""} ${S.selPort === p.name ? "sel" : ""}" data-port="${esc(p.name)}">${n}</div>`).join("")}</div></div>`;
    }).join("");

    $("pHead").innerHTML = `<tr><th>Port</th><th>Description</th><th>Status</th><th>VLAN</th><th>Speed</th>
      <th class="num">In</th><th class="num">Out</th><th class="num">Util</th><th class="num">PoE</th><th class="num" title="FCS/CRC errors since the switch booted">CRC</th><th class="num" title="All input + output errors since the switch booted">Errors</th>
      <th>Patch / location</th><th>Neighbor (CDP)</th><th>Last change</th></tr>`;
    const q = $("pFilter").value.trim().toLowerCase();
    const rows = d.ports.filter((p) => {
      if (S.vlanFilter != null && (p.trunk || p.vlan !== S.vlanFilter)) return false;
      if (q && !`${p.name} ${p.descr} ${p.alias} ${p.vlan ?? ""} ${vlanName(p.vlan)} ${p.neighbor ? p.neighbor.device : ""} ${patchText(p)}`.toLowerCase().includes(q)) return false;
      const c = portClass(d, p, akeys);
      switch (S.portFilter) {
        case "up": return c === "up";
        case "down": return c === "down" || c === "alarm";
        case "admin": return c === "admin";
        case "uplink": return lp.has(`${d.name}|${p.name}`) || !!p.neighbor;
        default: return true;
      }
    });
    $("pBody").innerHTML = rows.map((p) => {
      const c = portClass(d, p, akeys);
      const pill = { up: "Up", down: p.never_used ? "Down (never used)" : "Down", alarm: "Down (alarm)", admin: "Shutdown" }[c];
      const warn = S.alarms.size && [...S.alarms.values()].some((a) => a.key.startsWith(`${d.name}|${p.name}|`));
      const hot = p.util != null && p.util >= (S.thresholds.utilization_percent || 80);
      return `<tr class="${c === "alarm" ? "alarm" : warn ? "warnrow" : ""} ${S.selPort === p.name ? "sel" : ""}" data-port="${esc(p.name)}">
        <td class="mono nowrap"><b>${esc(p.name)}</b>${lp.has(`${d.name}|${p.name}`) ? `<span class="tag accent">Uplink</span>` : ""}</td>
        <td class="desc">${p.alias ? esc(p.alias) : `<span class="muted">—</span>`}</td>
        <td><span class="pill ${c}">${pill}</span></td>
        <td class="mono nowrap">${vlanCell(p)}</td>
        <td class="mono">${p.oper === "up" ? fmtSpeed(p.speed) : "—"}</td>
        <td class="num">${p.oper === "up" ? fmtBps(p.in_bps) : "—"}</td>
        <td class="num">${p.oper === "up" ? fmtBps(p.out_bps) : "—"}</td>
        <td class="num ${hot ? "err-n" : ""}">${p.util != null ? p.util.toFixed(p.util < 10 ? 1 : 0) + "%" : "—"}</td>
        <td class="num">${p.poe_w ? p.poe_w.toFixed(1) + " W" : "—"}</td>
        <td class="num ${p.crc ? "err-n" : "muted"}">${(p.crc || 0).toLocaleString()}</td>
        <td class="num ${p.in_errors + p.out_errors ? "err-n" : "muted"}">${(p.in_errors + p.out_errors).toLocaleString()}</td>
        <td>${p.patch ? `${esc(p.patch.panel)}/${p.patch.panel_port}<span class="muted"> ${esc(p.patch.location || "")}</span>` : `<span class="muted">—</span>`}</td>
        <td>${p.neighbor ? `${esc(p.neighbor.device.split(".")[0])} <span class="muted mono">${esc(p.neighbor.port)}</span>` : `<span class="muted">—</span>`}</td>
        <td class="muted">${p.last_change ? ago(p.last_change) : "—"}</td>
      </tr>`;
    }).join("") || `<tr><td colspan="14" class="empty">No ports match.</td></tr>`;
    if (scroll && S.selPort) {
      const tr = $("pBody").querySelector(`tr[data-port="${CSS.escape(S.selPort)}"]`);
      if (tr) tr.scrollIntoView({ block: "center" });
    }
  }

  function renderPortView(d, p, akeys) {
    const c = portClass(d, p, akeys);
    const pill = { up: "Up", down: p.never_used ? "Down (never used)" : "Down", alarm: "Down (alarm)", admin: "Shutdown" }[c];
    $("pvTitle").textContent = `${d.name} ${p.name}`;
    $("pvPill").innerHTML = `<span class="pill ${c}">${pill}</span>`;
    $("pvDesc").textContent = p.alias || "no description";
    $("pvConf").href = `/terminal?switch=${encodeURIComponent(d.name)}&port=${encodeURIComponent(p.name)}`;
    const mine = [...S.alarms.values()].filter((a) => a.device === d.name && (a.port === p.name || (a.also || []).includes(`${d.name}|${p.name}`)));
    $("pvAlarm").hidden = !mine.length;
    $("pvAlarm").innerHTML = mine.map((a) => `<div class="${a.severity}"><b>${esc(a.message)}</b>
      <span class="muted">, since ${fmtTime(a.raised_ts)} (<span class="dur" data-since="${a.raised_ts}">${fmtDur(Date.now() / 1000 - a.raised_ts)}</span>)${a.acked_by ? `, acknowledged by ${esc(a.acked_by)}` : ""}</span></div>`).join("");
    const up = p.oper === "up";
    const f = (k, v, cls = "") => `<div class="pv-f ${cls}"><span>${k}</span><b>${v}</b></div>`;
    const errs = p.in_errors + p.out_errors;
    $("pvGrid").innerHTML = [
      f("Admin / Oper", `${esc(p.admin)} / ${esc(p.oper)}`),
      f("Last change", p.last_change ? `${fmtTime(p.last_change)} (${ago(p.last_change)})` : "—"),
      f("Interface", esc(p.descr || p.name)),
      f("VLAN", vlanDetail(p)),
      f("Speed", up ? fmtSpeed(p.speed) : "—"),
      f("In / Out", up ? `${fmtBps(p.in_bps)} / ${fmtBps(p.out_bps)}` : "—"),
      f("Utilisation", p.util != null ? `${p.util.toFixed(p.util < 10 ? 1 : 0)}%` : "—", p.util != null && p.util >= (S.thresholds.utilization_percent || 80) ? "err" : ""),
      f("PoE", p.poe_w ? `${p.poe_w.toFixed(1)} W` : "—"),
      f("CRC (since boot)", (p.crc || 0).toLocaleString(), p.crc ? "warnf" : ""),
      f("Errors in / out (since boot)", `${p.in_errors.toLocaleString()} / ${p.out_errors.toLocaleString()}`, errs ? "warnf" : ""),
      p.in_discards != null ? f("Discards in / out (since boot)", `${p.in_discards.toLocaleString()} / ${(p.out_discards || 0).toLocaleString()}`) : "",
      up && p.duplex ? f("Duplex", esc(p.duplex), p.duplex === "half" ? "err" : "") : "",
      up && p.usual_speed && p.speed < p.usual_speed ? f("Normal speed", fmtSpeed(p.usual_speed), "err") : "",
      p.bcast_pps != null ? f("Broadcasts", `${Math.round(p.bcast_pps).toLocaleString()} packets/s`, p.bcast_pps >= (S.thresholds.broadcast_pps || 2000) ? "err" : "") : "",
      p.rx_dbm != null ? f("SFP light rx / tx", `${p.rx_dbm.toFixed(1)} / ${p.tx_dbm != null ? p.tx_dbm.toFixed(1) : "—"} dBm`, p.rx_dbm <= (p.rx_low_dbm ?? S.thresholds.sfp_rx_low_dbm ?? -20) ? "err" : "") : "",
      p.errdisable ? f("Err-disabled", `${esc(p.errdisable)} (needs shutdown / no shutdown)`, "err") : "",
      f("Neighbour (CDP)", p.neighbor ? `${esc(p.neighbor.device)} <span class="mono">${esc(p.neighbor.port)}</span>${p.neighbor.platform ? ` <span class="muted">${esc(p.neighbor.platform)}</span>` : ""}` : "—"),
      f("Patch / location", p.patch ? `${esc(p.patch.panel)}/${p.patch.panel_port} ${esc(p.patch.location || "")}` : "—"),
      f("Alarms when down", p.watch ? `Yes: ${esc(p.watch)}` : p.never_used ? "No: never used, no traffic since the switch started" : "No, only logged as an event"),
    ].join("");
  }
  function vlanDetail(p) {
    if (p.trunk) return "trunk";
    if (p.vlan == null) return "—";
    const v = vlanInfo(p.vlan);
    if (!v) return esc(p.vlan);
    if (!v.described) return `${esc(p.vlan)} <span class="muted">(not in the VLAN list)</span>`;
    return `${esc(p.vlan)}, ${esc(v.name)}${v.network ? ` <span class="muted mono">${esc(v.network)}${v.gateway ? ` gw ${esc(v.gateway)}` : ""}</span>` : ""}`;
  }
  async function loadPortEvents() {
    const d = S.devices.get(S.openDev);
    if (!d || !S.selPort) return;
    const port = S.selPort;
    const [ev, macs] = await Promise.all([
      api(`/api/events?device=${encodeURIComponent(d.name)}&port=${encodeURIComponent(port)}&limit=50`).catch(() => []),
      api(`/api/inventory/macs?device=${encodeURIComponent(d.name)}&port=${encodeURIComponent(port)}`).catch(() => [])]);
    if (S.selPort !== port) return;
    $("pvEvents").innerHTML = `<h3>Devices on ${esc(port)} (${macs.length})</h3>` + (macs.length
      ? `<table class="data"><thead><tr><th>MAC</th><th>IP</th><th>VLAN</th><th>First seen</th><th>Last seen</th></tr></thead><tbody>${macs.map((m) =>
          `<tr><td class="mono">${esc(m.mac)}</td><td class="mono">${esc(m.ip || "—")}</td><td class="mono">${m.vlan ?? "—"}</td><td class="muted">${m.first_seen ? fmtTime(m.first_seen) : "—"}</td><td class="muted">${m.last_seen ? ago(m.last_seen) : "—"}</td></tr>`).join("")}</tbody></table>`
      : `<div class="empty">No MAC address learned on this port${d.ports.find((x) => x.name === port && (x.trunk || x.neighbor)) ? " (uplinks and trunks are not counted: devices are shown on the access port they are plugged into)" : ""}.</div>`)
      + `<h3>History of ${esc(port)}</h3>` + (ev.length
      ? `<table class="data"><tbody>${ev.map((e) => `<tr><td class="muted nowrap">${fmtTime(e.ts)}</td><td><span class="pill ${e.severity === "critical" ? "alarm" : e.severity === "warning" ? "warnp" : "up"}">${esc(e.severity)}</span></td><td>${esc(e.message)}</td></tr>`).join("")}</tbody></table>`
      : `<div class="empty">No events for this port yet.</div>`);
  }
  const backToPorts = () => {
    S.selPort = null; $("chartBox").hidden = true; tip.hidden = true;
    renderDrawer(false);
  };
  $("pvBack").onclick = backToPorts;

  function renderPanelDrawer() {
    const name = S.openDev.slice(6);
    const pnl = S.panels.find((p) => p.name === name);
    if (!pnl) return;
    const akeys = alarmKeys();
    const swPort = (e) => { const d = S.devices.get(e.switch); return d ? [d, d.ports.find((p) => p.name === e.switch_port)] : [null, null]; };
    $("dStatus").className = "sdot up";
    $("portView").hidden = true; $("pvEvents").hidden = true; $("pTable").hidden = false; $("dVlans").hidden = true;
    $("dName").textContent = pnl.name;
    $("dSub").textContent = `Patch panel, serves ${pnl.switches.join(", ")}`;
    $("dPoll").hidden = true;
    $("pTools").hidden = true;
    $("chartBox").hidden = true;
    const used = pnl.entries.filter((e) => e.switch).length;
    $("dInfo").innerHTML = `<div class="vital"><span>Floor</span><b>${esc(pnl.floor ?? "—")}</b></div><div class="vital"><span>Ports</span><b>${pnl.ports_total}</b></div><div class="vital"><span>Cabled</span><b>${used}</b></div>`;
    const byPort = new Map(pnl.entries.map((e) => [e.panel_port, e]));
    let cells = "";
    for (let i = 1; i <= pnl.ports_total; i++) {
      const e = byPort.get(i);
      let cls = "empty";
      if (e) { const [d, p] = swPort(e); cls = d && p ? portClass(d, p, akeys) : "down"; }
      cells += `<div class="fp ${cls} ${S.selPort === String(i) ? "sel" : ""}" data-pp="${i}">${i}</div>`;
    }
    $("dFace").innerHTML = `<div class="fp-unit"><span class="fp-label">${esc(pnl.name)}</span><div class="fp-group panel-group">${cells}</div></div>`;
    $("pHead").innerHTML = `<tr><th>Panel port</th><th>Location</th><th>Switch</th><th>Switch port</th><th>Description</th><th>Status</th><th>VLAN</th></tr>`;
    $("pBody").innerHTML = pnl.entries.map((e) => {
      const [d, p] = swPort(e);
      const c = d && p ? portClass(d, p, akeys) : "down";
      const pill = { up: "Up", down: p && p.never_used ? "Down (never used)" : "Down", alarm: "Down (alarm)", admin: "Shutdown" }[c];
      return `<tr class="${c === "alarm" ? "alarm" : ""} ${S.selPort === String(e.panel_port) ? "sel" : ""}" data-pp="${e.panel_port}" data-sw="${esc(e.switch)}" data-swp="${esc(e.switch_port)}">
        <td class="mono"><b>${e.panel_port}</b></td><td>${esc(e.location || "—")}</td>
        <td>${esc(e.switch || "—")}</td><td class="mono">${esc(e.switch_port || "—")}</td>
        <td class="desc">${p && p.alias ? esc(p.alias) : `<span class="muted">—</span>`}</td>
        <td><span class="pill ${c}">${pill}</span></td><td class="mono">${p ? (p.trunk ? "trunk" : p.vlan ?? "—") : "—"}</td></tr>`;
    }).join("");
  }

  // faceplate interaction
  const tip = $("tip");
  $("dFace").addEventListener("mousemove", (e) => {
    const el = e.target.closest(".fp");
    if (!el || !S.openDev) { tip.hidden = true; return; }
    let p, d;
    if (S.openDev.startsWith("panel:")) {
      const pnl = S.panels.find((x) => x.name === S.openDev.slice(6));
      const en = pnl && pnl.entries.find((x) => String(x.panel_port) === el.dataset.pp);
      if (!en) { tip.innerHTML = `<b>Port ${esc(el.dataset.pp)}</b>not cabled`; tip.hidden = false; }
      else {
        d = S.devices.get(en.switch); p = d && d.ports.find((x) => x.name === en.switch_port);
        tip.innerHTML = `<b>Panel port ${en.panel_port} → ${esc(en.switch)} ${esc(en.switch_port)}</b>${esc(en.location || "")}${p ? `<br>${esc(p.alias || "")}, ${esc(p.oper.toUpperCase())}` : ""}`;
        tip.hidden = false;
      }
    } else {
      d = S.devices.get(S.openDev);
      p = d && d.ports.find((x) => x.name === el.dataset.port);
      if (!p) return;
      tip.innerHTML = `<b>${esc(p.name)} — ${esc(p.oper)}${p.admin !== "up" ? " (shutdown)" : ""}</b>
        ${p.alias ? esc(p.alias) + "<br>" : ""}${p.patch ? esc(patchText(p)) + "<br>" : ""}
        ${p.trunk ? "Trunk" : p.vlan != null ? "VLAN " + esc(p.vlan) + (vlanName(p.vlan) ? " " + esc(vlanName(p.vlan)) : "") : ""}${p.oper === "up" ? ", " + fmtSpeed(p.speed) : ""}
        ${p.oper === "up" ? `<br>In ${fmtBps(p.in_bps)}, Out ${fmtBps(p.out_bps)}` : ""}${p.poe_w ? `<br>PoE ${p.poe_w} W` : ""}${p.crc || p.in_errors + p.out_errors ? `<br>CRC ${p.crc || 0}, errors ${p.in_errors + p.out_errors}` : ""}
        ${p.neighbor ? `<br>→ ${esc(p.neighbor.device)} ${esc(p.neighbor.port)}` : ""}`;
      tip.hidden = false;
    }
    tip.style.left = Math.min(e.clientX + 14, window.innerWidth - 330) + "px";
    tip.style.top = e.clientY + 14 + "px";
  });
  $("dFace").addEventListener("mouseleave", () => { tip.hidden = true; });
  const selectPort = (name) => {
    // clicking the selected port again goes back to the list of all ports
    if (S.selPort === name) return backToPorts();
    S.selPort = name;
    $("pvEvents").innerHTML = "";
    renderDrawer(false); loadChart(); loadPortEvents();
  };
  $("dFace").addEventListener("click", (e) => {
    const el = e.target.closest(".fp"); if (!el) return;
    if (S.openDev.startsWith("panel:")) { S.selPort = el.dataset.pp; renderDrawer(true); return; }
    selectPort(el.dataset.port);
  });
  $("pBody").addEventListener("click", (e) => {
    const tr = e.target.closest("tr"); if (!tr) return;
    if (tr.dataset.sw) { if (tr.dataset.sw) openDrawer(tr.dataset.sw, tr.dataset.swp); return; }
    if (tr.dataset.port) selectPort(tr.dataset.port);
  });

  // ------------------------------------------------------------------ traffic chart
  $("chartSeg").addEventListener("click", (e) => {
    const b = e.target.closest("button"); if (!b) return;
    S.chartRange = b.dataset.r;
    $("chartSeg").querySelectorAll("button").forEach((x) => x.classList.toggle("active", x === b));
    loadChart();
  });
  async function loadChart() {
    const d = S.devices.get(S.openDev);
    const p = d && d.ports.find((x) => x.name === S.selPort);
    if (!p) return;
    $("chartBox").hidden = false;
    $("chartTitle").textContent = `${d.name} ${p.name}`;
    $("chartSub").textContent = [p.alias, patchText(p), p.speed ? fmtSpeed(p.speed) : ""].filter(Boolean).join(", ");
    $("chart").innerHTML = `<div class="empty">Loading…</div>`;
    try {
      const h = await api(`/api/history?device=${encodeURIComponent(d.name)}&port=${encodeURIComponent(p.name)}&range=${S.chartRange}`);
      drawChart(h.points, p.speed, S.chartRange);
    } catch (e) { $("chart").innerHTML = `<div class="empty">${esc(e.message)}</div>`; }
  }
  function drawChart(points, speedMbps, range) {
    const el = $("chart");
    if (!points.length) { el.innerHTML = `<div class="empty">No traffic history yet. Points appear every 5 minutes.</div>`; return; }
    const W = 900, H = 220, L = 64, R = 12, T = 12, B = 26;
    const t0 = points[0][0], t1 = Math.max(points[points.length - 1][0], t0 + 1);
    const peak = Math.max(...points.map((p) => Math.max(p[1], p[2])), 1);
    const nice = (v) => { const e = Math.pow(10, Math.floor(Math.log10(v))); for (const m of [1, 2, 2.5, 5, 10]) if (m * e >= v) return m * e; return 10 * e; };
    const ymax = nice(peak * 1.1);
    const x = (t) => L + (W - L - R) * (t - t0) / (t1 - t0), y = (v) => T + (H - T - B) * (1 - v / ymax);
    const path = (i) => points.map((p, k) => `${k ? "L" : "M"}${x(p[0]).toFixed(1)},${y(p[i]).toFixed(1)}`).join("");
    const area = (i) => `${path(i)}L${x(points[points.length - 1][0]).toFixed(1)},${y(0)}L${x(points[0][0]).toFixed(1)},${y(0)}Z`;
    let grid = "";
    for (let k = 0; k <= 4; k++) {
      const v = ymax * k / 4;
      grid += `<line x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}" class="gl"/><text x="${L - 6}" y="${y(v) + 4}" class="yl">${fmtBps(v)}</text>`;
    }
    const fmtX = (t) => { const d = new Date(t * 1000);
      return range === "day" ? d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false })
        : range === "week" ? d.toLocaleDateString([], { weekday: "short", day: "numeric" }) : d.toLocaleDateString([], { month: "short", day: "numeric" }); };
    for (let k = 0; k <= 5; k++) { const t = t0 + (t1 - t0) * k / 5; grid += `<text x="${x(t)}" y="${H - 6}" class="xl" text-anchor="${k === 0 ? "start" : k === 5 ? "end" : "middle"}">${fmtX(t)}</text>`; }
    const capLine = speedMbps && speedMbps * 1e6 <= ymax ? `<line x1="${L}" x2="${W - R}" y1="${y(speedMbps * 1e6)}" y2="${y(speedMbps * 1e6)}" class="cap"/>` : "";
    el.innerHTML = `<svg class="chart-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="Traffic graph">
      <defs><linearGradient id="gIn" x1="0" y1="0" x2="0" y2="1"><stop offset="0" style="stop-color:var(--series-in);stop-opacity:.28"/><stop offset="1" style="stop-color:var(--series-in);stop-opacity:0"/></linearGradient></defs>
      ${grid}${capLine}
      <path d="${area(1)}" class="a-in"/><path d="${path(1)}" class="l-in"/>
      <path d="${path(2)}" class="l-out"/>
      <line id="cx" class="cursor" y1="${T}" y2="${H - B}" x1="-10" x2="-10"/>
    </svg>
    <div class="chart-legend"><span><i class="lg-in"></i>In (avg)</span><span><i class="lg-out"></i>Out (avg)</span>
      <span class="muted">Peak ${fmtBps(peak)}${speedMbps ? `, ${(100 * peak / (speedMbps * 1e6)).toFixed(1)}% of ${fmtSpeed(speedMbps)}` : ""}</span><span id="cval" class="muted"></span></div>`;
    const svg = el.querySelector("svg");
    svg.addEventListener("mousemove", (ev) => {
      const r = svg.getBoundingClientRect();
      const t = t0 + (t1 - t0) * (((ev.clientX - r.left) / r.width * W) - L) / (W - L - R);
      let best = points[0]; for (const p of points) if (Math.abs(p[0] - t) < Math.abs(best[0] - t)) best = p;
      const cx = svg.querySelector("#cx"); cx.setAttribute("x1", x(best[0])); cx.setAttribute("x2", x(best[0]));
      $("cval").textContent = `${fmtTime(best[0])}, in ${fmtBps(best[1])}, out ${fmtBps(best[2])}, peak ${fmtBps(Math.max(best[3], best[4]))}`;
    });
  }

  // ------------------------------------------------------------------ views
  // views are hash routes: /#finder, /#health, /#compliance, /#finder=<query>, /#switch=<name>
  const VIEWS = ["command", "finder", "health", "compliance"];
  function setView(v) {
    if (!VIEWS.includes(v)) v = "command";
    S.view = v;
    shell.setPage(v);
    document.querySelectorAll(".view").forEach((el) => { el.hidden = el.id !== `view-${v}`; });
    if (v === "command") { needFit = true; renderTopology(); renderFloors(); }
    if (v === "finder") { loadNew(); if (!$("finderQ").value) $("finderQ").focus(); }
    if (v === "health") renderHealth();
    if (v === "compliance") loadCompliance();
    window.scrollTo(0, 0);
  }
  function route() {
    const h = decodeURIComponent(location.hash.slice(1));
    const [k, arg] = h.includes("=") ? [h.slice(0, h.indexOf("=")), h.slice(h.indexOf("=") + 1)] : [h, ""];
    if (k === "switch") { if (S.view !== "command") setView("command"); if (S.devices.has(arg)) openDrawer(arg); else S.pendingOpen = arg; return; }
    setView(k || "command");
    if (k === "finder" && arg) { $("finderQ").value = arg; $("finderForm").requestSubmit(); }
  }
  window.addEventListener("hashchange", route);

  // finder
  const macRow = (r) => `<tr data-dev="${esc(r.device)}" data-port="${esc(r.port)}">
      <td class="mono">${r.mac ? esc(r.mac) : `<span class="muted">no device</span>`}</td><td class="mono">${esc(r.ip || "—")}${r.via === "ssh" ? ` <span class="tag" title="Read over SSH">SSH</span>` : ""}</td>
      <td><b>${esc(r.device)}</b></td><td class="mono">${esc(r.port)}</td><td class="mono">${r.vlan ?? "—"}</td>
      <td>${esc(r.description || "—")}</td>
      <td>${r.patch ? `${esc(r.patch.panel)}/${r.patch.panel_port} <span class="muted">${esc(r.patch.location || "")}</span>` : "—"}</td>
      <td><span class="pill ${r.port_status === "up" ? "up" : "down"}">${esc(r.port_status === "up" ? "Up" : r.port_status === "down" ? "Down" : r.port_status)}</span></td>
      <td class="muted">${r.last_seen ? ago(r.last_seen) : "—"}</td></tr>`;
  const macHead = `<thead><tr><th>MAC</th><th>IP</th><th>Switch</th><th>Port</th><th>VLAN</th><th>Description</th><th>Patch / location</th><th>Port</th><th>Last seen</th></tr></thead>`;
  $("finderForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const q = $("finderQ").value.trim();
    if (!q) return;
    $("finderTable").innerHTML = `<tbody><tr><td class="empty">Searching…</td></tr></tbody>`;
    const rows = await api(`/api/find?q=${encodeURIComponent(q)}`).catch(() => []);
    $("finderTable").innerHTML = rows.length ? macHead + `<tbody>${rows.map(macRow).join("")}</tbody>`
      : `<tbody><tr><td class="empty">Nothing found for “${esc(q)}”. MAC tables refresh every few minutes; a device that is switched off is not in them.</td></tr></tbody>`;
  });
  async function loadSwitchMacs() {
    const rows = await api("/api/inventory/switches").catch(() => []);
    const scanTxt = (s, r) => {
      if (!s) return r.reachable === false
        ? `<span class="pill alarm">Not scanned</span> <span class="muted small">the switch does not answer SNMP, see Device health</span>`
        : `<span class="muted">not scanned yet</span>`;
      const ipTxt = s.arp ? `, ${s.arp} IPs (ARP)` : "";
      if (s.error) return `<span class="pill alarm" title="${esc(s.error)}">Failed</span> <span class="muted small">${esc(s.error)}</span>`;
      if (s.notes && s.notes.length) return `<span class="pill warnp">Partial</span> <span class="muted small">${esc(s.notes.join(", "))}</span>`;
      return `<span class="pill up">OK</span> <span class="muted small">${s.table} in table${s.vlans != null ? `, ${s.vlans} VLANs` : ""}${ipTxt}, ${ago(s.ts)}</span>`;
    };
    $("swMacTable").innerHTML = `<thead><tr><th>Switch</th><th class="num">Devices now</th><th class="num">Seen in total</th><th class="num">Ports</th><th>Last MAC table scan</th></tr></thead><tbody>` +
      rows.map((r) => `<tr data-macdev="${esc(r.device)}" class="clickable"><td><b>${esc(r.device)}</b>${r.is_core ? ` <span class="tag">Core</span>` : ""} <span class="muted small">${esc(r.host)}</span></td>
        <td class="num">${r.active}</td><td class="num">${r.total}</td><td class="num">${r.ports}</td><td>${scanTxt(r.scan, r)}</td></tr>`).join("") + "</tbody>";
  }
  $("swMacTable").addEventListener("click", async (e) => {
    const tr = e.target.closest("tr[data-macdev]"); if (!tr) return;
    const dev = tr.dataset.macdev;
    $("finderTable").innerHTML = `<tbody><tr><td class="empty">Loading…</td></tr></tbody>`;
    const rows = await api(`/api/inventory/macs?device=${encodeURIComponent(dev)}`).catch(() => []);
    $("finderTable").innerHTML = rows.length ? macHead + `<tbody>${rows.map(macRow).join("")}</tbody>`
      : `<tbody><tr><td class="empty">No devices learned on ${esc(dev)} yet. See its MAC table scan status below.</td></tr></tbody>`;
    $("finderTable").scrollIntoView({ block: "nearest" });
  });
  async function loadNew() {
    loadSwitchMacs();
    const r = await api("/api/inventory/new?hours=24").catch(() => ({ total: 0, new: [] }));
    $("finderCount").textContent = `${r.total} devices known`;
    $("newTable").innerHTML = r.new.length ? macHead + `<tbody>${r.new.map(macRow).join("")}</tbody>`
      : `<tbody><tr><td class="empty">No new devices in the last 24 hours.</td></tr></tbody>`;
  }
  ["finderTable", "newTable"].forEach((id) => $(id).addEventListener("click", (e) => {
    const tr = e.target.closest("tr[data-dev]"); if (tr) openDrawer(tr.dataset.dev, tr.dataset.port);
  }));

  // health: the dot reflects hardware health only (not port or uplink alarms)
  function healthDot(d, h, t) {
    if (d.status === "down" || d.reachable === false) return `<span class="sdot down" title="Not reachable"></span>`;
    if (!d.last_poll) return `<span class="sdot unknown" title="No reading yet"></span>`;
    const states = [h.tempState, h.fans ? h.fanState : "ok", h.psus ? h.psuState : "ok"];
    const over = (v, lim) => v != null && v >= lim;
    if (states.includes("bad")) return `<span class="sdot down" title="Hardware failure"></span>`;
    const poePct = h.poe && h.poe.budget_w ? 100 * h.poe.used_w / h.poe.budget_w : null;
    if (states.includes("warn") || over(h.cpu, t.cpu_percent || 90) || over(h.mem, t.memory_percent || 90) || over(poePct, t.poe_budget_percent || 90))
      return `<span class="sdot warning" title="Health warning"></span>`;
    return `<span class="sdot up" title="Healthy"></span>`;
  }
  function renderHealth() {
    if (S.view !== "health") return;
    const t = S.thresholds;
    const bar = (pct, limit) => pct == null ? `<span class="muted">—</span>` : meter(pct, limit);
    const st = { ok: `<span class="pill up">OK</span>`, warn: `<span class="pill warnp">Warning</span>`, bad: `<span class="pill alarm">Failed</span>`, na: `<span class="muted">—</span>` };
    const devs = [...S.devices.values()].sort((a, b) => (a.role === b.role ? a.floor - b.floor || a.name.localeCompare(b.name) : a.role === "core" ? -1 : 1));
    $("healthTable").innerHTML = `<thead><tr><th>Switch</th><th>CPU</th><th>Memory</th><th>Temperature</th><th>Fans</th><th>Power</th><th>PoE</th><th>Uptime</th></tr></thead><tbody>` +
      devs.map((d) => {
        const h = healthSummary(d);
        const poePct = h.poe && h.poe.budget_w ? 100 * h.poe.used_w / h.poe.budget_w : null;
        return `<tr data-dev="${esc(d.name)}"><td><span class="hstate">${healthDot(d, h, t)}<span><b>${esc(d.name)}</b><div class="muted small mono">${esc(d.host)}</div></span></span></td>
          <td class="barcell">${bar(h.cpu, t.cpu_percent || 90)}</td>
          <td class="barcell">${bar(h.mem, t.memory_percent || 90)}</td>
          <td class="nowrap">${h.temp != null ? `<span class="mono">${h.temp}°C</span>&nbsp; ${st[h.tempState]}` : `<span class="muted">—</span>`}</td>
          <td>${h.fans ? st[h.fanState] : st.na}</td><td>${h.psus ? st[h.psuState] : st.na}</td>
          <td class="barcell">${h.poe ? `${bar(poePct, t.poe_budget_percent || 90)}<div class="muted small mono">${Math.round(h.poe.used_w)} / ${Math.round(h.poe.budget_w)} W</div>` : st.na}</td>
          <td class="muted mono">${d.uptime ? fmtDur(d.uptime) : "—"}</td></tr>`;
      }).join("") + "</tbody>";
    const hs = devs.map((d) => ({ d, h: healthSummary(d) }));
    const read = hs.filter(({ d }) => d.last_poll);
    const avg = (k) => { const v = read.map(({ h }) => h[k]).filter((x) => x != null); return v.length ? v.reduce((a, b) => a + b, 0) / v.length : null; };
    const hw = read.filter(({ h }) => [h.tempState, h.fans ? h.fanState : "ok", h.psus ? h.psuState : "ok"].includes("bad")).length;
    const hot = read.filter(({ h }) => h.tempState === "warn" || h.tempState === "bad").length;
    const poe = read.reduce((a, { h }) => (h.poe ? [a[0] + h.poe.used_w, a[1] + h.poe.budget_w] : a), [0, 0]);
    const cell = (k, v, cls = "") => `<div><div class="k">${k}</div><div class="v ${cls}">${v}</div></div>`;
    $("healthSum").innerHTML = cell("Switches read", `${read.length}/${devs.length}`) +
      cell("Average CPU", avg("cpu") == null ? "—" : `${Math.round(avg("cpu"))}%`, avg("cpu") >= (t.cpu_percent || 90) ? "bad" : "") +
      cell("Average memory", avg("mem") == null ? "—" : `${Math.round(avg("mem"))}%`) +
      cell("Hardware failures", hw, hw ? "bad" : "") + cell("Temperature warnings", hot, hot ? "warn" : "") +
      cell("PoE in use", poe[1] ? `${Math.round(poe[0])} / ${Math.round(poe[1])} W` : "—");
    $("healthNote").textContent = `Warnings at CPU ${t.cpu_percent}%, memory ${t.memory_percent}%, PoE ${t.poe_budget_percent}% of budget`;
  }
  $("healthTable").addEventListener("click", (e) => { const tr = e.target.closest("tr[data-dev]"); if (tr) openDrawer(tr.dataset.dev); });

  // compliance
  let compOpen = new Set();
  async function loadCompliance() {
    const rows = await api("/api/compliance").catch(() => []);
    const icon = { pass: `<i class="ck pass"></i>`, warn: `<i class="ck warn"></i>`, fail: `<i class="ck fail"></i>`, unknown: `<i class="ck"></i>` };
    const word = { pass: "Pass", warn: "Warning", fail: "Failed", unknown: "Not checked" };
    const ic = (c) => `<span class="cico" title="${esc(c.title)}: ${word[c.status]}${c.detail ? ": " + esc(c.detail) : ""}">${icon[c.status]}</span>`;
    $("compLegend").innerHTML = Object.keys(icon).map((k) => `<span>${icon[k]} ${word[k]}</span>`).join("") + `<span class="muted">Hover an icon for the check name</span>`;
    $("compTable").innerHTML = `<thead><tr><th>Switch</th><th class="num">Score</th><th class="num">Failed</th><th class="num">Warnings</th><th>Checks</th></tr></thead><tbody>` +
      rows.map((r) => `<tr class="comp-row" data-dev="${esc(r.device)}"><td><b>${esc(r.device)}</b> <span class="muted small">${esc(r.host)}</span></td>
        <td class="num"><span class="score ${r.score == null ? "" : r.score >= 90 ? "good" : r.score >= 70 ? "mid" : "bad"}">${r.score == null ? "—" : r.score + "%"}${r.score == null ? "" : `<span class="score-bar"><i style="width:${r.score}%"></i></span>`}</span></td>
        <td class="num ${r.fails ? "bad" : "muted"}">${r.fails || "0"}</td><td class="num ${r.warns ? "stale" : "muted"}">${r.warns || "0"}</td>
        <td class="cicons">${r.checks.map(ic).join("")}</td></tr>
        <tr class="comp-detail" ${compOpen.has(r.device) ? "" : "hidden"}><td colspan="5"><ul class="checks">${r.checks.map((c) =>
          `<li class="${c.status}"><span title="${word[c.status]}">${icon[c.status]}</span><b>${esc(c.title)}</b><span class="muted">${esc(c.detail)}</span></li>`).join("")}</ul></td></tr>`).join("") + "</tbody>";
  }
  $("compTable").addEventListener("click", (e) => {
    const tr = e.target.closest("tr.comp-row"); if (!tr) return;
    const det = tr.nextElementSibling; det.hidden = !det.hidden;
    if (det.hidden) compOpen.delete(tr.dataset.dev); else compOpen.add(tr.dataset.dev);
  });

  $("demoFail").onclick = () => api("/api/demo/fail", { method: "POST" }).catch(() => {});

  // ------------------------------------------------------------------ render scheduling
  let pending = null;
  function render() {
    if (pending) return;
    pending = setTimeout(() => {
      pending = null;
      renderStats(); renderAlarms(); renderEvents();
      if (S.view === "command") { renderTopology(); renderFloors(); }
      if (S.view === "health") renderHealth();
      if (S.openDev) renderDrawer();
    }, 150);
  }

  // ------------------------------------------------------------------ websocket
  let retry = 1000;
  function connect() {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${proto}://${location.host}/ws`);
    ws.onopen = () => { retry = 1000; shell.setConn("ok", "Live"); };
    ws.onclose = (ev) => {
      if (ev.code === 4401) { location.href = "/login"; return; }
      shell.setConn("bad", "Reconnecting…");
      setTimeout(connect, retry); retry = Math.min(retry * 2, 10000);
    };
    ws.onmessage = (m) => handle(JSON.parse(m.data));
  }
  function handle(msg) {
    const d = msg.data;
    switch (msg.type) {
      case "state":
        S.devices = new Map(d.devices.map((x) => [x.name, x]));
        S.links = d.links; S.alarms = new Map(d.alarms.map((a) => [a.id, a]));
        S.events = d.events; S.demo = d.demo; S.panels = d.panels || []; S.thresholds = d.thresholds || {};
        S.polling = d.polling || {};
        S.loaded = true;
        applyRole();
        if (S.pendingOpen && S.devices.has(S.pendingOpen)) { const n = S.pendingOpen; S.pendingOpen = null; setTimeout(() => openDrawer(n), 200); }
        break;
      case "device": S.devices.set(d.name, d); break;
      case "links": S.links = d; break;
      case "event":
        S.events.unshift(d); newEventIds.add(d.id);
        if (S.events.length > 500) S.events.length = 500;
        break;
      case "alarm_raised": S.alarms.set(d.id, d); if (!d.maint) beep(d.severity !== "critical"); break;
      case "alarm_updated": if (S.alarms.has(d.id)) S.alarms.set(d.id, d); break;
      case "alarm_cleared": S.alarms.delete(d.id); break;
    }
    render();
  }

  api("/api/me").then((me) => { S.me = me; applyRole(); }).catch(() => {});
  connect();
  route();
})();
