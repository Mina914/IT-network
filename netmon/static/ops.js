/* Problems and Latest data pages. Read-only views of NetMon's own state; refresh every 15 s. */
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const page = document.body.dataset.page;
  const REFRESH = 15000;
  const LEVELS = ["disaster", "high", "average", "warning", "information"];
  const LABEL = { disaster: "Disaster", high: "High", average: "Average", warning: "Warning", information: "Information" };

  async function api(url, opts = {}) {
    const r = await fetch(url, { credentials: "same-origin", ...opts });
    if (r.status === 401) { location.href = "/login"; throw new Error("login required"); }
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
    return r.json();
  }
  const fmtDur = (s) => {
    s = Math.max(0, Math.round(s));
    const d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60);
    return d ? `${d}d ${h}h ${m}m` : h ? `${h}h ${m}m` : m ? (s % 60 ? `${m}m ${s % 60}s` : `${m}m`) : `${s}s`;
  };
  const fmtTime = (ts) => ts ? new Date(ts * 1000).toLocaleString([], { month: "short", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "";
  const ago = (ts) => ts ? `${fmtDur(Date.now() / 1000 - ts)} ago` : "—";
  const fmtBps = (b) => {
    const u = ["bps", "Kbps", "Mbps", "Gbps", "Tbps"]; let i = 0;
    while (b >= 1000 && i < u.length - 1) { b /= 1000; i++; }
    return `${b >= 100 || i === 0 ? Math.round(b) : b.toFixed(1)} ${u[i]}`;
  };
  const stamp = () => { $("updated").textContent = `Updated ${new Date().toLocaleTimeString([], { hour12: false })}`; };
  const shell = window.NetMonShell;
  const empty = (cols, text, ok) => `<tr><td colspan="${cols}" class="empty">${ok ? `<span class="empty-state">${shell ? shell.icon("check") : ""}<b>${text}</b></span>` : text}</td></tr>`;
  const params = new URLSearchParams(location.search);

  async function fillDevices() {
    const st = await api("/api/state");
    const sel = $("device");
    for (const d of st.devices.map((d) => d.name).sort()) sel.insertAdjacentHTML("beforeend", `<option>${esc(d)}</option>`);
    if (params.get("device")) sel.value = params.get("device");
  }

  // ================================================================ Problems
  async function problemsPage() {
    let range = "active", role = "viewer";
    try { role = (await api("/api/me")).role; } catch { /* viewer */ }
    await fillDevices();
    const load = async () => {
      const q = new URLSearchParams({ status: range === "active" ? "active" : "all", min_level: $("minLevel").value });
      if (range !== "active") q.set("hours", range);
      if ($("device").value) q.set("device", $("device").value);
      const rows = await api(`/api/problems?${q}`);
      const active = range === "active" ? rows : rows.filter((r) => r.status === "PROBLEM");
      $("sevbar").innerHTML = LEVELS.map((l) => {
        const n = active.filter((r) => r.level === l).length;
        return `<div class="sev-tile ${n ? "" : "zero"}" style="--c: var(--sev-${l})"><div class="k">${LABEL[l]}</div><div class="n">${n}</div></div>`;
      }).join("");
      $("rows").innerHTML = rows.length ? rows.map((r) => `
        <tr class="${r.status === "RESOLVED" ? "resolved" : ""}">
          <td class="nowrap mono muted">${esc(fmtTime(r.raised_ts))}</td>
          <td><span class="sev ${r.level}">${LABEL[r.level]}</span></td>
          <td><span class="${r.status === "PROBLEM" ? "st-problem" : "st-resolved"}">${r.status === "PROBLEM" ? "Problem" : "Resolved"}</span></td>
          <td class="nowrap"><a href="/#switch=${encodeURIComponent(r.device)}" title="Inspect ${esc(r.device)}">${esc(r.device)}</a></td>
          <td>${esc(r.message)}${r.maint ? ` <span class="tag" title="Raised during a maintenance window: no sound, no email/Teams">Maintenance</span>` : ""}</td>
          <td class="nowrap mono muted">${esc(fmtTime(r.cleared_ts)) || "—"}</td>
          <td class="num">${fmtDur(r.duration)}</td>
          <td class="nowrap">${r.acked_by ? `<span class="acked">${esc(r.acked_by)}</span>` : r.status === "PROBLEM" && role === "admin" ? `<button data-ack="${r.id}">Acknowledge</button>` : `<span class="muted">No</span>`}</td>
        </tr>`).join("") : empty(8, `No problems ${range === "active" ? "right now" : "in this period"}.`, true);
      stamp();
    };
    $("range").addEventListener("click", (e) => {
      const b = e.target.closest("button"); if (!b) return;
      range = b.dataset.v;
      for (const x of $("range").children) x.classList.toggle("on", x === b);
      load();
    });
    $("minLevel").addEventListener("change", load);
    $("device").addEventListener("change", load);
    $("rows").addEventListener("click", async (e) => {
      const b = e.target.closest("[data-ack]"); if (!b) return;
      b.disabled = true;
      try { await api(`/api/alarms/${b.dataset.ack}/ack`, { method: "POST", headers: { "X-Requested-With": "netmon" } }); }
      finally { load(); }
    });
    await load();
    setInterval(() => load().catch(() => {}), REFRESH);
  }

  // ================================================================ Latest data
  function fmtValue(it) {
    const v = it.value;
    if (v === null || v === undefined) return "—";
    if (it.units === "bps") return fmtBps(v);
    if (it.units === "s") return fmtDur(v);
    if (it.units) return `${v} ${it.units}`;
    return String(v);
  }

  function chartSvg(points, series, unitFmt) {
    if (!points.length) return `<p class="muted">No history yet (it fills in every 5 minutes).</p>`;
    const W = 900, H = 160, L = 64, R = 10, T = 8, B = 22;
    const t0 = points[0][0], t1 = points[points.length - 1][0] || t0 + 1;
    const max = Math.max(1e-9, ...points.flatMap((p) => series.map((s) => p[s.i] || 0)));
    const x = (t) => L + (W - L - R) * (t1 === t0 ? 1 : (t - t0) / (t1 - t0));
    const y = (v) => T + (H - T - B) * (1 - (v || 0) / max);
    const grid = [0, 0.5, 1].map((f) => `<line class="grid" x1="${L}" x2="${W - R}" y1="${y(max * f)}" y2="${y(max * f)}"/>
      <text x="${L - 6}" y="${y(max * f) + 4}" text-anchor="end">${esc(unitFmt(max * f))}</text>`).join("");
    const lines = series.map((s) => `<polyline class="${s.cls}" points="${points.map((p) => `${x(p[0]).toFixed(1)},${y(p[s.i]).toFixed(1)}`).join(" ")}"/>`).join("");
    const lbl = [t0, t1].map((t, i) => `<text x="${i ? W - R : L}" y="${H - 6}" text-anchor="${i ? "end" : "start"}">${esc(fmtTime(t))}</text>`).join("");
    return `<div class="legend">${series.map((s) => `<span><i style="background:var(${s.cls === "s1" ? "--series-in" : "--series-out"})"></i>${esc(s.name)}</span>`).join("")}</div>
      <svg class="chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="history chart">${grid}${lines}${lbl}</svg>`;
  }

  async function latestPage() {
    await fillDevices();
    let items = [], open = null;
    const render = () => {
      const dev = $("device").value, grp = $("group").value, q = $("q").value.trim().toLowerCase(), bad = $("onlyBad").checked;
      const list = items.filter((it) => (!dev || it.device === dev) && (!grp || it.group === grp)
        && (!q || it.item.toLowerCase().includes(q) || it.device.toLowerCase().includes(q)) && (!bad || !it.ok));
      const now = Date.now() / 1000;
      $("rows").innerHTML = list.length ? list.slice(0, 3000).map((it, n) => {
        const key = `${it.device}|${it.graph}|${it.item}`;
        const old = it.ts && now - it.ts > staleAfter;
        return `<tr>
          <td class="nowrap"><a href="/#switch=${encodeURIComponent(it.device)}">${esc(it.device)}</a></td><td class="muted">${esc(it.group)}</td>
          <td>${esc(it.item)}${it.raw && it.group === "Interfaces" && typeof it.raw === "number" ? ` <span class="muted">(changed ${esc(ago(it.raw))})</span>` : ""}
              ${it.raw && typeof it.raw === "string" ? `<div class="muted">${esc(it.raw)}</div>` : ""}</td>
          <td class="nowrap mono ${old ? "stale" : "muted"}" title="${esc(fmtTime(it.ts))}${old ? ", no fresh reading" : ""}">${it.ts ? esc(ago(it.ts)) : "—"}${old ? ", stale" : ""}</td>
          <td class="num ${it.ok ? "" : "bad"}">${esc(fmtValue(it))}</td>
          <td>${it.graph ? `<button data-graph="${esc(key)}" data-n="${n}">${open === key ? "Hide" : "Graph"}</button>` : ""}</td>
        </tr>${open === key ? `<tr class="chart-row"><td colspan="6" id="chartCell">Loading…</td></tr>` : ""}`;
      }).join("") : empty(6, "No items match.");
      $("itemCount").textContent = `${list.length.toLocaleString()} of ${items.length.toLocaleString()} items`;
      if (open && $("chartCell")) drawChart(open);
    };
    const drawChart = async (key) => {
      const [device, port] = key.split("|");      // device|graph|item
      const h = await api(`/api/history?device=${encodeURIComponent(device)}&port=${encodeURIComponent(port)}&range=day`);
      const cell = $("chartCell"); if (!cell) return;
      cell.innerHTML = port === "#ping"
        ? chartSvg(h.points, [{ i: 1, name: "Response time (ms, 5-min avg)", cls: "s1" }, { i: 2, name: "Loss (%)", cls: "s2" }], (v) => v.toFixed(1))
        : chartSvg(h.points, [{ i: 1, name: "In (5-min avg)", cls: "s1" }, { i: 2, name: "Out (5-min avg)", cls: "s2" }], fmtBps);
    };
    let staleAfter = 900;
    const load = async () => {
      const r = await api("/api/latest");
      items = r.items;
      const p = r.polling;
      staleAfter = (p.status_interval && p.status_interval < p.interval ? p.status_interval * 3 : p.interval * 2) + 60;
      $("pollNote").textContent = `Full SNMP refresh every ${fmtDur(p.interval)}` +
        (p.status_interval && p.status_interval < p.interval ? `, port up/down checked every ${fmtDur(p.status_interval)}` : "") +
        `. A port change counts after ${p.confirm_polls} matching reading${p.confirm_polls > 1 ? "s" : ""}. “stale” means no fresh reading.`;
      render(); stamp();
    };
    for (const id of ["device", "group", "onlyBad"]) $(id).addEventListener("change", render);
    $("q").addEventListener("input", render);
    $("rows").addEventListener("click", (e) => {
      const b = e.target.closest("[data-graph]"); if (!b) return;
      open = open === b.dataset.graph ? null : b.dataset.graph;
      render();
    });
    await load();
    setInterval(() => load().catch(() => {}), REFRESH);
  }

  // ================================================================ Verify
  const KIND = { false_alarm: "False alarm", missed_problem: "Missed problem", state_differs: "State differs",
    missed_restart: "Missed restart", expected: "Being confirmed" };
  const KIND_LEVEL = { false_alarm: "high", missed_problem: "disaster", state_differs: "average",
    missed_restart: "warning", expected: "information" };

  async function verifyPage() {
    if (shell) shell.setConn("", "Refreshes every 30 s");
    let role = "viewer", wasRunning = false, timer = null;
    try { role = (await api("/api/me")).role; } catch { /* viewer */ }
    if (role !== "admin") $("runBtn").hidden = true;
    const load = async () => {
      const v = await api("/api/verify");
      if (!v.enabled) {
        $("tiles").innerHTML = ""; $("runBtn").hidden = true;
        $("diffs").innerHTML = empty(5, "Verification is off (verify.enabled: false in config.yaml).");
        $("rows").innerHTML = ""; return;
      }
      const tile = (n, k, lvl, extra = "") => `<div class="sev-tile ${n ? "" : "zero"}" style="--c: var(--sev-${lvl})"><div class="k">${k}</div><div class="n">${n}${extra}</div></div>`;
      const acc = v.accuracy == null ? "—" : v.accuracy;
      $("tiles").innerHTML = `<div class="sev-tile" style="--c: var(${v.differences ? "--warn" : "--ok"})" title="${v.checked} items on ${v.switches} switches"><div class="k">Accuracy over ${v.checked} items</div><div class="n">${acc}${v.accuracy == null ? "" : "%"}</div></div>`
        + tile(v.counts.false_alarm, "False alarms", "high") + tile(v.counts.missed_problem, "Missed problems", "disaster")
        + tile(v.counts.state_differs, "Other differences", "average") + tile(v.counts.missed_restart, "Missed restarts", "warning");
      $("runBtn").disabled = v.running;
      $("runBtn").querySelector("span").textContent = v.running ? "Verifying…" : "Verify now";
      $("runNote").textContent = (v.last_run ? `Last full run ${ago(v.last_run)}` : "Not run yet")
        + (v.interval ? `, runs by itself every ${fmtDur(v.interval)}` : "");
      const res = v.results.filter((r) => !$("onlyBad").checked || !r.ok);
      const diffs = v.results.flatMap((r) => [...r.differences.map((d) => ({ ...d, device: r.device })),
        ...r.changing.map((d) => ({ ...d, device: r.device, kind: "changing" }))]);
      $("diffs").innerHTML = diffs.length ? diffs.map((d) => `<tr>
          <td class="nowrap">${esc(d.device)}</td>
          <td>${d.kind === "changing" ? `<span class="muted">Changed while checking</span>` : `<span class="sev ${KIND_LEVEL[d.kind]}">${KIND[d.kind]}</span>`}</td>
          <td>${esc(d.item)}</td><td>${esc(d.shown)}</td><td class="${d.kind === "expected" || d.kind === "changing" ? "" : "bad"}">${esc(d.actual)}</td></tr>`).join("")
        : empty(5, v.switches ? "NetMon matches every switch." : "No run yet.", !!v.switches);
      $("rows").innerHTML = res.length ? res.map((r) => {
        const n = r.differences.filter((d) => d.kind !== "expected").length;
        return `<tr>
          <td class="nowrap"><a href="/#switch=${encodeURIComponent(r.device)}">${esc(r.device)}</a> <span class="muted mono small">${esc(r.host)}</span></td>
          <td><span class="pill ${r.ok ? "up" : "alarm"}">${r.ok ? "Matches" : "Differs"}</span></td>
          <td class="nowrap muted" title="${esc(fmtTime(r.ts))}">${ago(r.ts)}</td>
          <td>${r.snmp_ok ? "answers" : `<span class="bad">no answer</span>${r.error ? ` <span class="muted">${esc(r.error)}</span>` : ""}`}</td>
          <td>${r.ping ? (r.ping.loss >= 100 ? `<span class="bad">no reply</span>` : `${r.ping.rtt != null ? r.ping.rtt + " ms" : "OK"}${r.ping.loss ? `, ${r.ping.loss}% loss` : ""}`) : "—"}</td>
          <td class="num">${r.checked}</td><td class="num ${n ? "bad" : ""}">${n}</td>
          <td>${role === "admin" ? `<button data-dev="${esc(r.device)}">Verify</button>` : ""}</td></tr>`;
      }).join("") : empty(8, v.switches ? "No switch with differences." : "Press Verify now, or wait for the automatic run.", !!v.switches);
      stamp();
      if (v.running && !timer) timer = setInterval(() => load().catch(() => {}), 2000);
      if (!v.running && timer) { clearInterval(timer); timer = null; }
      wasRunning = v.running;
    };
    const run = async (device) => {
      await api(`/api/verify${device ? `?device=${encodeURIComponent(device)}` : ""}`, { method: "POST", headers: { "X-Requested-With": "netmon" } });
      setTimeout(() => load().catch(() => {}), 300);
    };
    $("runBtn").addEventListener("click", () => run());
    $("rows").addEventListener("click", (e) => { const b = e.target.closest("[data-dev]"); if (b) { b.disabled = true; run(b.dataset.dev); } });
    $("onlyBad").addEventListener("change", () => load());
    await load();
    setInterval(() => { if (!wasRunning) load().catch(() => {}); }, 30000);
  }

  ({ problems: problemsPage, latest: latestPage, verify: verifyPage }[page])().catch((e) => {
    $("rows").innerHTML = `<tr><td colspan="8" class="empty bad">${esc(e.message)}</td></tr>`;
  });
})();
