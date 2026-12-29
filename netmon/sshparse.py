"""Turns the text of Cisco IOS / IOS XE `show` commands into the same reading SNMP gives.

Used when SNMP does not answer. A value that cannot be read with certainty is left out, never guessed:
a wrong "down" or "failed" here would raise a false alarm.
"""
from __future__ import annotations

import re

from .monitor import Port, short_ifname

# Ethernet ports and port channels, the interface types the SNMP poller shows
_PORT = re.compile(r"(?:\w*Ethernet|\w+Gig\w*|Port-channel)\d[\d/.]*$")
_HEAD = re.compile(r"^(\S+) is (administratively down|up|down)[^,\n]*, line protocol is (up|down)\b(?: \(([\w\- ]+)\))?", re.M)
_UNITS = {"year": 365 * 86400, "week": 7 * 86400, "day": 86400, "hour": 3600, "minute": 60}
_TEMP = {"GREEN": 1, "YELLOW": 2, "RED": 3}


def _int(pattern: str, text: str) -> int | None:
    m = re.search(pattern, text)
    return int(m.group(1)) if m else None


def parse_version(text: str) -> dict:
    """{"hostname", "uptime" (s), "sysdescr"}; a missing part is None."""
    m = re.search(r"^(\S+) uptime is (.+)$", text, re.M)
    uptime = None
    if m:
        parts = re.findall(r"(\d+) (year|week|day|hour|minute)s?", m.group(2))
        uptime = sum(int(n) * _UNITS[u] for n, u in parts) if parts else None
    descr = re.search(r"^Cisco (?:IOS|Internetwork Operating System) Software.*?(?:, | )Version.*$", text, re.M) \
        or re.search(r"^Cisco .*$", text, re.M)
    lines = re.findall(r"^Cisco IOS Software.*$", text, re.M)       # IOS XE prints its own name first
    return {"hostname": m.group(1) if m else None, "uptime": uptime,
            "sysdescr": (lines[0] if lines else descr.group(0) if descr else "").strip()[:200] or None}


def parse_interfaces(text: str) -> list[Port]:
    """`show interfaces`: state, description, speed, duplex and counters of every port."""
    heads = list(_HEAD.finditer(text))
    out = []
    for i, h in enumerate(heads):
        if not _PORT.match(h.group(1)):
            continue
        body = text[h.end():heads[i + 1].start() if i + 1 < len(heads) else len(text)]
        alias = re.search(r"^ +Description: (.*)$", body, re.M)
        duplex = re.search(r"\b(Full|Half)[ -]duplex", body, re.I)
        rx, tx = re.search(r"packets input, (\d+) bytes", body), re.search(r"packets output, (\d+) bytes", body)
        counters = {"in_octets": int(rx.group(1)) if rx else None, "out_octets": int(tx.group(1)) if tx else None,
                    "in_errors": _int(r"(\d+) input errors", body), "out_errors": _int(r"(\d+) output errors", body),
                    "crc": _int(r"(\d+) CRC\b", body)}
        cast = re.search(r"Received (\d+) broadcasts(?: \((\d+) (?:IP )?multicasts?\))?", body)
        bcast = int(cast.group(1)) - int(cast.group(2) or 0) if cast else -1      # Cisco counts multicast in it
        up = h.group(3) == "up"
        out.append(Port(
            ifindex=0, name=short_ifname(h.group(1)), descr=h.group(1), alias=alias.group(1).strip() if alias else "",
            admin="down" if h.group(2) == "administratively down" else "up", oper="up" if up else "down",
            speed=(_int(r"\bBW (\d+) Kbit", body) or 0) // 1000,
            duplex=duplex.group(1).lower() if duplex and up else None,
            errdisable="unknown cause" if h.group(4) == "err-disabled" else None,
            in_discards=_int(r"Input queue: \d+/\d+/(\d+)/", body), out_discards=_int(r"Total output drops: (\d+)", body),
            in_bcast=bcast if bcast >= 0 else None,
            missing=tuple(k for k, v in counters.items() if v is None), **{k: v or 0 for k, v in counters.items()}))
    return out


def parse_status(text: str) -> dict[str, dict]:
    """`show interfaces status`: {port: {"vlan": int | None, "trunk": bool}}."""
    out, at = {}, None
    for line in text.splitlines():
        if line.startswith("Port ") and "Status" in line and "Vlan" in line:
            at = line.index("Status")
        elif at is not None and line.strip():
            rest = line[at:].split()                    # by column: a description may hold any word
            if len(rest) >= 2 and line[at - 1] == " ":
                out[short_ifname(line.split()[0])] = {"vlan": int(rest[1]) if rest[1].isdigit() else None,
                                                      "trunk": rest[1] == "trunk"}
    return out


def parse_errdisabled(text: str) -> dict[str, str]:
    """`show interfaces status err-disabled`: {port: cause}."""
    return {short_ifname(m.group(1)): m.group(2) for m in re.finditer(
        r"^(\S+\d)\s.*\berr-disabled\s+([a-z][\w\-]*)", text, re.M)}


def parse_cdp(text: str) -> dict[str, dict]:
    """`show cdp neighbors detail`: {local port: {"device", "port", "platform"}}."""
    out = {}
    for block in re.split(r"^-{5,}\s*$", text, flags=re.M):
        dev = re.search(r"^Device ID: ?(\S.*)$", block, re.M)
        port = re.search(r"^Interface: (\S+?),\s+Port ID \(outgoing port\): (.+)$", block, re.M)
        if dev and port:
            platform = re.search(r"^Platform: ([^,\n]*)", block, re.M)
            out[short_ifname(port.group(1))] = {"device": dev.group(1).strip(), "port": port.group(2).strip(),
                                                "platform": platform.group(1).strip() if platform else ""}
    return out


