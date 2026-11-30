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
| **HTTPS** | `python -m netmon -c config.yaml cert --host <server-ip>` creates a certificate; set `web.tls_cert` and `web.tls_key` in the config. Login cookies then only travel encrypted. |
| **Command center** | One interface for every page: a sidebar, live status in the top bar, a status strip (switches, uplinks, ports, problems by severity), the CDP topology, an incident stream with acknowledge, and a fleet matrix with every switch's ports and vitals. Click any switch for the inspector (faceplate, vitals, ports, graphs). **Ctrl K** (or **/**) searches switches, pages and devices. |
| **Look** | Dark and light themes, a **wall display** mode for NOC screens and TVs (press **W**), works on phones, and your company name, colour and logo (`branding:` in the config). Fonts and icons are bundled, so nothing is loaded from the internet. |

Config backup over SSH is **not included**. It needs write-level access and a new dependency, so it waits for security approval.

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

### Service desk: Jitbit tickets (read-only)

NetMon can read your Jitbit Helpdesk tickets and put them next to the network problems.
It only sends **GET** requests: it never creates, changes, assigns or closes a ticket.

- **`/tickets`** (sidebar: Sources, Service desk): tickets sorted into network and other issues,
  where the user is (switch and port, or floor), and the network problem that was active at
  that time and place. Below them: **recurring issues** by topic, switch port, floor, user and
  category. Subjects in Arabic are shown right to left.
- **Network tickets** are found with English and Arabic keywords, Iraqi dialect included
  ("ماكو نت", "النت ثكيل", "انقطاع الشبكة", "Wi-Fi keeps disconnecting", ...), and with the
  Jitbit category (`network_categories`). A "network printer" ticket is not a network ticket.
- **Where the user is**, best evidence first: a MAC or IP address in the ticket (looked up in
  NetMon's MAC/ARP tables, so you get the exact switch port), a switch name, the submitter's
  last IP in Jitbit, your `locations` list, "floor 2" / "الطابق الثاني" in the text, or the
  user's Jitbit Location.
- **Linked to a problem** when the problem was active from 60 minutes before to 30 minutes after
  the ticket was opened, and on the user's port, switch or uplink, or on their floor. A core
  switch problem affects every floor. A PC port going down never explains another user's ticket.
- **Ticket spike alarm** (Average): 4 or more network tickets from one floor, or 8 from
  anywhere, within 30 minutes. The message names the likely cause, for example
  "Ticket spike: 5 network tickets from floor 2 in 30 min (likely cause: Link down: ...)".
  It closes by itself when the rate drops.
- On the command center, an incident shows "3 tickets from affected users", and Data sources
  shows the open network tickets.

**Connect it** (on the computer that runs NetMon):

1. In Jitbit, sign in with a technician account, open your profile and copy the **API token**.
   A technician (or admin) token is needed to read every ticket and the users' Location / IP.
   The token stops working when that account's password changes.
2. Save the token, alone on one line, in a text file that only your Windows user can read,
   for example `C:\Users\<you>\netmon\jitbit-token.txt`. Don't put it in `config.yaml`
   (NetMon refuses to start if you do), don't commit it, and don't send it in chat or email.
   In production you can instead add it to the secrets database as `jitbit_token`
   (see docs/secrets.md).
3. Add to `config.yaml` and restart NetMon:

```yaml
jitbit:
  enabled: true
  url: https://helpdesk.company.local/helpdesk     # your Jitbit address, without /api
  token_file: C:\Users\<you>\netmon\jitbit-token.txt
  # ca_bundle: C:\Users\<you>\netmon\company-root-ca.pem   # only if the certificate is not trusted
  # network_categories: ["Network", "الشبكة"]
  # locations:                                     # optional: Jitbit Location / department -> floor or switch
  #   - { match: "Finance", floor: 3 }
  #   - { match: "Reception", switch: OC-F0-SW1 }
```

If the helpdesk's HTTPS certificate is issued by your company CA (or rewritten by Fortinet),
export that root CA as a .pem/.crt file and set `ca_bundle`. NetMon never turns certificate
checking off. Plain `http://` is refused unless you set `allow_http: true`, because the token
would travel unencrypted. Other settings (defaults): `poll_interval_seconds: 300`,
`lookback_days: 14`, `max_requests_per_minute: 30` (Jitbit allows 90), `timeout_seconds: 15`,
`max_details_per_poll: 40`, `fetch_user_info: true`, `correlate_before_minutes: 60`,
`correlate_after_minutes: 30`, `recurring_days: 7`, `recurring_min_count: 3`,
`spike: {window_minutes: 30, floor_threshold: 4, total_threshold: 8}`.

Demo mode (`--demo`) shows synthetic tickets only: users of a floor open "no internet" tickets
a few minutes after its uplink fails. A real configuration never shows synthetic tickets.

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
  credentials.py runtime secrets: authPriv policy, mock (dev) + database (prod) providers
  snmp.py        read-only SNMPv3 authPriv poller: IF-MIB, Cisco VLAN/trunk MIBs, CDP
  ping.py        ICMP availability (system ping command, no shell)
  ops.py         Problems (severity levels) and Latest data views
  verify.py      independent re-reading of every switch to check what NetMon shows
  syslog.py      parses %LINK-3-UPDOWN / %LINEPROTO-5-UPDOWN for instant alarms
  monitor.py     state, topology learning, alarm rules
  servicedesk.py read-only Jitbit tickets: AR/EN classification, location, links to problems, spikes
  notify.py      email + Teams (Adaptive Card)
  db.py          SQLite: events, alarms, learned links
  simulator.py   demo building
  app.py         web server, REST API, WebSocket live updates
  static/        web interface: ui.css (design system), shell.js (sidebar, top bar, Ctrl K search),
                 command.css + app.js (command center), ops.* (Problems / Latest data / Verify),
                 tickets.* (Service desk),
                 fonts/ (Geist, SIL OFL), vis-network bundled for offline use
tests/           python -m pytest
docs/            Cisco config guide, screenshots
deploy/          hardened systemd service (database password via LoadCredential)
```

REST API: `GET /api/state`, `GET /api/problems?status=active|all&hours=24&min_level=warning&device=`,
`GET /api/latest?device=`, `GET /api/verify`, `POST /api/verify?device=` (admin), `GET /api/devices/{name}`, `POST /api/devices/{name}/poll`,
`GET /api/events`, `GET /api/alarms?history=true`, `POST /api/alarms/{id}/ack`,
`DELETE /api/links/{id}` (remove a link from the map after re-cabling), `POST /api/test-notify`,
`GET /api/servicedesk/summary`, `GET /api/servicedesk/tickets?hours=24&network=1&open=true&floor=&q=&linked=true`,
`GET /api/servicedesk/recurring?days=7`, `GET /api/servicedesk/alarm/{id}`, `POST /api/servicedesk/sync` (admin).

## 7. Ideas for next versions

- Login (local users or Active Directory/LDAP)
- Traffic graphs per port (history) and high-utilisation / error-rate alarms
- CPU, memory, temperature, PoE and power-supply / fan alarms
- MAC/ARP lookup ("which port is this PC on?")
- Nightly config backups (via SSH)
