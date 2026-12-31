# NetMon — live network monitor for our building

A small, self-hosted monitoring system for Cisco switches:

- **Topology map**: drawn automatically from CDP. Broken links turn **red and blink**.
- **Every switch, every port**: description, up/down, VLAN/trunk, speed, live traffic, errors, CDP neighbour, last change.
- **Front-panel view** of each switch (green = up, red blinking = alarm).
- **Live alarms**: a red banner, a sound, and a counter in the browser tab. Optional **email** and **Teams** messages (off by policy, see section 3).
- **SNMPv3 authPriv, read-only** polling, plus **syslog** for alarms within about a second.
- **No secrets in config files**: SNMPv3 keys are loaded at runtime from your secrets database on the internal production server (see [docs/secrets.md](docs/secrets.md)).
- **No data leaves the server by default**: email and Teams exist but are off unless a security exception is approved.
- Event log, alarm acknowledgement ("acknowledged by Mina"), and alarms saved across restarts.

**Also included:**

| Feature | What it gives you |
|---|---|
| **Login** | Users with `admin` (acknowledge, poll) or `viewer` (read only) roles. scrypt password hashes, lock-out after failed logins, HttpOnly/SameSite cookies, CSP. Manage users with `python -m netmon -c config.yaml user add/list/passwd/role/del`. |
| **Find device** | Type an IP, a MAC in any format, a room, or a description, and get the switch, port, VLAN and patch-panel location. Alerts on **new devices** and **devices that moved**. |
| **Switch health** | CPU, memory, temperature, fans, power supplies and PoE budget, with warnings and alarms. |
| **Utilisation & errors** | A warning when an uplink or server port runs above 80%, or when a port's error counters climb (bad cable or SFP). |
| **Traffic graphs** | Click any port for its day / week / month graph (5-minute averages for 7 days, hourly for 90). |
| **PoE** | Watts per port (⚡ on the front panel) and per switch budget. |
| **Patch panels** | Load a CSV (keep it in Excel). Each port shows `PP-F1-A/12 · Room 112`, panels appear on the map, and alarms tell you the room. |
| **Reports** | `/report`: outages, downtime and availability per uplink and switch, the busiest ports and the error ports, for a day, week or month. Prints or saves as PDF. |
| **Compliance** | Best-practice checks per switch: NTP, location and contact, unused ports shut down, descriptions, VLAN 1, errors, software version, uptime. |
| **Mobile page** | `/m`: alarms and switch status, sized for a phone. |
| **VLAN changes** | An event when an access port's VLAN changes. |
| **CRC errors** | A CRC column per port (EtherLike-MIB), plus an alarm when CRC errors keep growing. |
| **Loop and storm detection** | A **Disaster-level alarm** when a port receives a broadcast storm (any port, PC ports too, because a loop on one access port stops the whole floor), when syslog reports a MAC address flapping between two ports, and a warning when spanning tree keeps changing. |
| **Err-disabled ports** | The switch shut a port itself (BPDU guard, port security, storm control, link flap...). Read from CISCO-ERR-DISABLE-MIB, with the reason; syslog `%PM-4-ERR_DISABLE` is a hint. Alarm on uplinks and core ports, event on PC ports. |
| **Speed and duplex** | A warning when an uplink or core port links slower than it normally does (10G → 1G after a re-plug) or runs half duplex. A lower speed that stays for a day becomes the new normal. |
| **Discards** | Dropped packets on uplinks and core ports (ifIn/OutDiscards), with the same "keeps growing" rule as CRC errors: congestion before users complain. |
| **SFP light levels** | Receive and transmit power (dBm) of every optic that reports it, with a warning near the switch's own low limit: a dirty connector or dying SFP is found before the link drops. |
| **Config change detection** | "Configuration changed on OC-F2-SW2 at 10:42 by admin (not saved yet)", read with read-only SNMP (CISCO-CONFIG-MAN-MIB) and syslog `%SYS-5-CONFIG_I`. No write access. Compliance flags switches with unsaved changes. |
| **Maintenance windows** | `/maintenance`: pick switches, a start and a length. Their problems are shown with a MAINTENANCE tag but make no sound and send nothing; a problem still open when the window ends becomes a normal problem. |
| **Traffic baseline** | A warning when an uplink carries far more (or far less) than it usually does at that hour of the week, learned from the hourly history (needs 3 weeks). |
| **Capacity and free ports** | The report shows each uplink's 95th percentile, its 30-day trend and when it would reach 80%, plus access ports not used for 30 days. |
| **Scheduled reports** | The availability report is saved as an HTML file every week (`reports:` in the config); the report page lists them. |
| **HTTPS** | `python -m netmon -c config.yaml cert --host <server-ip>` creates a certificate; set `web.tls_cert` and `web.tls_key` in the config. Login cookies then only travel encrypted. |
| **Command center** | One interface for every page: a sidebar, live status in the top bar, a status strip (switches, uplinks, ports, problems by severity), the CDP topology, an incident stream with acknowledge, and a fleet matrix with every switch's ports and vitals. Click any switch for the inspector (faceplate, vitals, ports, graphs). **Ctrl K** (or **/**) searches switches, pages and devices. |
| **Terminal** | `/terminal`, or **Terminal** on any switch: work on the switch over SSH in the browser, one tab per switch. Admins only, off by default. Everyone signs in with their own switch account. See [Terminal](#terminal). |
| **Information over SSH** | On each switch: port details, inventory and serial numbers, switch log, MAC and ARP tables, spanning tree, port channels and more, read with fixed `show` commands every 6 hours or with **Read now**. Off by default. See [Information over SSH](#information-over-ssh). |
| **Look** | Dark and light themes, a **wall display** mode for NOC screens and TVs (press **W**), works on phones, and your company name, colour and logo (`branding:` in the config). Fonts and icons are bundled, so nothing is loaded from the internet. |

Config backup over SSH is **not included**. It needs a high-privilege account and would store secrets that are in the configuration, so it waits for security approval.

![Command center](docs/img/dashboard.png)
![Switch inspector](docs/img/switch-ports.png)
![Wall display](docs/img/wall-display.png)
![Light theme](docs/img/light-theme.png)

---

## 1. Try it in demo mode (no switches needed)

```bash
git clone https://github.com/Mina914/IT-network.git netmon && cd netmon
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m netmon --demo
```

Open <http://localhost:8080>. The demo simulates 2 core switches and 5 floors with 2 access
switches each. Click **Simulate failure** in the top bar to see an incident, and the bell button to hear alarms.

## 1a. Windows app for the team (installer)

NetMon also comes as a normal Windows program, so teammates don't need Python or Git.

**Get the installer.** Every push to `master` (and every pull request) builds it on GitHub:
open the repository's **Actions** tab, pick the latest **Windows app** run, and download
`NetMon-Windows-<version>` under *Artifacts* (a zip holding `NetMon-Setup-<version>.exe` and a
portable version). When the version number in `netmon/__init__.py` is new, the build on `master` also publishes it as a GitHub release (**Releases** on the repository page). To build
it on your own PC instead: `powershell -ExecutionPolicy Bypass -File packaging\windows\build.ps1`
(needs Python 3.11+, and Inno Setup 6 for the installer).

**Install.** Run `NetMon-Setup-<version>.exe`. It installs for your Windows user only, so no
administrator rights are needed. Windows SmartScreen may warn because the installer is not code-signed:
choose *More info*, then *Run anyway*.

**First start** (Start menu, **NetMon**): a setup window asks for three things.
1. **Your switches.** `config.yaml` opens in Notepad. Remove the `#` in front of the
   example lines under `devices:` and enter your switch names and IPs, then save and close Notepad.
2. **SNMPv3 credentials** (the read-only user on the switches). They are encrypted with Windows
   DPAPI, so only your Windows account on this PC can open them. They are never written in
   plain text, never in `config.yaml`, and copying the file to another PC doesn't work.
3. **Your dashboard login** (admin user).

The browser then opens <http://localhost:8080>. Keep the black NetMon window open, because
closing it stops NetMon. Starting NetMon again while it is running just opens the browser.

Everything that belongs to one PC lives in **`%LOCALAPPDATA%\NetMon`**: `config.yaml`,
`snmp-credentials.dat` and `netmon.db` (history, alarms, users). Upgrading or uninstalling
keeps this folder. The installer contains no IPs, credentials or personal paths, so you can share it freely.

| Start menu item | What it does |
|---|---|
| NetMon | Starts monitoring and opens the dashboard |
| NetMon demo | Simulated building, no switches needed |
| NetMon setup | Runs the first-start setup again |
| NetMon settings (config.yaml) | Opens your settings in Notepad (restart NetMon after saving) |
| NetMon SNMP credentials | Saves new SNMPv3 credentials (`NetMon.exe snmp-credentials list` / `remove`; `--device NAME` for one switch) |
| NetMon settings folder | Opens `%LOCALAPPDATA%\NetMon` |

Other commands work the same as `python -m netmon`, for example `NetMon.exe user add sara --role viewer`.
The installer can also start NetMon when you sign in to Windows.

By default, the dashboard is only reachable from the same PC (`web.host: 127.0.0.1`) and syslog is off,
because switches send syslog to one address. Turn on `syslog.enabled` only on the PC that receives
it. To use the company secrets database instead of the local credentials, set
`secrets.provider: database` as in section 2b.

## 2. Development (mock credentials only)

`config.dev.yaml` uses the built-in **mock** SNMPv3 credentials and a local test agent on
`127.0.0.1` ([docs/dev-snmpd.conf](docs/dev-snmpd.conf)). Never use production credentials
or production switches in development.

```bash
.venv/bin/python -m netmon -c config.dev.yaml
```

## 2b. Production

Install it on the internal production server only.

1. **Configure the switches**: follow [docs/cisco-switch-config.md](docs/cisco-switch-config.md)
   (read-only SNMPv3 authPriv user, syslog, CDP, descriptions).
2. **Store the SNMPv3 credentials** in the secrets database, and give NetMon a read-only
   database account: [docs/secrets.md](docs/secrets.md). The DB driver is installed on the
   server after security review.
3. **Write the config** (no secrets in it, and NetMon refuses any):
   ```bash
   cp config.example.yaml /opt/netmon/config.yaml      # IPs, names, floors, secrets DB host
   ```
4. **Start it as a service** (section 5). If any switch lacks a valid authPriv credential,
   NetMon refuses to start and names the switch.
5. In the dashboard, check that every switch is green and the uplinks appear on the map.

## 3. Email and Teams (off by policy)

These send monitoring data off the server, so they're **disabled** and NetMon refuses to
start with them enabled unless `alerts.security_exception` names an approved exception.
With an exception:

- **Email**: prefer an internal SMTP relay. The password is the `smtp_password` row in `netmon_secrets`.
- **Teams**: create a channel Workflow webhook. The URL is the `teams_webhook` row in `netmon_secrets`.

Test with `curl -X POST http://localhost:8080/api/test-notify`.

## 4. When does it alarm?

| Situation | Dashboard | Email / Teams |
|---|---|---|
| Uplink or switch-to-switch link goes down | 🔴 alarm, banner, sound, red link | ✅ after `notify_delay_seconds` (default 15 s) |
| Any used port of the **core** switch goes down | 🔴 alarm | ✅ |
| CRC / errors increasing on any port | 🟠 warning (count updated, closes after 3 clean polls) | only with `notify_warnings` |
| Port with description `UPLINK / SERVER / AP- / FIREWALL…` goes down | 🔴 alarm only with `alert_on: uplinks` | ✅ |
| Switch stops answering SNMP **and** ping (3 readings) | ⛔ Disaster "Switch DOWN", switch red | ✅ |
| Switch answers ping but not SNMP | 🟠 Average "SNMP not answering (ping OK)" | ✅ |
| Switch rejects the SNMPv3 user/keys | ⛔ "SNMP login rejected" (a credentials problem, not the network) | ✅ |
| Packet loss ≥ 20 % or ping slower than 100 ms (2 checks) | 🟠 warning | only with `notify_warnings` |
| Switch restarted (sysUpTime went back) | event log | ❌ |
| User PC port on an access switch goes up or down | status + event log only | ❌ (set `alert_on: all` to change this) |
| Port shut down by an admin | event log only | ❌ |
| Link flaps and recovers within the delay | event log | ❌ (no spam) |
| Alarm clears | alarm removed | ✅ "RECOVERED" with the outage duration |

### How NetMon makes sure a status is correct

| Reading | How often | What it reads |
|---|---|---|
| Full refresh | every **5 minutes** (`polling.interval_seconds`) | every port, counters, VLAN, CDP, health, PoE |
| Port check | every **30 s** (`polling.status_interval_seconds`) | only `ifAdminStatus` + `ifOperStatus` + uptime (a few packets) |
| Ping | every 60 s (`ping.interval_seconds`) | ICMP loss and reply time |
| Syslog | instant | only a *hint* that triggers an SNMP reading at once |

- **Confirmed, not guessed.** A port only changes state after **2 identical SNMP readings**
  taken 5 s apart (`confirm_polls`, `confirm_delay_seconds`). A port that drops and comes back
  in between is logged as a flap and never alarms. While a change is being confirmed the
  switch card shows "⏳ confirming".
- **Syslog is checked, not trusted.** Syslog is UDP: it can be lost, delayed or forged. A
  `%LINK-3-UPDOWN` message makes NetMon read that switch over SNMP immediately; the alarm is
  raised once SNMP agrees, usually within 5 to 10 seconds, and is marked `[syslog+snmp]`.
- **Nothing missing is shown as "down".** If a walk comes back short, the missing
  `ifOperStatus`/`ifAdminStatus` rows are fetched again with a direct GET. Anything that still
  cannot be read is "unknown" (grey) and never raises an alarm.
- **No old data shown as green.** Every switch shows when it was last *verified*. If no
  reading succeeds for longer than expected, the switch turns grey with "⚠ no fresh reading".
- **Why a switch is red.** Ping + SNMP together say whether the switch is down, only its SNMP
  is not answering (ACL, CPU, SNMP service), or our SNMPv3 credentials were rejected.

To get the same results as before (every change at once), set `polling.confirm_polls: 1`.

- **Unused ports never alarm.** A port that NetMon has never seen up (e.g. `notconnect`, nothing
  plugged in), or whose state could not be read, is shown as plain **Down** with no alarm.
  Alarms are for uplinks and ports with an important description, or (with `alert_on: all`)
  for ports that were really up and then went down.
- **Graphs only show real traffic.** No rate is computed when a counter was missing from a
  reading (it is kept, not treated as 0), after a switch restart, when a counter goes
  backwards, when the port was down in both readings, or when the rate would be faster than
  the port. The same rules apply to error and CRC alarms.

### Dependencies: one root cause, one alarm

Like Zabbix trigger dependencies, but learned from CDP instead of configured by hand. NetMon
walks the learned links outwards from the `core` switches, so it knows which switch each
switch hangs from. When a switch stops answering because **every** path to the core is
broken (the switch above it is down, or that switch's port towards it is down), it gets an
**Information** problem "unreachable behind F1-DIST is down" instead of its own Disaster, and
no email/Teams message. Only the real cause alarms. A switch with a second working uplink is
never hidden. When the upstream switch comes back, NetMon reads the switches behind it at
once. A switch behind it keeps its Information problem until fresh readings *after* the path
came back also fail (the normal failure threshold), so a switch that simply needed a few
seconds never shows a 0-second Disaster.

**Never-used ports.** A port that is important only because of its description (e.g.
`TRUNK-PORT`) does not alarm while it is down and has carried no traffic at all since the switch
started (0 octets in and out, like `notconnect` / "Last input never" on the CLI). It shows as
"Down (never used)". Learned uplinks, ports with a CDP neighbour, and ports NetMon has seen up
still alarm; if the counters cannot be read, NetMon keeps alarming rather than guess.

**One cable, one alarm.** When both ends of a learned link report down (e.g. `F1-SW1 Te1/1/1`
and `CORE Te1/0/1`), NetMon opens a single problem "Link down: F1-SW1 Te1/1/1 ⇄ CORE Te1/0/1"
and attaches the other end to it. The problem closes only when no end of the link is down.

**Other rules:** "Errors increasing" shows the errors of the last poll and the total since the
problem started, and closes after 3 clean polls. The availability report counts only the time
NetMon was actually monitoring (it says so when that is shorter than the requested period).
"New device" alerts are quiet for the first `inventory.learning_hours` (default 24) while
NetMon learns the MAC addresses that are already there.

### MAC addresses on every switch (Cisco per-VLAN tables)

Cisco keeps one MAC table per VLAN. Over SNMPv3 NetMon reads each active VLAN in the context
`vlan-<id>`, which the switch only allows when the SNMP group permits those contexts. If
**Find device → Devices per switch** shows *Partial* or *Failed* for a switch (typically the
Catalyst 9000s), add this once on that switch (read-only, same group/view you already use):

```
snmp-server group <your-group> v3 priv read <your-view> context vlan- match prefix
```

MACs are shown on the access port they are plugged into: uplinks, trunks and links to other
monitored switches are skipped, but a port with an IP phone (CDP neighbour) still counts, so
the PC behind the phone is found. IP addresses come from the core switch ARP table.

### Terminal

Off by default. To use it, set this in `config.yaml` and restart NetMon:

```yaml
ssh:
  terminal: true
```

- **Who:** signed-in NetMon **admins**, only to switches listed in `config.yaml`. NetMon refuses a terminal
  over plain HTTP from another PC: use the browser on the NetMon PC, or turn on HTTPS.
- **Your own account:** each terminal asks for your switch user name and password. NetMon uses them for one
  login and forgets them unless you save them, so the switch's own logs show who made a change. A wrong password is tried once.
- **Saving your sign-in:** under *Next time*, choose *Save for all switches* or only this one. The terminal then
  opens without asking. It belongs to your NetMon user only, is encrypted with Windows DPAPI in NetMon's
  database, and is never sent back to the browser. **Forget** removes it, and so does changing or removing your
  NetMon user or password. Anyone at your unlocked, signed-in browser can then open a switch: sign out when you leave.
  Saving is offered only when NetMon runs on Windows.
- **Configure a port:** open a switch, choose a port, then **Configure port**. After sign-in you are already in that
  port's configuration. Choose a VLAN and press **Change VLAN**, then **Save on the switch**. NetMon types the
  commands in your own session, where you see them. Uplinks and trunks have no quick VLAN change. The account needs
  configuration rights; if it starts without them, type `enable` first.
- **What is recorded:** who opened a terminal, to which switch, from where and for how long (event log).
  What you type and see is **not** recorded, because it can contain passwords.
- **The switch's identity:** the first connection shows the SSH key fingerprint to accept. If a switch later
  shows another key, NetMon stops before sending your password and asks an admin.
- **It closes** after 15 minutes without typing, when you sign out of NetMon, or when you close the page.
- **Keys:** **Ctrl Shift 6** (or the Break button) stops a running ping or name lookup. Ctrl C copies when
  text is selected, and Ctrl V pastes.
- **Old switches** that only offer SHA-1 key exchange, CBC ciphers or `ssh-rsa` need `ssh_legacy: true` on
  their line under `devices:`. NetMon says so when that is the reason.

The switch needs SSH on, and its VTY access list must allow the NetMon PC:
[docs/cisco-switch-config.md](docs/cisco-switch-config.md).

### Information over SSH

SNMP comes first for statuses and alarms. SSH adds the text an engineer would look at, and fills
**Find device** with the MAC and ARP tables of switches SNMP cannot read. This text never raises or clears an alarm.

1. Create a **read-only account** on the switches ([docs/cisco-switch-config.md](docs/cisco-switch-config.md), section 5).
2. Save it on the NetMon PC: `python -m netmon -c config.yaml ssh-credentials` (or `NetMon.exe ssh-credentials`;
   add `--device NAME` for one switch). It is encrypted with Windows DPAPI. With the secrets database, use the
   table in [docs/secrets.md](docs/secrets.md) instead.
3. Set `ssh.collect: true` in `config.yaml` and restart NetMon.
4. Open a switch, then **Information over SSH**, and accept its SSH key once.

NetMon can only send the `show` commands listed in `netmon/sshcollect.py`. It does not read the
configuration (`show running-config`), because that holds secrets. A rejected login is not repeated by the
schedule, and after two switches reject the account it is not tried on the others, so it is not locked out.
After you correct the account, restart NetMon and press **Read now**. Only admins see the output.

#### When SNMP does not answer

With `ssh.collect: true`, NetMon reads the same information over SSH as soon as a switch misses
`polling.fail_threshold` SNMP answers (or rejects the SNMP login): port states, descriptions, VLANs, speed,
traffic, errors and CRC, CDP neighbours, PoE, CPU, memory, temperature, fans, power supplies, fibre receive
level, and the MAC and ARP tables. Statuses and alarms then work as usual, with these differences:

- The switch shows **over SSH**, and one warning says that its SNMP needs attention.
- It is read every 2 minutes (`ssh.fallback_seconds`) instead of the 30-second light check. Every reading is one
  sign-in in the switch's log. SNMP is tried first each time and is used again as soon as it answers.
- Spanning tree change counts, "configuration changed" and contact/location come only from SNMP.
- The SSH key of each switch must be accepted once. If neither SNMP nor SSH answers, the switch is down.
- Cisco IOS and IOS XE only. `ssh.fallback: false` turns it off.

### Verify: proof that NetMon shows the truth

**`/verify`** re-reads every switch on its own, with a separate SNMP session (no state shared
with the poller) and a ping. Then it compares the reading with what NetMon shows and alarms:

| Difference | Meaning |
|---|---|
| **False alarm** | NetMon alarms on a port or switch that is actually fine |
| **Missed problem** | an important port or the switch is down, but NetMon shows it OK |
| **Other difference** | any other port whose shown state is not the real one |
| **Missed restart** | the switch restarted but NetMon still shows the old uptime |
| Being confirmed | a change NetMon has already seen and is still confirming (not an error) |

A difference only counts if a second reading a few seconds later agrees, so a port that
changes while it is checked is shown as "changed while checking", not as a NetMon mistake.
Every real difference is written to the event log and makes NetMon read that switch again.
The page shows the accuracy (items that match / items checked), the last verified time of
every switch, and a **Verify now** button (admins). It also runs by itself every 15 minutes
(`verify.interval_seconds`). It is read-only: only `ifAdminStatus`, `ifOperStatus`,
`sysUpTime` and ping.

For a later comparison with Zabbix (or another tool), `netmon/verify.py` has a hook
(`Verifier.external`) for a read-only source. Nothing is configured by default, and no data
leaves the server.

### Problems and Latest data (Zabbix-style)

- **`/problems`**: every problem with a Zabbix-style severity (Disaster, High, Average,
  Warning, Information), counts per severity, start and recovery time, duration and
  acknowledgement. Filter by active / last 24 h / 7 / 30 days, minimum severity and switch.
- **`/latest`**: the last value of every item (availability, ping, uptime, CPU, memory,
  temperatures, fans, PSUs, PoE, every port's status, traffic, utilisation and errors), with
  the time it was read. Stale values are marked ⚠. Traffic and ping have a 24 h graph.

Severity: switch down = Disaster; uplink / important port down, critical temperature, fan or
PSU = High; SNMP-only outage, packet loss, environment warnings = Average; CPU, memory,
utilisation, errors, PoE, slow ping = Warning.

## 4a. VLAN and static IP reference (/vlans)

The **VLANs** page lists every VLAN (ID, department, network, mask, usable hosts, first usable,
gateway, broadcast) and the devices with a fixed IP. Mask, hosts, first/last and broadcast are
worked out from the network address. Admins add, edit (click a row) and delete; viewers only read.
The lists live in NetMon's database.

Rows that look wrong are kept as typed and flagged: no network address (the subnet that the
gateway and mask point at is shown with a `?` as a hint only), a network without `/prefix`
(prefix taken from the mask), a mask that does not match, a gateway outside the subnet, a VLAN ID
listed twice, overlapping subnets, a static IP outside every VLAN.

The company VLAN list is **not** part of the code or the installer. Load it with **Import CSV**,
or put `vlans.csv` / `static-ips.csv` next to `config.yaml`: they are loaded once, on the first
start with an empty list. Both names are in `.gitignore`. Columns:

    vlan_id,name,cidr,mask,gateway,mark,notes      (mark: green | red | amber | blue)
    ip,device,notes

**Export CSV** gives the current list back (opens in Excel).

## 5. Run it as a service (Ubuntu/Debian server or VM)

```bash
sudo useradd -r -s /usr/sbin/nologin netmon
sudo mkdir -p /opt/netmon /etc/netmon && sudo cp -r . /opt/netmon && cd /opt/netmon
sudo python3 -m venv .venv && sudo .venv/bin/pip install -r requirements.txt
# security team: install the reviewed DB driver into .venv and create
# /etc/netmon/credentials/db-password (root, 0600). See docs/secrets.md
sudo chown -R netmon: /opt/netmon
sudo cp deploy/netmon.service /etc/systemd/system/ && sudo systemctl enable --now netmon
journalctl -u netmon -f
```

A small VM (1 vCPU, 1 GB RAM) handles 12 switches easily. The dashboard has **no login yet**,
so only expose port 8080 to the IT/management network.

## 6. Project layout

```
netmon/
  config.py      loads config.yaml (refuses any secret in it)
  credentials.py runtime secrets: authPriv policy, mock (dev), database and windows (DPAPI) providers
  desktop/       Windows app launcher: per-PC settings folder, first-start setup, opens the browser
  snmp.py        read-only SNMPv3 authPriv poller: IF-MIB, Cisco VLAN/trunk MIBs, CDP
  ping.py        ICMP availability (system ping command, no shell)
  ops.py         Problems (severity levels) and Latest data views
  verify.py      independent re-reading of every switch to check what NetMon shows
  syslog.py      parses %LINK-3-UPDOWN / %LINEPROTO-5-UPDOWN for instant alarms
  monitor.py     state, topology learning, alarm rules
  notify.py      email + Teams (Adaptive Card)
  db.py          SQLite: events, alarms, learned links
  simulator.py   demo building
  app.py         web server, REST API, WebSocket live updates
  static/        web interface: ui.css (design system), shell.js (sidebar, top bar, Ctrl K search),
                 command.css + app.js (command center), ops.* (Problems / Latest data / Verify),
                 fonts/ (Host Grotesk, Atkinson Hyperlegible Mono; SIL OFL), vis-network bundled for offline use
tests/           python -m pytest
docs/            Cisco config guide, screenshots
deploy/          hardened systemd service (database password via LoadCredential)
packaging/windows/  PyInstaller recipe, Inno Setup installer, build.ps1 (CI: .github/workflows/windows-app.yml)
```

REST API: `GET /api/state`, `GET /api/problems?status=active|all&hours=24&min_level=warning&device=`,
`GET /api/latest?device=`, `GET /api/verify`, `POST /api/verify?device=` (admin), `GET /api/devices/{name}`, `POST /api/devices/{name}/poll`,
`GET /api/events`, `GET /api/alarms?history=true`, `POST /api/alarms/{id}/ack`,
`DELETE /api/links/{id}` (remove a link from the map after re-cabling), `POST /api/test-notify`.

## 7. Ideas for next versions

- Login (local users or Active Directory/LDAP)
- Traffic graphs per port (history) and high-utilisation / error-rate alarms
- CPU, memory, temperature, PoE and power-supply / fan alarms
- MAC/ARP lookup ("which port is this PC on?")
- Nightly config backups (via SSH)
