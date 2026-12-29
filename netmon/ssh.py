"""SSH to the switches: host keys, algorithms and one interactive shell.

Rules this module enforces:
  * The switch's host key is checked before a password is sent. An unknown or changed key
    raises HostKeyProblem; a person decides, NetMon never accepts one on its own.
  * One login attempt per call, with exactly the name and password given. No SSH agent, no key
    files and no ~/.ssh/config of the Windows/Linux user are used.
  * Old algorithms (SHA-1 key exchange, CBC, ssh-rsa) only for switches with ssh_legacy: true.
  * Errors never contain the password.
"""
from __future__ import annotations

import asyncio
import logging
import time

import asyncssh

from .credentials import Secret

# asyncssh logs user names and every command at INFO; keep only real problems
logging.getLogger("asyncssh").setLevel(logging.WARNING)

KEX = ["curve25519-sha256", "curve25519-sha256@libssh.org", "ecdh-sha2-nistp521", "ecdh-sha2-nistp384",
       "ecdh-sha2-nistp256", "diffie-hellman-group-exchange-sha256", "diffie-hellman-group16-sha512",
       "diffie-hellman-group18-sha512", "diffie-hellman-group14-sha256"]
CIPHERS = ["aes256-gcm@openssh.com", "aes128-gcm@openssh.com", "chacha20-poly1305@openssh.com",
           "aes256-ctr", "aes192-ctr", "aes128-ctr"]
MACS = ["hmac-sha2-256-etm@openssh.com", "hmac-sha2-512-etm@openssh.com", "hmac-sha2-256", "hmac-sha2-512",
        "hmac-sha1"]                      # the only MAC many IOS versions offer; HMAC-SHA1 is still sound
HOST_KEYS = ["ssh-ed25519", "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384", "ecdsa-sha2-nistp521",
             "rsa-sha2-512", "rsa-sha2-256"]
LEGACY_KEX = ["diffie-hellman-group-exchange-sha1", "diffie-hellman-group14-sha1", "diffie-hellman-group1-sha1"]
LEGACY_CIPHERS = ["aes256-cbc", "aes192-cbc", "aes128-cbc", "3des-cbc"]
LEGACY_HOST_KEYS = ["ssh-rsa"]


class SshError(Exception):
    """A message for the person, and a code for the program:
    login | unreachable | algorithms | hostkey | closed"""

    def __init__(self, message: str, code: str):
        super().__init__(message)
        self.code = code


class HostKeyProblem(SshError):
    """The switch's key is new (changed=False) or not the one accepted before (changed=True)."""

    def __init__(self, device: str, key, previous: str | None):
        self.key, self.previous, self.changed = key, previous, previous is not None
        self.fingerprint = key.get_fingerprint()
        self.key_type = key.get_algorithm()
        super().__init__(f"{device}: the SSH key {'has changed' if self.changed else 'is not known yet'}", "hostkey")


class HostKeys:
    """Accepted switch keys, in NetMon's database (public keys only, nothing secret)."""

    def __init__(self, db):
        self.db = db
        db.execute("CREATE TABLE IF NOT EXISTS ssh_hostkeys (device TEXT PRIMARY KEY, public_key TEXT NOT NULL, "
                   "fingerprint TEXT NOT NULL, accepted_by TEXT, accepted_ts REAL NOT NULL)")

    def get(self, device: str):
        rows = self.db.query("SELECT public_key FROM ssh_hostkeys WHERE device=?", (device,))
        return asyncssh.import_public_key(rows[0]["public_key"]) if rows else None

    def accept(self, device: str, key, by: str):
        self.db.execute("INSERT OR REPLACE INTO ssh_hostkeys(device, public_key, fingerprint, accepted_by, accepted_ts) "
                        "VALUES (?,?,?,?,?)", (device, key.export_public_key().decode(), key.get_fingerprint(),
                                               by, time.time()))


