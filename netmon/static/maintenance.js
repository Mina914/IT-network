/* Maintenance windows: plan, list and end them. Admins only can change them. */
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const fmt = (ts) => new Date(ts * 1000).toLocaleString([], { month: "short", day: "2-digit", hour: "2-digit", minute: "2-digit" });
  const H = { "Content-Type": "application/json", "X-Requested-With": "netmon" };
  const STATE = { active: "Active", planned: "Planned", ended: "Ended" };
  let admin = false;

  async function api(url, opts = {}) {
    const r = await fetch(url, { credentials: "same-origin", ...opts });
    if (r.status === 401) { location.href = "/login"; throw new Error("login required"); }
    const body = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(body.detail || r.statusText);
    return body;
  }

  async function load() {
    const d = await api("/api/maintenance");
    const rows = d.windows.sort((a, b) => ["active", "planned", "ended"].indexOf(a.state) - ["active", "planned", "ended"].indexOf(b.state) || b.start_ts - a.start_ts);
    $("rows").innerHTML = rows.length ? rows.map((w) => `<tr class="${w.state === "ended" ? "resolved" : ""}">
        <td><span class="pill ${w.state === "active" ? "warnp" : w.state === "planned" ? "unk" : "down"}">${STATE[w.state]}</span></td>
        <td>${w.devices.length ? w.devices.map(esc).join(", ") : "<b>All switches</b>"}</td>
        <td class="nowrap mono">${esc(fmt(w.start_ts))}</td>
        <td class="nowrap mono">${esc(fmt(w.end_ts))}</td>
        <td>${esc(w.reason) || `<span class="muted">—</span>`}</td>
        <td class="muted">${esc(w.created_by || "")}</td>
        <td>${admin && w.state !== "ended" ? `<button class="btn sm" data-end="${w.id}">${w.state === "active" ? "End now" : "Cancel"}</button>` : ""}</td>
      </tr>`).join("") : `<tr><td colspan="7" class="empty">No maintenance windows in the last 7 days.</td></tr>`;
    $("updated").textContent = `Updated ${new Date().toLocaleTimeString([], { hour12: false })}`;
  }

  function startTs() {
    const v = $("mStart").value, now = Date.now() / 1000;
    if (v === "tonight") { const t = new Date(); t.setHours(22, 0, 0, 0); if (t.getTime() / 1000 < now) t.setDate(t.getDate() + 1); return t.getTime() / 1000; }
    return +v ? now + +v * 60 : null;
  }

  async function init() {
    try { admin = (await api("/api/me")).role === "admin"; } catch { /* viewer */ }
    $("planPanel").hidden = !admin;
    const st = await api("/api/state");
    $("mDevices").innerHTML = st.devices.map((d) => d.name).sort().map((n) => `<label class="check"><input type="checkbox" value="${esc(n)}"> ${esc(n)}</label>`).join("");
    $("mAdd").addEventListener("click", async (e) => {
      const btn = e.currentTarget; btn.disabled = true;
      try {
        await api("/api/maintenance", { method: "POST", headers: H, body: JSON.stringify({
          devices: [...$("mDevices").querySelectorAll("input:checked")].map((o) => o.value), minutes: +$("mLen").value,
          start_ts: startTs(), reason: $("mReason").value }) });
        $("mReason").value = "";
        $("mDevices").querySelectorAll("input:checked").forEach((o) => { o.checked = false; });
      } catch (err) { $("updated").textContent = `Could not save: ${err.message}`; }
      finally { btn.disabled = false; load(); }
    });
    $("rows").addEventListener("click", async (e) => {
      const b = e.target.closest("[data-end]"); if (!b) return;
      b.disabled = true;
      try { await api(`/api/maintenance/${b.dataset.end}/end`, { method: "POST", headers: H }); } finally { load(); }
    });
    await load();
    setInterval(() => load().catch(() => {}), 15000);
  }
  init();
})();
