"""Availability report: outages, downtime and availability per link and per switch."""
from __future__ import annotations

import html
import time
from pathlib import Path

UNUSED_DAYS = 30

RANGES = {"day": 86400, "week": 7 * 86400, "month": 30 * 86400}


def merge(intervals):
    """Merge overlapping [start, end] intervals."""
    out = []
    for s, e in sorted(intervals):
        if out and s <= out[-1][1]:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return out


def _clip(alarm, start, end):
    s = max(alarm["raised_ts"], start)
    e = min(alarm["cleared_ts"] or end, end)
    return (s, e) if e > s else None


def build(monitor, history, rng: str = "week", now: float | None = None) -> dict:
    if rng not in RANGES:
        raise ValueError("range must be day, week or month")
    now = now or time.time()
    start, end = now - RANGES[rng], now
    # only the time NetMon was actually monitoring counts (no 99.9% from 30 minutes of data)
    since = monitor.db.monitoring_since()
    start = max(start, since)
    span = max(end - start, 1.0)
    alarms = monitor.db.alarms_between(start, end)

    by_key: dict[str, list] = {}
    warnings: dict[str, int] = {}
    for a in alarms:
        if a["severity"] == "warning":
            last = a["key"].split("|")[-1]
            # cpu, mem, temp, fan, psu, poe, loss, rtt, util, err; "|*" warning = SNMP not answering
            kind = "snmp" if last == "*" else last.lstrip("#").split(":")[0]
            warnings[kind] = warnings.get(kind, 0) + 1
            continue
        iv = _clip(a, start, end)
        if iv:
            by_key.setdefault(a["key"], []).append(iv)

    links = []
    for l in monitor.db.links():
        a_key, b_key = f"{l['a_device']}|{l['a_port']}", f"{l['b_device']}|{l['b_port']}"
        ivs = by_key.get(a_key, []) + by_key.get(b_key, []) + \
            by_key.get(f"{l['a_device']}|*", []) + by_key.get(f"{l['b_device']}|*", [])
        m = merge(ivs)
        down = sum(e - s for s, e in m)
        links.append({"link": f"{l['a_device']} {l['a_port']} ⇄ {l['b_device']} {l['b_port']}",
                      "outages": len(m), "downtime_s": round(down),
                      "availability": round(100 * (1 - down / span), 3),
                      "longest_s": round(max((e - s for s, e in m), default=0))})
    links.sort(key=lambda x: (x["availability"], -x["outages"]))

    devices = []
    for name, d in monitor.devices.items():
        m = merge(by_key.get(f"{name}|*", []))
        down = sum(e - s for s, e in m)
        port_alarms = sum(1 for k in by_key if k.startswith(name + "|") and not k.endswith("|*"))
        devices.append({"device": name, "host": d.cfg.host, "floor": d.cfg.floor, "role": d.cfg.role,
                        "outages": len(m), "downtime_s": round(down),
                        "availability": round(100 * (1 - down / span), 3), "port_alarms": port_alarms})
    devices.sort(key=lambda x: (x["availability"], x["device"]))

    errors = []
    for name, d in monitor.devices.items():
        for p in d.ports.values():
            n = p.in_errors + p.out_errors
            if n:
                errors.append({"device": name, "port": p.name, "description": p.alias, "errors": n, "crc": p.crc})
    errors.sort(key=lambda x: -x["errors"])

    speeds = {(n, p.name): p.speed for n, d in monitor.devices.items() for p in d.ports.values() if p.speed}
    util = history.top_utilization(start, speeds) if history else []

    total_down = merge([iv for k, v in by_key.items() for iv in v])
    link_ports, cores = monitor._link_ports(), monitor.core_names()
    watched = {(n, p.name): p.speed for n, d in monitor.devices.items() for p in d.ports.values()
               if p.speed and monitor._is_critical(d, p, link_ports, use_all=False, cores=cores)}
    capacity = history.capacity(watched, start, now) if history and hasattr(history, "capacity") else []
    return {
        "range": rng, "start": start, "end": end, "generated": now,
        "requested_s": RANGES[rng], "monitored_s": round(span), "full_period": start <= now - RANGES[rng] + 1,
        "summary": {
            "switches": len(monitor.devices),
            "links": len(links),
            "link_outages": sum(l["outages"] for l in links),
            "switch_outages": sum(d["outages"] for d in devices),
            "worst_availability": round(min([l["availability"] for l in links] + [d["availability"] for d in devices] + [100.0]), 3),
            "time_with_any_problem_s": round(sum(e - s for s, e in total_down)),
            "warnings": warnings,
        },
        "links": links, "devices": devices, "errors": errors[:10], "utilization": util,
        "capacity": capacity[:15],
        "unused": unused_ports(monitor, now),
        "config_changes": config_changes(monitor, start, end),
    }


