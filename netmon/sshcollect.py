"""Read-only information from the switches over SSH.

SNMP comes first for statuses and alarms. This adds what SNMP does not give (logs, inventory, the
exact text an engineer would look at), and takes over while SNMP does not answer (`fallback`):
the same information, read with FALLBACK commands and given to the monitor like an SNMP reading.

Safety:
  * Only the fixed COMMANDS below are ever sent. There is no way to pass a command in: not in the
    config, not in the API. A test checks that each one only shows something.
  * It uses its own low-privilege switch account, never a person's, and never types "enable".
  * A rejected login is not retried by the schedule, and an account two switches rejected is not
    tried on the others, so NetMon cannot lock the account out.
  * An SSH key nobody accepted yet stops the reading before the password is sent.
  * The scheduled texts never raise or clear an alarm. A fallback reading does, like SNMP.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time

import asyncssh

from .credentials import SshCredential
from .inventory import normalize_mac
from .ssh import HostKeyProblem, SshError
from .sshparse import snapshot

log = logging.getLogger("netmon.sshcollect")

SETUP = ("terminal length 0", "terminal width 0")       # this session only: no pages, no wrapping
COMMANDS: dict[str, tuple[str, str]] = {
    "version": ("Version and uptime", "show version"),
    "inventory": ("Hardware and serial numbers", "show inventory"),
    "status": ("Port status", "show interfaces status"),
    "interfaces": ("Port details and counters", "show interfaces"),
    "ip": ("IP interfaces", "show ip interface brief"),
    "vlan": ("VLANs", "show vlan brief"),
    "trunk": ("Trunks", "show interfaces trunk"),
    "cdp": ("Neighbours (CDP)", "show cdp neighbors detail"),
    "mac": ("MAC addresses", "show mac address-table"),
    "arp": ("ARP table", "show ip arp"),
    "stp": ("Spanning tree", "show spanning-tree summary"),
    "etherchannel": ("Port channels", "show etherchannel summary"),
    "poe": ("Power over Ethernet", "show power inline"),
    "environment": ("Temperature, fans, power", "show environment all"),
    "cpu": ("CPU", "show processes cpu"),
    "log": ("Switch log", "show logging"),
    "memory": ("Memory", "show processes memory"),
    "errdisabled": ("Err-disabled ports", "show interfaces status err-disabled"),
    "optics": ("Fibre signal levels", "show interfaces transceiver"),
}
FALLBACK = ("version", "interfaces", "status", "errdisabled", "cdp", "poe", "cpu", "memory", "environment", "optics")
MAX_OUTPUT = 2_000_000
PROMPT = re.compile(rb"(?:^|[\r\n])([A-Za-z0-9][\w.\-:/@()+]{0,80}[>#]) ?$")
REFUSED = re.compile(r"^\s*(% ?(Invalid input|Incomplete command|Ambiguous command|Unknown command|Authorization failed)"
                     r"|Command authorization failed)", re.I | re.M)


def parse_mac_table(text: str) -> list[tuple[str, int | None, str]]:
    """[(mac, vlan, port)] of the learned (dynamic) entries."""
    out = []
    for line in text.splitlines():
        m = re.match(r"\s*[*+RSD ]*\s*(\d+|-+|N/A)\s+([0-9a-fA-F]{4}\.[0-9a-fA-F]{4}\.[0-9a-fA-F]{4})\s+(.*\S)", line)
        if not m or "dynamic" not in m.group(3).lower():
            continue
        port = m.group(3).split()[-1]
        if re.match(r"[A-Za-z][A-Za-z\-]*[\d/.]+$", port):
            out.append((normalize_mac(m.group(2)), int(m.group(1)) if m.group(1).isdigit() else None, port))
    return out


def parse_arp(text: str) -> list[tuple[str, str]]:
    """[(ip, mac)] without the switch's own addresses (age "-") and incomplete entries."""
    return [(m.group(1), normalize_mac(m.group(2))) for m in re.finditer(
        r"^Internet\s+(\d+\.\d+\.\d+\.\d+)\s+\d+\s+([0-9a-fA-F]{4}\.[0-9a-fA-F]{4}\.[0-9a-fA-F]{4})\s", text, re.M)]


