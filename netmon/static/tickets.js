/* Service desk page: Jitbit tickets (read-only), their link to network problems, spikes and
   recurring issues. Refreshes every 30 s. */
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const REFRESH = 30000;
  const shell = window.NetMonShell;

  async function api(url, opts = {}) {
    const r = await fetch(url, { credentials: "same-origin", ...opts });
    if (r.status === 401) { location.href = "/login"; throw new Error("login required"); }
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
    return r.json();
  }
  const fmtDur = (s) => {
    s = Math.max(0, Math.round(s));
    const d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60);
    return d ? `${d}d ${h}h` : h ? `${h}h ${m}m` : m ? `${m}m` : `${s}s`;
  };
  const ago = (ts) => (ts ? `${fmtDur(Date.now() / 1000 - ts)} ago` : "never");
  const fmtTime = (ts) => (ts ? new Date(ts * 1000).toLocaleString([], { month: "short", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false }) : "—");
  const empty = (cols, text, ok) => `<tr><td colspan="${cols}" class="empty">${ok ? `<span class="empty-state">${shell ? shell.icon("check") : ""}<b>${esc(text)}</b></span>` : esc(text)}</td></tr>`;

  let kind = "1", range = "24", recDays = "7", admin = false, sum = null;

  function renderConn(s) {
    const c = $("conn");
    if (!s.configured) { c.className = "sd-conn"; c.innerHTML = `<span class="lamp"></span><span>Not connected</span>`; return; }
    const src = s.demo ? "Demo tickets (synthetic, demo mode only)" : `Jitbit at <b>${esc(s.url)}</b> · read-only`;
    if (s.error) {
      c.className = "sd-conn bad";
      c.innerHTML = `<span class="lamp"></span><span>${src} · last attempt ${ago(s.last_sync)}: ${esc(s.error)}${s.last_ok ? ` · last good sync ${ago(s.last_ok)}` : ""}</span>`;
    } else {
      c.className = `sd-conn ${s.last_ok ? "ok" : ""}`;
      c.innerHTML = `<span class="lamp"></span><span>${src} · ${s.syncing ? "syncing…" : s.last_ok ? `synced ${ago(s.last_ok)}` : "first sync starting…"} · every ${fmtDur(s.interval)}${s.user_info ? "" : " · user locations not available with this token"}</span>`;
    }
  }

  function renderTiles(s) {
    const tile = (k, n, d, lvl) => `<div class="sev-tile ${n ? "" : "zero"}" style="--c: var(--sev-${lvl})"><div class="k">${k}</div><div class="n">${n}</div><div class="d">${d}</div></div>`;
    $("tiles").innerHTML = [
      tile("Open network", s.open_network, `of ${s.open} open tickets`, "high"),
      tile("Network, 24 h", s.network_24h, `of ${s.today} new tickets`, "average"),
      tile(`Last ${s.window_minutes} min`, s.network_window, "network tickets", "warning"),
      tile("Linked, 24 h", s.linked_24h, "explained by a network problem", "information"),
      tile("Ticket spikes", s.spikes.length, s.spikes.length ? "active now" : "none", "average"),
    ].join("");
    $("spikes").innerHTML = s.spikes.map((a) => `<div class="sd-spike"><span class="sev average">Average</span><span>${esc(a.message)}</span><span class="muted small" style="margin-left:auto">since ${fmtTime(a.raised_ts)}</span></div>`).join("");
  }

  function where(t) {
    const parts = [];
    if (t.device) parts.push(`<a href="/#switch=${encodeURIComponent(t.device)}">${esc(t.device)}</a>${t.port ? ` <span class="mono">${esc(t.port)}</span>` : ""}`);
    if (t.floor !== null && t.floor !== undefined) parts.push(`Floor ${esc(t.floor)}`);
    if (!parts.length) return `<span class="muted">Unknown</span>`;
    return `${parts.join(" · ")}${t.located_by ? `<small>${esc(t.located_by)}</small>` : ""}`;
  }

  function links(t) {
    if (!t.links.length) return t.is_network ? `<span class="muted">None found</span>` : `<span class="muted">—</span>`;
    return t.links.slice(0, 3).map((l) => `<span class="lk ${l.cleared_ts ? "" : "on"}" title="${esc(l.message)}">${esc(l.message.length > 90 ? l.message.slice(0, 88) + "…" : l.message)}<br><em>${esc(l.reason)} · ${l.cleared_ts ? `resolved ${fmtTime(l.cleared_ts)}` : "still active"}</em></span>`).join("")
      + (t.links.length > 3 ? `<span class="lk"><em>+${t.links.length - 3} more</em></span>` : "");
  }

  async function loadTickets() {
    const q = new URLSearchParams({ hours: range });
    if (kind === "linked") q.set("linked", "true"); else if (kind) q.set("network", kind);
    if ($("openOnly").checked) q.set("open", "true");
    const text = $("q").value.trim();
    if (text) q.set("q", text);
    const rows = await api(`/api/servicedesk/tickets?${q}`);
    $("rows").innerHTML = rows.length ? rows.map((t) => `
      <tr>
        <td class="nowrap mono muted">${fmtTime(t.created_ts)}</td>
        <td class="subj"><span class="id">#${t.id}</span>${t.url ? `<a href="${esc(t.url)}" target="_blank" rel="noopener noreferrer" dir="auto">${esc(t.subject)}</a>` : `<span dir="auto">${esc(t.subject)}</span>`}
          <span class="meta" dir="auto">${esc(t.category || "No category")}${t.topic ? ` · ${esc(t.topic)}` : ""}</span>
          ${t.keywords.slice(0, 4).map((k) => `<span class="kw" dir="auto">${esc(k)}</span>`).join("")}</td>
        <td dir="auto">${esc(t.user_name || t.username || "—")}</td>
        <td class="where">${where(t)}</td>
        <td class="nowrap"><span class="${t.is_open ? "st-open" : "st-closed"}">${esc(t.status || (t.is_open ? "Open" : "Closed"))}</span>${t.technician ? `<br><span class="muted small">${esc(t.technician)}</span>` : ""}</td>
        <td>${links(t)}</td>
      </tr>`).join("") : empty(6, kind === "1" ? "No network tickets in this period." : "No tickets in this period.", true);
  }

  async function loadRecurring() {
    const r = await api(`/api/servicedesk/recurring?days=${recDays}`);
    $("recNote").textContent = `${r.min_count}+ tickets in ${r.days} days (same port: 2+)`;
    const block = (title, list) => `<div><h4>${title}</h4>${list.length ? `<ul>${list.map((x) => `<li title="Tickets ${x.ids.map((i) => "#" + i).join(", ")}"><span dir="auto">${esc(x.label)}</span><em>${x.open} open</em><b>${x.n}</b></li>`).join("")}</ul>` : `<p class="muted small">Nothing repeats.</p>`}</div>`;
    $("recurring").innerHTML = [
      block("Network topics", r.topics), block("Same switch port", r.ports), block("Floors (network)", r.floors),
      block("Users", r.users), block("Categories", r.categories),
    ].join("");
  }

  async function load() {
    sum = await api("/api/servicedesk/summary");
    renderConn(sum);
    $("setup").hidden = sum.configured;
    $("main").hidden = !sum.configured;
    $("syncBtn").hidden = !(admin && sum.enabled);
    if (sum.configured) {
      renderTiles(sum);
      await Promise.all([loadTickets(), loadRecurring()]);
    }
    $("updated").textContent = `Updated ${new Date().toLocaleTimeString([], { hour12: false })}`;
  }

  const seg = (id, set) => $(id).addEventListener("click", (e) => {
    const b = e.target.closest("button"); if (!b) return;
    for (const x of $(id).children) x.classList.toggle("on", x === b);
    set(b.dataset.v);
  });
  seg("kind", (v) => { kind = v; loadTickets(); });
  seg("range", (v) => { range = v; loadTickets(); });
  seg("recDays", (v) => { recDays = v; loadRecurring(); });
  $("openOnly").addEventListener("change", loadTickets);
  let timer = null;
  $("q").addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(loadTickets, 250); });
  $("syncBtn").addEventListener("click", async () => {
    $("syncBtn").disabled = true;
    try { await api("/api/servicedesk/sync", { method: "POST", headers: { "X-Requested-With": "netmon" } }); }
    catch (e) { $("conn").textContent = e.message; }
    setTimeout(() => { $("syncBtn").disabled = false; load().catch(() => {}); }, 3000);
  });

  (async () => {
    try { admin = (await api("/api/me")).role === "admin"; } catch { /* viewer */ }
    await load().catch((e) => { $("conn").textContent = e.message; });
    setInterval(() => load().catch(() => {}), REFRESH);
  })();
})();
