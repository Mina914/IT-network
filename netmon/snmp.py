"""SNMPv3 poller for Cisco switches (IF-MIB, CISCO-VLAN-MEMBERSHIP, VTP, CDP).

Security:
  * READ-ONLY: only GET and GETBULK/walk are used. SET is never imported
    (tests/test_credentials.py checks this file for it).
  * authPriv only: every request is authenticated AND encrypted. There is no
    code path for noAuthNoPriv or authNoPriv.
  * Keys come from Device.cred (loaded at runtime by netmon.credentials) and are
    revealed only when building the USM user; they are never logged.
"""
from __future__ import annotations

import logging
import re

from pysnmp.hlapi.v3arch.asyncio import (
    ContextData, ObjectIdentity, ObjectType, SnmpEngine, UdpTransportTarget, UsmUserData,
    bulk_walk_cmd, get_cmd,
    usm3DESEDEPrivProtocol, usmAesCfb128Protocol, usmAesCfb192Protocol, usmAesCfb256Protocol,
    usmDESPrivProtocol, usmHMAC128SHA224AuthProtocol, usmHMAC192SHA256AuthProtocol,
    usmHMAC256SHA384AuthProtocol, usmHMAC384SHA512AuthProtocol, usmHMACMD5AuthProtocol,
    usmHMACSHAAuthProtocol,
)

from .config import Device
from .inventory import mac_from_bytes
from .monitor import Port, short_ifname

log = logging.getLogger("netmon.snmp")

AUTH = {
    "MD5": usmHMACMD5AuthProtocol, "SHA": usmHMACSHAAuthProtocol,
    "SHA1": usmHMACSHAAuthProtocol, "SHA224": usmHMAC128SHA224AuthProtocol,
    "SHA256": usmHMAC192SHA256AuthProtocol, "SHA384": usmHMAC256SHA384AuthProtocol,
    "SHA512": usmHMAC384SHA512AuthProtocol,
}
# AES192/AES256 use the Cisco-compatible key extension.
PRIV = {
    "DES": usmDESPrivProtocol, "3DES": usm3DESEDEPrivProtocol,
    "AES": usmAesCfb128Protocol, "AES128": usmAesCfb128Protocol,
    "AES192": usmAesCfb192Protocol, "AES256": usmAesCfb256Protocol,
}

SYS_DESCR = "1.3.6.1.2.1.1.1.0"
SYS_UPTIME = "1.3.6.1.2.1.1.3.0"
SYS_NAME = "1.3.6.1.2.1.1.5.0"

COLUMNS = {
    "descr":      "1.3.6.1.2.1.2.2.1.2",
    "type":       "1.3.6.1.2.1.2.2.1.3",
    "admin":      "1.3.6.1.2.1.2.2.1.7",
    "oper":       "1.3.6.1.2.1.2.2.1.8",
    "in_errors":  "1.3.6.1.2.1.2.2.1.14",
    "out_errors": "1.3.6.1.2.1.2.2.1.20",
    "name":       "1.3.6.1.2.1.31.1.1.1.1",
    "in_octets":  "1.3.6.1.2.1.31.1.1.1.6",
    "out_octets": "1.3.6.1.2.1.31.1.1.1.10",
    "speed":      "1.3.6.1.2.1.31.1.1.1.15",
    "alias":      "1.3.6.1.2.1.31.1.1.1.18",
    "crc":        "1.3.6.1.2.1.10.7.2.1.3",           # EtherLike-MIB dot3StatsFCSErrors (CRC)
    "vlan":       "1.3.6.1.4.1.9.9.68.1.2.2.1.2",     # vmVlan
    "trunk":      "1.3.6.1.4.1.9.9.46.1.6.1.1.14",    # vlanTrunkPortDynamicStatus
    "in_discards":  "1.3.6.1.2.1.2.2.1.13",           # ifInDiscards (congestion / buffer drops)
    "out_discards": "1.3.6.1.2.1.2.2.1.19",           # ifOutDiscards
    "in_bcast":   "1.3.6.1.2.1.31.1.1.1.9",           # ifHCInBroadcastPkts (broadcast storm / loop)
    "duplex":     "1.3.6.1.2.1.10.7.2.1.19",          # dot3StatsDuplexStatus: 1 unknown, 2 half, 3 full
}
# counters a port may not have; a missing one is "not read" (None), never 0
OPTIONAL_COUNTERS = ("in_discards", "out_discards", "in_bcast")
DUPLEX = {2: "half", 3: "full"}

