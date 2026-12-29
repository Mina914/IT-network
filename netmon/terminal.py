"""Web terminal: a signed-in admin works on one switch, with their own switch account.

This is the only place in NetMon from which a switch can be changed, and only by what a person
types. Nothing in NetMon calls it to send a command.

  * The browser first asks for a ticket (POST /api/terminal), then opens /ws/terminal and sends
    the ticket with the switch user name and password in its first message.
  * A ticket works once, for 30 seconds, for the same NetMon session and one switch.
  * The password is used for one login and then dropped, unless the person asked to save the sign-in
    (savedlogins.py: encrypted, theirs only). It is never logged or returned to the browser.
  * What is typed or shown is not recorded, because it can hold passwords. NetMon records who
    opened a terminal, to which switch, from where and for how long.
  * It closes when idle, when the NetMon session ends, or when the user stops being an admin.

Messages from the browser (JSON): open, accept_key, data, resize.
Messages to the browser: binary = output of the switch; JSON = connecting, hostkey, ready, error, closed.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import secrets
import time
from collections import Counter
from dataclasses import dataclass
from urllib.parse import urlparse

from .credentials import Secret, SecretsError, SshCredential
from .savedlogins import ALL
from .ssh import HostKeyProblem, SshError

log = logging.getLogger("netmon.terminal")

TICKET_SECONDS = 30
KEY_QUESTION_SECONDS = 180
MAX_MESSAGE = 256 * 1024


class TerminalRefused(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


@dataclass
class Ticket:
    username: str
    session: str | None         # the NetMon session cookie it was given to
    device: str
    expires: float


class _Gone(Exception):
    """The browser closed the connection."""


def _size(msg: dict) -> tuple[int, int]:
    def n(key, default, top):
        v = msg.get(key)
        return min(max(v, 2), top) if isinstance(v, int) and not isinstance(v, bool) else default
    return n("cols", 80, 500), n("rows", 24, 300)


def _printable(s, longest: int) -> bool:
    return isinstance(s, str) and 0 < len(s) <= longest and s.isprintable()


def _duration(seconds: float) -> str:
    return f"{int(seconds)} s" if seconds < 60 else f"{int(seconds // 60)} min"


def safe_connection(client: str, secure: bool) -> bool:
    """The switch password travels from the browser to NetMon: same PC, or HTTPS."""
    if secure:
        return True
    try:
        ip = ipaddress.ip_address(client)
    except ValueError:
        return False
    return (getattr(ip, "ipv4_mapped", None) or ip).is_loopback


class TerminalManager:
    def __init__(self, cfg, monitor, connector, session_user, saved, demo: bool = False):
        """session_user(session_cookie) -> {"username", "role"} or None."""
        self.cfg, self.monitor, self.connector = cfg, monitor, connector
        self.session_user, self.saved, self.demo = session_user, saved, demo
        self.enabled = demo or cfg.terminal
        self.idle_seconds = cfg.idle_minutes * 60
        self.check_seconds = 2.0
        self.tickets: dict[str, Ticket] = {}
        self.active: Counter = Counter()            # terminals open per NetMon user

    # ---------------------------------------------------------------- before connecting
    def refusal(self, user: dict | None, client: str, secure: bool) -> TerminalRefused | None:
        if not self.enabled:
            return TerminalRefused(409, "The terminal is off. Set ssh.terminal: true in config.yaml and restart NetMon.")
        if not user or user["role"] != "admin":
            return TerminalRefused(403, "Only NetMon administrators may open a terminal.")
        if not self.demo and not safe_connection(client, secure):
            return TerminalRefused(403, "The terminal needs HTTPS, or a browser on the NetMon PC itself.")
        return None

    def _full(self, username: str) -> str | None:
        if self.active[username] >= self.cfg.max_per_user:
            return f"You already have {self.active[username]} terminals open. Close one first."
        if sum(self.active.values()) >= self.cfg.max_total:
            return "Too many terminals are open in NetMon. Try again later."
        return None

    def status(self, user: dict, client: str, secure: bool) -> dict:
        no = self.refusal(user, client, secure)
        return {"enabled": self.enabled, "allowed": no is None, "reason": str(no) if no else "",
                "active": self.active[user["username"]], "max_per_user": self.cfg.max_per_user,
                "idle_minutes": self.cfg.idle_minutes, "demo": self.demo,
                "can_save": no is None and self.saved.available,
                "saved": self.saved.list(user["username"]) if no is None else []}

    def issue(self, user: dict, session: str | None, device: str, client: str, secure: bool) -> str:
        no = self.refusal(user, client, secure)
        if no:
            raise no
        if device not in self.monitor.devices:
            raise TerminalRefused(404, "unknown switch")
        full = self._full(user["username"])
        if full:
            raise TerminalRefused(429, full)
        now = time.time()
        self.tickets = {k: t for k, t in self.tickets.items() if t.expires > now}
        ticket = secrets.token_urlsafe(32)
        self.tickets[ticket] = Ticket(user["username"], session, device, now + TICKET_SECONDS)
        return ticket

    def _redeem(self, ticket, user: dict, session: str | None) -> str | None:
        t = self.tickets.pop(ticket, None) if isinstance(ticket, str) else None
        if t is None or t.expires < time.time() or (t.username, t.session) != (user["username"], session):
            return None
        return t.device

    # ---------------------------------------------------------------- one terminal
    async def serve(self, sock, session: str | None):
        client = sock.client.host if sock.client else ""
        origin = sock.headers.get("origin")
        user = self.session_user(session)
        if not origin or urlparse(origin).netloc != sock.headers.get("host") \
                or self.refusal(user, client, sock.url.scheme == "wss"):
            await sock.close(code=4403)
            return
        await sock.accept()
        try:
            last = await self._run(sock, user, session, client)
        except _Gone:
            return
        except SshError as e:
            last = {"type": "error", "code": e.code, "message": str(e)}
        try:
            await sock.send_json(last)
            await sock.close()
        except Exception:                           # the browser left first
            pass

    async def _message(self, sock, seconds: float | None = None) -> dict | None:
        """The next message as a dict, {} when it is not one, None after `seconds`."""
        try:
            m = await asyncio.wait_for(sock.receive(), seconds)
        except TimeoutError:
            return None
        if m["type"] == "websocket.disconnect":
            raise _Gone
        text = m.get("text") or ""
        if len(text) > MAX_MESSAGE:
            return {}
        try:
            msg = json.loads(text)
        except ValueError:
            return {}
        return msg if isinstance(msg, dict) else {}

    async def _run(self, sock, user: dict, session, client: str) -> dict:
        first = await self._message(sock, 15) or {}
        name = user["username"]
        username, password = first.get("username"), first.get("password")
        use_saved = first.get("saved") is True
        save_for = {"all": ALL, "switch": None}.get(first.get("save"), "")      # None: this switch only
        if first.get("type") != "open" or not use_saved and not (_printable(username, 64) and _printable(password, 256)):
            raise SshError("Enter the switch user name and password.", "input")
        device = self._redeem(first.get("ticket"), user, session)
        if device is None:
            raise SshError("This sign-in form has expired. Try again.", "ticket")
        full = self._full(name)
        if full:
            raise SshError(full, "limit")
        cols, rows = _size(first)
        if use_saved:
            cred = self.saved.get(name, device)
            if cred is None:
                raise SshError("There is no saved sign-in for this switch. Type it once more.", "input")
            save_for = ""
        else:
            cred = SshCredential(username, Secret(password))
        first.clear()
        del password
        dev = self.monitor.devices[device].cfg

        self.active[name] += 1
        try:
            shell = await self._connect(sock, dev, cred.user, cred.password, cols, rows, name, client)
            note = ""
            if save_for != "":                      # only a sign-in the switch accepted is worth saving
                try:
                    self.saved.save(name, save_for or device, cred)
                except SecretsError as e:
                    note = f"The sign-in was not saved: {e}"
            del cred
            started = time.time()
            self.monitor._event("info", device, None, f"Terminal opened by {name} from {client}")
            reason = "The browser closed the terminal."
            try:
                await sock.send_json({"type": "ready", "device": device, "note": note})
                reason = await self._pump(sock, shell, session)
            finally:
                self.monitor._event("info", device, None, f"Terminal closed after {_duration(time.time() - started)}, "
                                    f"opened by {name}. {reason}")
                await shell.close()
            return {"type": "closed", "reason": reason}
        finally:
            self.active[name] -= 1

    async def _connect(self, sock, dev, username, secret, cols, rows, name, client):
        while True:
            try:
                return await self.connector.open(dev, username, secret, cols, rows)
            except HostKeyProblem as p:
                await sock.send_json({"type": "hostkey", "device": dev.name, "host": dev.host, "changed": p.changed,
                                      "fingerprint": p.fingerprint, "previous": p.previous, "key_type": p.key_type})
                answer = await self._message(sock, KEY_QUESTION_SECONDS) or {}
                if answer.get("type") != "accept_key" or answer.get("fingerprint") != p.fingerprint:
                    raise SshError("The switch's SSH key was not accepted, so nothing was sent to it.", "hostkey") from None
                self.connector.keys.accept(dev.name, p.key, name)
                self.monitor._event("warning" if p.changed else "info", dev.name, None,
                                    f"{'Changed' if p.changed else 'New'} SSH key {p.fingerprint} accepted by {name}")
            except SshError as e:
                if e.code == "login":
                    self.monitor._event("warning", dev.name, None,
                                        f"Terminal for {name} from {client}: the switch sign-in was rejected")
                raise

    async def _pump(self, sock, shell, session) -> str:
        """Move data both ways until one side ends. Returns the reason in words."""
        last_typed = time.monotonic()

        async def from_switch():
            while data := await shell.read():
                await sock.send_bytes(data)
            return "The switch closed the session."

        async def from_browser():
            nonlocal last_typed
            while True:
                msg = await self._message(sock)
                if msg.get("type") == "data" and isinstance(msg.get("data"), str):
                    last_typed = time.monotonic()
                    await shell.write(msg["data"].encode())
                elif msg.get("type") == "resize":
                    shell.resize(*_size(msg))

        async def watch():
            while True:
                await asyncio.sleep(self.check_seconds)
                user = self.session_user(session)
                if not user or user["role"] != "admin":
                    return "Your NetMon sign-in ended."
                if time.monotonic() - last_typed > self.idle_seconds:
                    return f"It was idle for {self.cfg.idle_minutes:g} minutes."

        tasks = [asyncio.create_task(f()) for f in (from_switch, from_browser, watch)]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for t in tasks:
                if t in done:
                    try:
                        return t.result()
                    except SshError as e:
                        return str(e)
                    except _Gone:
                        return "The browser closed the terminal."
                    except Exception as e:          # e.g. sending to a browser that just left
                        log.warning("terminal ended: %s", type(e).__name__)
                        return "The connection to the browser was lost."
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
