"""Zabbix-style views: Problems (with severity levels) and Latest data (every item's last value).

Both are read from NetMon's own state and database; nothing here talks to a switch.
"""
from __future__ import annotations

import time

# Zabbix-like levels, most severe first
LEVELS = ["disaster", "high", "average", "warning", "information"]


def problem_level(alarm: dict) -> str:
    key, sev = alarm["key"], alarm["severity"]
    if sev == "info":
        return "information"                                         # behind a failed switch/uplink
    if key.endswith("|*"):
        return "disaster" if sev == "critical" else "average"      # switch down / only SNMP down
    if "|#" in key:                                                  # switch health / ping
        kind = key.split("|#", 1)[1].split(":")[0]
        if sev == "critical":
            return "high"
        return "average" if kind in ("temp", "fan", "psu", "loss") else "warning"
    if sev == "critical":
        return "high"                                                # uplink / important port down
    return "warning"                                                 # utilisation, errors


def problems(db, status: str = "active", hours: float = 24, device: str | None = None,
             min_level: str = "information", now: float | None = None) -> list[dict]:
    now = now or time.time()
    if status == "active":
        rows = db.active_alarms()
    else:
        rows = db.alarms_between(now - hours * 3600, now)
    if min_level not in LEVELS:
        raise ValueError(f"min_level must be one of {', '.join(LEVELS)}")
    limit = LEVELS.index(min_level)
    out = []
    for a in rows:
        if device and a["device"] != device:
            continue
        lvl = problem_level(a)
        if LEVELS.index(lvl) > limit:
            continue
        end = a["cleared_ts"] or now
        out.append({**a, "level": lvl, "status": "RESOLVED" if a["cleared_ts"] else "PROBLEM",
                    "duration": round(end - a["raised_ts"])})
    out.sort(key=lambda r: (r["status"] != "PROBLEM", LEVELS.index(r["level"]), -r["raised_ts"]))
    return out


def _item(dev, group, name, value, units="", ts=None, ok=True, graph=None, port=None, raw=None):
    return {"device": dev.cfg.name, "group": group, "item": name, "value": value, "units": units,
            "ts": ts, "ok": ok, "graph": graph, "port": port, "raw": raw}


