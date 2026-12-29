/* NetMon application shell: navigation rail, top bar, command palette, theme, wall display.
   Loaded on every signed-in page right after <body> content, before the page script.
   It builds the same chrome everywhere so every page looks and works the same. */
(() => {
  "use strict";
  const doc = document, body = doc.body, root = doc.documentElement;
  const store = {
    get(k, d) { try { const v = localStorage.getItem(k); return v === null ? d : v; } catch { return d; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch { /* private mode */ } },
  };
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  // ------------------------------------------------------------------ icons (24px grid, stroke)
  const P = {
    radar: '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1"/><path d="M12 12l6.4-6.4"/>',
    alert: '<path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/><path d="M12 9v4M12 17h.01"/>',
    activity: '<path d="M22 12h-4l-3 9L9 3l-3 9H2"/>',
    search: '<circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3"/>',
    cpu: '<rect x="5" y="5" width="14" height="14" rx="2"/><rect x="9" y="9" width="6" height="6"/><path d="M9 2v3M15 2v3M9 19v3M15 19v3M2 9h3M2 15h3M19 9h3M19 15h3"/>',
    shield: '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><path d="m9 12 2 2 4-4"/>',
    verify: '<path d="M3 7V5a2 2 0 0 1 2-2h2M17 3h2a2 2 0 0 1 2 2v2M21 17v2a2 2 0 0 1-2 2h-2M7 21H5a2 2 0 0 1-2-2v-2"/><path d="m8 12 3 3 5-6"/>',
    report: '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6M8 13h8M8 17h5"/>',
    phone: '<rect x="6" y="2" width="12" height="20" rx="2.5"/><path d="M11 18h2"/>',
    db: '<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v14c0 1.7 3.6 3 8 3s8-1.3 8-3V5M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3"/>',
    sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
    moon: '<path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/>',
    wall: '<rect x="2" y="3" width="20" height="14" rx="2"/><path d="M8 21h8M12 17v4"/>',
    logout: '<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4M16 17l5-5-5-5M21 12H9"/>',
    bell: '<path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/><path d="M10.3 21a1.9 1.9 0 0 0 3.4 0"/>',
    belloff: '<path d="M6 8a6 6 0 0 1 9.3-5M18 8c0 7 3 9 3 9H9M6.3 9.5C6 14.6 3 17 3 17h3"/><path d="M10.3 21a1.9 1.9 0 0 0 3.4 0M2 2l20 20"/>',
    x: '<path d="M18 6 6 18M6 6l12 12"/>',
    refresh: '<path d="M21 12a9 9 0 1 1-3-6.7L21 8"/><path d="M21 3v5h-5"/>',
    zap: '<path d="M13 2 3 14h9l-1 8 10-12h-9z"/>',
    topo: '<rect x="9" y="2" width="6" height="6" rx="1"/><rect x="2" y="16" width="6" height="6" rx="1"/><rect x="16" y="16" width="6" height="6" rx="1"/><path d="M12 8v4M5 16v-2a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2v2"/>',
    server: '<rect x="2" y="4" width="20" height="7" rx="1.5"/><rect x="2" y="13" width="20" height="7" rx="1.5"/><path d="M6 7.5h.01M6 16.5h.01M10 7.5h.01M10 16.5h.01"/>',
    clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    wrench: '<path d="M14.7 6.3a4 4 0 0 0 5 5L22 14l-8 8-2.3-2.3a4 4 0 0 0-5-5L2 10l8-8z" transform="scale(.9) translate(1.3 1.3)"/>',
    ext: '<path d="M15 3h6v6M10 14 21 3M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>',
    back: '<path d="M19 12H5M12 19l-7-7 7-7"/>',
    chev: '<path d="m9 18 6-6-6-6"/>',
    panel: '<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M9 3v18"/>',
    check: '<path d="M20 6 9 17l-5-5"/>',
    checks: '<path d="M18 6 7 17l-5-5M22 10l-7.5 7.5L13 16"/>',
    fit: '<path d="M8 3H5a2 2 0 0 0-2 2v3M21 8V5a2 2 0 0 0-2-2h-3M3 16v3a2 2 0 0 0 2 2h3M16 21h3a2 2 0 0 0 2-2v-3"/>',
    print: '<path d="M6 9V2h12v7M6 18H4a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2h-2"/><rect x="6" y="14" width="12" height="8"/>',
    plug: '<path d="M12 22v-5M9 8V2M15 8V2M18 8v5a4 4 0 0 1-4 4h-4a4 4 0 0 1-4-4V8z"/>',
    thermo: '<path d="M14 14.8V3.5a2.5 2.5 0 0 0-5 0v11.3a4.5 4.5 0 1 0 5 0z"/>',
    menu: '<path d="M3 6h18M3 12h18M3 18h18"/>',
    info: '<circle cx="12" cy="12" r="9"/><path d="M12 16v-4M12 8h.01"/>',
    link: '<path d="M10 13a5 5 0 0 0 7.5.5l3-3a5 5 0 0 0-7-7l-1.8 1.7"/><path d="M14 11a5 5 0 0 0-7.5-.5l-3 3a5 5 0 0 0 7 7l1.7-1.7"/>',
    signal: '<path d="M2 20h.01M7 20v-4M12 20v-8M17 20V8M22 4v16"/>',
    pulse: '<path d="M3 12h4l2-5 4 10 2-5h6"/>',
    full: '<path d="M15 3h6v6M9 21H3v-6M21 3l-7 7M3 21l7-7"/>',
    layers: '<path d="m12 2 10 5-10 5L2 7z"/><path d="m2 17 10 5 10-5M2 12l10 5 10-5"/>',
    term: '<rect x="2" y="4" width="20" height="16" rx="2"/><path d="m6 9 3 3-3 3M12 15h5"/>',
    mark: '<circle cx="12" cy="5" r="2.2"/><circle cx="5" cy="18" r="2.2"/><circle cx="19" cy="18" r="2.2"/><path d="M11 6.9 6.1 16M13 6.9l4.9 9.1M7.2 18h9.6"/>',
  };
  const icon = (n, cls = "") => `<svg class="ico ${cls}" viewBox="0 0 24 24" aria-hidden="true">${P[n] || ""}</svg>`;

  // ------------------------------------------------------------------ navigation model
  const NAV = [
    { group: "Operate", items: [
      { key: "command", label: "Command center", href: "/", icon: "radar", hint: "Live topology, incidents and fleet" },
      { key: "problems", label: "Problems", href: "/problems", icon: "alert", hint: "Every problem with severity and history" },
      { key: "latest", label: "Latest data", href: "/latest", icon: "activity", hint: "Last value of every monitored item" },
      { key: "terminal", label: "Terminal", href: "/terminal", icon: "term", hint: "Work on a switch over SSH" },
      { key: "maintenance", label: "Maintenance", href: "/maintenance", icon: "wrench", hint: "Silence alarms during planned work" },
      { key: "vlans", label: "VLANs", href: "/vlans", icon: "layers", hint: "VLAN and static IP reference list" },
    ] },
    { group: "Investigate", items: [
      { key: "finder", label: "Find device", href: "/#finder", icon: "search", hint: "IP, MAC, room or description" },
      { key: "health", label: "Device health", href: "/#health", icon: "cpu", hint: "CPU, memory, temperature, power, PoE" },
      { key: "compliance", label: "Compliance", href: "/#compliance", icon: "shield", hint: "Best-practice checks per switch" },
      { key: "verify", label: "Verify", href: "/verify", icon: "verify", hint: "Independent re-reading of every switch" },
    ] },
    { group: "Report", items: [
      { key: "report", label: "Availability", href: "/report", icon: "report", hint: "Outages and availability, printable" },
      { key: "mobile", label: "Mobile view", href: "/m", icon: "phone", hint: "Alarms and switch status for a phone" },
    ] },
    { group: "Sources", items: [
      { key: "zabbix", label: "Zabbix", icon: "db", soon: true, hint: "Zabbix comparison: read-only integration, not connected" },
    ] },
  ];
  const ALL = NAV.flatMap((g) => g.items.map((i) => ({ ...i, group: g.group })));
  const INDEX = location.pathname === "/";
  let current = body.dataset.page || "command";

  // ------------------------------------------------------------------ build chrome
  const rail = doc.createElement("aside");
  rail.className = "rail"; rail.id = "rail"; rail.setAttribute("aria-label", "Main navigation");
  rail.innerHTML = `
    <a class="rail-brand" href="/" title="Command center"><span class="mark" id="brandLogo">${icon("mark")}</span>
      <span class="rail-name"><b id="brandName">NetMon</b><small id="brandSub">Network operations</small></span></a>
    <nav>${NAV.map((g) => `<div class="nav-group"><div class="nav-label">${g.group}</div>${g.items.map((i) => i.soon
      ? `<div class="nav-item soon" title="${esc(i.hint)}">${icon(i.icon)}<span>${i.label}</span><em class="tag-soon">Not connected</em></div>`
      : `<a class="nav-item" href="${i.href}" data-key="${i.key}" title="${esc(i.label)}">${icon(i.icon)}<span>${i.label}</span>${i.key === "problems" ? `<em class="count" id="navCount" hidden></em>` : ""}</a>`).join("")}</div>`).join("")}</nav>
    <div class="rail-foot">
      <div class="user-row" id="userRow" hidden><span class="avatar" id="userAv"></span><span class="who"><b id="userName"></b><span id="userRole"></span></span></div>
      <div class="rail-tools">
        <button class="btn ghost icon" id="themeBtn" title="Switch theme" aria-label="Switch theme"></button>
        <button class="btn ghost icon" id="wallBtn" title="Wall display (W)" aria-label="Wall display">${icon("wall")}</button>
        <button class="btn ghost icon rail-collapse" id="railBtn" title="Collapse sidebar" aria-label="Collapse sidebar">${icon("panel")}</button>
        <button class="btn ghost icon" id="logoutBtn" title="Sign out" aria-label="Sign out" hidden>${icon("logout")}</button>
      </div>
    </div>`;
  const bar = doc.createElement("header");
  bar.className = "bar";
  bar.innerHTML = `
    <button class="btn ghost icon menu-btn" id="menuBtn" aria-label="Open navigation">${icon("menu")}</button>
    <div class="crumbs"><span class="sect" id="crumbSect"></span><span class="sep">/</span><h1 id="crumbTitle"></h1></div>
    <span class="demo-chip" id="demoChip" hidden>DEMO</span>
    <div class="bar-spacer"></div>
    <div class="bar-slot" id="barSlot"></div>
    <a class="gstatus" id="gStatus" href="/problems" title="Active problems"><span class="lamp"></span><span class="gtext" id="gText">Checking…</span></a>
    <button class="cmdk" id="cmdkBtn" aria-label="Search and commands">${icon("search", "sm")}<span>Search or jump to…</span><kbd>Ctrl K</kbd></button>
    <span class="clock" id="clock"></span>`;
  body.classList.add("app");
  body.prepend(bar);
  body.prepend(rail);
  const $ = (id) => doc.getElementById(id);

  // ------------------------------------------------------------------ page + nav state
  function setPage(key) {
    current = key;
    const it = ALL.find((i) => i.key === key) || ALL[0];
    $("crumbSect").textContent = it.group;
    $("crumbTitle").textContent = it.label;
    rail.querySelectorAll(".nav-item[data-key]").forEach((a) => {
      const on = a.dataset.key === key;
      a.classList.toggle("on", on);
      if (on) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
    });
  }
  setPage(current);
  // on the dashboard, its sub-views are hash routes: stay on the page instead of reloading
  rail.addEventListener("click", (e) => {
    const a = e.target.closest("a.nav-item");
    if (!a) return;
    body.classList.remove("rail-open");
    if (INDEX && a.getAttribute("href").startsWith("/")) {
      const href = a.getAttribute("href");
      if (href === "/" || href.startsWith("/#")) {
        e.preventDefault();
        location.hash = href === "/" ? "" : href.slice(1);
        if (href === "/") history.replaceState(null, "", "/");
        window.dispatchEvent(new HashChangeEvent("hashchange"));
      }
    }
  });
  $("menuBtn").onclick = () => body.classList.toggle("rail-open");
  doc.addEventListener("click", (e) => { if (body.classList.contains("rail-open") && !e.target.closest(".rail, #menuBtn")) body.classList.remove("rail-open"); });

  // ------------------------------------------------------------------ theme, rail, wall display
  const themeIcon = () => { const light = root.dataset.theme === "light"; $("themeBtn").innerHTML = icon(light ? "moon" : "sun"); $("themeBtn").title = light ? "Dark theme" : "Light theme"; };
  function toggleTheme() {
    const next = root.dataset.theme === "light" ? "dark" : "light";
    root.classList.add("theming");
    root.dataset.theme = next; store.set("netmon.theme", next); themeIcon();
    setTimeout(() => root.classList.remove("theming"), 300);
    window.dispatchEvent(new CustomEvent("nm:theme", { detail: next }));
  }
  $("themeBtn").onclick = toggleTheme; themeIcon();

  if (store.get("netmon.rail", "full") === "min") body.classList.add("rail-min");
  $("railBtn").onclick = () => {
    const min = body.classList.toggle("rail-min");
    store.set("netmon.rail", min ? "min" : "full");
    window.dispatchEvent(new Event("resize"));
  };

  // wall display: no chrome, larger type, everything on one screen (NOC wall / TV)
  const wallExit = doc.createElement("button");
  wallExit.className = "btn sm wall-exit"; wallExit.innerHTML = `${icon("x", "sm")} Exit wall display`;
  body.append(wallExit);
  function setWall(on) {
    body.classList.toggle("wall", on);
    store.set("netmon.wall", on ? "1" : "0");
    $("wallBtn").classList.toggle("on", on);
    if (!on && doc.fullscreenElement) doc.exitFullscreen().catch(() => {});
    window.dispatchEvent(new CustomEvent("nm:wall", { detail: on }));
    setTimeout(() => window.dispatchEvent(new Event("resize")), 60);
  }
  $("wallBtn").onclick = () => { const on = !body.classList.contains("wall"); setWall(on); if (on && doc.documentElement.requestFullscreen) doc.documentElement.requestFullscreen().catch(() => {}); };
  wallExit.onclick = () => setWall(false);
  if (store.get("netmon.wall", "0") === "1" && INDEX) setWall(true);

  // ------------------------------------------------------------------ clock
  const tick = () => {
    const d = new Date();
    $("clock").innerHTML = `${d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false })}<small>${d.toLocaleDateString([], { weekday: "short", day: "numeric", month: "short" })}</small>`;
  };
  tick(); setInterval(tick, 1000);

  // ------------------------------------------------------------------ user
  const me = fetch("/api/me").then((r) => (r.ok ? r.json() : null)).catch(() => null);
  me.then((u) => {
    if (!u) return;
    $("demoChip").hidden = !u.demo;
    if (u.auth_enabled) {
      $("userRow").hidden = false;
      $("userName").textContent = u.username; $("userRole").textContent = u.role === "admin" ? "Administrator" : "Viewer";
      $("userAv").textContent = (u.username || "?").slice(0, 2);
      $("logoutBtn").hidden = false;
    } else if (u.demo) {
      $("userRow").hidden = false;
      $("userName").textContent = "Demo"; $("userRole").textContent = "No sign-in"; $("userAv").textContent = "D";
    }
    body.classList.toggle("viewer", u.role !== "admin");
  });
  $("logoutBtn").onclick = async () => {
    await fetch("/api/logout", { method: "POST", headers: { "X-Requested-With": "netmon" } }).catch(() => {});
    location.href = "/login";
  };

  // ------------------------------------------------------------------ global status
  // The dashboard pushes live status from its websocket; other pages read active problems.
  const LV = ["disaster", "high", "average", "warning", "information"];
  const LVL = { disaster: "Disaster", high: "High", average: "Average", warning: "Warning", information: "Information" };
  function setStatus(levels) {
    // levels: array of Zabbix-style levels of the active problems; null while no data yet
    if (levels === null) { $("gStatus").className = "gstatus"; $("gText").textContent = "Waiting for readings"; return; }
    const n = levels.length;
    const worst = LV.find((l) => levels.includes(l));
    const el = $("gStatus");
    el.className = "gstatus " + (!n ? "ok" : worst === "disaster" || worst === "high" ? "crit" : worst === "information" ? "ok" : "warn");
    $("gText").textContent = !n ? "All systems normal" : `${n} active problem${n > 1 ? "s" : ""}, ${LVL[worst]}`;
    const c = $("navCount");
    c.hidden = !n; c.textContent = n;
    c.classList.toggle("warn", !(worst === "disaster" || worst === "high"));
  }
  let pushed = false;
  async function pollStatus() {
    if (pushed) return;
    try {
      const r = await fetch("/api/problems?status=active");
      if (r.status === 401) { location.href = "/login"; return; }
      if (r.ok) setStatus((await r.json()).map((p) => p.level));
    } catch { /* offline: leave as is */ }
  }
  if (!INDEX) { pollStatus(); setInterval(pollStatus, 30000); }

  // ------------------------------------------------------------------ command palette
  let pal = null, palItems = [], palSel = 0, switches = null;
  const ACTIONS = [
    { label: "Switch light / dark theme", icon: "sun", run: toggleTheme, hint: "" },
    { label: "Wall display on / off", icon: "wall", run: () => $("wallBtn").click(), hint: "W" },
  ];
  async function loadSwitches() {
    if (switches) return switches;
    if (window.NetMonShell.switchSource) { switches = window.NetMonShell.switchSource(); return switches; }
    try { switches = (await (await fetch("/api/state")).json()).devices.map((d) => ({ name: d.name, host: d.host, status: d.status })); }
    catch { switches = []; }
    return switches;
  }
  function openPalette() {
    if (pal) return;
    pal = doc.createElement("div");
    pal.className = "palette-bg";
    pal.innerHTML = `<div class="palette" role="dialog" aria-modal="true" aria-label="Search and commands">
      <div class="palette-in">${icon("search")}<input id="palQ" placeholder="Search switches, pages, or find a device by IP / MAC…" autocomplete="off" spellcheck="false"><kbd>Esc</kbd></div>
      <div class="palette-list" id="palList" role="listbox"></div>
      <div class="palette-foot"><span><kbd>↑</kbd> <kbd>↓</kbd> move</span><span><kbd>Enter</kbd> open</span><span><kbd>Esc</kbd> close</span></div></div>`;
    body.append(pal);
    const q = pal.querySelector("#palQ");
    pal.addEventListener("mousedown", (e) => { if (e.target === pal) closePalette(); });
    q.addEventListener("input", () => { palSel = 0; paintPalette(q.value); });
    q.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown") { palSel = Math.min(palItems.length - 1, palSel + 1); paintSel(); e.preventDefault(); }
      else if (e.key === "ArrowUp") { palSel = Math.max(0, palSel - 1); paintSel(); e.preventDefault(); }
      else if (e.key === "Enter") { const it = palItems[palSel]; if (it) { closePalette(); it.run(); } e.preventDefault(); }
      else if (e.key === "Escape") { closePalette(); e.preventDefault(); }
    });
    pal.querySelector("#palList").addEventListener("click", (e) => {
      const el = e.target.closest(".palette-item"); if (!el) return;
      const it = palItems[+el.dataset.i]; closePalette(); it.run();
    });
    pal.querySelector("#palList").addEventListener("mousemove", (e) => {
      const el = e.target.closest(".palette-item"); if (el && +el.dataset.i !== palSel) { palSel = +el.dataset.i; paintSel(); }
    });
    paintPalette("");
    q.focus();
    loadSwitches().then(() => paintPalette(q.value));
  }
  function closePalette() { if (pal) { pal.remove(); pal = null; } }
  const go = (href) => {
    if (INDEX && (href === "/" || href.startsWith("/#"))) { location.hash = href === "/" ? "" : href.slice(1); window.dispatchEvent(new HashChangeEvent("hashchange")); }
    else location.href = href;
  };
  function paintPalette(qs) {
    const q = qs.trim().toLowerCase();
    const sects = [];
    const sw = (switches || []).filter((s) => !q || `${s.name} ${s.host}`.toLowerCase().includes(q)).slice(0, q ? 8 : 6)
      .map((s) => ({ label: s.name, sub: s.host, icon: "server", dot: s.status, hint: s.host,
        run: () => (INDEX && window.NetMonShell.openSwitch ? window.NetMonShell.openSwitch(s.name) : (location.href = `/#switch=${encodeURIComponent(s.name)}`)) }));
    const pages = ALL.filter((i) => !i.soon && (!q || `${i.label} ${i.hint} ${i.group}`.toLowerCase().includes(q)))
      .map((i) => ({ label: i.label, icon: i.icon, hint: i.group, run: () => go(i.href) }));
    const acts = ACTIONS.filter((a) => !q || a.label.toLowerCase().includes(q));
    const find = q ? [{ label: `Find device “${qs.trim()}”`, icon: "search", hint: "IP, MAC or room", run: () => go(`/#finder=${encodeURIComponent(qs.trim())}`) }] : [];
    if (find.length && /[\d:.-]{4,}/.test(q)) sects.push(["Find", find]);
    if (sw.length) sects.push(["Switches", sw]);
    if (pages.length) sects.push(["Go to", pages]);
    if (find.length && !/[\d:.-]{4,}/.test(q)) sects.push(["Find", find]);
    if (acts.length) sects.push(["Actions", acts]);
    palItems = sects.flatMap(([, l]) => l);
    let i = 0;
    pal.querySelector("#palList").innerHTML = sects.map(([t, l]) => `<div class="palette-sect">${t}</div>${l.map((it) =>
      `<div class="palette-item" role="option" data-i="${i++}">${it.dot ? `<span class="dot ${esc(it.dot)}"></span>` : icon(it.icon)}<span>${esc(it.label)}</span><span class="hint">${esc(it.hint || "")}</span></div>`).join("")}`).join("")
      || `<div class="empty">Nothing matches.</div>`;
    paintSel();
  }
  function paintSel() {
    if (!pal) return;
    pal.querySelectorAll(".palette-item").forEach((el) => {
      const on = +el.dataset.i === palSel; el.classList.toggle("on", on); if (on) el.scrollIntoView({ block: "nearest" });
    });
  }
  $("cmdkBtn").onclick = openPalette;
  doc.addEventListener("keydown", (e) => {
    const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName) || e.target.isContentEditable;
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); pal ? closePalette() : openPalette(); return; }
    if (typing || e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.key === "/") { e.preventDefault(); openPalette(); }
    else if (e.key.toLowerCase() === "w" && INDEX) setWall(!body.classList.contains("wall"));
  });

  window.NetMonShell = {
    icon, setPage, setStatus: (lv) => { pushed = true; setStatus(lv); },
    setConn(state, text) { const c = $("liveConn"); if (c) { c.className = `conn ${state}`; c.querySelector("span").textContent = text; } },
    slot: () => $("barSlot"), store, esc, me,
    switchSource: null, openSwitch: null,
  };
  // live connection indicator (pages with a websocket fill it in)
  $("barSlot").insertAdjacentHTML("beforeend", `<span class="conn" id="liveConn"><i></i><span>${INDEX ? "Connecting…" : "Refreshes every 15 s"}</span></span>`);
})();