class SshShell:
    """One interactive session on a switch."""

    def __init__(self, conn, process):
        self._conn, self._process = conn, process

    async def read(self) -> bytes:
        """The next output, or b'' when the switch ended the session."""
        try:
            return await self._process.stdout.read(16384)
        except (asyncssh.Error, OSError):
            return b""

    async def write(self, data: bytes):
        try:
            self._process.stdin.write(data)
            await self._process.stdin.drain()
        except (asyncssh.Error, OSError):
            raise SshError("The connection to the switch was lost.", "closed") from None

    def resize(self, cols: int, rows: int):
        try:
            self._process.change_terminal_size(cols, rows)
        except (asyncssh.Error, OSError):
            pass

    async def close(self):
        self._conn.close()
        try:
            await asyncio.wait_for(self._conn.wait_closed(), 3)
        except Exception:
            self._conn.abort()


class SshConnector:
    def __init__(self, keys: HostKeys, timeout: float = 15):
        self.keys, self.timeout = keys, timeout

    def _algorithms(self, dev) -> dict:
        old = dev.ssh_legacy
        host_keys = HOST_KEYS + (LEGACY_HOST_KEYS if old else [])
        return {"kex_algs": KEX + (LEGACY_KEX if old else []),
                "encryption_algs": CIPHERS + (LEGACY_CIPHERS if old else []),
                "mac_algs": MACS, "server_host_key_algs": host_keys}

    async def connect(self, dev, username: str, password: Secret):
        """A signed-in connection, or SshError / HostKeyProblem."""
        try:
            async with asyncio.timeout(self.timeout):
                return await self._connect(dev, username, password)
        except SshError:
            raise
        except asyncssh.PermissionDenied:
            err = SshError("The switch rejected the user name or password. NetMon tried once.", "login")
        except asyncssh.KeyExchangeFailed:
            hint = ("" if dev.ssh_legacy else f" If it is an old model, set ssh_legacy: true for {dev.name} "
                    "in config.yaml and restart NetMon.")
            err = SshError(f"{dev.name} and NetMon have no secure SSH algorithm in common.{hint}", "algorithms")
        except TimeoutError:
            err = SshError(f"{dev.name} did not answer on SSH port {dev.ssh_port} in {self.timeout:g} seconds.",
                           "unreachable")
        except (OSError, asyncssh.Error) as e:
            err = SshError(f"Could not open SSH to {dev.name} ({type(e).__name__}). Check that SSH is on and that "
                           "its access list allows this PC.", "unreachable")
        raise err

    async def _connect(self, dev, username, password):
        known = self.keys.get(dev.name)
        if known is None:
            raise HostKeyProblem(dev.name, await self._fetch_key(dev), None)
        try:
            return await asyncssh.connect(
                dev.host, dev.ssh_port, config=None, known_hosts=([known], [], []), username=username,
                password=password.reveal(), client_keys=None, agent_path=None, gss_host=None,
                preferred_auth="password,keyboard-interactive", x509_trusted_certs=None,
                login_timeout=self.timeout, keepalive_interval=30, **self._algorithms(dev))
        except (asyncssh.HostKeyNotVerifiable, asyncssh.KeyExchangeFailed):
            # another key, or a key of another type: show the person what the switch offers now
            now = await self._fetch_key(dev)
            if now.public_data == known.public_data:
                raise
            raise HostKeyProblem(dev.name, now, known.get_fingerprint()) from None

    async def _fetch_key(self, dev):
        opts = asyncssh.SSHClientConnectionOptions(config=None, client_keys=None, agent_path=None, gss_host=None,
                                                   username="netmon", **self._algorithms(dev))
        alg = self._algorithms(dev)         # these two are taken from the arguments, not from the options
        key = await asyncssh.get_server_host_key(dev.host, dev.ssh_port, config=None, options=opts,
                                                 kex_algs=alg["kex_algs"],
                                                 server_host_key_algs=alg["server_host_key_algs"])
        if key is None:
            raise SshError(f"{dev.name} did not show an SSH key.", "unreachable")
        return key

    async def open(self, dev, username: str, password: Secret, cols: int, rows: int) -> SshShell:
        conn = await self.connect(dev, username, password)
        try:
            process = await asyncio.wait_for(conn.create_process(
                term_type="xterm", term_size=(cols, rows), encoding=None, stderr=asyncssh.STDOUT), self.timeout)
        except (asyncssh.Error, OSError, TimeoutError):
            conn.abort()
            raise SshError(f"{dev.name} accepted the sign-in but did not open a session.", "closed") from None
        except BaseException:
            conn.abort()
            raise
        return SshShell(conn, process)
