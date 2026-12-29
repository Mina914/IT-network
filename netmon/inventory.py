"""Where is this device? MAC and ARP tables from the switches.

* MAC addresses are learned only on edge ports (not switch-to-switch links or trunks),
  so a PC is reported on the port it is plugged into, not on every uplink on the way.
* IP addresses come from the ARP tables (normally on the core).
* After the first full round, a MAC address never seen before raises a "new device"
  event, and a known MAC appearing on another port raises a "device moved" event.
"""
from __future__ import annotations

import re
import time

_HEX = re.compile(r"[^0-9a-f]")


def normalize_mac(s: str) -> str | None:
    h = _HEX.sub("", s.lower())
    if len(h) != 12:
        return None
    return ":".join(h[i:i + 2] for i in range(0, 12, 2))


def mac_from_bytes(b) -> str:
    return ":".join(f"{x:02x}" for x in bytes(b))


class Inventory:
    def __init__(self, db, monitor, cfg):
        self.db = db
        self.monitor = monitor
        self.cfg = cfg                         # InventoryCfg
        self.arp: dict[str, str] = {}          # mac -> ip
        self._baseline_done: set[str] = set()
        self.via_ssh: set[str] = set()         # MACs whose place or IP was last read over SSH
        self.scans: dict[str, dict] = {}       # device -> last MAC table scan: counts, notes, error

    def _edge_port(self, dev, port, link_ports=None) -> bool:
        """A port where end devices are plugged in. Switch-to-switch links and trunks are not
        (every MAC behind them would show up there too). An IP phone's CDP neighbour does not
        make a port an uplink: the PC behind the phone is still on this port."""
        if port is None or port.trunk:
            return False
        if port.neighbor and self.monitor._known_device_for(port.neighbor.get("device", "")):
            return False
        link_ports = link_ports if link_ports is not None else self.monitor._link_ports()
        return (dev.cfg.name, port.name) not in link_ports

    def record_scan(self, device: str, res: dict | None = None, error: str = ""):
        prev = self.scans.get(device, {})
        if error:
            self.scans[device] = {**prev, "ts": time.time(), "error": error}
            return
        self.scans[device] = {"ts": time.time(), "error": "", "table": len(res.get("macs", [])),
                              "arp": len(res.get("arp", [])), "vlans": res.get("vlans"), "vlan_ids": res.get("vlan_ids"),
                              "vlans_failed": res.get("vlans_failed", 0), "notes": res.get("notes", [])}

    def apply(self, device: str, fdb: list[tuple[str, int | None, int]], arp: list[tuple[str, str]],
              via: str = "snmp"):
        """fdb: [(mac, vlan, ifindex)], arp: [(ip, mac)]"""
        now = time.time()
        link_ports = self.monitor._link_ports()
        for ip, mac in arp:
            self.arp[mac] = ip
            (self.via_ssh.add if via == "ssh" else self.via_ssh.discard)(mac)
            self.db.execute("UPDATE macs SET ip=? WHERE mac=?", (ip, mac))
        dev = self.monitor.devices.get(device)
        if dev is None:
            return
        known_for_device = bool(self.db.query("SELECT 1 FROM macs WHERE device=? LIMIT 1", (device,)))
        learning = now - self.db.monitoring_since() < float(self.cfg.learning_hours) * 3600
        # Baseline: everything seen while NetMon is still learning (first day by default), and the
        # first scan of a switch that has no MACs yet (e.g. a switch added later), is not "new".
        quiet = learning or (device not in self._baseline_done and not known_for_device)
        edge = [(mac, vlan, ifindex) for mac, vlan, ifindex in fdb
                if self._edge_port(dev, dev.ports.get(ifindex), link_ports)]
        if edge:                                   # a scan that saw nothing does not end the baseline
            self._baseline_done.add(device)
        for mac, vlan, ifindex in edge:
            if via == "ssh" or mac not in self.arp:     # an IP that came over SSH keeps its mark
                (self.via_ssh.add if via == "ssh" else self.via_ssh.discard)(mac)
            port = dev.ports.get(ifindex)
            ip = self.arp.get(mac)
            row = self.db.query("SELECT device, port FROM macs WHERE mac=?", (mac,))
            if not row:
                self.db.execute(
                    "INSERT INTO macs(mac, ip, device, port, vlan, first_seen, last_seen, is_new) VALUES (?,?,?,?,?,?,?,?)",
                    (mac, ip, device, port.name, vlan, now, now, 0 if quiet else 1))
                if not quiet and self.cfg.new_device_events:
                    self.monitor._event("warning", device, port.name,
                                        f"New device {mac}{' (' + ip + ')' if ip else ''} on {self.monitor.port_label(dev, port)}"
                                        f"{' VLAN ' + str(vlan) if vlan else ''}")
            else:
                old = row[0]
                if (old["device"], old["port"]) != (device, port.name) and self.cfg.new_device_events:
                    self.monitor._event("info", device, port.name,
                                        f"Device {mac} moved from {old['device']} {old['port']} to {device} {port.name}")
                self.db.execute(
                    "UPDATE macs SET device=?, port=?, vlan=?, last_seen=?, ip=COALESCE(?, ip) WHERE mac=?",
                    (device, port.name, vlan, now, ip, mac))

    def _decorate(self, rows):
        out = []
        for r in rows:
            d = self.monitor.devices.get(r["device"])
            p = d.port_by_name(r["port"]) if d else None
            r["description"] = p.alias if p else ""
            r["port_status"] = (p.oper if p else "unknown")
            r["via"] = "ssh" if r["mac"] in self.via_ssh else "snmp"
            r["patch"] = p.patch if p else None
            out.append(r)
        return out

    def search(self, q: str, limit=100) -> list[dict]:
        q = q.strip()
        if not q:
            return []
        mac = normalize_mac(q)
        if mac:
            rows = self.db.query("SELECT * FROM macs WHERE mac=?", (mac,))
        elif re.fullmatch(r"\d{1,3}(\.\d{1,3}){0,3}\.?", q):
            exact = q.count(".") == 3
            rows = self.db.query("SELECT * FROM macs WHERE ip = ? OR (? = 0 AND ip LIKE ?) ORDER BY ip LIMIT ?",
                                 (q, int(exact), q.rstrip(".") + ".%", limit))
        else:
            like = f"%{q.lower()}%"
            hexq = _HEX.sub("", q.lower())
            rows = self.db.query(
                "SELECT * FROM macs WHERE ip LIKE ? OR LOWER(device) LIKE ? OR LOWER(port) = ? "
                "OR (? <> '' AND LENGTH(?) >= 4 AND REPLACE(mac, ':', '') LIKE ?) "
                "ORDER BY last_seen DESC LIMIT ?",
                (like, like, q.lower(), hexq, hexq, f"%{hexq}%", limit))
            # also match on port descriptions (e.g. "Room 305", "PRINTER")
            ql = q.lower()
            hits = {(d.cfg.name, p.name) for d in self.monitor.devices.values() for p in d.ports.values()
                    if ql in (p.alias or "").lower() or (p.patch and ql in (p.patch.get("location") or "").lower())}
            if hits:
                seen = {r["mac"] for r in rows}
                for dn, pn in sorted(hits)[:200]:
                    found = self.db.query("SELECT * FROM macs WHERE device=? AND port=?", (dn, pn))
                    for r in found:
                        if r["mac"] not in seen:
                            rows.append(r)
                            seen.add(r["mac"])
                    if not found:          # the port matches but nothing is plugged in / switched on
                        p = self.monitor.devices[dn].port_by_name(pn)
                        rows.append({"mac": None, "ip": None, "device": dn, "port": pn,
                                     "vlan": p.vlan if p else None, "first_seen": None, "last_seen": None})
        return self._decorate(rows[:limit])

    def recent_new(self, hours=24, limit=200) -> list[dict]:
        rows = self.db.query("SELECT * FROM macs WHERE is_new = 1 AND first_seen >= ? ORDER BY first_seen DESC LIMIT ?",
                             (time.time() - hours * 3600, limit))
        return self._decorate(rows)

    def per_switch(self, active_minutes: int = 30) -> list[dict]:
        """Per switch: MACs on its access ports now (seen in the last scans) and in total,
        plus how the last MAC table scan went."""
        since = time.time() - active_minutes * 60
        rows = {r["device"]: r for r in self.db.query(
            "SELECT device, COUNT(*) AS total, SUM(last_seen >= ?) AS active, COUNT(DISTINCT port) AS ports "
            "FROM macs GROUP BY device", (since,))}
        out = []
        for name, st in self.monitor.devices.items():
            r = rows.get(name, {})
            out.append({"device": name, "host": st.cfg.host, "is_core": name in self.monitor.core_names(),
                        "reachable": st.reachable,
                        "active": int(r.get("active") or 0), "total": int(r.get("total") or 0),
                        "ports": int(r.get("ports") or 0), "scan": self.scans.get(name)})
        return out

    def on_switch(self, device: str, port: str | None = None, limit: int = 2000) -> list[dict]:
        if port:
            rows = self.db.query("SELECT * FROM macs WHERE device=? AND port=? ORDER BY last_seen DESC LIMIT ?",
                                 (device, port, limit))
        else:
            rows = self.db.query("SELECT * FROM macs WHERE device=? ORDER BY port, mac LIMIT ?", (device, limit))
        return self._decorate(rows)

    def count(self) -> int:
        return self.db.query("SELECT COUNT(*) AS n FROM macs")[0]["n"]
