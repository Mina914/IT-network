# SSH and web terminal: implementation plan

**Goal:** a web terminal to every monitored switch (PR 1), then read-only SSH collection (PR 2).

**Spec:** `docs/superpowers/specs/2026-12-29-ssh-terminal-design.md` (approved by the owner 2026-12-29,
option A: SSH beside SNMP). Executed natively, test first.

**Constraints:** no command API; passwords only in memory as `Secret`; nothing typed or shown is
logged; CSP unchanged; assets local; alarm policy unchanged; tests use a local fake SSH server only.

## Review focus

1. A switch key that changed: SSH is refused before the password is sent.
2. Wrong switch password: exactly one attempt reaches the switch.
3. NetMon logout, password change or role change while a terminal is open: it closes.
4. Paste of a long config: arrives complete and in order.
5. Old IOS (CBC, group1/14-sha1, ssh-rsa): clear message that names `ssh_legacy`, and works with it.

## PR 1: SSH core and terminal

- [ ] **Config** (`netmon/config.py`, `tests/test_ssh.py`): `SshCfg(terminal=False, idle_minutes=15,
  max_per_user=4, max_total=10, connect_timeout_seconds=15)`, `Device.ssh_port=22`,
  `Device.ssh_legacy=False`. `ssh.terminal: true` with `auth.enabled: false` is refused.
- [ ] **SSH core** (`netmon/ssh.py`, `tests/test_ssh.py`): `HostKeys(db)` with `get/accept`,
  `SshConnector(keys, timeout).open(dev, username, password, cols, rows) -> SshShell`,
  `HostKeyProblem(fingerprint, changed, previous)`, `SshError(message, code)`. `SshShell` has
  `read/write/resize/close`.
- [ ] **Terminal** (`netmon/terminal.py`, `tests/test_terminal.py`): `TerminalManager` with one-time
  tickets (30 s), limits, idle timeout, session re-check, events. `GET/POST /api/terminal`,
  `/ws/terminal`, `/terminal`.
- [ ] **Demo** (`netmon/demo_shell.py`): a pretend IOS prompt, no network.
- [ ] **Page** (`netmon/static/terminal.{html,js,css}`, `vendor/xterm*`): tabs, sign-in form, host key
  question, Break key. "Terminal" button in the switch inspector, navigation entry.
- [ ] **Docs and packaging**: README, CLAUDE.md rule, switch config, config examples, PyInstaller.

## PR 2: SSH collection

- [ ] **Credentials**: `ssh-credentials` command, Windows DPAPI file, `netmon_ssh_credentials` table.
- [ ] **Collector** (`netmon/sshcollect.py`): fixed `show` list, every 6 h and on demand, 3 at a time,
  no retry after a rejected login, stored per switch and command.
- [ ] **Parsers** for MAC and ARP into Find device, marked as SSH.
- [ ] **SSH tab** in the inspector.
