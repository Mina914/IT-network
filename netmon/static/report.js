(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const dur = (s) => { s = Math.round(s); if (!s) return "0"; const d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60);
    return d ? `${d}d ${h}h` : h ? `${h}h ${m}m` : m ? `${m}m ${s % 60}s` : `${s}s`; };
  const pct = (v) => `<span class="${v >= 99.9 ? "good" : v >= 99 ? "warn" : "bad"}">${v === 100 ? "100" : Math.min(v, 99.999).toFixed(3)}%</span>`;
  const dt = (t) => new Date(t * 1000).toLocaleString([], { year: "numeric", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
  const fmtBps = (m) => m >= 1000 ? `${m / 1000}G` : `${m}M`;
  const WARN = { cpu: "High CPU", mem: "High memory", temp: "Temperature", fan: "Fan", psu: "Power supply", poe: "PoE budget", util: "High utilisation", err: "Port errors",
    snmp: "SNMP not answering (ping OK)", loss: "Packet loss", rtt: "Slow ping" };
  let range = "week";

  async function load() {
    $("out").innerHTML = `<p class="muted">Loading…</p>`;
    const r = await fetch(`/api/report?range=${range}`);
    if (r.status === 401) { location.href = "/login"; return; }
    const d = await r.json();
    const s = d.summary;
    const warn = Object.entries(s.warnings);
    $("out").innerHTML = `
      <h1>Network availability report</h1>
      <p class="period">${dt(d.start)} – ${dt(d.end)} · ${s.switches} switches · ${s.links} uplinks</p>
      ${d.full_period ? "" : `<p class="note callout">NetMon has only been monitoring for ${dur(d.monitored_s)} of the ${dur(d.requested_s)} asked for. Availability is calculated over the monitored time only.</p>`}
      <div class="kpis">
        <div class="kpi"><div class="k">Worst availability</div><div class="v">${pct(s.worst_availability)}</div></div>
        <div class="kpi"><div class="k">Uplink outages</div><div class="v">${s.link_outages}</div></div>
        <div class="kpi"><div class="k">Switch outages</div><div class="v">${s.switch_outages}</div></div>
        <div class="kpi"><div class="k">Time with any problem</div><div class="v">${dur(s.time_with_any_problem_s)}</div></div>
      </div>
      ${warn.length ? `<p class="note">Warnings in this period: ${warn.map(([k, n]) => `${esc(WARN[k] || k)} ×${n}`).join(" · ")}</p>` : ""}

      <h2>Uplinks</h2>
      <div class="table-wrap"><table><thead><tr><th>Link</th><th class="num">Outages</th><th class="num">Downtime</th><th class="num">Longest</th><th class="num">Availability</th></tr></thead>
      <tbody>${d.links.map((l) => `<tr><td>${esc(l.link)}</td><td class="num">${l.outages}</td><td class="num">${dur(l.downtime_s)}</td><td class="num">${dur(l.longest_s)}</td><td class="num">${pct(l.availability)}</td></tr>`).join("")}</tbody></table></div>
      <p class="note">An outage on either end of a link counts once. A switch that stops answering counts as an outage of all its links.</p>

      <h2>Switches</h2>
      <div class="table-wrap"><table><thead><tr><th>Switch</th><th>Floor</th><th class="num">Unreachable</th><th class="num">Downtime</th><th class="num">Port alarms</th><th class="num">Availability</th></tr></thead>
      <tbody>${d.devices.map((x) => `<tr><td><b>${esc(x.device)}</b> <span class="muted">${esc(x.host)}</span></td><td>${x.role === "core" ? "Core" : x.floor}</td><td class="num">${x.outages}</td><td class="num">${dur(x.downtime_s)}</td><td class="num">${x.port_alarms}</td><td class="num">${pct(x.availability)}</td></tr>`).join("")}</tbody></table></div>

      <h2>Busiest ports (peak)</h2>
      ${d.utilization.length ? `<div class="table-wrap"><table><thead><tr><th>Switch</th><th>Port</th><th class="num">Speed</th><th class="num">Peak</th><th class="num">Average</th></tr></thead>
      <tbody>${d.utilization.map((u) => `<tr><td>${esc(u.device)}</td><td>${esc(u.port)}</td><td class="num">${fmtBps(u.speed)}</td><td class="num ${u.peak_pct >= 80 ? "bad" : ""}">${u.peak_pct.toFixed(1)}%</td><td class="num">${u.avg_pct.toFixed(1)}%</td></tr>`).join("")}</tbody></table></div>` : `<p class="muted">No traffic history yet.</p>`}

      <h2>Ports with the most errors</h2>
      ${d.errors.length ? `<div class="table-wrap"><table><thead><tr><th>Switch</th><th>Port</th><th>Description</th><th class="num">CRC</th><th class="num">All errors since boot</th></tr></thead>
      <tbody>${d.errors.map((e) => `<tr><td>${esc(e.device)}</td><td>${esc(e.port)}</td><td>${esc(e.description || "—")}</td><td class="num">${(e.crc || 0).toLocaleString()}</td><td class="num">${e.errors.toLocaleString()}</td></tr>`).join("")}</tbody></table></div>
      <p class="note">Steadily growing errors usually mean a bad cable, patch cord or SFP.</p>` : `<p class="muted">No port errors.</p>`}
      <h2>Capacity of uplinks and core ports</h2>
      ${d.capacity && d.capacity.length ? `<div class="table-wrap"><table><thead><tr><th>Switch</th><th>Port</th><th class="num">Speed</th><th class="num">95th percentile</th><th class="num">Average</th><th class="num">Trend</th><th>Reaches 80%</th></tr></thead>
      <tbody>${d.capacity.map((c) => `<tr><td>${esc(c.device)}</td><td>${esc(c.port)}</td><td class="num">${fmtBps(c.speed)}</td><td class="num ${c.p95_pct >= 80 ? "bad" : c.p95_pct >= 60 ? "warn" : ""}">${c.p95_pct.toFixed(1)}%</td><td class="num">${c.avg_pct.toFixed(1)}%</td><td class="num">${c.trend_pct_per_week == null ? "—" : `${c.trend_pct_per_week >= 0 ? "+" : ""}${c.trend_pct_per_week.toFixed(2)}%/week`}</td><td>${c.days_to_limit == null ? (c.p95_pct >= 80 ? `<span class="bad">already</span>` : `<span class="muted">not growing</span>`) : c.days_to_limit < 90 ? `<span class="bad">in about ${c.days_to_limit} days</span>` : `in about ${c.days_to_limit} days`}</td></tr>`).join("")}</tbody></table></div>
      <p class="note">The 95th percentile is the busy level the link stays under 95% of the time. The trend needs 14 days of history.</p>` : `<p class="muted">No traffic history yet.</p>`}

      <h2>Configuration changes</h2>
      ${d.config_changes && d.config_changes.length ? `<div class="table-wrap"><table><thead><tr><th>Time</th><th>Switch</th><th>Change</th></tr></thead>
      <tbody>${d.config_changes.map((c) => `<tr><td class="nowrap">${dt(c.ts)}</td><td>${esc(c.device)}</td><td>${esc(c.message)}</td></tr>`).join("")}</tbody></table></div>` : `<p class="muted">No configuration changes in this period.</p>`}

      <h2>Unused access ports</h2>
      ${!d.unused.ready ? `<p class="muted">Ready after ${d.unused.days} days of monitoring (${d.unused.monitored_days} days so far).</p>` : d.unused.switches.length ? `<div class="table-wrap"><table><thead><tr><th>Switch</th><th class="num">Free ports</th><th>Ports not up for ${d.unused.days} days</th></tr></thead>
      <tbody>${d.unused.switches.map((x) => `<tr><td>${esc(x.device)}</td><td class="num">${x.count}</td><td class="mono">${x.ports.slice(0, 24).map((p) => esc(p.port)).join(", ")}${x.count > 24 ? " …" : ""}</td></tr>`).join("")}</tbody></table></div>
      <p class="note">Free for new users, or shut them down (compliance check "Unused ports are shut down").</p>` : `<p class="muted">Every enabled access port was used in the last ${d.unused.days} days.</p>`}

      <h2>Saved reports</h2>
      <div id="saved"><p class="muted">Loading…</p></div>
      <p class="note">Generated by NetMon on ${dt(d.generated)}.</p>`;
    loadSaved();
  }
  async function loadSaved() {
    const r = await fetch("/api/reports/saved");
    if (!r.ok || !$("saved")) return;
    const s = await r.json();
    const when = { daily: "every morning", weekly: "every week", monthly: "on the 1st of every month" }[s.schedule];
    $("saved").innerHTML = (when ? `<p class="note">NetMon saves this report ${when} in <span class="mono">${esc(s.folder)}</span>.</p>` : `<p class="note">Scheduled reports are off (reports.schedule in config.yaml).</p>`)
      + (s.files.length ? `<ul class="saved">${s.files.slice(0, 12).map((f) => `<li><a href="/reports/saved/${encodeURIComponent(f.name)}" target="_blank" rel="noopener">${esc(f.name)}</a> <span class="muted">${dt(f.ts)}</span></li>`).join("")}</ul>` : `<p class="muted">No saved reports yet.</p>`);
  }
  if (window.NetMonShell) window.NetMonShell.slot().innerHTML = "";
  $("seg").addEventListener("click", (e) => {
    const b = e.target.closest("button"); if (!b) return;
    range = b.dataset.r;
    $("seg").querySelectorAll("button").forEach((x) => x.classList.toggle("active", x === b));
    load();
  });
  $("print").addEventListener("click", () => window.print());
  load();
})();