# Spanning tree (BRIDGE-MIB, default context = VLAN 1 / the CST instance)
STP_CHANGES = "1.3.6.1.2.1.17.2.4.0"                  # dot1dStpTopChanges
STP_SINCE = "1.3.6.1.2.1.17.2.3.0"                    # dot1dStpTimeSinceTopologyChange (ticks)
# CISCO-CONFIG-MAN-MIB: sysUpTime (ticks) of the last running-config change / save
CFG_RUNNING_CHANGED = "1.3.6.1.4.1.9.9.43.1.1.1.0"   # ccmHistoryRunningLastChanged
CFG_RUNNING_SAVED = "1.3.6.1.4.1.9.9.43.1.1.2.0"     # ccmHistoryRunningLastSaved
CFG_STARTUP_CHANGED = "1.3.6.1.4.1.9.9.43.1.1.3.0"   # ccmHistoryStartupLastChanged
# CISCO-ERR-DISABLE-MIB cErrDisableIfStatusCause, index ifIndex.vlan (0 = whole port)
ERRDISABLE = "1.3.6.1.4.1.9.9.548.1.3.1.1.2"
ERRDISABLE_CAUSE = {
    1: "udld", 2: "bpduguard", 3: "channel misconfig", 4: "pagp flap", 5: "dtp flap", 6: "link flap",
    7: "l2pt guard", 8: "dot1x security violation", 9: "port security violation", 10: "gbic invalid",
    11: "dhcp rate limit", 12: "unicast flood", 13: "vmps", 14: "storm control", 15: "inline power",
    16: "arp inspection", 17: "loopback", 18: "packet buffer", 19: "mac limit",
}
# Transceiver light levels: CISCO-ENTITY-SENSOR-MIB values + ENTITY-MIB names
SENSOR = {
    "type":      "1.3.6.1.4.1.9.9.91.1.1.1.1.1",       # entSensorType, 14 = dBm
    "precision": "1.3.6.1.4.1.9.9.91.1.1.1.1.3",
    "value":     "1.3.6.1.4.1.9.9.91.1.1.1.1.4",
    "name":      "1.3.6.1.2.1.47.1.1.1.1.7",           # entPhysicalName "Te1/1/1 Receive Power Sensor"
    "thr_rel":   "1.3.6.1.4.1.9.9.91.1.2.1.1.3",       # entSensorThresholdRelation 1 lt, 2 le, 3 gt, 4 ge
    "thr_val":   "1.3.6.1.4.1.9.9.91.1.2.1.1.4",       # entSensorThresholdValue
}
SENSOR_DBM = 14
_OPTIC_NAME = re.compile(r"^(?P<ifname>[A-Za-z\-]+[0-9/.:]+)\s+.*?(?P<dir>receive|rx|transmit|tx)\b", re.I)
CDP = {
    "device":   "1.3.6.1.4.1.9.9.23.1.2.1.1.6",
    "port":     "1.3.6.1.4.1.9.9.23.1.2.1.1.7",
    "platform": "1.3.6.1.4.1.9.9.23.1.2.1.1.8",
}
SYS_CONTACT = "1.3.6.1.2.1.1.4.0"
SYS_LOCATION = "1.3.6.1.2.1.1.6.0"
NTP_STATUS = "1.3.6.1.4.1.9.9.168.1.1.11.0"          # CISCO-NTP-MIB cntpSysSrvStatus

