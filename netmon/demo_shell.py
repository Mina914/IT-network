"""Demo mode: a pretend switch prompt for the terminal page. No network, no real commands."""
from __future__ import annotations

import asyncio
import hashlib

from .ssh import HostKeyProblem, HostKeys


class _DemoKey:
    def __init__(self, device: str):
        self.fp = "SHA256:demo" + hashlib.sha256(device.encode()).hexdigest()[:39]

    def get_fingerprint(self):
        return self.fp

    def get_algorithm(self):
        return "ssh-rsa"


class _DemoKeys(HostKeys):
    def __init__(self):                         # in memory only: a demo key never reaches the database
        self.accepted = set()

    def accept(self, device, key, by):
        self.accepted.add(device)


class DemoConnector:
    def __init__(self, monitor):
        self.monitor, self.keys = monitor, _DemoKeys()

    async def open(self, dev, username, password, cols, rows):
        await asyncio.sleep(0.3)
        if dev.name not in self.keys.accepted:
            raise HostKeyProblem(dev.name, _DemoKey(dev.name), None)
        return DemoShell(self.monitor, dev.name)


class DemoShell:
    def __init__(self, monitor, name: str):
        self.monitor, self.device, self.host = monitor, name, name
        self.mode, self.line = "", ""
        self.out: asyncio.Queue[bytes] = asyncio.Queue()
        self._say("\r\nDemo switch. Nothing here is real, and nothing leaves this PC.\r\n"
                  "Try: show version, show interfaces status, show vlan brief, conf t\r\n\r\n" + self._prompt())

    def _prompt(self):
        return f"{self.host}{f'({self.mode})' if self.mode else ''}#"

    def _say(self, text: str):
        self.out.put_nowait(text.encode())

    async def read(self) -> bytes:
        return await self.out.get()

    def resize(self, cols, rows):
        pass

    async def close(self):
        pass

    async def write(self, data: bytes):
        for ch in data.decode(errors="ignore"):
            if ch == "\r":
                self._say("\r\n")
                line, self.line = self.line.strip(), ""
                if self._run(line):
                    self.out.put_nowait(b"")            # the end of the session
                    return
                self._say(self._prompt())
            elif ch in "\x7f\b":
                if self.line:
                    self.line = self.line[:-1]
                    self._say("\b \b")
            elif ch == "\x1a":                          # Ctrl Z
                self.mode, self.line = "", ""
                self._say("^Z\r\n" + self._prompt())
            elif ch == "\x03":
                self.line = ""
                self._say("^C\r\n" + self._prompt())
            elif ch.isprintable():
                self.line += ch
                self._say(ch)

    def _run(self, line: str) -> bool:
        words = line.lower().split()
        if not words:
            return False
        if words[0] in ("exit", "quit", "logout"):
            if not self.mode:
                return True
            self.mode = "config" if self.mode != "config" else ""
        elif words[0] == "end":
            self.mode = ""
        elif self.mode:
            if words[0].startswith("int"):
                self.mode = "config-if"
            elif words[0] == "hostname" and len(words) > 1:
                self.host = line.split()[1][:30]
        elif words[0].startswith("conf"):
            self.mode = "config"
            self._say("Enter configuration commands, one per line.  End with CNTL/Z.\r\n")
        elif words[0].startswith("sh") and len(words) > 1:
            self._show(words[1:])
        elif words[0] not in ("enable", "en", "terminal", "wr", "write"):
            self._say("% Unknown command in the demo\r\n")
        return False

    def _show(self, words):
        ports = list(self.monitor.devices[self.device].ports.values())
        if words[0].startswith("ver"):
            self._say("Cisco IOS Software (demo), C9300-48P\r\n")
        elif words[0].startswith("int"):
            self._say(f"{'Port':<11}{'Name':<27}{'Status':<13}{'Vlan':<7}Speed\r\n")
            for p in ports or []:
                state = "connected" if p.oper == "up" else "notconnect"
                self._say(f"{p.name:<11}{(p.alias or '')[:25]:<27}{state:<13}"
                          f"{'trunk' if p.trunk else p.vlan or 1!s:<7}{p.speed or 'auto'}\r\n")
        elif words[0].startswith("vl"):
            self._say(f"{'VLAN':<6}Ports\r\n")
            for v in sorted({p.vlan for p in ports if p.vlan and not p.trunk}):
                self._say(f"{v:<6}{', '.join([p.name for p in ports if p.vlan == v][:6])}\r\n")
        else:
            self._say("% Not part of the demo\r\n")


class DemoReader:
    """Pretend SSH readings built from the simulated switches."""

    def __init__(self, monitor, sim):
        self.monitor, self.sim = monitor, sim

    async def read(self, dev, cred, keys=None):
        from .sshcollect import COMMANDS
        await asyncio.sleep(0.6)
        scan = await self.sim.poll_fdb(dev)
        ports = self.monitor.devices[dev.name].ports
        dotted = lambda mac: ".".join(mac.replace(":", "")[i:i + 4] for i in (0, 4, 8))
        shell = DemoShell(self.monitor, dev.name)
        out = {}
        for key, (_, command) in COMMANDS.items():
            shell.out = asyncio.Queue()
            if key == "mac":
                text = "Vlan    Mac Address       Type        Ports\n" + "\n".join(
                    f"{vlan or 1:>4}    {dotted(mac)}    DYNAMIC     {ports[i].name}"
                    for mac, vlan, i in scan["macs"] if i in ports)
            elif key == "arp":
                text = "Protocol  Address          Age (min)  Hardware Addr   Type   Interface\n" + "\n".join(
                    f"Internet  {ip:<16} 5  {dotted(mac)}  ARPA   Vlan10" for ip, mac in scan["arp"])
            else:
                shell._show(command.split()[1:])
                text = shell.out.get_nowait().decode()
                while not shell.out.empty():
                    text += shell.out.get_nowait().decode()
                if key in ("interfaces", "trunk") or "Not part" in text:
                    text = "% Invalid input detected (not part of the demo)"
            out[key] = text.replace("\r\n", "\n").strip("\n")
        return out, False
