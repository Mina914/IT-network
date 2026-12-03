"""VLAN and static IP reference: the list of every VLAN (ID, department, subnet, gateway) and the
devices with fixed addresses, kept by the admins in NetMon's own database.

NetMon only reads these lists; nothing is sent to a switch. The subnet numbers (mask, usable
hosts, first and last usable address, broadcast) are worked out from the network address, so
they can never disagree with it. Values that look wrong are kept as typed and flagged:

* no network address, or an address without /prefix (the prefix is then taken from the mask)
* a network address that is not the start of its subnet (192.168.10.5/27)
* a mask that does not match the prefix
* a gateway outside the subnet
* a VLAN ID used twice, or two VLANs whose subnets overlap

The company's VLAN list is not part of the program (the source code and the installer are
public). It is loaded from a CSV file: through the Import button on the VLANs page, or
automatically on first start from ``vlans.csv`` / ``static-ips.csv`` next to config.yaml.
"""
from __future__ import annotations

import csv
import io
import ipaddress
import time
from pathlib import Path

VLAN_COLUMNS = ("vlan_id", "name", "cidr", "mask", "gateway", "mark", "notes")
STATIC_COLUMNS = ("ip", "device", "notes")
MARKS = ("", "green", "red", "amber", "blue")

# header names accepted on import (lower case) -> our column
VLAN_ALIASES = {
    "vlan_id": "vlan_id", "vlan": "vlan_id", "vlan id": "vlan_id", "id": "vlan_id",
    "name": "name", "dep.": "name", "dep": "name", "department": "name",
    "cidr": "cidr", "network": "cidr", "network ( cidr )": "cidr", "network (cidr)": "cidr", "subnet": "cidr",
    "mask": "mask", "gateway": "gateway", "last usable (gateway)": "gateway",
    "mark": "mark", "colour": "mark", "color": "mark", "notes": "notes", "note": "notes",
}
STATIC_ALIASES = {"ip": "ip", "address": "ip", "device": "device", "name": "device",
                  "notes": "notes", "note": "notes", "location": "notes"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS vlans (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    vlan_id    INTEGER NOT NULL,
    name       TEXT NOT NULL DEFAULT '',
    cidr       TEXT NOT NULL DEFAULT '',     -- as typed: 192.168.10.0/24 (may be empty or have no /prefix)
    mask       TEXT NOT NULL DEFAULT '',     -- as typed; only used when cidr has no /prefix
    gateway    TEXT NOT NULL DEFAULT '',
    mark       TEXT NOT NULL DEFAULT '',     -- colour tag: green | red | amber | blue
    notes      TEXT NOT NULL DEFAULT '',
    updated_by TEXT,
    updated_ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS static_ips (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ip         TEXT NOT NULL,
    device     TEXT NOT NULL DEFAULT '',
    notes      TEXT NOT NULL DEFAULT '',
    updated_by TEXT,
    updated_ts REAL NOT NULL
);
"""


def _clean(s, limit=200) -> str:
    return " ".join(str(s or "").split())[:limit]


def _addr(s: str):
    try:
        return ipaddress.IPv4Address(s.strip())
    except (ipaddress.AddressValueError, ValueError):
        return None


def subnet(cidr: str, mask: str = "") -> dict:
    """Work out a subnet from the network address. Returns the numbers plus a list of flags."""
    cidr, mask = (cidr or "").replace(" ", ""), (mask or "").replace(" ", "")
    out = {"network": None, "prefix": None, "mask_calc": None, "hosts": None, "first": None,
           "last": None, "broadcast": None, "flags": []}
    if not cidr:
        out["flags"].append("No network address")
        return out
    addr, _, prefix = cidr.partition("/")
    if not prefix:
        if not mask:
            out["flags"].append("Network has no /prefix and no mask")
            return out
        prefix = mask
        out["flags"].append("Network typed without /prefix; prefix taken from the mask")
    try:
        net = ipaddress.IPv4Network(f"{addr}/{prefix}", strict=False)
    except ValueError:
        out["flags"].append(f"Not a valid network address: {cidr}")
        return out
    if net.network_address != ipaddress.IPv4Address(addr):
        out["flags"].append(f"{addr} is not the start of its subnet (that is {net.network_address})")
    if mask and "/" in cidr:
        try:
            if ipaddress.IPv4Network(f"0.0.0.0/{mask}").prefixlen != net.prefixlen:
                out["flags"].append(f"Mask {mask} does not match /{net.prefixlen}")
        except ValueError:
            out["flags"].append(f"Not a valid mask: {mask}")
    usable = net.num_addresses - 2 if net.prefixlen < 31 else net.num_addresses
    out.update(network=str(net), prefix=net.prefixlen, mask_calc=str(net.netmask), hosts=usable,
               first=str(net.network_address + (1 if net.prefixlen < 31 else 0)),
               last=str(net.broadcast_address - (1 if net.prefixlen < 31 else 0)),
               broadcast=str(net.broadcast_address) if net.prefixlen < 31 else None)
    return out


def _suggest(row: dict) -> str | None:
    """With no network address but a mask and a gateway, the subnet they point at (shown as a hint only)."""
    gw, mask = _addr(row["gateway"]), (row["mask"] or "").strip()
    if not gw or not mask:
        return None
    try:
        return str(ipaddress.IPv4Network(f"{gw}/{mask}", strict=False))
    except ValueError:
        return None


def check_vlan(body: dict) -> dict:
    """Validate and clean one VLAN from the form or a CSV row. Raises ValueError."""
    try:
        vid = int(str(body.get("vlan_id", "")).strip())
    except ValueError:
        raise ValueError("VLAN ID must be a number") from None
    if not 1 <= vid <= 4094:
        raise ValueError("VLAN ID must be 1 to 4094")
    mark = _clean(body.get("mark"), 10).lower()
    if mark not in MARKS:
        raise ValueError(f"mark must be one of: {', '.join(m for m in MARKS if m)}")
    return {"vlan_id": vid, "name": _clean(body.get("name"), 80), "cidr": _clean(body.get("cidr"), 40).replace(" ", ""),
            "mask": _clean(body.get("mask"), 20).replace(" ", ""), "gateway": _clean(body.get("gateway"), 40).replace(" ", ""),
            "mark": mark, "notes": _clean(body.get("notes"), 300)}


def check_static(body: dict) -> dict:
    ip = _clean(body.get("ip"), 40).replace(" ", "")
    if not _addr(ip):
        raise ValueError(f"not an IPv4 address: {ip or '(empty)'}")
    return {"ip": ip, "device": _clean(body.get("device"), 120), "notes": _clean(body.get("notes"), 300)}


class VlanStore:
    def __init__(self, db):
        self.db = db
        with db._lock:
            db._conn.executescript(SCHEMA)

    # ---- VLANs -------------------------------------------------------------
    def list(self) -> dict:
        rows = self.db.query("SELECT * FROM vlans ORDER BY vlan_id, id")
        nets = []
        for r in rows:
            r.update(subnet(r["cidr"], r["mask"]))
            r["suggested"] = _suggest(r) if r["network"] is None else None
            gw = _addr(r["gateway"])
            if r["network"] and r["gateway"]:
                if not gw:
                    r["flags"].append(f"Gateway {r['gateway']} is not an IP address")
                elif gw not in ipaddress.IPv4Network(r["network"]):
                    r["flags"].append(f"Gateway {r['gateway']} is outside {r['network']}")
            if r["network"]:
                nets.append((ipaddress.IPv4Network(r["network"]), r))
        by_id: dict[int, list] = {}
        for r in rows:
            by_id.setdefault(r["vlan_id"], []).append(r)
        for vid, same in by_id.items():
            if len(same) > 1:
                for r in same:
                    others = ", ".join(o["name"] or "(no name)" for o in same if o is not r)
                    r["flags"].append(f"VLAN {vid} is listed more than once (also: {others})")
        for i, (na, ra) in enumerate(nets):
            for nb, rb in nets[i + 1:]:
                if na.overlaps(nb):
                    ra["flags"].append(f"Subnet overlaps VLAN {rb['vlan_id']} ({nb})")
                    rb["flags"].append(f"Subnet overlaps VLAN {ra['vlan_id']} ({na})")
        statics = self.list_static(rows)
        return {"vlans": rows, "static": statics,
                "flagged": sum(1 for r in rows if r["flags"]), "count": len(rows)}

    def for_switch(self, ports, switch_vlans=None) -> dict:
        """The VLANs of one switch, each with its name, subnet and notes from the reference list.
        A VLAN counts when an access port carries it or when the switch itself reports it
        (its VTP VLAN table, read with the MAC table scan). Trunks carry many VLANs and are
        not counted as members of any one."""
        ref: dict[int, list] = {}
        for r in self.list()["vlans"]:
            ref.setdefault(r["vlan_id"], []).append(r)
        members: dict[int, list] = {}
        for p in ports:
            if p.vlan is not None and not p.trunk:
                members.setdefault(int(p.vlan), []).append(p)
        on_switch = {int(v) for v in switch_vlans or []}
        out = []
        for vid in sorted(set(members) | on_switch):
            rows = ref.get(vid, [])
            main = next((r for r in rows if r["network"]), rows[0] if rows else {})
            ps = sorted(members.get(vid, []), key=lambda p: p.ifindex)
            out.append({
                "vlan_id": vid, "described": bool(rows),
                "name": " / ".join(dict.fromkeys(r["name"] for r in rows if r["name"])),
                "network": main.get("network") or main.get("cidr") or "",
                "gateway": main.get("gateway") or "", "mark": main.get("mark") or "",
                "notes": "; ".join(dict.fromkeys(r["notes"] for r in rows if r["notes"])),
                "on_switch": vid in on_switch,
                "ports": [p.name for p in ps], "ports_up": sum(1 for p in ps if p.oper == "up"),
            })
        return {"vlans": out, "switch_list": switch_vlans is not None,
                "undescribed": sum(1 for v in out if not v["described"])}

    def add(self, body: dict, by: str) -> int:
        v = check_vlan(body)
        cur = self.db.execute(
            "INSERT INTO vlans(vlan_id, name, cidr, mask, gateway, mark, notes, updated_by, updated_ts) "
            "VALUES (?,?,?,?,?,?,?,?,?)", (*[v[c] for c in VLAN_COLUMNS], by, time.time()))
        return cur.lastrowid

    def update(self, row_id: int, body: dict, by: str) -> bool:
        v = check_vlan(body)
        cur = self.db.execute(
            "UPDATE vlans SET vlan_id=?, name=?, cidr=?, mask=?, gateway=?, mark=?, notes=?, updated_by=?, updated_ts=? "
            "WHERE id=?", (*[v[c] for c in VLAN_COLUMNS], by, time.time(), row_id))
        return cur.rowcount > 0

    def delete(self, row_id: int) -> bool:
        return self.db.execute("DELETE FROM vlans WHERE id=?", (row_id,)).rowcount > 0

    # ---- static IPs --------------------------------------------------------
    def list_static(self, vlans: list[dict] | None = None) -> list[dict]:
        vlans = vlans if vlans is not None else self.list()["vlans"]
        nets = [(ipaddress.IPv4Network(v["network"]), v) for v in vlans if v["network"]]
        rows = self.db.query("SELECT * FROM static_ips ORDER BY id")
        rows.sort(key=lambda r: (_addr(r["ip"]) or ipaddress.IPv4Address(0)))
        seen: dict[str, int] = {}
        for r in rows:
            ip = _addr(r["ip"])
            match = next((v for n, v in nets if ip and ip in n), None)
            r["vlan_id"], r["vlan_name"] = (match["vlan_id"], match["name"]) if match else (None, None)
            r["flags"] = [] if match else ["Not inside any VLAN in the list"]
            seen[r["ip"]] = seen.get(r["ip"], 0) + 1
        for r in rows:
            if seen[r["ip"]] > 1:
                r["flags"].append("Same IP listed more than once")
        return rows

    def add_static(self, body: dict, by: str) -> int:
        s = check_static(body)
        cur = self.db.execute("INSERT INTO static_ips(ip, device, notes, updated_by, updated_ts) VALUES (?,?,?,?,?)",
                              (s["ip"], s["device"], s["notes"], by, time.time()))
        return cur.lastrowid

    def update_static(self, row_id: int, body: dict, by: str) -> bool:
        s = check_static(body)
        cur = self.db.execute("UPDATE static_ips SET ip=?, device=?, notes=?, updated_by=?, updated_ts=? WHERE id=?",
                              (s["ip"], s["device"], s["notes"], by, time.time(), row_id))
        return cur.rowcount > 0

    def delete_static(self, row_id: int) -> bool:
        return self.db.execute("DELETE FROM static_ips WHERE id=?", (row_id,)).rowcount > 0

    # ---- CSV ---------------------------------------------------------------
    def import_csv(self, text: str, by: str, replace: bool = False) -> dict:
        """Import a VLAN CSV or a static IP CSV (told apart by the header). All rows or none."""
        reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
        heads = [(h or "").strip().lower() for h in (reader.fieldnames or [])]
        if any(VLAN_ALIASES.get(h) == "vlan_id" for h in heads):
            kind, aliases, check = "vlans", VLAN_ALIASES, check_vlan
        elif any(STATIC_ALIASES.get(h) == "ip" for h in heads):
            kind, aliases, check = "static", STATIC_ALIASES, check_static
        else:
            raise ValueError("CSV needs a vlan_id column (VLAN list) or an ip column (static IPs)")
        rows = []
        for i, raw in enumerate(reader, start=2):
            r = {aliases[h.strip().lower()]: v for h, v in raw.items()
                 if h and h.strip().lower() in aliases}
            if not any(str(v or "").strip() for v in r.values()):
                continue
            try:
                rows.append(check(r))
            except ValueError as e:
                raise ValueError(f"line {i}: {e}") from None
        if not rows:
            raise ValueError("the CSV has no rows")
        now = time.time()
        if kind == "vlans":
            if replace:
                self.db.execute("DELETE FROM vlans")
            self.db.executemany(
                "INSERT INTO vlans(vlan_id, name, cidr, mask, gateway, mark, notes, updated_by, updated_ts) "
                "VALUES (?,?,?,?,?,?,?,?,?)", [(*[r[c] for c in VLAN_COLUMNS], by, now) for r in rows])
        else:
            if replace:
                self.db.execute("DELETE FROM static_ips")
            self.db.executemany("INSERT INTO static_ips(ip, device, notes, updated_by, updated_ts) VALUES (?,?,?,?,?)",
                                [(r["ip"], r["device"], r["notes"], by, now) for r in rows])
        return {"kind": kind, "imported": len(rows)}

    def export_csv(self, kind: str) -> str:
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\r\n")
        if kind == "static":
            w.writerow(STATIC_COLUMNS)
            for r in self.db.query("SELECT * FROM static_ips ORDER BY id"):
                w.writerow([r[c] for c in STATIC_COLUMNS])
        else:
            w.writerow(VLAN_COLUMNS)
            for r in self.db.query("SELECT * FROM vlans ORDER BY vlan_id, id"):
                w.writerow([r[c] for c in VLAN_COLUMNS])
        return "﻿" + buf.getvalue()          # BOM so Excel opens Arabic / UTF-8 correctly

    def seed_from(self, folder: str) -> list[str]:
        """First start only: load vlans.csv / static-ips.csv from the config folder if the lists are empty.
        Done once per list; deleting every VLAN later does not bring them back."""
        done = []
        if not folder:
            return done
        for kind, fname, table in (("vlans", "vlans.csv", "vlans"), ("static", "static-ips.csv", "static_ips")):
            key = f"seeded_{table}"
            if self.db.query("SELECT 1 FROM meta WHERE key=?", (key,)):
                continue
            path = Path(folder) / fname
            if not path.is_file() or self.db.query(f"SELECT 1 FROM {table} LIMIT 1"):
                continue
            res = self.import_csv(path.read_text(encoding="utf-8-sig"), "import")
            if res["kind"] != kind:
                raise ValueError(f"{fname} is not a {kind} CSV")
            self.db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, str(time.time())))
            done.append(f"{fname}: {res['imported']} rows")
        return done