class SshReader:
    """Signs in once and runs the fixed commands in one session."""

    def __init__(self, connector, command_timeout: float = 45):
        self.connector, self.command_timeout = connector, command_timeout

    async def read(self, dev, cred: SshCredential, keys=tuple(COMMANDS)) -> tuple[dict[str, str], bool]:
        """({command id: output}, privileged). `privileged`: the account can change the switch."""
        conn = await self.connector.connect(dev, cred.user, cred.password)
        try:
            process = await asyncio.wait_for(conn.create_process(
                term_type="vt100", term_size=(200, 24), encoding=None, stderr=asyncssh.STDOUT), 15)
            _, prompt = await self._until_prompt(process, None, 20)
            for line in SETUP:
                process.stdin.write(line.encode() + b"\r")
                await self._until_prompt(process, prompt, 15)
            out = {}
            for key in keys:
                command = COMMANDS[key][1]
                process.stdin.write(command.encode() + b"\r")
                raw, _ = await self._until_prompt(process, prompt, self.command_timeout)
                out[key] = self._clean(raw, command, prompt)
            process.stdin.write(b"exit\r")
            return out, prompt.endswith(b"#")
        except TimeoutError:
            raise SshError(f"{dev.name} stopped answering during the reading.", "closed") from None
        except (asyncssh.Error, OSError):
            raise SshError(f"The connection to {dev.name} was lost during the reading.", "closed") from None
        finally:
            conn.close()
            try:
                await asyncio.wait_for(conn.wait_closed(), 3)
            except Exception:
                conn.abort()

    async def _until_prompt(self, process, prompt: bytes | None, seconds: float) -> tuple[bytes, bytes]:
        buf, more = bytearray(), None
        async with asyncio.timeout(seconds):
            while True:
                data = more or await process.stdout.read(65536)
                more = None
                if not data:
                    raise SshError("The switch closed the session during the reading.", "closed")
                buf += data
                if len(buf) > MAX_OUTPUT:
                    raise SshError("The switch sent more output than expected.", "closed")
                tail = bytes(buf[-200:])
                if prompt is not None:
                    if re.search(rb"(?:^|[\r\n])" + re.escape(prompt) + rb" ?$", tail):
                        return bytes(buf), prompt
                elif m := PROMPT.search(tail):
                    # a banner line can look like a prompt; the real one is followed by silence
                    try:
                        more = await asyncio.wait_for(process.stdout.read(65536), 0.5)
                    except TimeoutError:
                        return bytes(buf), m.group(1)

    @staticmethod
    def _clean(raw: bytes, command: str, prompt: bytes) -> str:
        text = raw.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "")
        lines = text.split("\n")
        if lines and command in lines[0]:
            lines = lines[1:]
        if lines and lines[-1].strip() == prompt.decode("utf-8", "replace"):
            lines = lines[:-1]
        return "\n".join(line.rstrip() for line in lines).strip("\n")


