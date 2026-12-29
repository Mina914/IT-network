"""Switch sign-ins that a person chose to save for the web terminal.

* Each belongs to one NetMon user, for one switch or for every switch ("*"). Nobody else can use,
  list or remove it, and the password never goes back to the browser.
* Name and password are encrypted together with Windows DPAPI: only the Windows user who runs
  NetMon, on this PC, can open them. Where DPAPI does not exist, saving is not offered.
* The owner and the switch are inside the encrypted part, so a row copied to another user is refused.
* They are removed with the NetMon user, and when that user's NetMon password is changed (Auth).
"""
from __future__ import annotations

import json
import logging
import os
import time

from .credentials import Secret, SecretsError, SshCredential, WindowsProvider, validate_ssh_credential

log = logging.getLogger("netmon.savedlogins")
ALL = "*"


class SavedLogins:
    def __init__(self, db, protect=None, unprotect=None):
        self.db = db
        self.available = protect is not None or os.name == "nt"
        self._protect = protect or WindowsProvider.protect
        self._unprotect = unprotect or WindowsProvider.unprotect

    @classmethod
    def for_demo(cls, db):
        """A key that lives only as long as this demo runs."""
        from cryptography.fernet import Fernet
        f = Fernet(Fernet.generate_key())
        return cls(db, f.encrypt, f.decrypt)

    def save(self, owner: str, device: str, cred: SshCredential):
        if not self.available:
            raise SecretsError("saving a sign-in needs Windows")
        validate_ssh_credential(cred, device)
        blob = self._protect(json.dumps({"owner": owner, "device": device, "user": cred.user,
                                         "password": cred.password.reveal()}).encode())
        self.db.execute("INSERT OR REPLACE INTO ssh_logins(owner, device, data, saved_ts) VALUES (?,?,?,?)",
                        (owner, device, blob, time.time()))

    def _open(self, owner: str, device: str, blob: bytes) -> SshCredential | None:
        try:
            d = json.loads(self._unprotect(bytes(blob)))
            if (d["owner"], d["device"]) == (owner, device):
                return SshCredential(d["user"], Secret(d["password"]))
        except Exception as e:                      # another Windows user or PC, or a damaged row
            log.warning("a saved sign-in of %s cannot be opened (%s)", owner, type(e).__name__)
        return None

    def get(self, owner: str, device: str) -> SshCredential | None:
        """The sign-in for this switch, else the one for every switch."""
        for key in (device, ALL):
            rows = self.db.query("SELECT data FROM ssh_logins WHERE owner=? AND device=?", (owner, key))
            if rows and (cred := self._open(owner, key, rows[0]["data"])):
                return cred
        return None

    def list(self, owner: str) -> list[dict]:
        rows = self.db.query("SELECT device, data FROM ssh_logins WHERE owner=? ORDER BY device", (owner,))
        return [{"device": r["device"], "username": c.user} for r in rows if (c := self._open(owner, r["device"], r["data"]))]

    def remove(self, owner: str, device: str):
        self.db.execute("DELETE FROM ssh_logins WHERE owner=? AND device=?", (owner, device))
