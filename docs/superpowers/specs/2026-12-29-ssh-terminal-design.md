# SSH collection and web terminal: design

Status: approved by the owner on 2026-12-29 and built.

## Intent

The owner asked for SSH access to the switches, all switch information read over SSH, and
terminals inside NetMon to open a switch and change its configuration directly.

Today NetMon reads everything over read-only SNMPv3 and has no SSH. Its rules say it never writes to a
device. The terminal is a deliberate exception that the owner asked for: **a person** can change a
switch from it; **NetMon itself** still never does.

## Approaches

| | What it means | Trade-off |
|---|---|---|
| **A. SSH beside SNMP (recommended)** | SNMP keeps doing status and alarms. SSH adds what SNMP cannot give, and covers a switch SNMP cannot reach. Terminal for changes. | Two ways to read a switch, clearly labelled |
| B. SSH replaces SNMP | Everything comes from parsing `show` output | A VTY login on every switch every 30 s, text formats that differ per IOS version, less accurate alarms, and a rewrite of what works now |
| C. Terminal only | No SSH collection | Smallest, but does not give the information that was asked for |

## Part 1: information over SSH

- New `netmon/sshcollect.py`, using a **separate read-only switch account** for NetMon.
- Fixed command list in the code, `show` commands only. No API accepts a command. A test checks that
  every command starts with `show ` or is `terminal length 0` / `terminal width 0`.
- Collected: `version`, `inventory`, `interfaces status`, `interfaces`, `ip interface brief`,
  `vlan brief`, `interfaces trunk`, `cdp neighbors detail`, `mac address-table`, `ip arp`,
  `spanning-tree summary`, `etherchannel summary`, `power inline`, `environment all`,
  `processes cpu`, `logging`. A command that a model does not support is shown as "not supported".
- `show running-config` is **not** collected: it needs a higher privilege and holds secrets.
- Runs when an admin presses **Read over SSH**, and every 6 hours. One session per switch, at most 3
  switches at a time, and never retried after a rejected login (so the account is not locked out).
- Shown in a new **SSH** tab of the switch inspector: raw output, search, and the time it was read.
  MAC and ARP rows also feed Find device, marked as read over SSH.
- SSH results never raise or clear an alarm. The alarm policy does not change.

## Part 2: terminal

- **Open terminal** on each switch and a `/terminal` page with one tab per switch.
- Admin role only. The switch must be in `config.yaml`; no free host field, so NetMon cannot be used
  to reach other machines.
- **Each person types their own switch username and password** when opening a terminal. It is held in
  memory for the login only: never saved, logged or shared, and never the collector account. The
  switch and its AAA logs then show who made the change.
- NetMon records who opened a terminal, to which switch, from where, and for how long. It does
  **not** record what was typed or shown, because that can contain passwords.
- Closes after 15 idle minutes, on logout, and when the tab closes. Limits: 4 per user, 10 in total.
- Off by default (`ssh.terminal: false`). When on, NetMon refuses a terminal unless dashboard login
  is enabled and the browser is on the same PC or using HTTPS.
- The existing WebSocket origin and session checks apply, with a one-time ticket per terminal.

## Shared safety

- **Host keys**: the first connection shows the switch's fingerprint and an admin accepts it. A
  changed key blocks SSH to that switch until an admin accepts the new one.
- **Old switches**: modern algorithms by default. SHA-1 key exchange, CBC ciphers and `ssh-rsa` are
  enabled per switch with `ssh_legacy: true`, never for all of them silently.
- **Collector password**: same stores as the SNMPv3 keys: Windows DPAPI (`NetMon.exe ssh-credentials`)
  or the secrets database. Never in `config.yaml`. NetMon still starts when it is missing; only SSH
  collection stays off.
- The demo uses a fake switch, so no SSH leaves the PC.

## New dependencies

- `asyncssh` (EPL-2.0 or GPL-2.0+), Python, built on `cryptography`, which NetMon already uses.
- `@xterm/xterm` and its fit addon (MIT), copied into `netmon/static/vendor/`. No CDN.

## Needed on the switches (done by the owner)

SSH version 2, a low-privilege user for the collector, and the NetMon PC allowed in the VTY
access list. The steps go into `docs/cisco-switch-config.md`. The PC needs a fixed IP, as for SNMP.

## Rule change in CLAUDE.md

"Never write to a device" becomes: "NetMon's own code never writes to a device: SNMP and SSH
collection are read-only. The only exception is the web terminal, where a signed-in admin types
commands with their own switch account." Claude still never opens it on a production switch.

## Not included

Config backup, pushing one command to many switches, saved command macros, Telnet.

## Testing

Tests first, against a local fake SSH switch: command list, login failure without retry, changed
host key, roles, origin, ticket reuse, idle timeout, limits, and no password in logs, database or API.
Then the pages in a real browser with the demo.

## Delivery

Two pull requests, each merged only after the owner approves: (1) SSH core and terminal, (2) SSH
collection and the SSH tab.

## Change on 2026-12-29: saved sign-ins

The owner asked to save the SSH user name and password for each user. This replaces "never saved" in part 2.

- Per NetMon user, for all switches or for one (one switch wins). Opt-in at sign-in, saved only after the
  switch accepted it, listed and removable on the page.
- Encrypted with Windows DPAPI in NetMon's database, with the owner and switch inside the encrypted part.
  Not offered where DPAPI does not exist.
- Never returned to the browser. Removed when the NetMon user is removed or their password changes.
- Other ways considered: one file per user (no gain over the database), and a key from the NetMon password
  (safer against other people on the PC, but lost at every restart and password change).

## Change on 2026-12-29: SSH takes over when SNMP is down

The owner asked that NetMon gets the same information over SSH when it sees SNMP is not answering. This
replaces "SNMP stays the source of statuses and alarms" with "SNMP first, SSH while SNMP is silent".

- Starts after `fail_threshold` failed SNMP readings, ends with the first good one. Same confirmation
  (`confirm_polls`) and alarm rules; one warning per switch that SNMP is not answering.
- `netmon/sshparse.py` turns fixed `show` commands into the SNMP reading. What cannot be read is left out.
- Ports are matched by name, and counters of the two sources are never compared with each other.
- An unproven account is tried on one switch at a time and dropped after two rejections.
- Other ways considered: one SSH session kept open per switch (faster, but holds a VTY line of every switch all
  day), and SSH only from the 6-hour collection (no new code, but statuses hours old).
