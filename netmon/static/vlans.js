/* VLAN and static IP reference: list, search, and (admins) add, edit, delete, import, export. */
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const H = { "Content-Type": "application/json", "X-Requested-With": "netmon" };
  const DASH = `<span class="muted">—</span>`;
  const MARKS = [["", "None"], ["green", "Green"], ["red", "Red"], ["amber", "Amber"], ["blue", "Blue"]];
  let admin = false, tab = "vlans", data = { vlans: [], static: [] }, editing = null, pendingCsv = "";

  async function api(url, opts = {}) {
    const r = await fetch(url, { credentials: "same-origin", ...opts });
    if (r.status === 401) { location.href = "/login"; throw new Error("login required"); }
    const body = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(typeof body.detail === "string" ? body.detail : r.statusText);
    return body;
  }

  /* ---------- subnet maths for the live preview in the form (the server does the real work) ---------- */
  const ip2n = (s) => { const p = String(s).trim().split("."); if (p.length !== 4 || p.some((x) => !/^\d{1,3}$/.test(x) || +x > 255)) return null; return p.reduce((a, x) => a * 256 + +x, 0); };
  const n2ip = (n) => [24, 16, 8, 0].map((b) => Math.floor(n / 2 ** b) % 256).join(".");
  function maskLen(m) {
    if (/^\d{1,2}$/.test(m) && +m <= 32) return +m;
    const n = ip2n(m); if (n === null) return null;
    const bits = n.toString(2).padStart(32, "0");
    return /^1*0*$/.test(bits) ? bits.indexOf("0") === -1 ? 32 : bits.indexOf("0") : null;
  }
  function calc(cidr, mask) {
    cidr = (cidr || "").replace(/\s/g, ""); mask = (mask || "").replace(/\s/g, "");
    if (!cidr) return { bad: "No network address" };
    let [a, p] = cidr.split("/"); let note = "";
    if (p === undefined) { if (!mask) return { bad: "Add /prefix or a mask" }; p = mask; note = "prefix taken from the mask"; }
    const n = ip2n(a), len = maskLen(p);
    if (n === null || len === null) return { bad: "Not a valid network address" };
    const size = 2 ** (32 - len), net = Math.floor(n / size) * size, bc = net + size - 1;
    const usable = len < 31 ? size - 2 : size;
    return { net: `${n2ip(net)}/${len}`, mask: n2ip(2 ** 32 - size), usable, first: n2ip(len < 31 ? net + 1 : net),
      last: n2ip(len < 31 ? bc - 1 : bc), bc: len < 31 ? n2ip(bc) : "", note: net !== n ? `${a} is not the start of its subnet` : note };
  }

  /* ---------- table ---------- */
  const flagCell = (r) => (r.flags.length ? `<span class="vl-flag" title="${esc(r.flags.join("\n"))}">!</span>` : "");
  function matches(r, q) {
    if (!q) return true;
    return Object.values(r).some((v) => v !== null && typeof v !== "object" && String(v).toLowerCase().includes(q));
  }

  function render() {
    const q = $("q").value.trim().toLowerCase(), only = $("onlyFlagged").checked;
    const t = $("vlTable"); t.classList.toggle("can-edit", admin);
    $("export").href = `/api/vlans/export/${tab === "vlans" ? "vlans" : "static-ips"}.csv`;
    $("add").textContent = tab === "vlans" ? "Add VLAN" : "Add static IP";
    let rows, cols;
    if (tab === "vlans") {
      cols = ["VLAN", "Department", "Network", "Mask", "Usable", "First usable", "Gateway", "Broadcast", "Notes"];
      rows = data.vlans.filter((r) => (!only || r.flags.length) && matches(r, q));
      $("thead").innerHTML = `<tr>${cols.map((c, i) => `<th class="${i === 4 ? "num" : ""} ${i === 7 || i === 8 ? "hide-sm" : ""}">${c}</th>`).join("")}</tr>`;
      $("rows").innerHTML = rows.length ? rows.map((r) => `<tr data-id="${r.id}" class="${r.flags.length ? "has-flags" : ""}">
          <td class="vid"><span class="vl-mark ${esc(r.mark)}" title="${r.mark ? `Marked ${esc(r.mark)}` : "No mark"}"></span>${r.vlan_id}${flagCell(r)}</td>
          <td class="name">${esc(r.name) || DASH}</td>
          <td class="mono">${r.network ? esc(r.network) : r.cidr ? esc(r.cidr) : r.suggested ? `<span class="vl-sug" title="Not in the list. Worked out from the gateway and the mask; check before using.">${esc(r.suggested)}?</span>` : DASH}</td>
          <td class="mono">${esc(r.mask_calc || r.mask) || DASH}</td>
          <td class="mono num">${r.hosts ?? DASH}</td>
          <td class="mono">${esc(r.first) || DASH}</td>
          <td class="mono">${esc(r.gateway) || DASH}</td>
          <td class="mono hide-sm">${esc(r.broadcast) || DASH}</td>
          <td class="vl-notes hide-sm">${esc(r.notes)}</td></tr>
          ${r.flags.length ? `<tr class="flag-row"><td></td><td colspan="8">${r.flags.map(esc).join(" · ")}</td></tr>` : ""}`).join("")
        : `<tr><td colspan="9" class="empty">${data.vlans.length ? "No VLAN matches." : admin ? "No VLANs yet. Add one, or import your VLAN list as a CSV file." : "No VLANs yet."}</td></tr>`;
    } else {
      cols = ["IP", "Device", "VLAN", "Notes"];
      rows = data.static.filter((r) => (!only || r.flags.length) && matches(r, q));
      $("thead").innerHTML = `<tr>${cols.map((c) => `<th>${c}</th>`).join("")}</tr>`;
      $("rows").innerHTML = rows.length ? rows.map((r) => `<tr data-id="${r.id}" class="${r.flags.length ? "has-flags" : ""}">
          <td class="mono">${esc(r.ip)}${flagCell(r)}</td>
          <td class="name">${esc(r.device) || DASH}</td>
          <td>${r.vlan_id ? `<span class="mono">${r.vlan_id}</span> <span class="muted">${esc(r.vlan_name)}</span>` : DASH}</td>
          <td class="vl-notes">${esc(r.notes)}</td></tr>
          ${r.flags.length ? `<tr class="flag-row"><td></td><td colspan="3">${r.flags.map(esc).join(" · ")}</td></tr>` : ""}`).join("")
        : `<tr><td colspan="4" class="empty">${data.static.length ? "No static IP matches." : "No static IPs yet."}</td></tr>`;
    }
    const nets = data.vlans.filter((v) => v.hosts).reduce((a, v) => a + v.hosts, 0);
    const fl = data.vlans.filter((v) => v.flags.length).length + data.static.filter((v) => v.flags.length).length;
    $("stats").innerHTML = `<span><b>${data.vlans.length}</b>VLANs</span><span><b>${nets.toLocaleString()}</b>usable addresses</span>
      <span><b>${data.static.length}</b>static IPs</span><span class="${fl ? "warnc" : ""}"><b>${fl}</b>flagged</span>`;
  }

  async function load() {
    data = await api("/api/vlans");
    render();
    $("updated").textContent = `Updated ${new Date().toLocaleTimeString([], { hour12: false })}`;
  }

  /* ---------- add / edit form ---------- */
  const FIELDS = {
    vlans: [["vlan_id", "VLAN ID", "10"], ["name", "Department", "Sales"], ["cidr", "Network (CIDR)", "192.168.10.0/24"],
      ["mask", "Mask (only if no /prefix)", "255.255.255.0"], ["gateway", "Gateway", "192.168.10.254"], ["mark", "Colour mark"], ["notes", "Notes", "", "wide"]],
    static: [["ip", "IP address", "192.168.10.5"], ["device", "Device", "Print server"], ["notes", "Notes", "Floor 0", "wide"]],
  };
  function openForm(row) {
    editing = row;
    const kind = tab, noun = kind === "vlans" ? "VLAN" : "static IP";
    $("dlgTitle").textContent = row ? `Edit ${noun}${kind === "vlans" ? ` ${row.vlan_id}` : ""}` : `Add ${noun}`;
    $("fields").innerHTML = FIELDS[kind].map(([k, label, ph, cls]) => `<label class="${cls || ""}">${label}${k === "mark"
      ? `<select class="input" name="mark">${MARKS.map(([v, l]) => `<option value="${v}" ${row && row.mark === v ? "selected" : ""}>${l}</option>`).join("")}</select>`
      : `<input class="input ${k === "notes" || k === "name" || k === "device" ? "" : "mono"}" name="${k}" value="${esc(row ? row[k] : "")}" placeholder="${esc(ph)}" ${k === "vlan_id" || k === "ip" ? "required" : ""} autocomplete="off">`}</label>`).join("");
    $("del").hidden = !row; $("err").hidden = true;
    $("preview").hidden = kind !== "vlans";
    preview();
    $("dlg").showModal();
    $("fields").querySelector("input").focus();
  }
  function preview() {
    if (tab !== "vlans") return;
    const f = $("form"), c = calc(f.cidr.value, f.mask.value);
    $("preview").innerHTML = c.bad ? `<span class="bad">${esc(c.bad)}</span>`
      : `${esc(c.net)} · mask ${esc(c.mask)} · ${c.usable} usable<br>first ${esc(c.first)} · last ${esc(c.last)}${c.bc ? ` · broadcast ${esc(c.bc)}` : ""}${c.note ? `<br><span class="bad">${esc(c.note)}</span>` : ""}`;
  }
  async function save(e) {
    e.preventDefault();
    const body = Object.fromEntries(new FormData($("form")).entries());
    const base = tab === "vlans" ? "/api/vlans" : "/api/static-ips";
    try {
      await api(editing ? `${base}/${editing.id}` : base, { method: editing ? "PUT" : "POST", headers: H, body: JSON.stringify(body) });
      $("dlg").close(); await load();
    } catch (err) { $("err").textContent = err.message; $("err").hidden = false; }
  }
  async function remove() {
    if (!editing) return;
    const b = $("del");
    if (b.dataset.confirm !== "1") { b.dataset.confirm = "1"; b.textContent = "Click again to delete"; return; }
    try {
      await api(`${tab === "vlans" ? "/api/vlans" : "/api/static-ips"}/${editing.id}`, { method: "DELETE", headers: H });
      $("dlg").close(); await load();
    } catch (err) { $("err").textContent = err.message; $("err").hidden = false; }
  }

  /* ---------- import ---------- */
  async function pickFile() {
    const f = $("file").files[0]; $("file").value = "";
    if (!f) return;
    pendingCsv = await f.text();
    const lines = pendingCsv.split(/\r?\n/).filter((l) => l.trim()).length - 1;
    const head = (pendingCsv.replace(/^﻿/, "").split(/\r?\n/)[0] || "").toLowerCase();
    const kind = /(^|,)\s*"?(vlan_id|vlan|vlan id)"?\s*(,|$)/.test(head) ? "VLAN list" : /(^|,)\s*"?(ip|address)"?\s*(,|$)/.test(head) ? "static IP list" : "unknown list";
    $("impInfo").textContent = `${f.name}: ${lines} row(s), looks like a ${kind}. Columns: vlan_id, name, cidr, mask, gateway, mark, notes (VLANs) or ip, device, notes (static IPs).`;
    $("impErr").hidden = true;
    $("impDlg").showModal();
  }
  async function doImport(e) {
    e.preventDefault();
    try {
      const r = await api("/api/vlans/import", { method: "POST", headers: H, body: JSON.stringify({ csv: pendingCsv, replace: $("impReplace").checked }) });
      $("impDlg").close();
      tab = r.kind; setTab();
      await load();
      $("updated").textContent = `Imported ${r.imported} row(s)`;
    } catch (err) { $("impErr").textContent = err.message; $("impErr").hidden = false; }
  }

  function setTab() {
    $("tabs").querySelectorAll("button").forEach((b) => b.classList.toggle("on", b.dataset.tab === tab));
    render();
  }

  async function init() {
    try { admin = (await api("/api/me")).role === "admin"; } catch { /* viewer */ }
    document.querySelector(".vl-admin").hidden = !admin;
    $("tabs").addEventListener("click", (e) => { const b = e.target.closest("button[data-tab]"); if (b) { tab = b.dataset.tab; setTab(); } });
    $("q").addEventListener("input", render);
    $("onlyFlagged").addEventListener("change", render);
    $("add").addEventListener("click", () => openForm(null));
    $("import").addEventListener("click", () => $("file").click());
    $("file").addEventListener("change", pickFile);
    $("form").addEventListener("submit", save);
    $("form").addEventListener("input", preview);
    $("cancel").addEventListener("click", () => $("dlg").close());
    $("dlg").addEventListener("close", () => { $("del").dataset.confirm = ""; $("del").textContent = "Delete"; });
    $("del").addEventListener("click", remove);
    $("impForm").addEventListener("submit", doImport);
    $("impCancel").addEventListener("click", () => $("impDlg").close());
    $("rows").addEventListener("click", (e) => {
      if (!admin) return;
      const tr = e.target.closest("tr[data-id]"); if (!tr) return;
      const list = tab === "vlans" ? data.vlans : data.static;
      openForm(list.find((r) => String(r.id) === tr.dataset.id));
    });
    await load();
  }
  init();
})();