def latest(monitor, device: str | None = None) -> list[dict]:
    """One row per monitored value, with the time it was last read (like Zabbix Latest data)."""
    items = []
    t = monitor.cfg.thresholds
    for dev in monitor.devices.values():
        if device and dev.cfg.name != device:
            continue
        full, status_ts = dev.last_poll, dev.last_status or dev.last_poll
        avail = {True: "available", False: "not available", None: "unknown"}[dev.reachable]
        items.append(_item(dev, "Availability", "SNMP availability", avail, ts=status_ts,
                           ok=dev.reachable is not False, raw=dev.last_error or None))
        if dev.ping:
            pg = dev.ping
            items.append(_item(dev, "Availability", "ICMP ping", "up" if pg["loss"] < 100 else "down",
                               ts=pg["ts"], ok=pg["loss"] < 100))
            items.append(_item(dev, "Availability", "ICMP loss", pg["loss"], "%", pg["ts"],
                               ok=pg["loss"] < monitor.cfg.ping.loss_warning_percent, graph="#ping"))
            if pg.get("rtt") is not None:
                items.append(_item(dev, "Availability", "ICMP response time", pg["rtt"], "ms", pg["ts"],
                                   ok=pg["rtt"] < monitor.cfg.ping.rtt_warning_ms, graph="#ping"))
        if dev.last_poll is None:
            continue
        items.append(_item(dev, "System", "Uptime", dev.uptime, "s", status_ts))
        if dev.sysdescr:
            items.append(_item(dev, "System", "Description", dev.sysdescr, ts=full))
        h = dev.health or {}
        if h.get("cpu") is not None:
            items.append(_item(dev, "Health", "CPU utilisation", h["cpu"], "%", full, h["cpu"] < t.cpu_percent))
        if h.get("mem_pct") is not None:
            items.append(_item(dev, "Health", "Memory utilisation", h["mem_pct"], "%", full,
                               h["mem_pct"] < t.memory_percent))
        for s in h.get("temps", []):
            items.append(_item(dev, "Health", f"Temperature: {s['name']}", s["value"], "°C", full, s["state"] == 1))
        for kind, label in (("fans", "Fan"), ("psus", "Power supply")):
            for s in h.get(kind, []):
                st = {1: "normal", 2: "warning", 3: "critical", 4: "shutdown", 6: "not functioning"}.get(s["state"], "?")
                items.append(_item(dev, "Health", f"{label}: {s['name']}", st, ts=full, ok=s["state"] == 1))
        if dev.poe and dev.poe.get("budget_w"):
            pct = round(100 * dev.poe.get("used_w", 0) / dev.poe["budget_w"], 1)
            items.append(_item(dev, "Health", "PoE budget used", pct, "%", full, pct < t.poe_budget_percent))
        if dev.stp:
            items.append(_item(dev, "System", "Spanning tree topology changes", dev.stp["changes"], ts=full,
                               ok=f"{dev.cfg.name}|#stp" not in monitor.active))
        if dev.config and dev.config.get("changed_ts"):
            items.append(_item(dev, "System", "Configuration last changed",
                               time.strftime("%Y-%m-%d %H:%M", time.localtime(dev.config["changed_ts"]))
                               + (" (not saved)" if dev.config.get("unsaved") else ""),
                               ts=full, ok=not dev.config.get("unsaved")))
        for p in sorted(dev.ports.values(), key=lambda p: p.ifindex):
            label = f"{p.name}" + (f" ({p.alias})" if p.alias else "")
            if p.admin != "up":
                state, ok = "admin down", True
            else:
                state, ok = p.oper, p.oper == "up" or not monitor.port_alarmed(dev.cfg.name, p.name)
            items.append(_item(dev, "Interfaces", f"{label}: status", state, ts=status_ts, ok=ok, port=p.name,
                               raw=p.last_change))
            if p.oper == "up":
                items.append(_item(dev, "Interfaces", f"{label}: bits received", round(p.in_bps), "bps", full,
                                   graph=p.name, port=p.name))
                items.append(_item(dev, "Interfaces", f"{label}: bits sent", round(p.out_bps), "bps", full,
                                   graph=p.name, port=p.name))
                if p.util is not None:
                    items.append(_item(dev, "Interfaces", f"{label}: utilisation", p.util, "%", full,
                                       p.util < t.utilization_percent, port=p.name))
            name = dev.cfg.name
            if p.errdisable:
                items.append(_item(dev, "Interfaces", f"{label}: err-disabled", p.errdisable, ts=full, ok=False, port=p.name))
            if p.oper == "up" and p.duplex:
                items.append(_item(dev, "Interfaces", f"{label}: duplex", p.duplex, ts=full, ok=p.duplex == "full",
                                   port=p.name))
            if p.in_discards is not None and (p.in_discards or p.out_discards):
                items.append(_item(dev, "Interfaces", f"{label}: discards (in / out)",
                                   f"{p.in_discards} / {p.out_discards or 0}", ts=full,
                                   ok=f"{name}|{p.name}|disc" not in monitor.active, port=p.name))
            if p.bcast_pps:
                items.append(_item(dev, "Interfaces", f"{label}: broadcast packets", p.bcast_pps, "pps", full,
                                   ok=p.bcast_pps < t.broadcast_pps, port=p.name))
            if p.rx_dbm is not None:
                low = p.rx_low_dbm if p.rx_low_dbm is not None else t.sfp_rx_low_dbm
                items.append(_item(dev, "Interfaces", f"{label}: SFP receive power", p.rx_dbm, "dBm", full,
                                   ok=p.rx_dbm > low, port=p.name))
            if p.tx_dbm is not None:
                items.append(_item(dev, "Interfaces", f"{label}: SFP transmit power", p.tx_dbm, "dBm", full, port=p.name))
            errs = p.in_errors + p.out_errors
            if errs or p.crc:
                items.append(_item(dev, "Interfaces", f"{label}: errors (in+out / CRC)", f"{errs} / {p.crc}",
                                   ts=full, ok=f"{dev.cfg.name}|{p.name}|err" not in monitor.active, port=p.name))
    return items