def unused_ports(monitor, now: float | None = None, days: int = UNUSED_DAYS) -> dict:
    """Access ports that are enabled but have not been up for `days` days: free for new users,
    or to shut down. Needs `days` of monitoring before a port counts as unused."""
    now = now or time.time()
    since = monitor.db.monitoring_since()
    seen = {(r["device"], r["port"]): r["last_up"] for r in
            monitor.db.query("SELECT device, port, last_up FROM port_seen")}
    cores = monitor.core_names()
    out = []
    for name, d in monitor.devices.items():
        if name in cores or d.cfg.role == "core":
            continue
        free = []
        for p in sorted(d.ports.values(), key=lambda p: p.ifindex):
            if p.trunk or p.neighbor or p.name.startswith(("Po", "Vl")) or p.admin != "up" or p.oper == "up":
                continue
            last = seen.get((name, p.name))
            if (last or since) < now - days * 86400:
                free.append({"port": p.name, "description": p.alias, "last_up": last})
        if free:
            out.append({"device": name, "floor": d.cfg.floor, "count": len(free), "ports": free})
    out.sort(key=lambda x: -x["count"])
    return {"days": days, "ready": since < now - days * 86400,
            "monitored_days": round((now - since) / 86400, 1), "switches": out}


def config_changes(monitor, start: float, end: float) -> list[dict]:
    rows = monitor.db.query(
        "SELECT ts, device, message FROM events WHERE ts >= ? AND ts <= ? AND message LIKE 'Configuration changed on %' "
        "ORDER BY ts DESC LIMIT 100", (start, end))
    return rows


# ---------------------------------------------------------------------------- saved reports
def _pct(v):
    return "100%" if v == 100 else f"{min(v, 99.999):.3f}%"


def _dur(s):
    s = int(s)
    d, h, m = s // 86400, s % 86400 // 3600, s % 3600 // 60
    return f"{d}d {h}h" if d else f"{h}h {m}m" if h else f"{m}m {s % 60}s" if m else f"{s}s"


