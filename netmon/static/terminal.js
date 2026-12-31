/* Web terminal: one tab per switch. The password goes from the form into one message and is
   not kept here; NetMon saves it, encrypted, only when the person asks. Nothing typed or shown is stored by this page. */
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const css = (n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
  const H = { "Content-Type": "application/json", "X-Requested-With": "netmon" };
  const BREAK = "\x1e";                      // Ctrl Shift 6, the Cisco escape sequence
  const CHUNK = 4000;
  const tabs = [];
  let current = null, lastUser = "", saveAs = "", demo = false, canSave = false, saved = [];

  async function api(url, opts = {}) {
    const r = await fetch(url, { credentials: "same-origin", ...opts });
    if (r.status === 401) { location.href = "/login"; throw new Error("Sign in to NetMon first."); }
    const body = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(typeof body.detail === "string" ? body.detail : r.statusText);
    return body;
  }
  const el = (tag, props = {}, ...kids) => { const e = Object.assign(document.createElement(tag), props); e.append(...kids); return e; };

  const savedFor = (device) => saved.find((s) => s.device === device) || saved.find((s) => s.device === "*");
  async function loadSaved() {
    const st = await api("/api/terminal").catch(() => null);
    if (!st) return;
    saved = st.saved; canSave = st.can_save;
    $("tmSaved").hidden = !saved.length;
    $("tmSaved").replaceChildren("Saved sign-ins:", ...saved.map((s) => {
      const where = s.device === "*" ? "all switches" : s.device;
      const x = el("button", { type: "button", className: "btn sm ghost", textContent: "Forget" });
      x.setAttribute("aria-label", `Forget the sign-in for ${where}`);
      x.onclick = async () => { await api(`/api/terminal/saved?device=${encodeURIComponent(s.device)}`, { method: "DELETE", headers: H }).catch(() => {}); loadSaved(); };
      return el("span", {}, el("b", { textContent: s.username }), ` for ${where} `, x);
    }));
  }

  const colours = () => ({ background: css("--surface"), foreground: css("--text"), cursor: css("--accent"), cursorAccent: css("--surface"),
    selectionBackground: css("--cool-soft"), red: css("--crit"), green: css("--ok"), yellow: css("--warn"), blue: css("--cool"), white: css("--text-2"), brightBlack: css("--text-4") });

  class Tab {
    constructor(device, port) {
      this.device = device; this.ws = null; this.state = "form";
      this.port = port && new PortConfig(port, { send: (t) => this.type(t), alive: () => this.state === "live", changed: () => { if (this === current) paintPort(); } });
      this.decoder = new TextDecoder();
      this.pane = el("div", { className: "tm-pane", role: "tabpanel" });
      this.pane.setAttribute("aria-label", `Terminal ${device}`);
      this.screen = el("div", { className: "tm-screen" });
      this.over = el("div", { className: "tm-over" });
      this.pane.append(this.screen, this.over);
      this.btn = el("button", { type: "button" }, el("i"), device);
      this.btn.setAttribute("role", "tab");
      const x = el("button", { type: "button", className: "x", textContent: "×" });
      x.setAttribute("aria-label", `Close ${device}`);
      this.head = el("span", { className: "tm-tab" }, this.btn, x);
      this.btn.onclick = () => show(this);
      x.onclick = () => { if (this.state !== "live" || confirm(`Disconnect from ${device}?`)) this.remove(); };
      $("tmPanes").append(this.pane); $("tmTabs").append(this.head);
      this.term = new Terminal({ fontFamily: css("--mono"), fontSize: 14, lineHeight: 1.2, scrollback: 5000, cursorBlink: false, theme: colours() });
      this.fit = new FitAddon.FitAddon();
      this.term.loadAddon(this.fit);
      this.term.open(this.screen);
      this.term.onData((d) => this.type(d));
      this.term.onResize(({ cols, rows }) => { if (this.state === "live") this.send({ type: "resize", cols, rows }); });
      this.term.attachCustomKeyEventHandler((e) => this.key(e));
    }
    key(e) {
      if (!e.ctrlKey || e.altKey || e.metaKey) return true;
      const k = e.key.toLowerCase();
      if (e.shiftKey && e.code === "Digit6") { if (e.type === "keydown") this.type(BREAK); e.preventDefault(); return false; }
      if (k === "v" || (k === "c" && this.term.hasSelection())) return false;      // the browser's own copy and paste
      if (k === "k") e.stopPropagation();                                          // for the switch, not the NetMon search
      return true;
    }
    send(m) { if (this.ws && this.ws.readyState === 1) this.ws.send(JSON.stringify(m)); }
    type(text) {
      if (this.state !== "live") return;
      for (let i = 0; i < text.length; i += CHUNK) this.send({ type: "data", data: text.slice(i, i + CHUNK) });
    }
    set(state) {
      this.state = state;
      this.head.classList.toggle("live", state === "live"); this.head.classList.toggle("ended", state === "ended");
      if (this === current) tools();
    }
    card(...kids) { this.over.replaceChildren(el("div", { className: "tm-card" }, ...kids)); this.over.hidden = false; }

    form(error = "", ended = false) {
      const user = el("input", { className: "input", autocomplete: "off", spellcheck: false, required: true, maxLength: 64, value: lastUser });
      user.autocapitalize = "none";
      const pass = el("input", { className: "input", type: "password", autocomplete: "new-password", required: true, maxLength: 256 });
      const f = el("form", { className: "tm-card" },
        el("h3", { textContent: `Sign in to ${this.device}` }),
        el("p", { textContent: demo ? "This is the demo: any name and password work, and nothing leaves this PC." : "Your own account on the switch, not your NetMon password." }));
      if (error) { const p = el("p", { className: "tm-err", textContent: error }); p.setAttribute("role", "alert"); f.append(p); }
      f.append(el("label", {}, "Switch user name", user), el("label", {}, "Switch password", pass));
      const keep = el("select", { className: "input" }, new Option("Do not save", ""), new Option("Save for all switches", "all"), new Option(`Save for ${this.device} only`, "switch"));
      keep.value = saveAs;
      if (canSave) f.append(el("label", {}, "Next time", keep));
      const row = el("div", { className: "row" }, el("button", { className: "btn primary", type: "submit", textContent: "Connect" }));
      const s = savedFor(this.device);
      if (s) row.append(el("button", { className: "btn", type: "button", textContent: `Use saved sign-in (${s.username})`, onclick: () => this.connect({ saved: true }) }));
      if (ended) row.append(el("button", { className: "btn", type: "button", textContent: "Back to the output", onclick: () => { this.over.hidden = true; } }));
      f.append(row);
      f.onsubmit = (e) => { e.preventDefault(); lastUser = user.value; const p = pass.value; pass.value = ""; saveAs = keep.value; this.connect({ username: user.value, password: p, save: saveAs }); };
      this.over.replaceChildren(f); this.over.hidden = false;
      if (this === current) (lastUser ? pass : user).focus();
    }
    async connect(login) {
      this.set("connecting");
      this.card(el("h3", { textContent: `Connecting to ${this.device}…` }));
      let ticket;
      try { ticket = (await api("/api/terminal", { method: "POST", headers: H, body: JSON.stringify({ device: this.device }) })).ticket; }
      catch (e) { this.set("form"); return this.form(e.message); }
      if (this.state === "removed") return;
      try { this.fit.fit(); } catch { /* pane not visible */ }
      const ws = this.ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws/terminal`);
      ws.binaryType = "arraybuffer";
      let told = false;
      ws.onopen = () => { ws.send(JSON.stringify({ type: "open", ticket, ...login, cols: this.term.cols, rows: this.term.rows })); login = null; };
      ws.onmessage = (e) => {
        if (typeof e.data !== "string") {
          if (this.port) this.port.output(this.decoder.decode(e.data, { stream: true }));
          return this.term.write(new Uint8Array(e.data));
        }
        const m = JSON.parse(e.data);
        if (m.type === "hostkey") this.askKey(m);
        else if (m.type === "ready") { this.term.reset(); if (this.port) this.port.reset(); this.over.hidden = true; this.set("live"); if (this === current) { this.refit(); this.term.focus(); $("tmMsg").textContent = m.note || ""; } loadSaved(); }
        else if (m.type === "error") { told = true; this.set("form"); this.form(m.message); }
        else if (m.type === "closed") { told = true; this.ended(m.reason); }
      };
      ws.onclose = () => {
        if (told || this.state === "removed" || this.state === "ended") return;
        if (this.state === "live") this.ended("The connection to NetMon was lost.");
        else { this.set("form"); this.form("NetMon closed the connection. Try again."); }
      };
    }
    ended(reason) {
      this.set("ended");
      this.term.write(`\r\n\r\n[${reason}]\r\n`);
      if (this === current) $("tmMsg").textContent = `${this.device}: ${reason}`;
    }
    askKey(m) {
      const dl = el("dl", { className: "tm-key" }, el("dt", { textContent: `Fingerprint now (${m.key_type})` }), el("dd", { textContent: m.fingerprint }));
      if (m.changed) dl.append(el("dt", { textContent: "Accepted before" }), el("dd", { textContent: m.previous }));
      const yes = el("button", { className: m.changed ? "btn danger" : "btn primary", type: "button", textContent: m.changed ? "Accept the new key" : "Accept and connect" });
      yes.onclick = () => { this.send({ type: "accept_key", fingerprint: m.fingerprint }); this.card(el("h3", { textContent: `Connecting to ${this.device}…` })); };
      const no = el("button", { className: "btn", type: "button", textContent: "Cancel", onclick: () => this.send({ type: "cancel" }) });
      this.card(
        el("h3", { textContent: m.changed ? `The SSH key of ${m.device} has changed` : `First connection to ${m.device}` }),
        el("p", { className: m.changed ? "tm-err" : "", textContent: m.changed
          ? "This is normal after the switch was replaced or its key was made again. Otherwise, another device may be answering in its place. Your password has not been sent to it."
          : `NetMon has not seen the SSH key of ${m.host} before. Compare it with the switch if you can. Your password has not been sent to it yet.` }),
        dl, el("div", { className: "row" }, yes, no));
      if (this === current) no.focus();
    }
    refit() { if (!this.pane.hidden) try { this.fit.fit(); } catch { /* not visible */ } }
    remove() {
      this.state = "removed";
      if (this.ws) this.ws.close();
      this.term.dispose(); this.pane.remove(); this.head.remove();
      const i = tabs.indexOf(this); tabs.splice(i, 1);
      if (current === this) { current = null; show(tabs[Math.min(i, tabs.length - 1)] || null); }
    }
  }

  function tools() {
    const s = current && current.state;
    $("tmTools").hidden = s !== "live" && s !== "ended";
    $("tmBreak").hidden = $("tmClose").hidden = s !== "live";
    $("tmAgain").hidden = s !== "ended";
    paintPort();
  }
  // ------------------------------------------------------------------ one port's configuration
  let vlans = [], painted = null;
  function paintPort() {
    const c = current && current.port;
    $("tmPort").hidden = !c || current.state !== "live";
    if (!c) { painted = null; return; }
    const p = c.port;
    if (painted !== c) {                       // keep the choice while the same port is shown
      painted = c;
      const here = [...new Set(c.siblings.filter((x) => x.vlan && !x.trunk).map((x) => x.vlan))].sort((a, b) => a - b);
      const name = (id) => { const v = vlans.find((x) => Number(x.vlan_id) === id); return v && v.name ? `${id}, ${v.name}` : `${id}`; };
      const other = vlans.map((v) => Number(v.vlan_id)).filter((id) => id >= 1 && id <= 4094 && !here.includes(id)).sort((a, b) => a - b);
      const group = (label, ids) => { const g = el("optgroup", { label }); g.append(...[...new Set(ids)].map((id) => new Option(name(id), id))); return g; };
      $("tpVlan").replaceChildren(new Option("Choose", ""), group("Used on this switch", here));
      if (other.length) $("tpVlan").append(group("Not used here yet (created if missing)", other));
    }
    $("tpName").textContent = p.name;
    $("tpDesc").textContent = [p.alias, p.trunk ? "trunk" : p.vlan ? `VLAN ${p.vlan}` : ""].filter(Boolean).join(", ");
    $("tpField").hidden = $("tpGo").hidden = c.uplink;
    $("tpGo").disabled = c.busy || !(c.entered || c.bad); $("tpSave").hidden = !c.unsaved; $("tpSave").disabled = c.busy;
    $("tpNote").textContent = c.busy ? "Working…" : c.note || "";
    if (c.uplink && !c.busy && !c.bad) $("tpNote").textContent = "This is an uplink or trunk. A mistake here can cut off the switch, so there is no quick VLAN change.";
    $("tpNote").classList.toggle("tm-err", c.bad && !c.busy);
  }
  function show(tab) {
    current = tab;
    $("tmMsg").textContent = "";
    $("tmEmpty").hidden = !!tab;
    for (const t of tabs) {
      const on = t === tab;
      t.pane.hidden = !on; t.head.classList.toggle("on", on); t.btn.setAttribute("aria-selected", on);
    }
    tools();
    if (!tab) return;
    tab.refit();
    if (tab.over.hidden) tab.term.focus(); else tab.over.querySelector("input")?.focus();
  }
  function open(device, port, siblings) {
    const t = new Tab(device, port);
    if (port) t.port.siblings = siblings;
    tabs.push(t); show(t);
    if (savedFor(device)) t.connect({ saved: true }); else t.form();
  }

  async function init() {
    const st = await api("/api/terminal");
    demo = st.demo;
    if (!st.allowed) { $("tmWhy").textContent = st.reason; $("tmOff").hidden = false; return; }
    const { devices, links } = await api("/api/state"), names = devices.map((d) => d.name).sort();
    $("tmSwitch").append(...names.map((n) => new Option(n, n)));
    $("tm").hidden = false;
    await loadSaved();
    await document.fonts.load(`14px ${css("--mono")}`).catch(() => {});       // measure the right font
    $("tmNew").onclick = () => open($("tmSwitch").value);
    $("tmBreak").onclick = () => { current.type(BREAK); current.term.focus(); };
    $("tmClose").onclick = () => { const t = current; if (t.ws) t.ws.close(); t.set("ended"); t.ended("You disconnected."); };
    $("tmAgain").onclick = () => (savedFor(current.device) ? current.connect({ saved: true }) : current.form("", true));
    new ResizeObserver(() => current && current.refit()).observe($("tmPanes"));
    window.addEventListener("nm:theme", () => tabs.forEach((t) => { t.term.options.theme = colours(); }));
    window.addEventListener("beforeunload", (e) => { if (tabs.some((t) => t.state === "live")) e.preventDefault(); });
    const q = new URLSearchParams(location.search), want = q.get("switch");
    const ports = names.includes(want) ? devices.find((d) => d.name === want).ports : [];
    const port = ports.find((p) => p.name === q.get("port"));                 // only a port NetMon knows
    if (port) port.uplink = links.some((l) => (l.a_device === want && l.a_port === port.name) || (l.b_device === want && l.b_port === port.name));
    if (port) vlans = (await api("/api/vlans").catch(() => ({}))).vlans || [];
    $("tmPort").onsubmit = async (e) => {
      e.preventDefault();
      const t = current, id = Number($("tpVlan").value);
      if (!id) return $("tpVlan").focus();
      await t.port.vlan(id); t.term.focus();
      if (!t.port.bad) api(`/api/devices/${encodeURIComponent(t.device)}/poll`, { method: "POST", headers: H }).catch(() => {});
    };
    $("tpSave").onclick = async () => { const t = current; await t.port.save(); t.term.focus(); };
    if (names.includes(want)) { $("tmSwitch").value = want; open(want, port, ports); }
  }
  init().catch((e) => { $("tmWhy").textContent = e.message; $("tmOff").hidden = false; });
})();
