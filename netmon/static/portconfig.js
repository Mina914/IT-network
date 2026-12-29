/* Terminal page: takes a person into one port's configuration, and changes its VLAN when they press the button.
   The commands are fixed (COMMANDS below), go through the person's own session where they see them, and wait
   for the switch's prompt after each one. The port and VLAN come from NetMon's own list, never from the address bar. */
(() => {
  "use strict";
  const COMMANDS = {
    config: () => "configure terminal",
    port: (p) => `interface ${p}`,
    vlan: (v) => `switchport access vlan ${v}`,
    end: () => "end",
    save: () => "write memory",
  };
  const PORT = /^[A-Za-z][A-Za-z-]*\d[\d/.]*$/;
  const PROMPT = /(?:^|[\r\n])[\w.\-:/@]{1,80}?(\(config[\w-]*\))?([#>]) ?$/;
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));

  class PortConfig {
    /** send(text): type into the session. alive(): is it still open. changed(): called after each step. */
    constructor(port, { send, alive, changed }) {
      this.port = port; this.send = send; this.alive = alive; this.changed = changed;
      this.name = PORT.test(port.descr) ? port.descr : port.name;       // the full name is never ambiguous
      this.uplink = port.trunk || port.uplink;
      this.reset();
    }
    reset() { this.text = ""; this.seen = 0; this.busy = this.entered = this.unsaved = false; this.note = ""; this.bad = false; clearTimeout(this.timer); }
    /** The switch sent something. */
    output(text) {
      this.seen++;
      this.text = (this.text + text.replace(/\x1b\[[0-9;?]*[A-Za-z]/g, "")).slice(-20000);
      if (this.entered || this.busy) return;
      clearTimeout(this.timer);
      this.timer = setTimeout(() => this.first(), 400);                 // a prompt is followed by silence
    }
    prompt() { const m = this.text.match(PROMPT); return m && { mode: m[1] || "", admin: m[2] === "#" }; }
    say(note, bad = false) { this.note = note; this.bad = bad; this.changed(); }
    first() {
      const p = this.prompt();
      if (!p || this.entered || this.busy) return;
      if (p.admin) this.enter();
      else this.say("Your account starts without configuration rights. Type enable, and NetMon opens the port after that.");
    }
    /** One command; resolves when the prompt is back, throws what the switch complained about. */
    async run(command, mode, seconds = 15) {
      this.text = ""; const from = this.seen;
      this.send(`${command}\r`);
      for (let left = seconds * 10; left > 0; left--) {
        await wait(100);
        if (!this.alive()) throw new Error("The session ended.");
        const p = this.seen > from && this.prompt();
        if (!p) continue;
        const error = this.text.split(/[\r\n]+/).find((l) => /^\s*%\s?(invalid|incomplete|ambiguous|unknown|authorization|error|.*(fail|denied|reject|not allowed))/i.test(l) || /command (authorization failed|rejected)/i.test(l));
        if (error) throw new Error(`The switch answered: ${error.trim()}`);
        if (p.mode !== mode) throw new Error("The switch is not in the expected mode. Look at the terminal.");
        return;
      }
      throw new Error("The switch did not answer in time. Look at the terminal.");
    }
    async steps(work) {
      if (this.busy) return;
      const p = this.prompt();
      if (!p || !p.admin) return this.say(p ? "Type enable first." : "Finish or clear the line in the terminal first.", true);
      this.busy = true; this.changed();
      try { await work(p); } catch (e) { this.note = e.message; this.bad = true; }
      this.busy = false; this.changed();
    }
    async goto(p) {
      if (!p.mode) await this.run(COMMANDS.config(), "(config)");
      await this.run(COMMANDS.port(this.name), "(config-if)");          // always: the person may be on another port
      this.entered = true;
    }
    enter() { return this.steps(async (p) => { await this.goto(p); this.note = "You are in this port's configuration."; this.bad = false; }); }
    vlan(id) {
      if (this.uplink || !Number.isInteger(id) || id < 1 || id > 4094) return;
      return this.steps(async (p) => {
        await this.goto(p);
        await this.run(COMMANDS.vlan(id), "(config-if)");
        this.port.vlan = id; this.unsaved = true; this.bad = false;
        this.note = `VLAN is now ${id}. It is lost when the switch restarts, until you save.`;
      });
    }
    save() {
      return this.steps(async (p) => {
        if (p.mode) await this.run(COMMANDS.end(), "");
        await this.run(COMMANDS.save(), "", 90);
        this.unsaved = false; this.bad = false; this.note = "Saved on the switch.";
      });
    }
  }
  window.PortConfig = PortConfig;
})();