def render_html(d: dict, title: str = "Network availability report") -> str:
    """A self-contained HTML file of the report: opens in any browser, prints to PDF."""
    e = html.escape
    t = lambda ts: time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))

    def table(head, rows):
        if not rows:
            return '<p class="muted">Nothing in this period.</p>'
        return ("<table><thead><tr>" + "".join(f"<th>{e(h)}</th>" for h in head) + "</tr></thead><tbody>"
                + "".join("<tr>" + "".join(f"<td>{e(str(c))}</td>" for c in r) + "</tr>" for r in rows)
                + "</tbody></table>")
    s = d["summary"]
    cap = [(c["device"], c["port"], f"{c['speed']} Mbps", f"{c['p95_pct']:.1f}%", f"{c['avg_pct']:.1f}%",
            "" if c["trend_pct_per_week"] is None else f"{c['trend_pct_per_week']:+.2f}%/week",
            "" if c["days_to_limit"] is None else f"about {c['days_to_limit']} days")
           for c in d.get("capacity", [])]
    un = d.get("unused", {"switches": []})
    parts = [
        f"<h1>{e(title)}</h1><p class='muted'>{t(d['start'])} to {t(d['end'])} · {s['switches']} switches · "
        f"{s['links']} uplinks · generated {t(d['generated'])}</p>",
        f"<p><b>Worst availability</b> {_pct(s['worst_availability'])} · <b>Uplink outages</b> {s['link_outages']} · "
        f"<b>Switch outages</b> {s['switch_outages']} · <b>Time with any problem</b> {_dur(s['time_with_any_problem_s'])}</p>",
        "<h2>Uplinks</h2>", table(["Link", "Outages", "Downtime", "Longest", "Availability"],
                                  [(l["link"], l["outages"], _dur(l["downtime_s"]), _dur(l["longest_s"]), _pct(l["availability"]))
                                   for l in d["links"]]),
        "<h2>Switches</h2>", table(["Switch", "Floor", "Unreachable", "Downtime", "Port alarms", "Availability"],
                                   [(x["device"], x["floor"], x["outages"], _dur(x["downtime_s"]), x["port_alarms"], _pct(x["availability"]))
                                    for x in d["devices"]]),
        "<h2>Capacity of uplinks and core ports</h2>",
        table(["Switch", "Port", "Speed", "95th percentile", "Average", "Trend", "Reaches 80%"], cap),
        "<h2>Configuration changes</h2>",
        table(["Time", "Switch", "Change"], [(t(c["ts"]), c["device"], c["message"]) for c in d.get("config_changes", [])]),
        f"<h2>Unused access ports (not up for {un.get('days', UNUSED_DAYS)} days)</h2>",
        table(["Switch", "Free ports", "Ports"], [(x["device"], x["count"], ", ".join(p["port"] for p in x["ports"][:24])
                                                   + (" ..." if x["count"] > 24 else "")) for x in un["switches"]])
        if un.get("ready", True) else f"<p class='muted'>Available after {un['days']} days of monitoring "
                                      f"({un['monitored_days']} so far).</p>",
        "<h2>Ports with the most errors</h2>",
        table(["Switch", "Port", "Description", "CRC", "All errors"],
              [(x["device"], x["port"], x["description"] or "", x["crc"], x["errors"]) for x in d["errors"]]),
    ]
    css = ("body{font:14px/1.45 system-ui,Segoe UI,Arial,sans-serif;margin:32px;color:#111}"
           "h1{font-size:22px;margin:0 0 4px}h2{font-size:16px;margin:28px 0 8px}"
           "table{border-collapse:collapse;width:100%}th,td{border-bottom:1px solid #ddd;padding:5px 8px;text-align:left}"
           "th{background:#f4f5f7}.muted{color:#666}")
    return (f"<!doctype html><html lang='en'><head><meta charset='utf-8'><title>{e(title)}</title>"
            f"<style>{css}</style></head><body>{''.join(parts)}</body></html>")


PERIOD = {"daily": ("day", 86400), "weekly": ("week", 7 * 86400), "monthly": ("month", 30 * 86400)}


def due(cfg, last: float | None, now: float | None = None) -> bool:
    """Is a scheduled report due? cfg is config.ReportsCfg; last = when the previous one was written."""
    if cfg.schedule not in PERIOD:
        return False
    now = now or time.time()
    lt = time.localtime(now)
    if lt.tm_hour < int(cfg.hour):
        return False
    if cfg.schedule == "weekly" and lt.tm_wday != int(cfg.weekday):
        return False
    if cfg.schedule == "monthly" and lt.tm_mday != 1:
        return False
    return last is None or now - last > 20 * 3600          # once per scheduled day


def save_report(monitor, history, cfg, now: float | None = None) -> Path:
    now = now or time.time()
    rng, _ = PERIOD[cfg.schedule]
    data = build(monitor, history, rng, now)
    folder = Path(cfg.folder)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"netmon-{rng}-report-{time.strftime('%Y-%m-%d', time.localtime(now))}.html"
    title = {"day": "Daily", "week": "Weekly", "month": "Monthly"}[rng] + " network availability report"
    path.write_text(render_html(data, title), encoding="utf-8")
    old = sorted(folder.glob("netmon-*-report-*.html"), key=lambda p: p.stat().st_mtime)
    for p in old[:-int(cfg.keep)]:
        p.unlink(missing_ok=True)
    return path


def saved_reports(cfg) -> list[dict]:
    folder = Path(cfg.folder)
    if not folder.is_dir():
        return []
    files = sorted(folder.glob("netmon-*-report-*.html"), key=lambda p: -p.stat().st_mtime)
    return [{"name": p.name, "size": p.stat().st_size, "ts": p.stat().st_mtime} for p in files]
