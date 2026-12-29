"""The monitoring engine.

Keeps the live state of every switch and port, learns the topology from
CDP neighbours, decides when something deserves an alarm, and pushes every
change to the web dashboard.

Data arrives from three places:
  * SNMP polling (full snapshot of a switch every N seconds)
  * syslog %LINK-3-UPDOWN messages (instant, a single port)
  * the demo simulator (same shapes as the two above)
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import asdict, dataclass, field

from .config import Config, Device
from .db import Database

log = logging.getLogger("netmon.monitor")

_ABBR = [
    ("TwentyFiveGigE", "Twe"), ("TenGigabitEthernet", "Te"), ("TwoGigabitEthernet", "Tw"),
    ("FiveGigabitEthernet", "Fi"), ("FortyGigabitEthernet", "Fo"), ("HundredGigE", "Hu"),
    ("AppGigabitEthernet", "Ap"), ("GigabitEthernet", "Gi"), ("FastEthernet", "Fa"),
    ("Port-channel", "Po"), ("Ethernet", "Eth"),
]


def short_ifname(name: str) -> str:
    """GigabitEthernet1/0/5 -> Gi1/0/5 (the form Cisco uses for ifName)."""
    name = name.strip()
    for long, short in _ABBR:
        if name.startswith(long):
            return short + name[len(long):]
    return name


def short_hostname(device_id: str) -> str:
    """CDP device-id 'F1-SW1.corp.local' or 'N9K(FDO123)' -> 'f1-sw1' / 'n9k'."""
    return device_id.split("(")[0].split(".")[0].strip().lower()


@dataclass
class Port:
    ifindex: int
    name: str                 # short name, e.g. Gi1/0/5
    descr: str = ""           # ifDescr, e.g. GigabitEthernet1/0/5
    alias: str = ""           # the 'description' configured on the port
    admin: str = "up"         # up | down
    oper: str = "down"        # up | down | ...
    speed: int = 0            # Mbps
    vlan: int | None = None
    trunk: bool = False
    in_errors: int = 0
    out_errors: int = 0
    crc: int = 0                     # FCS/CRC errors (EtherLike-MIB), since the switch booted
    in_octets: int = 0
    out_octets: int = 0
    in_bps: float = 0.0
    out_bps: float = 0.0
    last_change: float | None = None
    neighbor: dict | None = None     # {"device", "port", "platform"} from CDP
    util: float | None = None        # % of link speed (max of in/out)
    poe_w: float | None = None       # PoE watts delivered on this port
    patch: dict | None = None        # {"panel", "panel_port", "location"} from the patch panel CSV
    missing: tuple = ()              # counters the switch did not return in this reading
    counters_ok: bool = True         # False: no trustworthy rate can be computed from this reading
    seen_up: bool = False            # NetMon has seen this port up (it is a port people really use)
    in_discards: int | None = None   # ifIn/OutDiscards since boot (None: the switch did not return it)
    out_discards: int | None = None
    in_bcast: int | None = None      # broadcast packets received since boot
    bcast_pps: float | None = None   # broadcast packets/s over the last full refresh
    duplex: str | None = None        # full | half | None (unknown)
    errdisable: str | None = None    # cause when the switch err-disabled the port, e.g. "bpduguard"
    usual_speed: int = 0             # the speed this port normally links at (Mbps), learned
    rx_dbm: float | None = None      # SFP receive light level
    tx_dbm: float | None = None      # SFP transmit light level
    rx_low_dbm: float | None = None  # the switch's low warning limit for rx (None: config default)


@dataclass
class DeviceState:
    cfg: Device
    reachable: bool | None = None
    fail_count: int = 0
    last_poll: float | None = None             # last successful FULL refresh
    last_status: float | None = None           # last successful reading of any kind (full or light)
    last_error: str = ""
    error_kind: str = ""                       # timeout | auth | snmp (ping OK) | error
    ping: dict | None = None                   # {"loss", "rtt", "ts", "received", "sent"}
    path_restored: bool = False                # its upstream came back: wait for fresh readings
    sysname: str = ""
    sysdescr: str = ""
    uptime: int = 0                  # seconds
    ports: dict[int, Port] = field(default_factory=dict)
    health: dict = field(default_factory=dict)   # cpu, mem_pct, temps, fans, psus
    poe: dict | None = None                      # {"budget_w", "used_w"}
    info: dict = field(default_factory=dict)     # contact, location, ntp
    stp: dict | None = None                      # {"changes", "since_s"} spanning tree (BRIDGE-MIB)
    config: dict | None = None                   # last config change: {"changed_ts", "by", "unsaved", ...}
    loop_ts: float = 0.0                         # last MAC-flap (loop) message from syslog
    source: str = "snmp"                         # where the shown reading came from: snmp | ssh
    snmp_error: str = ""                         # why SNMP is not used while source is ssh
    ssh_note: str = ""                           # why SSH could not take over (sshcollect codes)

    def port_by_name(self, name: str) -> Port | None:
        name = short_ifname(name)
        for p in self.ports.values():
            if p.name == name or short_ifname(p.descr) == name:
                return p
        return None


def _is_up(oper: str) -> bool:
    return oper == "up"


# ifOperStatus values that really mean "the link is down". "unknown", "testing" and
# "dormant" are NOT treated as down, so a value we could not read never raises an alarm.
DOWN_STATES = {"down", "lowerLayerDown", "notPresent"}


def _is_down(oper: str) -> bool:
    return oper in DOWN_STATES


SSH_IFINDEX = 1_000_000_000         # own port ids for a switch SNMP has never read
SYSUPTIME_WRAP = 2 ** 32 // 100      # sysUpTime (TimeTicks) wraps after ~497 days
ERR_CLEAN_POLLS = 3                  # clean full refreshes before an "errors increasing" problem closes
LOOP_CLEAR_SECONDS = 900             # a loop problem closes after 15 min without MAC flapping
BOOT_CONFIG_SECONDS = 300            # config "changes" in the first 5 min after boot are the boot load
SPEED_ACCEPT_SECONDS = 86400         # a lower speed that stays for a day becomes the new normal


class Monitor:
    def __init__(self, cfg: Config, db: Database, notifier):
        self.cfg = cfg
        self.db = db
        self.notifier = notifier
        self.devices: dict[str, DeviceState] = {}
        self.active: dict[str, dict] = {a["key"]: a for a in db.active_alarms()}
        self._listeners: set[asyncio.Queue] = set()
        self._critical_re = re.compile(cfg.alerts.critical_description_regex) \
            if cfg.alerts.critical_description_regex else None
        self.poll_request = lambda name: None      # set by the scheduler
        self.confirm_request = lambda name: None   # re-read a switch after confirm_delay (scheduler)
        # port changes seen but not yet confirmed: "dev|ifindex" -> {admin, oper, count, since, source}
        self._pending: dict[str, dict] = {}
        # far end of a link whose near end already has the alarm: "dev|port" -> primary alarm key
        self._aliases: dict[str, str] = {}
        self._tasks: set[asyncio.Task] = set()
        self.history = None                        # history.History
        self.panels = None                         # patchpanels.PatchPanels
        self._over: dict[str, int] = {}            # consecutive polls above a threshold
        self._clean: dict[str, int] = {}           # consecutive clean polls (errors)
        self._err_total: dict[str, int] = {}       # errors counted since an "errors increasing" problem opened
        self._errdis_hint: dict[str, str] = {}     # "dev|port" -> err-disable cause from syslog
        self._config_by: dict[str, str] = {}       # device -> who changed the config (syslog CONFIG_I)
        self._speed_low_since: dict[str, float] = {}
        self._maint: list[dict] = []               # maintenance windows (see maintenance_refresh)
        self.maintenance_refresh()

    def add_device(self, dev: Device):
        self.devices[dev.name] = DeviceState(cfg=dev)

    # ------------------------------------------------------------------ pub/sub
    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=2000)
        self._listeners.add(q)
        return q

    def unsubscribe(self, q):
        self._listeners.discard(q)

    def _publish(self, msg: dict):
        for q in list(self._listeners):
            try:
                q.put_nowait(msg)
            except asyncio.QueueFull:
                self._listeners.discard(q)

    def _publish_device(self, dev: DeviceState):
        self._publish({"type": "device", "data": self.device_dict(dev)})
        self._publish({"type": "links", "data": self.links()})

    def _event(self, severity, device, port, message):
        ev = self.db.add_event(severity, device, port, message)
        log.info("[%s] %s %s %s", severity, device, port or "", message)
        self._publish({"type": "event", "data": ev})

    def _spawn(self, coro):
        t = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

    # ------------------------------------------------------------------ topology
    def _known_device_for(self, neighbor_id: str) -> str | None:
        want = short_hostname(neighbor_id)
        for d in self.devices.values():
            if want in (d.cfg.name.lower(), short_hostname(d.sysname or "")):
                return d.cfg.name
        return None

    def _link_ports(self) -> set[tuple[str, str]]:
        s = set()
        for l in self.db.links():
            s.add((l["a_device"], l["a_port"]))
            s.add((l["b_device"], l["b_port"]))
        return s

    def links(self) -> list[dict]:
        out = []
        for l in self.db.links():
            ends = []
            for dname, pname in ((l["a_device"], l["a_port"]), (l["b_device"], l["b_port"])):
                d = self.devices.get(dname)
                p = d.port_by_name(pname) if d else None
                ends.append((d, p))
            states = []
            speed = 0
            for d, p in ends:
                if d is not None and d.reachable is False:
                    states.append("down")
                elif p is not None:
                    states.append("up" if _is_up(p.oper) else "down" if _is_down(p.oper) else "unknown")
                    speed = max(speed, p.speed)
                else:
                    states.append("unknown")
            status = "down" if "down" in states else ("up" if "up" in states else "unknown")
            out.append({**l, "status": status, "speed": speed})
        return out

    def _learn_links(self, dev: DeviceState):
        changed = False
        for p in dev.ports.values():
            if not p.neighbor:
                continue
            other = self._known_device_for(p.neighbor.get("device", ""))
            if other and other != dev.cfg.name:
                if self.db.upsert_link(dev.cfg.name, p.name, other, short_ifname(p.neighbor.get("port", ""))):
                    changed = True
                    self._event("info", dev.cfg.name, p.name,
                                f"New link discovered: {dev.cfg.name} {p.name} <-> {other} {short_ifname(p.neighbor.get('port', ''))}")
        return changed

    # ------------------------------------------------------------------ alarm rules
    def core_names(self) -> set[str]:
        """The core switch(es): alerts.core_switches, else devices with role: core, else
        auto-detected as the switch with the most learned switch-to-switch links (CDP hub)."""
        configured = [n for n in (self.cfg.alerts.core_switches or []) if n in self.devices]
        if configured:
            return set(configured)
        by_role = {n for n, s in self.devices.items() if s.cfg.role == "core"}
        if by_role:
            return by_role
        count: dict[str, int] = {}
        for l in self.db.links():
            for d in (l["a_device"], l["b_device"]):
                count[d] = count.get(d, 0) + 1
        count = {d: c for d, c in count.items() if d in self.devices}
        if not count:
            return set()
        best = max(count.values())
        top = [d for d, c in count.items() if c == best]
        return set(top) if best >= 2 and len(top) == 1 else set()

    def _is_critical(self, dev: DeviceState, p: Port, link_ports=None, use_all=True, cores=None) -> bool:
        """use_all=False ignores alert_on: all, i.e. only real uplinks / important ports."""
        mode = self.cfg.alerts.alert_on
        if use_all and mode == "all":
            return True
        link_ports = link_ports if link_ports is not None else self._link_ports()
        if (dev.cfg.name, p.name) in link_ports:
            return True
        if p.neighbor and self._known_device_for(p.neighbor.get("device", "")):
            return True
        if mode == "core":
            # core policy: every used port of the core switch; access-switch user ports never
            cores = cores if cores is not None else self.core_names()
            return dev.cfg.name in cores and not self.never_used(dev, p, link_ports)
        if self._critical_re and p.alias and self._critical_re.search(p.alias) and not self.never_used(dev, p, link_ports):
            return True
        return False

    def never_used(self, dev: DeviceState, p: Port, link_ports=None) -> bool:
        """A down port that has carried no traffic at all since the switch started (like
        "notconnect", "Last input never" on the CLI). Its description alone (e.g. "TRUNK-PORT")
        does not make it worth an alarm: nothing is plugged in. Learned uplinks, ports with a
        CDP neighbour and ports NetMon has seen up are never "never used"."""
        if _is_up(p.oper) or p.seen_up or p.neighbor:
            return False
        if {"in_octets", "out_octets"} & set(p.missing):
            return False                    # could not read the counters: don't guess
        if p.in_octets or p.out_octets:
            return False
        link_ports = link_ports if link_ports is not None else self._link_ports()
        return (dev.cfg.name, p.name) not in link_ports

    def watch_reason(self, dev: DeviceState, p: Port, link_ports=None, cores=None) -> str | None:
        """Why NetMon alarms when this port goes down (None: it only logs an event)."""
        link_ports = link_ports if link_ports is not None else self._link_ports()
        if (dev.cfg.name, p.name) in link_ports:
            return "learned uplink between two monitored switches"
        if p.neighbor and self._known_device_for(p.neighbor.get("device", "")):
            return f"CDP neighbour {p.neighbor.get('device', '')} is a monitored switch"
        if self.cfg.alerts.alert_on == "core":
            if dev.cfg.name in (cores if cores is not None else self.core_names()) and not self.never_used(dev, p, link_ports):
                return "port of the core switch"
            return None
        if self._critical_re and p.alias and self._critical_re.search(p.alias):
            if self.never_used(dev, p, link_ports):
                return None
            return f"description \"{p.alias}\" matches the important-port pattern"
        if self.cfg.alerts.alert_on == "all":
            return "alerts are on for all ports"
        return None

    def _port_label(self, p: Port) -> str:
        label = f"{p.name} ({p.alias})" if p.alias else p.name
        if p.patch:
            label += f" @ {p.patch['panel']}/{p.patch['panel_port']}"
            if p.patch.get("location"):
                label += f" {p.patch['location']}"
        return label

    def port_label(self, dev, p: Port) -> str:
        return f"{dev.cfg.name} {self._port_label(p)}"

    def _port_changed(self, dev: DeviceState, p: Port, old_oper: str, old_admin: str, source: str):
        name, key = dev.cfg.name, f"{dev.cfg.name}|{p.name}"
        if p.admin != "up" and old_admin == "up":
            self._event("info", name, p.name, f"{self._port_label(p)} administratively shut down")
            self._clear_port(key, f"{p.name} was shut down by an admin")
            return
        if p.admin != "up":
            return
        if _is_down(p.oper) and not _is_down(old_oper):
            # Alarm only for a port that matters: an uplink / important description, or (with
            # alert_on: all) a port that was really UP and went down. A never-connected port
            # ("notconnect") or one whose state was just unreadable is plain Down, no alarm.
            important = self._is_critical(dev, p, use_all=False)
            if not _is_up(old_oper) and not important:
                return
            if important or (self.cfg.alerts.alert_on == "all" and p.seen_up):
                self._event("critical", name, p.name, f"LINK DOWN {self._port_label(p)} [{source}]")
                self._raise_port(dev, p)
                self._recheck_dependents()
            else:
                self._event("info", name, p.name, f"{self._port_label(p)} went down [{source}]")
        elif _is_up(p.oper) and not _is_up(old_oper):
            if key in self.active or key in self._aliases:
                self._event("recovery", name, p.name, f"LINK UP {self._port_label(p)} [{source}]")
                self._clear_port(key, f"{name} {p.name} is back up")
                self._recheck_dependents()
            else:
                self._event("info", name, p.name, f"{self._port_label(p)} came up [{source}]")

    # ------------------------------------------------------------------ one alarm per link
    def _link_peer(self, device: str, port: str) -> tuple[str, str] | None:
        for l in self.db.links():
            if (l["a_device"], l["a_port"]) == (device, port):
                return l["b_device"], l["b_port"]
            if (l["b_device"], l["b_port"]) == (device, port):
                return l["a_device"], l["a_port"]
        return None

    def port_alarmed(self, device: str, port: str) -> bool:
        key = f"{device}|{port}"
        return key in self.active or key in self._aliases

    def _raise_port(self, dev: DeviceState, p: Port):
        """Link-down alarm. When the other end of the same link is already alarmed, this end
        joins that alarm instead of opening a second problem for the same cable."""
        name, key = dev.cfg.name, f"{dev.cfg.name}|{p.name}"
        if key in self.active or key in self._aliases:
            return
        peer = self._link_peer(name, p.name)
        if peer:
            pkey = f"{peer[0]}|{peer[1]}"
            primary = self._aliases.get(pkey, pkey)
            alarm = self.active.get(primary)
            if alarm:
                self._aliases[key] = primary
                alarm["also"] = sorted(set(alarm.get("also") or []) | {key})
                self._publish({"type": "alarm_updated", "data": alarm})
                return
        msg = f"Link down: {name} {self._port_label(p)}"
        if peer:
            msg += f" ⇄ {peer[0]} {peer[1]}"
        self._raise(key, name, p.name, "critical", msg)

    def _clear_port(self, key: str, message: str):
        """A link end is up again. The link's alarm closes when no end of it is still down."""
        if key in self._aliases:
            primary = self._aliases.pop(key)
            alarm = self.active.get(primary)
            if alarm and key in (alarm.get("also") or []):
                alarm["also"] = [k for k in alarm["also"] if k != key]
            return
        if key not in self.active:
            return
        still_down = [k for k, v in self._aliases.items() if v == key]
        self._clear(key, message)
        for k in still_down:                      # the other end did not come back: it keeps an alarm
            del self._aliases[k]
            dname, pname = k.split("|", 1)
            d = self.devices.get(dname)
            p = d.port_by_name(pname) if d else None
            if p is not None and p.admin == "up" and _is_down(p.oper):
                self._raise_port(d, p)

    def _raise(self, key, device, port, severity, message):
        if key in self.active:
            return
        mw = self.in_maintenance(device)
        alarm = self.db.raise_alarm(key, device, port, severity, message, maint=bool(mw))
        self.active[key] = alarm
        self._publish({"type": "alarm_raised", "data": alarm})
        if mw:
            return            # planned work: shown, logged, no sound, no email/Teams
        if severity == "critical" or (severity == "warning" and self.cfg.alerts.notify_warnings):
            self._spawn(self._notify_later(alarm))

    # ------------------------------------------------------------------ maintenance windows
    def maintenance_refresh(self):
        self._maint = self.db.maintenance_windows(since=time.time() - 7 * 86400)

    def in_maintenance(self, device: str, now: float | None = None) -> dict | None:
        """The maintenance window that covers this switch now, or None."""
        now = now or time.time()
        for w in self._maint:
            if w["ended_ts"] is None and w["start_ts"] <= now < w["end_ts"] and \
                    (not w["devices"] or device in w["devices"]):
                return w
        return None

    def maintenance_tick(self):
        """Called every 30 s: when a window ends, problems raised during it that are still open
        become normal problems (and are notified), since the work should be finished."""
        now = time.time()
        changed = False
        for key, alarm in list(self.active.items()):
            if alarm.get("maint") and not self.in_maintenance(alarm["device"], now):
                alarm["maint"] = 0
                self.db.set_alarm_maint(alarm["id"], False)
                self._event("warning", alarm["device"], alarm["port"],
                            f"Still a problem after maintenance ended: {alarm['message']}")
                self._publish({"type": "alarm_updated", "data": alarm})
                if alarm["severity"] == "critical" or (alarm["severity"] == "warning" and self.cfg.alerts.notify_warnings):
                    self._spawn(self._notify_later(alarm))
                changed = True
        for name, dev in self.devices.items():
            mw = self.in_maintenance(name, now)
            if bool(mw) != bool(getattr(dev, "_maint_on", False)):
                dev._maint_on = bool(mw)
                self._event("info", name, None, f"Maintenance started: {mw['reason'] or 'planned work'} "
                            f"(until {time.strftime('%H:%M', time.localtime(mw['end_ts']))})" if mw
                            else "Maintenance ended")
                self._publish({"type": "device", "data": self.device_dict(dev)})
        return changed

    def _clear(self, key, message, quiet=False):
        """quiet: the alarm is being replaced (reason changed), so no "RECOVERED" message."""
        alarm = self.active.pop(key, None)
        if not alarm:
            return
        alarm = self.db.clear_alarm(alarm["id"])
        self._publish({"type": "alarm_cleared", "data": alarm})
        if alarm["notified"] and self.cfg.alerts.send_recovery and not quiet:
            self._spawn(self.notifier.send(alarm, self._context(alarm), recovered=True))

    async def _notify_later(self, alarm):
        await asyncio.sleep(self.cfg.alerts.notify_delay_seconds)
        current = self.active.get(alarm["key"])
        if not current or current["id"] != alarm["id"]:
            log.info("alarm %s cleared within %ss, no notification sent", alarm["id"],
                     self.cfg.alerts.notify_delay_seconds)
            return
        current["notified"] = 1
        self.db.mark_notified(alarm["id"])
        await self.notifier.send(current, self._context(current), recovered=False)

    def _context(self, alarm) -> dict:
        d = self.devices.get(alarm["device"])
        ctx = {"Device": alarm["device"]}
        if d:
            ctx["IP"] = d.cfg.host
            ctx["Floor"] = str(d.cfg.floor)
            ctx["Role"] = d.cfg.role
            if alarm["port"]:
                p = d.port_by_name(alarm["port"])
                if p:
                    ctx["Port"] = p.name
                    if p.alias:
                        ctx["Description"] = p.alias
                    if p.neighbor:
                        ctx["Neighbor"] = f"{p.neighbor.get('device')} {p.neighbor.get('port')}"
                    if p.patch:
                        ctx["Patch panel"] = f"{p.patch['panel']} port {p.patch['panel_port']}"
                        if p.patch.get("location"):
                            ctx["Location"] = p.patch["location"]
        ctx["Raised"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(alarm["raised_ts"]))
        if alarm.get("cleared_ts"):
            ctx["Cleared"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(alarm["cleared_ts"]))
            ctx["Duration"] = _fmt_duration(alarm["cleared_ts"] - alarm["raised_ts"])
        return ctx

    def ack(self, alarm_id: int, by: str):
        alarm = self.db.ack_alarm(alarm_id, by)
        if alarm and alarm["key"] in self.active and self.active[alarm["key"]]["id"] == alarm_id:
            self.active[alarm["key"]] = alarm
        if alarm:
            self._publish({"type": "alarm_updated", "data": alarm})
            self._event("info", alarm["device"], alarm["port"], f"Alarm acknowledged by {by}")
        return alarm

    # ------------------------------------------------------------------ confirmation
    def _confirmed(self, dev: DeviceState, old: Port, admin: str, oper: str, source: str) -> bool:
        """Decide whether a reading that differs from the confirmed state of a port is real.

        A change only counts after `confirm_polls` identical SNMP readings, taken
        `confirm_delay` seconds apart. A port that changes and comes straight back is
        logged as a flap and never raises an alarm. Values we could not read ("unknown")
        never change the confirmed state."""
        key = f"{dev.cfg.name}|{old.ifindex}"
        if "unknown" in (admin, oper):
            return False
        if (admin, oper) == (old.admin, old.oper):
            pend = self._pending.pop(key, None)
            if pend and pend["count"] < self.cfg.confirm_polls:
                what = "shut down" if pend["admin"] != "up" else pend["oper"]
                self._event("info", dev.cfg.name, old.name,
                            f"{self._port_label(old)} briefly reported {what} [{pend['source']}] "
                            f"but {source.upper()} did not confirm it: not counted (flap)")
            return False
        if self.cfg.confirm_polls <= 1:
            self._pending.pop(key, None)
            return True
        pend = self._pending.get(key)
        if pend and (pend["admin"], pend["oper"]) == (admin, oper):
            pend["count"] += 1
        else:
            pend = self._pending[key] = {"admin": admin, "oper": oper, "count": 1,
                                         "since": time.time(), "source": source}
        if pend["count"] >= self.cfg.confirm_polls:
            self._pending.pop(key, None)
            return True
        self.confirm_request(dev.cfg.name)
        return False

    def _pending_source(self, dev: DeviceState, ifindex: int, default: str) -> str:
        pend = self._pending.get(f"{dev.cfg.name}|{ifindex}")
        return pend["source"] if pend and pend["source"] != default else default

    def _mark_reachable(self, dev: DeviceState, now: float):
        was_down = dev.reachable is False
        dev.reachable = True
        dev.fail_count = 0
        dev.last_error = ""
        dev.error_kind = ""
        dev.path_restored = False
        dev.last_status = now
        if was_down:
            self._event("recovery", dev.cfg.name, None, "Device is reachable again")
            self._clear(f"{dev.cfg.name}|*", f"{dev.cfg.name} is reachable again")
            self._recheck_dependents()

    def _check_reboot(self, dev: DeviceState, uptime: int | None) -> bool:
        """sysUpTime going backwards means the switch restarted (unless the counter wrapped)."""
        if uptime is None or not dev.uptime:
            return False
        if uptime + 60 < dev.uptime and dev.uptime < SYSUPTIME_WRAP - 3600:
            self._event("warning", dev.cfg.name, None,
                        f"Switch restarted: {dev.cfg.name} uptime went from {_fmt_duration(dev.uptime)} "
                        f"to {_fmt_duration(uptime)}")
            return True
        return False

    def _rates(self, dev: DeviceState, p: Port, old: Port, dt: float, rebooted: bool):
        """Traffic rate from two counter readings, only when it can be trusted.

        No rate (0) when: a counter was missing in either reading, the switch restarted,
        a counter went backwards (reset / wrap), the port was down in both readings (a down
        port carries no traffic, so a counter jump there is a discontinuity, not traffic),
        or the rate is above the port's speed (impossible)."""
        for f in p.missing:                     # keep the last known total, but no rate from it
            setattr(p, f, getattr(old, f))
        p.counters_ok = not (set(p.missing) - {"crc"})
        if dt <= 0 or rebooted or not p.counters_ok or not old.counters_ok:
            return
        if not _is_up(p.oper) and not _is_up(old.oper):
            return
        din, dout = p.in_octets - old.in_octets, p.out_octets - old.out_octets
        if din < 0 or dout < 0:
            return
        in_bps, out_bps = din * 8 / dt, dout * 8 / dt
        limit = p.speed * 1e6 * 1.05 if p.speed else None
        if limit and max(in_bps, out_bps) > limit:
            log.info("%s %s: ignored impossible rate %.0f bps on a %s Mbps port (counter discontinuity)",
                     dev.cfg.name, p.name, max(in_bps, out_bps), p.speed)
            return
        p.in_bps, p.out_bps = in_bps, out_bps

    # ------------------------------------------------------------------ inputs
    def apply_ssh_snapshot(self, name: str, snap: dict, error: str, kind: str):
        """A reading taken over SSH because SNMP failed (`error`, `kind`: see apply_poll_failure).
        It counts like an SNMP reading; one warning says that SNMP itself needs attention."""
        dev, key = self.devices[name], f"{name}|#snmp"
        known = {p.name: p.ifindex for p in dev.ports.values()}
        spare = max([SSH_IFINDEX, *known.values()])
        for p in snap["ports"]:                 # the CLI shows no ifIndex: keep the known one
            if p.name in known:
                p.ifindex = known[p.name]
            else:
                spare += 1
                p.ifindex = spare
        if short_hostname(snap.get("sysname", "")) == short_hostname(dev.sysname):
            snap["sysname"] = dev.sysname       # SNMP gives it with the domain
        dev.snmp_error, dev.ssh_note = error, ""
        self.apply_snapshot(name, snap, source="ssh")
        if key not in self.active:
            what = "SNMP login rejected by" if kind == "auth" else "SNMP not answering on"
            msg = f"{what} {name} ({dev.cfg.host}): NetMon reads this switch over SSH instead"
            self._event("warning", name, None, f"{msg} ({error})")
            self._raise(key, name, None, "warning", msg)

    def _source_changed(self, dev: DeviceState, ports: list[Port], source: str):
        """SNMP <-> SSH. Ports are matched by name, and nothing that the two count differently is
        compared: `clear counters` resets the CLI counters only, sysUpTime wraps after 497 days."""
        ids = {p.name: p.ifindex for p in ports}
        dev.ports = {ids[p.name]: p for p in dev.ports.values() if p.name in ids}
        for p in dev.ports.values():
            p.ifindex = ids[p.name]
            p.counters_ok = False
            p.vlan = p.in_bcast = p.in_discards = p.out_discards = None
        for k in [k for k in self._pending if k.startswith(dev.cfg.name + "|")]:
            del self._pending[k]
        if source == "snmp":
            dev.uptime %= SYSUPTIME_WRAP
        dev.source = source

    def apply_snapshot(self, name: str, snap: dict, source: str = "snmp"):
        dev = self.devices[name]
        now = time.time()
        if source != dev.source:
            self._source_changed(dev, snap["ports"], source)
        if source == "snmp":
            dev.snmp_error = dev.ssh_note = ""
            if f"{name}|#snmp" in self.active:
                self._event("recovery", name, None, "SNMP answers again")
                self._clear(f"{name}|#snmp", "SNMP answers again")
        first = dev.last_poll is None
        dt = (now - dev.last_poll) if dev.last_poll else 0

        rebooted = self._check_reboot(dev, snap.get("uptime"))
        dev.sysname = snap.get("sysname", dev.sysname)
        dev.sysdescr = snap.get("sysdescr", dev.sysdescr)
        dev.uptime = snap.get("uptime", dev.uptime)
        if "health" in snap:
            dev.health = snap["health"] or {}
        if "poe" in snap:
            dev.poe = snap["poe"]
        if "info" in snap:
            dev.info = snap["info"] or {}
        poe_ports = (snap.get("poe") or {}).get("ports", {})

        old_ports = dev.ports
        new_ports: dict[int, Port] = {}
        changes = []
        for p in snap["ports"]:
            old = old_ports.get(p.ifindex)
            if old is None:
                p.counters_ok = not (set(p.missing) - {"crc"})
                for f in p.missing:
                    setattr(p, f, 0)
            if old is not None:
                self._rates(dev, p, old, dt, rebooted)
                p.seen_up = old.seen_up
                p.usual_speed = old.usual_speed
                p.last_change = old.last_change
                if dt > 0 and not rebooted and p.in_bcast is not None and old.in_bcast is not None \
                        and p.in_bcast >= old.in_bcast:
                    p.bcast_pps = round((p.in_bcast - old.in_bcast) / dt, 1)
                # a link that just went down has no CDP neighbour any more; keep the old one
                if p.neighbor is None and old.neighbor and not _is_up(p.oper):
                    p.neighbor = old.neighbor
                if (old.oper, old.admin) != (p.oper, p.admin) or f"{name}|{p.ifindex}" in self._pending:
                    via = self._pending_source(dev, p.ifindex, source)
                    if self._confirmed(dev, old, p.admin, p.oper, source):
                        p.last_change = now
                        changes.append((p, old.oper, old.admin, via))
                    else:
                        p.oper, p.admin = old.oper, old.admin      # keep the confirmed state
                if old.vlan is not None and p.vlan is not None and old.vlan != p.vlan and not p.trunk:
                    self._event("warning", name, p.name, f"VLAN changed {old.vlan} → {p.vlan} on {self._port_label(p)}")
            if _is_up(p.oper):
                p.seen_up = True
                if not p.usual_speed and p.speed:
                    p.usual_speed = self._learned_speed(name, p.name) or p.speed
            optic = (snap.get("optics") or {}).get(p.name)
            if optic:
                p.rx_dbm, p.tx_dbm, p.rx_low_dbm = optic.get("rx"), optic.get("tx"), optic.get("rx_low")
            if not p.errdisable and not _is_up(p.oper) and f"{name}|{p.name}" in self._errdis_hint:
                p.errdisable = self._errdis_hint[f"{name}|{p.name}"]       # MIB not supported: syslog cause
            if _is_up(p.oper):
                self._errdis_hint.pop(f"{name}|{p.name}", None)
            if p.speed and _is_up(p.oper) and p.counters_ok:
                p.util = round(100 * max(p.in_bps, p.out_bps) / (p.speed * 1e6), 1)
            p.poe_w = poe_ports.get(p.name)
            if self.panels:
                p.patch = self.panels.lookup(name, p.name)
            if self.history is not None and old is not None and dt > 0 and p.counters_ok and old.counters_ok:
                self.history.add(name, p.name, p.in_bps, p.out_bps, now)
            new_ports[p.ifindex] = p
        dev.ports = new_ports
        dev.last_poll = now
        # forget pending changes of ports that disappeared
        for k in [k for k in self._pending if k.startswith(name + "|") and int(k.split("|")[1]) not in new_ports]:
            del self._pending[k]

        self._learn_links(dev)
        self._check_health(dev)
        self._check_ports(dev, old_ports, dt)
        self._check_stp(dev, snap.get("stp"), rebooted)
        self._check_config(dev, snap.get("config"), rebooted, now)
        if dev.loop_ts and now - dev.loop_ts > LOOP_CLEAR_SECONDS and f"{name}|#loop" in self.active:
            self._event("recovery", name, None, "No MAC address flapping for 15 minutes: loop problem closed")
            self._clear(f"{name}|#loop", "MAC flapping stopped")
        self._remember_ports(dev, now)

        self._mark_reachable(dev, now)

        for p, old_oper, old_admin, via in changes:
            self._port_changed(dev, p, old_oper, old_admin, source=via)
        self._check_errdisable(dev, old_ports)

        # a port alarmed only for its description that turns out never to have carried traffic
        for p in dev.ports.values():
            key = f"{name}|{p.name}"
            if (key in self.active or key in self._aliases) and _is_down(p.oper) and self.never_used(dev, p) \
                    and not self._is_critical(dev, p, use_all=False):
                self._event("info", name, p.name, f"{self._port_label(p)} has never carried traffic: no alarm")
                self._clear_port(key, f"{name} {p.name} was never used (no traffic since the switch started)")

        if first:
            # On start-up, alarm on important links that are already down. Ports that are
            # down when monitoring starts are not alarmed just because alert_on is "all":
            # a PC switched off overnight is not a failure; only a port going down is.
            link_ports, cores = self._link_ports(), self.core_names()
            for p in dev.ports.values():
                if p.admin == "up" and _is_down(p.oper) and self._is_critical(dev, p, link_ports, use_all=False, cores=cores) \
                        and not self.port_alarmed(name, p.name):
                    self._raise_port(dev, p)
                    self._event("critical", name, p.name, f"LINK DOWN {self._port_label(p)} (found at start-up)")
            # and clear stale alarms from a previous run that are fine now
            for key, alarm in list(self.active.items()):
                if alarm["device"] == name and alarm["port"] and key == f"{name}|{alarm['port']}":
                    p = dev.port_by_name(alarm["port"])
                    if (p is None or not _is_down(p.oper) or p.admin != "up"
                            or not self._is_critical(dev, p, link_ports, use_all=False, cores=cores)):
                        self._clear_port(key, "resolved while monitor was offline, or no longer an important port")
        self._publish_device(dev)

    # ------------------------------------------------------------------ health & port checks
    def _threshold(self, key, device, port, over: bool, clear: bool, message: str, polls=2):
        """Raise a warning after `polls` consecutive polls over the limit; clear when `clear`."""
        if over:
            self._over[key] = self._over.get(key, 0) + 1
            if self._over[key] >= polls and key not in self.active:
                self._event("warning", device, port, message)
                self._raise(key, device, port, "warning", message)
        else:
            self._over.pop(key, None)
            if clear and key in self.active:
                self._event("recovery", device, port, f"OK again: {self.active[key]['message']}")
                self._clear(key, "back to normal")

    def _check_health(self, dev: DeviceState):
        t, h, name = self.cfg.thresholds, dev.health or {}, dev.cfg.name
        cpu = h.get("cpu")
        if cpu is not None:
            self._threshold(f"{name}|#cpu", name, None, cpu >= t.cpu_percent, cpu < t.cpu_percent - 10,
                            f"High CPU on {name}: {cpu:.0f}%")
        mem = h.get("mem_pct")
        if mem is not None:
            self._threshold(f"{name}|#mem", name, None, mem >= t.memory_percent, mem < t.memory_percent - 5,
                            f"High memory use on {name}: {mem:.0f}%")
        # environment: Cisco states 1 normal, 2 warning, 3 critical, 4 shutdown, 5 notPresent, 6 notFunctioning
        seen = set()
        for kind, items in (("temp", h.get("temps", [])), ("fan", h.get("fans", [])), ("psu", h.get("psus", []))):
            for it in items:
                key = f"{name}|#{kind}:{it['name']}"
                seen.add(key)
                state = it.get("state", 1)
                bad = state in (2, 3, 4, 6)
                sev = "warning" if state == 2 else "critical"
                what = {"temp": "Temperature", "fan": "Fan", "psu": "Power supply"}[kind]
                val = f" {it['value']}°C" if kind == "temp" and it.get("value") is not None else ""
                text = {2: "WARNING", 3: "CRITICAL", 4: "SHUTDOWN", 6: "NOT WORKING"}.get(state, "")
                if bad and key not in self.active:
                    msg = f"{what} {text} on {name}: {it['name']}{val}"
                    self._event(sev, name, None, msg)
                    self._raise(key, name, None, sev, msg)
                elif not bad and key in self.active:
                    self._event("recovery", name, None, f"{what} OK on {name}: {it['name']}")
                    self._clear(key, "normal")
        shown = {kind for kind in ("temp", "fan", "psu") if f"{kind}s" in h}       # a part not read says nothing
        for key in [k for k in self.active if k.startswith(f"{name}|#") and k.split("|#")[1].split(":")[0] in shown
                    and k not in seen]:
            self._clear(key, "sensor gone")
        if dev.poe and dev.poe.get("budget_w"):
            pct = 100 * dev.poe.get("used_w", 0) / dev.poe["budget_w"]
            self._threshold(f"{name}|#poe", name, None, pct >= t.poe_budget_percent, pct < t.poe_budget_percent - 5,
                            f"PoE budget almost used on {name}: {dev.poe.get('used_w', 0):.0f} of "
                            f"{dev.poe['budget_w']:.0f} W ({pct:.0f}%)", polls=1)

    def _rising(self, key, name, port, delta: int, limit: int, message: str):
        """A counter that keeps growing (errors, discards): warning while it grows by at least
        `limit` per full refresh; closes after ERR_CLEAN_POLLS clean refreshes."""
        if delta >= limit:
            self._clean.pop(key, None)
            total = self._err_total[key] = self._err_total.get(key, 0) + delta
            msg = message.format(delta=delta, total=total)
            if key not in self.active:
                self._event("warning", name, port, msg)
                self._raise(key, name, port, "warning", msg)
            else:                                   # keep the count in the problem up to date
                alarm = self.active[key]
                alarm["message"] = msg
                self.db.update_alarm_message(alarm["id"], msg)
                self._publish({"type": "alarm_updated", "data": alarm})
        elif key in self.active:
            self._clean[key] = self._clean.get(key, 0) + 1
            if self._clean[key] >= ERR_CLEAN_POLLS:
                self._clean.pop(key)
                self._err_total.pop(key, None)
                self._event("recovery", name, port, f"OK again: {self.active[key]['message'].split(':')[0]}")
                self._clear(key, "stopped")
        else:
            self._err_total.pop(key, None)

    def _check_ports(self, dev: DeviceState, old_ports: dict, dt: float = 0):
        t, name = self.cfg.thresholds, dev.cfg.name
        link_ports, cores = self._link_ports(), self.core_names()
        now = time.time()
        for p in dev.ports.values():
            watch = self._is_critical(dev, p, link_ports, cores=cores)
            important = watch if self.cfg.alerts.alert_on != "all" else \
                self._is_critical(dev, p, link_ports, use_all=False, cores=cores)
            self._check_link_quality(dev, p, important, now)
            self._check_storm(dev, p)
            if important and _is_up(p.oper) and p.counters_ok and dt > 0:
                self._check_baseline(dev, p, now)
            elif f"{name}|{p.name}|base" in self.active and not _is_up(p.oper):
                self._clear(f"{name}|{p.name}|base", "link down")
            if watch and p.util is not None:
                self._threshold(f"{name}|{p.name}|util", name, p.name, p.util >= t.utilization_percent,
                                p.util < t.utilization_clear_percent,
                                f"High utilisation on {name} {self._port_label(p)}: {p.util:.0f}% of {p.speed // 1000 if p.speed >= 1000 else p.speed}{'G' if p.speed >= 1000 else 'M'}")
            elif f"{name}|{p.name}|util" in self.active and not _is_up(p.oper):
                self._clear(f"{name}|{p.name}|util", "link down")
            old = old_ports.get(p.ifindex)
            if old is None or not p.counters_ok or not old.counters_ok:
                continue
            delta = (p.in_errors - old.in_errors) + (p.out_errors - old.out_errors)
            crc_delta = 0 if "crc" in p.missing or "crc" in old.missing else max(0, p.crc - old.crc)
            if important and p.in_discards is not None and old.in_discards is not None \
                    and p.out_discards is not None and old.out_discards is not None:
                dd = (p.in_discards - old.in_discards) + (p.out_discards - old.out_discards)
                if dd >= 0:
                    self._rising(f"{name}|{p.name}|disc", name, p.name, dd, t.discards_per_poll,
                                 f"Packets dropped (discards) on {name} {self._port_label(p)}: +{{delta}} in the last "
                                 f"poll, +{{total}} since the problem started (link congested or buffers full)")
            key = f"{name}|{p.name}|err"
            if delta >= t.errors_per_poll or crc_delta >= t.errors_per_poll:
                self._clean.pop(key, None)
                total = self._err_total[key] = self._err_total.get(key, 0) + max(delta, crc_delta)
                crc_txt = f", CRC +{crc_delta}" if crc_delta else ""
                msg = (f"Errors increasing on {name} {self._port_label(p)}: +{max(delta, crc_delta)} in the last poll"
                       f"{crc_txt}, +{total} since the problem started (cable/SFP/duplex?)")
                if key not in self.active:
                    self._event("warning", name, p.name, msg)
                    self._raise(key, name, p.name, "warning", msg)
                else:                                   # keep the count in the problem up to date
                    alarm = self.active[key]
                    alarm["message"] = msg
                    self.db.update_alarm_message(alarm["id"], msg)
                    self._publish({"type": "alarm_updated", "data": alarm})
            elif key in self.active:
                # errors stopped: close after ERR_CLEAN_POLLS clean polls (15 min at the default 5-min refresh)
                self._clean[key] = self._clean.get(key, 0) + 1
                if self._clean[key] >= ERR_CLEAN_POLLS:
                    self._clean.pop(key)
                    self._err_total.pop(key, None)
                    self._event("recovery", name, p.name, f"No new errors on {name} {p.name}")
                    self._clear(key, "errors stopped")
            else:
                self._err_total.pop(key, None)

    def _check_link_quality(self, dev: DeviceState, p: Port, important: bool, now: float):
        """Uplinks and core ports: speed below what the port normally runs at, half duplex,
        and SFP receive light close to the limit (a weak fibre or a dying optic)."""
        t, name = self.cfg.thresholds, dev.cfg.name
        k_speed, k_dup, k_rx = f"{name}|{p.name}|speed", f"{name}|{p.name}|duplex", f"{name}|{p.name}|optic"
        up = _is_up(p.oper)
        if not important or not up:
            for k in (k_speed, k_dup, k_rx):
                if k in self.active:
                    self._clear(k, "port is not up" if not up else "no longer an important port")
            self._over.pop(k_speed, None)
            self._speed_low_since.pop(k_speed, None)
            return
        slow = bool(p.speed and p.usual_speed and p.speed < p.usual_speed)
        if slow:
            since = self._speed_low_since.setdefault(k_speed, now)
            if now - since >= SPEED_ACCEPT_SECONDS:
                self._event("info", name, p.name, f"{self._port_label(p)} has run at {_fmt_speed(p.speed)} for a day: "
                            f"that is now its normal speed")
                p.usual_speed = p.speed
                self._remember_speed(name, p.name, p.speed)
                self._speed_low_since.pop(k_speed, None)
                slow = False
        else:
            self._speed_low_since.pop(k_speed, None)
        self._threshold(k_speed, name, p.name, slow, not slow,
                        f"Link speed dropped on {name} {self._port_label(p)}: {_fmt_speed(p.speed)}, normally "
                        f"{_fmt_speed(p.usual_speed)} (bad cable or SFP, or plugged into the wrong port?)")
        half = p.duplex == "half"
        self._threshold(k_dup, name, p.name, half, p.duplex == "full",
                        f"Half duplex on {name} {self._port_label(p)} (duplex mismatch: collisions and CRC errors)")
        if p.rx_dbm is not None:
            low = p.rx_low_dbm if p.rx_low_dbm is not None else t.sfp_rx_low_dbm
            self._threshold(k_rx, name, p.name, p.rx_dbm <= low, p.rx_dbm > low + 1,
                            f"Weak fibre signal on {name} {self._port_label(p)}: receive {p.rx_dbm:.1f} dBm, "
                            f"limit {low:.1f} dBm (dirty connector, bad fibre or dying SFP)")

    def _check_storm(self, dev: DeviceState, p: Port):
        """Broadcast storm on ANY port, PC ports too: a loop on one access port can stop the
        whole floor and the core, so this is never just a PC event."""
        t, name, key = self.cfg.thresholds, dev.cfg.name, f"{dev.cfg.name}|{p.name}|storm"
        pps = p.bcast_pps
        if pps is not None and pps >= t.broadcast_pps and key not in self.active:
            msg = (f"Broadcast storm on {name} {self._port_label(p)}: {pps:,.0f} broadcast packets/s "
                   f"(a network loop? check what is plugged in here)")
            self._event("critical", name, p.name, msg)
            self._raise(key, name, p.name, "critical", msg)
        elif key in self.active and (pps is None or pps < t.broadcast_pps / 2 or not _is_up(p.oper)):
            self._event("recovery", name, p.name, f"Broadcast traffic normal again on {name} {p.name}")
            self._clear(key, "broadcast traffic normal")

    def _check_baseline(self, dev: DeviceState, p: Port, now: float):
        """Traffic far from what this uplink usually carries at this hour of the week."""
        usual_fn = getattr(self.history, "usual", None)
        if usual_fn is None or not p.speed:
            return
        usual = usual_fn(dev.cfg.name, p.name, now)
        if usual is None:
            return                                   # not enough history yet (needs 3 weeks)
        t, name = self.cfg.thresholds, dev.cfg.name
        cur, speed = max(p.in_bps, p.out_bps), p.speed * 1e6
        high = cur > usual * t.baseline_factor and cur - usual > 0.10 * speed
        low = usual > 0.05 * speed and cur < usual / (t.baseline_factor * 3)
        when = time.strftime("%A %H:00", time.localtime(now))
        self._threshold(f"{name}|{p.name}|base", name, p.name, high or low, not (high or low),
                        f"Unusual{' high' if high else ' low'} traffic on {name} {self._port_label(p)}: "
                        f"{_fmt_bps(cur)}, usually about {_fmt_bps(usual)} on {when}"
                        + (" (a server or service down?)" if low else ""))

    def _check_stp(self, dev: DeviceState, stp: dict | None, rebooted: bool):
        if not stp:
            return
        name, old = dev.cfg.name, dev.stp
        dev.stp = stp
        if not old or rebooted or stp["changes"] < old["changes"]:
            return
        delta = stp["changes"] - old["changes"]
        if delta and name in self.core_names():
            self._event("info", name, None, f"Spanning tree topology changed {delta} time(s) on {name}")
        self._rising(f"{name}|#stp", name, None, delta, self.cfg.thresholds.stp_changes_per_poll,
                     f"Spanning tree keeps changing on {name}: +{{delta}} topology changes in the last poll, "
                     f"+{{total}} in total (a loop or a flapping link?)")

    def _check_config(self, dev: DeviceState, cfg: dict | None, rebooted: bool, now: float):
        """Config change detection over read-only SNMP (CISCO-CONFIG-MAN-MIB): when the running
        config last changed, and whether it was saved. No SSH and no config download needed."""
        if not cfg or not cfg.get("running_changed"):
            return
        name, old = dev.cfg.name, dev.config or {}
        changed = cfg["running_changed"]
        if changed < BOOT_CONFIG_SECONDS:
            dev.config = {**cfg, "changed_ts": None, "by": None, "unsaved": False}
            return                                 # the config loaded at boot, not a change
        saved = max(cfg.get("startup_changed") or 0, cfg.get("running_saved") or 0)
        changed_ts = now - max(0, dev.uptime - changed)
        by = self._config_by.pop(name, None) if not old or changed != old.get("running_changed") else old.get("by")
        dev.config = {**cfg, "changed_ts": changed_ts, "by": by, "unsaved": changed > saved}
        if old and not rebooted and old.get("running_changed") is not None and changed > old["running_changed"]:
            self._event("warning", name, None,
                        f"Configuration changed on {name} at {time.strftime('%H:%M', time.localtime(changed_ts))}"
                        + (f" by {by}" if by else "") + ("" if changed <= saved else " (not saved yet)"))

    def _check_errdisable(self, dev: DeviceState, old_ports: dict):
        name, link_ports, cores = dev.cfg.name, self._link_ports(), self.core_names()
        for p in dev.ports.values():
            key = f"{name}|{p.name}|errdis"
            old = old_ports.get(p.ifindex)
            was = old.errdisable if old else None
            if p.errdisable and p.errdisable != was:
                text = f"{self._port_label(p)} err-disabled by the switch ({p.errdisable})"
                if self.port_alarmed(name, p.name):           # one alarm per cable: add the reason to it
                    primary = self._aliases.get(f"{name}|{p.name}", f"{name}|{p.name}")
                    alarm = self.active.get(primary)
                    if alarm and "err-disabled" not in alarm["message"]:
                        alarm["message"] += f" · err-disabled ({p.errdisable})"
                        self.db.update_alarm_message(alarm["id"], alarm["message"])
                        self._publish({"type": "alarm_updated", "data": alarm})
                    self._event("critical", name, p.name, text)
                elif self._is_critical(dev, p, link_ports, use_all=False, cores=cores):
                    msg = (f"Port err-disabled: {name} {text}. It stays down until "
                           f"'shutdown' / 'no shutdown' or errdisable recovery")
                    self._event("critical", name, p.name, msg)
                    self._raise(key, name, p.name, "critical", msg)
                else:
                    self._event("warning", name, p.name, text)
            elif not p.errdisable and was:
                self._event("recovery", name, p.name, f"{self._port_label(p)} is no longer err-disabled")
                if key in self.active:
                    self._clear(key, "port recovered")

    # ------------------------------------------------------------------ learned per-port facts
    def _learned_speed(self, device: str, port: str) -> int:
        rows = self.db.query("SELECT usual_speed FROM port_seen WHERE device=? AND port=?", (device, port))
        return int(rows[0]["usual_speed"] or 0) if rows else 0

    def _remember_speed(self, device: str, port: str, speed: int):
        self.db.execute("UPDATE port_seen SET usual_speed=? WHERE device=? AND port=?", (speed, device, port))

    def _remember_ports(self, dev: DeviceState, now: float):
        """When each port was last up and the speed it normally runs at (for the unused-port
        and speed checks; survives restarts)."""
        rows = [(dev.cfg.name, p.name, now, max(p.usual_speed, p.speed)) for p in dev.ports.values()
                if _is_up(p.oper) and p.speed]
        for (_, pn, _, sp) in rows:
            q = dev.port_by_name(pn)
            if q and sp > q.usual_speed and not self._speed_low_since.get(f"{dev.cfg.name}|{pn}|speed"):
                q.usual_speed = sp
        if rows:
            self.db.executemany(
                "INSERT INTO port_seen(device, port, last_up, usual_speed) VALUES (?,?,?,?) "
                "ON CONFLICT(device, port) DO UPDATE SET last_up=excluded.last_up, "
                "usual_speed=MAX(port_seen.usual_speed, excluded.usual_speed)", rows)

    # ------------------------------------------------------------------ syslog hints
    def apply_mac_flap(self, name: str, mac: str, vlan: str, ports: list[str]):
        """%SW_MATM-4-MACFLAP_NOTIF: one MAC seen on two ports in turn = a loop (or a
        mis-cabled pair of links). Raised right away: a loop takes the whole network down."""
        dev = self.devices.get(name)
        if not dev:
            return
        dev.loop_ts = time.time()
        key = f"{name}|#loop"
        msg = (f"Possible network loop on {name}: MAC {mac} in VLAN {vlan} is flapping between "
               f"{' and '.join(ports)}")
        if key not in self.active:
            self._event("critical", name, None, msg)
            self._raise(key, name, None, "critical", msg)
        self.poll_request(name)

    def apply_errdisable_hint(self, name: str, port_name: str, cause: str):
        """%PM-4-ERR_DISABLE: the reason is kept, the alarm waits until SNMP shows the port down."""
        dev = self.devices.get(name)
        if not dev:
            return
        self._errdis_hint[f"{name}|{short_ifname(port_name)}"] = cause.strip().lower()
        self.poll_request(name)

    def apply_config_hint(self, name: str, by: str):
        """%SYS-5-CONFIG_I: who changed the config. The change itself is read over SNMP."""
        if name in self.devices:
            self._config_by[name] = by.strip()[:80]
            self.poll_request(name)

    def _ping_ok(self, dev: DeviceState) -> bool:
        """The switch answered ping recently (so it is alive even if SNMP is not)."""
        pg = dev.ping
        return bool(pg and pg["loss"] < 100 and time.time() - pg["ts"] < 3 * self.cfg.ping.interval_seconds + 30)

    def apply_poll_failure(self, name: str, error: str, kind: str = "error", ssh_note: str = ""):
        """kind: timeout (no answer), auth (SNMPv3 user/keys rejected) or error.
        ssh_note: why SSH could not take over, when it was asked to."""
        dev = self.devices[name]
        dev.ssh_note = ssh_note
        dev.fail_count += 1
        dev.last_error = error
        if kind == "timeout" and self._ping_ok(dev):
            kind = "snmp"                      # alive on the network, only SNMP is not answering
        dev.error_kind = kind
        if dev.path_restored and dev.fail_count >= self.cfg.fail_threshold:
            # still silent after its upstream came back: now it is a problem of its own
            dev.path_restored = False
            self._clear(f"{name}|*", "dependency changed", quiet=True)
            self._raise_unreachable(dev, error)
            self._publish_device(dev)
        elif dev.fail_count >= self.cfg.fail_threshold and dev.reachable is not False:
            dev.reachable = False
            self._raise_unreachable(dev, error)
            self._publish_device(dev)
        else:
            self._publish({"type": "device", "data": self.device_dict(dev)})

    # ------------------------------------------------------------------ dependencies
    def _parents(self, name: str) -> dict[str, str]:
        """Upstream neighbours of a switch: {parent device: parent's port facing this switch}.
        Learned links are walked outwards from the core switches (like Zabbix trigger
        dependencies, but built from CDP instead of by hand)."""
        links = self.db.links()
        cores = sorted(self.core_names())
        if not cores or name in cores:
            return {}
        dist = {c: 0 for c in cores}
        frontier = list(cores)
        while frontier:
            nxt = []
            for l in links:
                for a, b in ((l["a_device"], l["b_device"]), (l["b_device"], l["a_device"])):
                    if a in frontier and b in self.devices and b not in dist:
                        dist[b] = dist[a] + 1
                        nxt.append(b)
            frontier = nxt
        if name not in dist:
            return {}
        out = {}
        for l in links:
            for (me, _), (other, oport) in (((l["a_device"], l["a_port"]), (l["b_device"], l["b_port"])),
                                             ((l["b_device"], l["b_port"]), (l["a_device"], l["a_port"]))):
                if me == name and dist.get(other, 1 << 30) < dist[name]:
                    out[other] = oport
        return out

    def _blocked_by(self, name: str) -> str | None:
        """Why this switch cannot be reached because of a problem closer to the core, or None.
        Only when EVERY upstream path is broken (a switch with two uplinks is not hidden
        by one of them failing)."""
        parents = self._parents(name)
        if not parents:
            return None
        reasons = []
        for pname, pport in parents.items():
            pdev = self.devices[pname]
            if pdev.reachable is False and pdev.error_kind != "snmp":
                reasons.append(f"{pname} is down")
                continue
            p = pdev.port_by_name(pport)
            if p is not None and (_is_down(p.oper) or p.admin != "up"):
                reasons.append(f"{pname} {pport} is down")
                continue
            return None
        return ", ".join(reasons)

    def _recheck_dependents(self):
        """A switch or uplink changed state: switches behind it may now be (or no longer be)
        hidden by it. Their open 'unreachable' alarm is replaced quietly."""
        for d in self.devices.values():
            if d.reachable is not False or d.error_kind in ("snmp", "auth"):
                continue
            alarm = self.active.get(f"{d.cfg.name}|*")
            blocked = self._blocked_by(d.cfg.name)
            if not alarm:
                continue
            if blocked and alarm["severity"] != "info":
                self._clear(f"{d.cfg.name}|*", "dependency changed", quiet=True)
                self._raise_unreachable(d, d.last_error or "")
            elif not blocked and alarm["severity"] == "info" and not d.path_restored:
                # The path is back. Do NOT call it a Disaster yet: the old failures were caused by
                # the upstream problem. Keep the information problem, start counting failures
                # again and read the switch now; only fresh failures make it a problem of its own.
                d.path_restored = True
                d.fail_count = 0
                self._event("info", d.cfg.name, None, "Path to the switch is back, checking it again")
                self.poll_request(d.cfg.name)

    def _raise_unreachable(self, dev: DeviceState, error: str):
        name, kind = dev.cfg.name, dev.error_kind
        host = f"{name} ({dev.cfg.host})"
        self._clear(f"{name}|#snmp", "SSH stopped answering too", quiet=True)
        blocked = self._blocked_by(name) if kind not in ("snmp", "auth") else None
        if blocked:
            # not a problem of its own: no Disaster, no email/Teams (Zabbix "dependent trigger")
            self._event("info", name, None, f"Device unreachable because {blocked} ({error})")
            self._raise(f"{name}|*", name, None, "info", f"{host} unreachable behind {blocked}")
            return
        why, severity, msg = {
            "timeout": (f"no SNMP answer after {dev.fail_count} attempts"
                        + (" and no ping reply" if dev.ping else ""), "critical",
                        f"Switch DOWN: {host}" if dev.ping else f"Switch unreachable: {host}"),
            "snmp": (f"no SNMP answer after {dev.fail_count} attempts, but ping is OK "
                     f"(check SNMP service, ACL or CPU)", "warning",
                     f"SNMP not answering on {host} (ping OK)"),
            "auth": ("the switch rejected the SNMPv3 credentials (check user/keys, not the network)",
                     "critical", f"SNMP login rejected by {host}"),
        }.get(kind, (error, "critical", f"Switch unreachable: {host}"))
        self._event(severity, name, None, f"Device unreachable: {why} ({error})")
        self._raise(f"{name}|*", name, None, severity, msg)
        self._recheck_dependents()

    def apply_ping(self, name: str, res: dict):
        """Result of an ICMP check: {"loss": %, "rtt": ms|None, "sent", "received"}."""
        dev = self.devices[name]
        now = time.time()
        was_ok = self._ping_ok(dev) if dev.ping else None
        dev.ping = {**res, "ts": now}
        if self.history is not None and hasattr(self.history, "add_ping"):
            self.history.add_ping(name, res["loss"], res.get("rtt"), now)
        t = self.cfg.ping
        loss, rtt = res["loss"], res.get("rtt")
        self._threshold(f"{name}|#loss", name, None, t.loss_warning_percent <= loss < 100,
                        loss < t.loss_warning_percent, f"Packet loss to {name}: {loss:.0f}%")
        self._threshold(f"{name}|#rtt", name, None, rtt is not None and rtt >= t.rtt_warning_ms,
                        rtt is not None and rtt < t.rtt_warning_ms * 0.8,
                        f"Slow ping to {name}: {rtt or 0:.0f} ms")
        if loss >= 100 and was_ok:
            # ping just stopped: check SNMP right away instead of waiting for the next poll
            self.poll_request(name)
        if dev.reachable is False and dev.error_kind in ("timeout", "snmp"):
            # keep the reason of an open "unreachable" alarm in line with the newest ping
            kind = "snmp" if loss < 100 else "timeout"
            if kind != dev.error_kind:
                dev.error_kind = kind
                self._clear(f"{name}|*", "reason changed", quiet=True)
                self._raise_unreachable(dev, dev.last_error)
        self._publish({"type": "device", "data": self.device_dict(dev)})

    def apply_status(self, name: str, res: dict):
        """Result of the light check (snmp.poll_status): {"uptime", "status": {ifindex: (admin, oper)}}.
        Updates only the up/down state of ports already known from a full refresh."""
        dev = self.devices[name]
        if dev.last_poll is None or dev.source != "snmp":      # no full SNMP refresh to compare with
            self.poll_request(name)
            return
        now = time.time()
        self._check_reboot(dev, res.get("uptime"))
        dev.uptime = res.get("uptime", dev.uptime)
        was_down = dev.reachable is False
        self._mark_reachable(dev, now)
        changed = was_down
        for ifindex, (admin, oper) in res["status"].items():
            p = dev.ports.get(ifindex)
            if p is None:                  # a new interface (module inserted): full refresh
                self.poll_request(name)
                continue
            key = f"{name}|{ifindex}"
            if (p.admin, p.oper) == (admin, oper) and key not in self._pending:
                continue
            source = self._pending_source(dev, ifindex, "snmp")
            if self._confirmed(dev, p, admin, oper, "snmp"):     # also logs and clears a flap
                old_oper, old_admin = p.oper, p.admin
                p.admin, p.oper, p.last_change = admin, oper, now
                if not _is_up(p.oper):
                    p.in_bps = p.out_bps = 0.0
                    p.util = None
                elif not _is_up(old_oper):
                    self.poll_request(name)     # traffic and UTIL need a full reading now, not in 5 min
                self._port_changed(dev, p, old_oper, old_admin, source)
                changed = True
        if changed:
            self._publish_device(dev)
        else:
            self._publish({"type": "device", "data": self.device_dict(dev)})

    def apply_port_status(self, name: str, port_name: str, state: str, source: str = "syslog"):
        """Instant update for one port, e.g. from a syslog message.
        state: 'up', 'down' or 'admin_down'."""
        dev = self.devices.get(name)
        if not dev:
            return
        p = dev.port_by_name(port_name)
        if p is None:
            self.poll_request(name)
            return
        old_oper, old_admin = p.oper, p.admin
        admin, oper = {"admin_down": ("down", "down"), "down": ("up", "down")}.get(state, ("up", "up"))
        if self.cfg.confirm_polls > 1:
            # syslog is only a hint (it is UDP and can be lost, delayed or spoofed): note it
            # and read the port over SNMP right away; the change counts once SNMP confirms it.
            if (admin, oper) != (old_admin, old_oper):
                key = f"{name}|{p.ifindex}"
                self._pending[key] = {"admin": admin, "oper": oper, "count": 0,
                                      "since": time.time(), "source": f"{source}+snmp"}
                log.info("%s %s: %s says %s, confirming over SNMP", name, p.name, source, state)
            self.poll_request(name)
            return
        p.admin, p.oper = admin, oper
        if (old_oper, old_admin) != (p.oper, p.admin):
            p.last_change = time.time()
            if not _is_up(p.oper):
                p.in_bps = p.out_bps = 0.0
            self._port_changed(dev, p, old_oper, old_admin, source)
            self._publish_device(dev)
        self.poll_request(name)      # confirm with SNMP straight away

    def find_device_by_ip(self, ip: str) -> str | None:
        for d in self.devices.values():
            if d.cfg.host == ip or getattr(d.cfg, "resolved_ip", None) == ip:
                return d.cfg.name
        return None

    # ------------------------------------------------------------------ views
    def stale_after(self) -> float:
        """Seconds without any successful reading before the shown state is called stale."""
        light = self.cfg.status_interval if 0 < self.cfg.status_interval < self.cfg.poll_interval else 0
        return (light * 3 if light else self.cfg.poll_interval * 2) + 60

    def is_stale(self, dev: DeviceState, now: float | None = None) -> bool:
        last = dev.last_status or dev.last_poll
        limit = self.cfg.ssh.fallback_seconds * 3 + 60 if dev.source == "ssh" else self.stale_after()
        return bool(dev.reachable and last and (now or time.time()) - last > limit)

    def device_status(self, dev: DeviceState) -> str:
        if dev.reachable is False:
            return "warning" if dev.error_kind == "snmp" else "down"     # snmp: alive, only SNMP is off
        if dev.reachable is None or self.is_stale(dev):
            return "unknown"            # never show an old reading as if it were current
        if any(a["device"] == dev.cfg.name for a in self.active.values()):
            return "warning"
        return "up"

    def device_dict(self, dev: DeviceState) -> dict:
        ports = sorted(dev.ports.values(), key=lambda p: p.ifindex)
        link_ports = self._link_ports()
        cores = self.core_names()
        return {
            "name": dev.cfg.name,
            "host": dev.cfg.host,
            "role": dev.cfg.role,
            "is_core": dev.cfg.name in cores,
            "floor": dev.cfg.floor,
            "status": self.device_status(dev),
            "reachable": dev.reachable,
            "last_poll": dev.last_poll,
            "last_verified": dev.last_status or dev.last_poll,
            "stale": self.is_stale(dev),
            "pending": sum(1 for k in self._pending if k.startswith(dev.cfg.name + "|")),
            "last_error": dev.last_error,
            "error_kind": dev.error_kind,
            "source": dev.source,
            "snmp_error": dev.snmp_error,
            "ssh_note": dev.ssh_note,
            "blocked_by": (self._blocked_by(dev.cfg.name)
                           if dev.reachable is False and dev.error_kind not in ("snmp", "auth") else None),
            "ping": dev.ping,
            "sysname": dev.sysname,
            "sysdescr": dev.sysdescr,
            "uptime": dev.uptime,
            "ports_up": sum(1 for p in ports if _is_up(p.oper)),
            "ports_total": len(ports),
            "health": dev.health,
            "poe": dev.poe,
            "info": dev.info,
            "stp": dev.stp,
            "config": dev.config,
            "maintenance": self.in_maintenance(dev.cfg.name),
            "ports": [{**asdict(p), "watch": self.watch_reason(dev, p, link_ports, cores),
                        "never_used": self.never_used(dev, p, link_ports)} for p in ports],
        }

    def state(self) -> dict:
        return {
            "devices": [self.device_dict(d) for d in self.devices.values()],
            "links": self.links(),
            "alarms": sorted(self.active.values(), key=lambda a: -a["raised_ts"]),
            "events": self.db.recent_events(150),
            "panels": self.panels.to_list() if self.panels else [],
            "thresholds": vars(self.cfg.thresholds),
            "polling": {"interval": self.cfg.poll_interval, "status_interval": self.cfg.status_interval,
                        "confirm_polls": self.cfg.confirm_polls,
                        "ping": self.cfg.ping.enabled and self.cfg.ping.interval_seconds},
            "demo": self.cfg.demo,
        }


def _fmt_speed(mbps: int) -> str:
    return f"{mbps // 1000}G" if mbps >= 1000 and mbps % 1000 == 0 else f"{mbps}M"


def _fmt_bps(b: float) -> str:
    for unit in ("bps", "Kbps", "Mbps", "Gbps"):
        if b < 1000 or unit == "Gbps":
            return f"{b:.0f} {unit}" if b >= 100 or unit == "bps" else f"{b:.1f} {unit}"
        b /= 1000
    return f"{b:.1f} Gbps"


def _fmt_duration(sec: float) -> str:
    sec = int(sec)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}h {m}m {s}s" if h else (f"{m}m {s}s" if m else f"{s}s")