HEALTH = {
    "cpu":        "1.3.6.1.4.1.9.9.109.1.1.1.1.7",     # cpmCPUTotal1minRev (%)
    "mem_used":   "1.3.6.1.4.1.9.9.109.1.1.1.1.12",    # cpmCPUMemoryUsed (KB)
    "mem_free":   "1.3.6.1.4.1.9.9.109.1.1.1.1.13",    # cpmCPUMemoryFree (KB)
    "temp_descr": "1.3.6.1.4.1.9.9.13.1.3.1.2",        # CISCO-ENVMON-MIB
    "temp_value": "1.3.6.1.4.1.9.9.13.1.3.1.3",
    "temp_state": "1.3.6.1.4.1.9.9.13.1.3.1.6",
    "fan_descr":  "1.3.6.1.4.1.9.9.13.1.4.1.2",
    "fan_state":  "1.3.6.1.4.1.9.9.13.1.4.1.3",
    "psu_descr":  "1.3.6.1.4.1.9.9.13.1.5.1.2",
    "psu_state":  "1.3.6.1.4.1.9.9.13.1.5.1.3",
}
POE = {
    "budget":     "1.3.6.1.2.1.105.1.3.1.1.2",         # pethMainPsePower (W), per stack member
    "used":       "1.3.6.1.2.1.105.1.3.1.1.4",         # pethMainPseConsumptionPower (W)
    "port_mw":    "1.3.6.1.4.1.9.9.402.1.2.1.9",       # cpeExtPsePortPwrConsumption (mW)
}
FDB = {
    "vlans":      "1.3.6.1.4.1.9.9.46.1.3.1.1.2",      # vtpVlanState (index 1.<vlan>)
    "fdb_port":   "1.3.6.1.2.1.17.4.3.1.2",            # dot1dTpFdbPort (per-VLAN context)
    "fdb_status": "1.3.6.1.2.1.17.4.3.1.3",            # 3 = learned
    "bridge_if":  "1.3.6.1.2.1.17.1.4.1.2",            # dot1dBasePortIfIndex
    "qfdb_port":  "1.3.6.1.2.1.17.7.1.2.2.1.2",        # Q-BRIDGE fallback (no context)
    "arp":        "1.3.6.1.2.1.4.22.1.2",              # ipNetToMediaPhysAddress
    "arp_phys":   "1.3.6.1.2.1.4.35.1.4",              # ipNetToPhysicalPhysAddress (newer IOS-XE)
}

# ethernetCsmacd, ieee8023adLag (port-channel). Add 53 to include SVIs (Vlan interfaces).
IF_TYPES = {6, 161}
OPER = {1: "up", 2: "down", 3: "testing", 4: "unknown", 5: "dormant", 6: "notPresent", 7: "lowerLayerDown"}
ADMIN = {1: "up", 2: "down", 3: "testing"}


class SnmpError(Exception):
    pass


# The columns every port status depends on. If one of them cannot be read completely,
# the poll fails instead of guessing (a missing ifOperStatus must never look like "down").
REQUIRED = ("type", "descr", "admin", "oper")


def error_kind(msg: str) -> str:
    """Classify an SNMP failure so the dashboard says WHY a switch is not answering."""
    m = msg.lower()
    if any(w in m for w in ("unknownusername", "unknown user", "digest",
                            "decryptionerror", "decryption error", "unsupportedseclevel",
                            "authorization", "authenticationfailure")):
        return "auth"         # switch answers, but rejects our SNMPv3 user/keys
    if "timeout" in m or "no snmp response" in m or "timed out" in m:
        return "timeout"      # nothing came back: switch off, path down, ACL, or wrong IP
    return "error"


def _text(v) -> str:
    try:
        return bytes(v).decode("utf-8", "replace").strip("\x00 ").strip()
    except Exception:
        return v.prettyPrint()