class SshCollector:
    def __init__(self, db, monitor, inventory, reader, keys, enabled: bool, hours: float):
        self.db, self.monitor, self.inventory = db, monitor, inventory
        self.reader, self.keys = reader, keys
        self.enabled, self.interval = enabled, hours * 3600
        self.creds: dict[str, SshCredential] = {}       # device or "*" -> account
        self.running: set[str] = set()
        self.key_problems: dict[str, HostKeyProblem] = {}
        self._rejected: dict[str, str] = {}             # device -> user name the switch rejected
        self._limit = asyncio.Semaphore(3)
        self._tasks: set[asyncio.Task] = set()
        self._proven: set[str] = set()                  # accounts a switch has accepted
        self._refusals: dict[str, int] = {}             # account -> rejections since it last worked
        self._proving: dict[str, asyncio.Lock] = {}
        self._last_fallback: dict[str, float] = {}
        self._last_feed: dict[str, float] = {}
        self.fallback_on = True
        self.min_gap = 15.0                             # s between two fallback sign-ins on one switch
        db.execute("CREATE TABLE IF NOT EXISTS ssh_output (device TEXT NOT NULL, command TEXT NOT NULL, "
                   "state TEXT NOT NULL, output TEXT NOT NULL, ts REAL NOT NULL, PRIMARY KEY (device, command))")
        db.execute("CREATE TABLE IF NOT EXISTS ssh_runs (device TEXT PRIMARY KEY, ts REAL NOT NULL, ok_ts REAL, "
                   "code TEXT NOT NULL, message TEXT NOT NULL)")

    def cred(self, device: str) -> SshCredential | None:
        return self.creds.get(device) or self.creds.get("*")

    # ---------------------------------------------------------------- reading
    async def read(self, device: str) -> str:
        """Read one switch now. Returns "" or the code of what went wrong; never raises."""
        cred = self.cred(device)
        if not self.enabled or cred is None or device in self.running:
            return "off" if not self.enabled else "account" if cred is None else "running"
        self.running.add(device)
        try:
            output, privileged = await self._sign_in(device, cred)
            await asyncio.to_thread(self._store, device, output)
            self._rejected.pop(device, None)
            self.key_problems.pop(device, None)
            self._record(device, "", "This account can also change the switch. A read-only account is safer."
                         if privileged else "")
            self._feed(device, output)
            return ""
        except HostKeyProblem as p:
            self.key_problems[device] = p
            self._record(device, "hostkey", str(p))
            return "hostkey"
        except SshError as e:
            self._record(device, e.code, str(e))
            return e.code
        except Exception as e:
            log.error("SSH reading of %s failed: %s", device, type(e).__name__)
            self._record(device, "error", f"The reading failed ({type(e).__name__}).")
            return "error"
        finally:
            self.running.discard(device)

    async def _sign_in(self, device: str, cred: SshCredential, **kw) -> tuple[dict[str, str], bool]:
        """One sign-in and reading, remembering whether the switch accepted the account."""
        try:
            async with self._limit, asyncio.timeout(300):      # not counting the wait for a free slot
                result = await self.reader.read(self.monitor.devices[device].cfg, cred, **kw)
        except SshError as e:
            if e.code == "login":
                self._rejected[device] = cred.user
                self._refusals[cred.user] = self._refusals.get(cred.user, 0) + 1
            raise
        self._proven.add(cred.user)
        self._refusals.pop(cred.user, None)
        return result

    async def fallback(self, device: str, error: str, kind: str) -> str:
        """SNMP failed: read the same information over SSH and give it to the monitor.
        Returns "" when that worked, else the code of what stops it; never raises."""
        cred = self.cred(device)
        if not self.enabled or not self.fallback_on:
            return "off"
        if cred is None:
            return "account"
        if device in self.key_problems:
            return "hostkey"                    # waits for a person
        try:
            if cred.user in self._proven:
                return await self._fallback(device, cred, error, kind)
            # one at a time until a switch accepted the account, so a wrong one is not tried everywhere
            async with self._proving.setdefault(cred.user, asyncio.Lock()):
                return await self._fallback(device, cred, error, kind)
        except HostKeyProblem as p:
            self.key_problems[device] = p
            self._record(device, "hostkey", str(p))
            return "hostkey"
        except SshError as e:
            if e.code != "unreachable":
                self._record(device, e.code, str(e))
            return e.code
        except TimeoutError:
            return "closed"
        except ValueError as e:                 # the output is not what we know
            self._record(device, "output", f"Could not read the ports over SSH: {e}")
            return "output"
        except Exception as e:
            log.exception("SSH fallback of %s failed", device)
            self._record(device, "error", f"The reading failed ({type(e).__name__}).")
            return "error"

    async def _fallback(self, device: str, cred: SshCredential, error: str, kind: str) -> str:
        if device in self._rejected or self._refusals.get(cred.user, 0) >= 2:
            return "login"
        await asyncio.sleep(max(0.0, self._last_fallback.get(device, 0) + self.min_gap - time.time()))
        keys, tables = FALLBACK, self.inventory.cfg
        feed = tables.enabled and time.time() - self._last_feed.get(device, 0) >= tables.interval_seconds
        if feed:
            keys += ("mac", "arp")
        dev = self.monitor.devices[device]
        if not self.monitor._ping_ok(dev) and not await self._answers(dev.cfg):
            return "unreachable"                # a dead switch is reported at once and takes no slot
        try:
            output, _ = await self._sign_in(device, cred, keys=keys)
        finally:
            self._last_fallback[device] = time.time()
        self.monitor.apply_ssh_snapshot(device, snapshot(output), error, kind)
        if feed:
            self._last_feed[device] = time.time()
            self._feed(device, output)
        return ""

    @staticmethod
    async def _answers(dev) -> bool:
        try:
            async with asyncio.timeout(4):
                _, writer = await asyncio.open_connection(dev.host, dev.ssh_port)
            writer.close()
            return True
        except (OSError, TimeoutError):
            return False

    def start(self, device: str):
        t = asyncio.create_task(self.read(device))
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

    async def read_due(self, now: float | None = None):
        """One round of the schedule. The account is proven on one switch before it is used on
        several at once; two rejections without a success stop the round for that account."""
        now = now or time.time()
        last = {r["device"]: r["ts"] for r in self.db.query("SELECT device, ts FROM ssh_runs")}
        groups: dict[str, list[str]] = {}
        for name in self.monitor.devices:
            cred = self.cred(name)
            if cred is None or name in self._rejected or self._refusals.get(cred.user, 0) >= 2 or now - last.get(name, 0) < self.interval:
                continue
            groups.setdefault(cred.user, []).append(name)
        for names in groups.values():
            rejected = 0
            while names and rejected < 2:
                code = await self.read(names.pop(0))
                if code == "login":
                    rejected += 1
                elif code == "":
                    await asyncio.gather(*(self.read(n) for n in names))
                    names = []
            for n in names:
                self._rejected[n] = self.cred(n).user
                self._record(n, "login", "Not tried: two other switches rejected this account.")

    async def loop(self, first_delay: float):
        await asyncio.sleep(first_delay)
        while True:
            try:
                await self.read_due()
            except Exception as e:
                log.error("SSH collection failed: %s", type(e).__name__)
            await asyncio.sleep(60)

    # ---------------------------------------------------------------- results
    def _store(self, device: str, output: dict[str, str]):
        now = time.time()
        self.db.executemany(
            "INSERT OR REPLACE INTO ssh_output(device, command, state, output, ts) VALUES (?,?,?,?,?)",
            [(device, key, "refused" if REFUSED.search(text[:400]) else "ok", text, now) for key, text in output.items()])

    def _record(self, device: str, code: str, message: str):
        now = time.time()
        if code:
            log.warning("SSH reading of %s: %s", device, message)
        self.db.execute(
            "INSERT INTO ssh_runs(device, ts, ok_ts, code, message) VALUES (?,?,?,?,?) ON CONFLICT(device) DO UPDATE SET "
            "ts=excluded.ts, ok_ts=COALESCE(excluded.ok_ts, ok_ts), code=excluded.code, message=excluded.message",
            (device, now, None if code else now, code, message))

    def _feed(self, device: str, output: dict[str, str]):
        """MAC and ARP tables into Find device."""
        if not self.inventory.cfg.enabled:
            return
        dev = self.monitor.devices[device]
        macs = []
        for mac, vlan, port in parse_mac_table(output.get("mac", "")):
            p = dev.port_by_name(port)
            if p is not None:
                macs.append((mac, vlan, p.ifindex))
        self.inventory.apply(device, macs, parse_arp(output.get("arp", "")), via="ssh")

    # ---------------------------------------------------------------- for the page
    def summary(self, device: str) -> dict:
        run = self.db.query("SELECT ts, ok_ts, code, message FROM ssh_runs WHERE device=?", (device,))
        have = {r["command"]: r for r in self.db.query(
            "SELECT command, state, ts, LENGTH(output) AS size FROM ssh_output WHERE device=?", (device,))}
        p = self.key_problems.get(device)
        return {"enabled": self.enabled, "account": self.cred(device) is not None, "running": device in self.running,
                "hours": self.interval / 3600, "last": run[0] if run else None,
                "key": {"fingerprint": p.fingerprint, "previous": p.previous, "changed": p.changed,
                        "key_type": p.key_type} if p else None,
                "commands": [{"id": k, "label": label, "command": command, "state": have[k]["state"] if k in have else "none",
                              "ts": have[k]["ts"] if k in have else None} for k, (label, command) in COMMANDS.items()]}

    def output(self, device: str, key: str) -> dict | None:
        rows = self.db.query("SELECT state, output, ts FROM ssh_output WHERE device=? AND command=?", (device, key))
        return rows[0] if rows else None

    def accept_key(self, device: str, fingerprint: str, by: str) -> bool:
        p = self.key_problems.get(device)
        if p is None or p.fingerprint != fingerprint:
            return False
        self.keys.accept(device, p.key, by)
        del self.key_problems[device]
        self.monitor.poll_request(device)       # SSH may take over now if SNMP is down
        self.monitor._event("warning" if p.changed else "info", device, None,
                            f"{'Changed' if p.changed else 'New'} SSH key {p.fingerprint} accepted by {by}")
        return True