def parse_poe(text: str) -> dict | None:
    """`show power inline`: {"budget_w", "used_w", "ports": {port: watts}}."""
    totals = [(float(a), float(b)) for a, b in re.findall(
        r"^\s*\d+\s+(\d+\.\d+)\s+(\d+\.\d+)\s+-?\d+\.\d+\s*$", text, re.M)] or \
             [(float(a), float(b)) for a, b in re.findall(r"Available:\s*([\d.]+)\(w\)\s+Used:\s*([\d.]+)\(w\)", text)]
    if not totals:
        return None
    ports = {short_ifname(n): float(w) for n, w in re.findall(
        r"^([A-Za-z]+\d[\d/]*)\s+(?:auto|static|consump\w*)\s+on\s+(\d+(?:\.\d+)?)\s", text, re.M) if float(w) > 0}
    return {"budget_w": sum(t[0] for t in totals), "used_w": sum(t[1] for t in totals), "ports": ports}


def parse_health(cpu: str, memory: str, environment: str) -> dict:
    """Same shape as the SNMP health; a part the switch did not show is not in it."""
    h: dict = {}
    pct = _int(r"one minute: (\d+)%", cpu)
    if pct is not None:
        h["cpu"] = pct
    pools = re.findall(r"Pool Total:\s*(\d+)\s+Used:\s*(\d+)", memory)
    if sum(int(t) for t, _ in pools):
        h["mem_pct"] = round(100 * sum(int(u) for _, u in pools) / sum(int(t) for t, _ in pools), 1)

    fans, temps, psus = [], [], []
    for name, state in re.findall(r"^\s*((?:Switch \d+:? )?FAN(?: [\w\-]+)?) is (.+?)\s*$", environment, re.M | re.I):
        word = state.upper()
        if word == "OK" or "FAULT" in word or "FAIL" in word or word == "NOT OK":
            fans.append({"name": name, "state": 1 if word == "OK" else 3})
    for name, state, value in re.findall(          # table: SYSTEM INLET   1   GREEN   25 Celsius ...
            r"^ *(\S.*?)\s{2,}(?:\d+\s+)?(GREEN|YELLOW|RED)\s+(\d+) Celsius", environment, re.M):
        temps.append({"name": name, "value": int(value), "state": _TEMP[state]})
    if not temps:                                  # "Temperature Value: 33 Degree Celsius / Temperature State: GREEN"
        for n, (label, value, state) in enumerate(re.findall(
                r"^ *(\w[\w ]*)? ?Temperature Value: (\d+) Degree Celsius\s+Temperature State: (GREEN|YELLOW|RED)",
                environment, re.M), 1):
            temps.append({"name": f"{label.strip() or 'Temperature'} {n}", "value": int(value), "state": _TEMP[state]})
    for name, rest in re.findall(r"^ ?(\d+[AB])\s+(\S.*)$", environment, re.M):
        word = rest.upper()
        if "NOT PRESENT" in word:
            continue
        if re.search(r"NO INPUT POWER|FAULTY|\bBAD\b|\bFAIL", word):
            psus.append({"name": f"PSU {name}", "state": 3})
        elif re.search(r"\b(OK|GOOD)\b", word):
            psus.append({"name": f"PSU {name}", "state": 1})
    for key, items in (("fans", fans), ("temps", temps), ("psus", psus)):
        if items:
            h[key] = items
    return h


def parse_optics(text: str) -> dict[str, dict]:
    """`show interfaces transceiver`: {port: {"rx": dBm, "tx": dBm}}. The last two columns are Tx and Rx."""
    out = {}
    for line in text.splitlines():
        m = re.match(r"^([A-Za-z]+\d[\d/]*)\s+(.*\d)\s*$", line)
        cols = m.group(2).split() if m else []
        if len(cols) >= 4 and all(re.fullmatch(r"-?\d+\.\d+|N/A", c) for c in cols):
            vals = {k: float(v) for k, v in (("tx", cols[-2]), ("rx", cols[-1])) if v != "N/A"}
            if vals:
                out[short_ifname(m.group(1))] = vals
    return out


def snapshot(out: dict[str, str]) -> dict:
    """The reading for Monitor.apply_ssh_snapshot. ValueError when the port list cannot be read."""
    ports = parse_interfaces(out.get("interfaces", ""))
    if not ports:
        raise ValueError("the switch did not show its ports in a form NetMon knows (show interfaces)")
    status, cause, cdp = (parse_status(out.get("status", "")), parse_errdisabled(out.get("errdisabled", "")),
                          parse_cdp(out.get("cdp", "")))
    for p in ports:
        p.vlan, p.trunk = status.get(p.name, {}).get("vlan"), status.get(p.name, {}).get("trunk", False)
        if p.errdisable:
            p.errdisable = cause.get(p.name, p.errdisable)
        p.neighbor = cdp.get(p.name)
    v = parse_version(out.get("version", ""))
    snap = {"ports": ports, "poe": parse_poe(out.get("poe", "")), "optics": parse_optics(out.get("optics", "")),
            "health": parse_health(out.get("cpu", ""), out.get("memory", ""), out.get("environment", ""))}
    for key, value in (("sysname", v["hostname"]), ("uptime", v["uptime"]), ("sysdescr", v["sysdescr"])):
        if value is not None:
            snap[key] = value
    return snap