class SnmpBackend:
    def __init__(self):
        self._engines: dict[str, SnmpEngine] = {}

    def _engine(self, dev: Device) -> SnmpEngine:
        # one engine per device so different SNMPv3 keys never clash
        if dev.name not in self._engines:
            self._engines[dev.name] = SnmpEngine()
        return self._engines[dev.name]

    def _auth(self, dev: Device) -> UsmUserData:
        c = dev.cred
        if c is None:
            raise SnmpError("no SNMPv3 credential loaded for this device")
        try:
            auth = AUTH[c.auth_protocol.upper()]
            priv = PRIV[c.priv_protocol.upper()]
        except KeyError as e:
            raise SnmpError(f"unsupported SNMPv3 protocol {e}") from None
        if not c.auth_key or not c.priv_key:
            raise SnmpError("authPriv requires both an auth key and a privacy key")
        return UsmUserData(
            c.user,
            authKey=c.auth_key.reveal(), privKey=c.priv_key.reveal(),
            authProtocol=auth, privProtocol=priv,
        )

    async def _target(self, dev: Device):
        return await UdpTransportTarget.create(
            (dev.host, dev.snmp.port), timeout=dev.snmp.timeout, retries=dev.snmp.retries)

    async def _get(self, dev, target, *oids):
        err, status, idx, vbs = await get_cmd(
            self._engine(dev), self._auth(dev), target, ContextData(),
            *[ObjectType(ObjectIdentity(o)) for o in oids])
        if err:
            raise SnmpError(str(err))
        if status:
            raise SnmpError(status.prettyPrint())
        return [v for _, v in vbs]

    async def _get_optional(self, dev, target, *oids) -> list:
        """GET that returns None for objects the switch doesn't support."""
        try:
            vals = await self._get(dev, target, *oids)
        except SnmpError:
            return [None] * len(oids)
        return [None if v.__class__.__name__ in ("NoSuchObject", "NoSuchInstance", "EndOfMibView") else v
                for v in vals]

    async def _walk(self, dev, target, oid, context: str = "", required: bool = False) -> dict[tuple, object]:
        """Walk one column; returns {index_tuple: value}.
        required=True: an error status raises instead of silently returning a partial column."""
        base = tuple(int(x) for x in oid.split("."))
        out = {}
        async for err, status, idx, vbs in bulk_walk_cmd(
                self._engine(dev), self._auth(dev), target, ContextData(contextName=context), 0, 30,
                ObjectType(ObjectIdentity(oid)), lexicographicMode=False):
            if err:
                raise SnmpError(str(err))
            if status:      # e.g. noSuchName: the MIB is not supported -> empty column
                if required:
                    raise SnmpError(f"walk of {oid} failed: {status.prettyPrint()}")
                break
            for name, val in vbs:
                o = tuple(name)
                if o[:len(base)] != base:
                    continue
                if val.__class__.__name__ in ("NoSuchObject", "NoSuchInstance", "EndOfMibView"):
                    continue
                out[o[len(base):]] = val
        return out

    def _reset(self, dev: Device):
        """Forget cached SNMPv3 engine state (boots/time) for this device.
        Needed after a switch reboots, otherwise every request keeps failing."""
        eng = self._engines.pop(dev.name, None)
        if eng is not None:
            try:
                eng.close_dispatcher()
            except Exception:
                pass

    async def poll(self, dev: Device) -> dict:
        try:
            return await self._poll(dev)
        except BaseException:
            self._reset(dev)
            raise

    async def _poll(self, dev: Device) -> dict:
        target = await self._target(dev)
        sysdescr, uptime, sysname = await self._get(dev, target, SYS_DESCR, SYS_UPTIME, SYS_NAME)

        cols = {k: await self._walk(dev, target, oid, required=k in REQUIRED) for k, oid in COLUMNS.items()}
        await self._complete_status(dev, target, cols)
        cdp = {k: await self._walk(dev, target, oid) for k, oid in CDP.items()}

        neighbors: dict[int, dict] = {}
        for idx, val in cdp["device"].items():
            ifindex = idx[0]
            neighbors[ifindex] = {
                "device": _text(val),
                "port": _text(cdp["port"].get(idx, "")) if idx in cdp["port"] else "",
                "platform": _text(cdp["platform"][idx]) if idx in cdp["platform"] else "",
            }

        errdis: dict[int, str] = {}
        for idx, cause in (await self._walk(dev, target, ERRDISABLE)).items():
            if idx:
                errdis.setdefault(idx[0], ERRDISABLE_CAUSE.get(int(cause), f"cause {int(cause)}"))

        ports = []
        for idx, t in cols["type"].items():
            if int(t) not in IF_TYPES:
                continue
            i = idx[0]

            def g(col, default=None, conv=int):
                v = cols[col].get(idx)
                return default if v is None else conv(v)

            descr = g("descr", "", _text)
            ports.append(Port(
                ifindex=i,
                name=g("name", "", _text) or short_ifname(descr),
                descr=descr,
                alias=g("alias", "", _text),
                # never default to "down": a value we could not read is "unknown"
                admin=ADMIN.get(g("admin", 0), "unknown"),
                oper=OPER.get(g("oper", 0), "unknown"),
                speed=g("speed", 0),
                vlan=g("vlan"),
                trunk=g("trunk", 2) == 1,
                in_errors=g("in_errors", 0),
                out_errors=g("out_errors", 0),
                crc=g("crc", 0),
                in_octets=g("in_octets", 0),
                out_octets=g("out_octets", 0),
                in_discards=g("in_discards"),
                out_discards=g("out_discards"),
                in_bcast=g("in_bcast"),
                duplex=DUPLEX.get(g("duplex", 0)),
                errdisable=errdis.get(i),
                # a counter the switch did not return is NOT zero: the monitor keeps the last
                # value and computes no rate/errors from it (no phantom traffic spikes)
                missing=tuple(c for c in ("in_octets", "out_octets", "in_errors", "out_errors")
                              if idx not in cols[c]) + (("crc",) if cols["crc"] and idx not in cols["crc"] else ()),
                neighbor=neighbors.get(i),
            ))
        contact, location, ntp = await self._get_optional(dev, target, SYS_CONTACT, SYS_LOCATION, NTP_STATUS)
        stp_tc, stp_since = await self._get_optional(dev, target, STP_CHANGES, STP_SINCE)
        run_chg, run_saved, start_chg = await self._get_optional(
            dev, target, CFG_RUNNING_CHANGED, CFG_RUNNING_SAVED, CFG_STARTUP_CHANGED)
        return {
            "sysname": _text(sysname),
            "sysdescr": _text(sysdescr).splitlines()[0][:200],
            "uptime": int(uptime) // 100,
            "ports": ports,
            "health": await self._health(dev, target),
            "poe": await self._poe(dev, target, ports),
            "info": {"contact": _text(contact) if contact is not None else "",
                     "location": _text(location) if location is not None else "",
                     "ntp": int(ntp) if ntp is not None else None},
            "stp": ({"changes": int(stp_tc), "since_s": int(stp_since) // 100 if stp_since is not None else None}
                    if stp_tc is not None else None),
            # seconds of switch uptime at the last change / save (0 = not since boot)
            "config": ({"running_changed": int(run_chg) // 100,
                        "running_saved": int(run_saved) // 100 if run_saved is not None else None,
                        "startup_changed": int(start_chg) // 100 if start_chg is not None else None}
                       if run_chg is not None else None),
            "optics": await self._optics(dev, target),
        }

    async def _optics(self, dev, target) -> dict:
        """Receive/transmit light level (dBm) of every SFP that reports it, by interface name,
        with the switch's own low-alarm threshold for the receive level when it has one."""
        try:
            types = await self._walk(dev, target, SENSOR["type"])
            dbm = {idx for idx, t in types.items() if int(t) == SENSOR_DBM}
            if not dbm:
                return {}
            prec = await self._walk(dev, target, SENSOR["precision"])
            vals = await self._walk(dev, target, SENSOR["value"])
            names = await self._walk(dev, target, SENSOR["name"])
            rel = await self._walk(dev, target, SENSOR["thr_rel"])
            thr = await self._walk(dev, target, SENSOR["thr_val"])
        except SnmpError as e:
            log.info("%s: transceiver sensors not readable: %s", dev.name, e)
            return {}
        out: dict[str, dict] = {}
        for idx in dbm:
            m = _OPTIC_NAME.match(_text(names.get(idx, b"")) if idx in names else "")
            if not m or idx not in vals:
                continue
            scale = 10 ** int(prec.get(idx, 0) or 0)
            o = out.setdefault(short_ifname(m.group("ifname")), {})
            key = "rx" if m.group("dir").lower() in ("receive", "rx") else "tx"
            o[key] = round(int(vals[idx]) / scale, 2)
            if key == "rx":
                # thresholds are indexed <sensor>.<n>; "less than" ones are the low limits
                lows = [int(v) / scale for t, v in thr.items()
                        if t[:-1] == idx and int(rel.get(t, 0)) in (1, 2)]
                if lows:
                    o["rx_low"] = round(max(lows), 2)        # the first (warning) limit reached
        return out

    async def _complete_status(self, dev, target, cols: dict):
        """Make sure every port has BOTH ifAdminStatus and ifOperStatus.
        A walk can come back short (lost/oversized response, agent busy). The missing
        rows are fetched again with a direct GET; anything still missing stays unknown."""
        ports = [idx for idx, t in cols["type"].items() if int(t) in IF_TYPES]
        for col in ("admin", "oper"):
            missing = [idx for idx in ports if idx not in cols[col]]
            for i in range(0, len(missing), 20):
                chunk = missing[i:i + 20]
                vals = await self._get_optional(dev, target, *[
                    COLUMNS[col] + "." + ".".join(str(x) for x in idx) for idx in chunk])
                for idx, v in zip(chunk, vals):
                    if v is not None:
                        cols[col][idx] = v
            still = [idx for idx in ports if idx not in cols[col]]
            if still:
                log.warning("%s: %s missing for %d port(s) after retry; marked unknown",
                            dev.name, "ifOperStatus" if col == "oper" else "ifAdminStatus", len(still))

    async def poll_status(self, dev: Device) -> dict:
        """Light, fast check between full refreshes: only sysUpTime and the up/down state
        of every port (ifAdminStatus + ifOperStatus). Read-only, a few packets per switch."""
        try:
            target = await self._target(dev)
            (uptime,) = await self._get(dev, target, SYS_UPTIME)
            cols = {k: await self._walk(dev, target, COLUMNS[k], required=True) for k in ("type", "admin", "oper")}
            await self._complete_status(dev, target, cols)
        except BaseException:
            self._reset(dev)
            raise
        status = {}
        for idx, t in cols["type"].items():
            if int(t) not in IF_TYPES:
                continue
            a, o = cols["admin"].get(idx), cols["oper"].get(idx)
            status[idx[0]] = (ADMIN.get(int(a), "unknown") if a is not None else "unknown",
                              OPER.get(int(o), "unknown") if o is not None else "unknown")
        return {"uptime": int(uptime) // 100, "status": status}

    async def _health(self, dev, target) -> dict:
        w = {k: await self._walk(dev, target, oid) for k, oid in HEALTH.items()}
        h: dict = {}
        if w["cpu"]:
            h["cpu"] = max(int(v) for v in w["cpu"].values())
        if w["mem_used"] and w["mem_free"]:
            used = sum(int(v) for v in w["mem_used"].values())
            free = sum(int(v) for v in w["mem_free"].values())
            if used + free:
                h["mem_pct"] = round(100 * used / (used + free), 1)
        h["temps"] = [{"name": _text(w["temp_descr"].get(i, "")) or f"sensor {i[0]}",
                       "value": int(w["temp_value"][i]) if i in w["temp_value"] else None,
                       "state": int(st)} for i, st in w["temp_state"].items() if int(st) != 5]
        h["fans"] = [{"name": _text(w["fan_descr"].get(i, "")) or f"fan {i[0]}", "state": int(st)}
                     for i, st in w["fan_state"].items() if int(st) != 5]
        h["psus"] = [{"name": _text(w["psu_descr"].get(i, "")) or f"PSU {i[0]}", "state": int(st)}
                     for i, st in w["psu_state"].items() if int(st) != 5]
        return h

    async def _poe(self, dev, target, ports) -> dict | None:
        budget = await self._walk(dev, target, POE["budget"])
        if not budget:
            return None
        used = await self._walk(dev, target, POE["used"])
        per_port = await self._walk(dev, target, POE["port_mw"])
        # (stack member, port number) -> interface name ending in "<member>/0/<port>"
        by_suffix = {}
        for p in ports:
            m = re.match(r"^[A-Za-z]+(\d+)/0/(\d+)$", p.name)
            if m:
                by_suffix[(int(m.group(1)), int(m.group(2)))] = p.name
        port_w = {}
        for idx, mw in per_port.items():
            if len(idx) >= 2 and int(mw) > 0 and (idx[0], idx[1]) in by_suffix:
                port_w[by_suffix[(idx[0], idx[1])]] = round(int(mw) / 1000, 1)
        return {"budget_w": float(sum(int(v) for v in budget.values())),
                "used_w": float(sum(int(v) for v in used.values())),
                "ports": port_w}

    async def poll_fdb(self, dev: Device) -> dict:
        """MAC address table (per VLAN, Cisco community/context indexing) and ARP table."""
        try:
            return await self._poll_fdb(dev)
        except BaseException:
            self._reset(dev)
            raise

    async def _poll_fdb(self, dev: Device) -> dict:
        """Cisco keeps one bridge (MAC) table per VLAN. Over SNMPv3 each VLAN is read in the
        context "vlan-<id>"; the switch must allow those contexts for our group
        (snmp-server group <group> v3 priv read <view> context vlan- match prefix).
        One VLAN that fails never loses the others, and the result says what could not be read."""
        target = await self._target(dev)
        seen: dict[str, tuple[str, int | None, int]] = {}
        notes: list[str] = []
        try:
            vlan_rows = await self._walk(dev, target, FDB["vlans"])
        except SnmpError as e:
            vlan_rows, notes = {}, [f"VLAN list not readable: {e}"]
        vlans = [idx[-1] for idx, st in vlan_rows.items() if int(st) == 1 and not 1002 <= idx[-1] <= 1005]
        failed: list[int] = []
        for vlan in vlans:
            try:
                got = await self._bridge_table(dev, target, f"vlan-{vlan}", vlan)
            except SnmpError:
                failed.append(vlan)
                continue
            for m in got:
                seen.setdefault(m[0], m)
        if failed:
            notes.append(f"{len(failed)} of {len(vlans)} VLAN MAC tables not readable (e.g. VLAN {failed[0]}): "
                         "allow the SNMPv3 contexts on the switch with "
                         "'snmp-server group <group> v3 priv read <view> context vlan- match prefix'")
        per_vlan_empty = not seen and len(vlans) > 1
        if not seen:
            # no per-VLAN contexts: Q-BRIDGE (all VLANs at once) or the default context (VLAN 1)
            try:
                qfdb = await self._walk(dev, target, FDB["qfdb_port"])
                bridge = await self._walk(dev, target, FDB["bridge_if"])
                for idx, bport in qfdb.items():
                    if len(idx) == 7:
                        ifindex = bridge.get((int(bport),))
                        if ifindex is not None:
                            seen.setdefault(mac_from_bytes(idx[1:]), (mac_from_bytes(idx[1:]), idx[0], int(ifindex)))
                if not seen:
                    for m in await self._bridge_table(dev, target, "", None):
                        seen.setdefault(m[0], m)
            except SnmpError as e:
                notes.append(f"bridge table not readable: {e}")
            if per_vlan_empty and seen and not failed:
                # every VLAN came back empty but the default context (VLAN 1) did not: the switch
                # answers the vlan-<id> contexts without data, i.e. our SNMPv3 group may not read them
                notes.append(f"the {len(vlans)} per-VLAN MAC tables came back empty, only VLAN 1 was read: "
                             "allow the SNMPv3 contexts on the switch with "
                             "'snmp-server group <group> v3 priv read <view> context vlan- match prefix'")
        arp = []
        try:
            for idx, val in (await self._walk(dev, target, FDB["arp"])).items():
                if len(idx) == 5:
                    arp.append((".".join(str(x) for x in idx[1:]), mac_from_bytes(bytes(val))))
            if not arp:     # newer IOS-XE fills only the ipNetToPhysical table
                for idx, val in (await self._walk(dev, target, FDB["arp_phys"])).items():
                    # index: ifIndex, addressType (1 = IPv4), length 4, a, b, c, d
                    if len(idx) == 7 and idx[1] == 1 and idx[2] == 4:
                        arp.append((".".join(str(x) for x in idx[3:]), mac_from_bytes(bytes(val))))
        except SnmpError as e:
            notes.append(f"ARP table not readable: {e}")
        return {"macs": list(seen.values()), "arp": arp, "vlans": len(vlans), "vlan_ids": sorted(vlans),
                "vlans_failed": len(failed), "notes": notes}

    async def _bridge_table(self, dev, target, ctx: str, vlan: int | None) -> list[tuple[str, int | None, int]]:
        # required: a refused context (e.g. authorizationError) is a failed VLAN, not an empty one
        fdb = await self._walk(dev, target, FDB["fdb_port"], ctx, required=bool(ctx))
        if not fdb:
            return []
        status = await self._walk(dev, target, FDB["fdb_status"], ctx)
        bridge = await self._walk(dev, target, FDB["bridge_if"], ctx)
        out = []
        for idx, bport in fdb.items():
            if len(idx) != 6 or int(status.get(idx, 3)) != 3:      # 3 = learned (not self/static)
                continue
            ifindex = bridge.get((int(bport),))
            if ifindex is not None:
                out.append((mac_from_bytes(idx), vlan, int(ifindex)))
        return out
