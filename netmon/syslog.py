"""Syslog receiver: turns Cisco %LINK / %LINEPROTO messages into instant alarms.

On each switch:
    logging host <monitor-ip> transport udp port 5514
    logging source-interface Vlan<mgmt>
    logging trap notifications
"""
from __future__ import annotations

import asyncio
import logging
import re

log = logging.getLogger("netmon.syslog")

# %LINK-3-UPDOWN: Interface GigabitEthernet1/0/5, changed state to down
# %LINEPROTO-5-UPDOWN: Line protocol on Interface Gi1/0/5, changed state to up
# %LINK-5-CHANGED: Interface GigabitEthernet1/0/5, changed state to administratively down
LINK_RE = re.compile(
    r"%(?P<fac>LINK|LINEPROTO)-\d-(?:UPDOWN|CHANGED):.*?Interface\s+(?P<ifname>[A-Za-z\-]+[0-9/.:]+),"
    r"\s*changed state to\s+(?P<state>administratively down|down|up)",
    re.IGNORECASE,
)


# %SW_MATM-4-MACFLAP_NOTIF: Host 0011.2233.4455 in vlan 10 is flapping between port Gi1/0/1 and port Gi1/0/2
MACFLAP_RE = re.compile(r"%SW_MATM-\d-MACFLAP_NOTIF:\s*Host\s+(?P<mac>[0-9a-fA-F.:]+)\s+in\s+vlan\s+(?P<vlan>\d+)"
                        r"\s+is flapping between port\s+(?P<p1>\S+)\s+and port\s+(?P<p2>\S+)", re.IGNORECASE)
# %PM-4-ERR_DISABLE: bpduguard error detected on Gi1/0/5, putting Gi1/0/5 in err-disable state
ERRDIS_RE = re.compile(r"%PM-\d-ERR_DISABLE:\s*(?P<cause>[\w\- ]+?) error detected on (?P<ifname>[A-Za-z\-]+[0-9/.:]+)",
                       re.IGNORECASE)
# %SYS-5-CONFIG_I: Configured from console by admin on vty0 (10.1.2.3)
CONFIG_RE = re.compile(r"%SYS-\d-CONFIG_I:\s*Configured from (?P<src>\S+) by (?P<by>.+?)\s*$", re.IGNORECASE)


def parse_hint(text: str):
    """Other messages NetMon uses as hints: ('macflap', mac, vlan, [p1, p2]),
    ('errdisable', ifname, cause) or ('config', who). None when not one of them."""
    m = MACFLAP_RE.search(text)
    if m:
        return "macflap", m.group("mac"), m.group("vlan"), [m.group("p1").rstrip(","), m.group("p2").rstrip(",.")]
    m = ERRDIS_RE.search(text)
    if m:
        return "errdisable", m.group("ifname"), m.group("cause")
    m = CONFIG_RE.search(text.strip())
    if m:
        return "config", m.group("by")
    return None


def parse_link_message(text: str):
    m = LINK_RE.search(text)
    if not m:
        return None
    state = m.group("state").lower()
    if state == "administratively down":
        state = "admin_down"
    # LINEPROTO "up" is the true signal a link carries traffic; LINK "up" arrives a bit earlier.
    if state == "up" and m.group("fac").upper() == "LINK":
        return None
    return m.group("ifname"), state


class _Proto(asyncio.DatagramProtocol):
    def __init__(self, monitor):
        self.monitor = monitor

    def datagram_received(self, data, addr):
        text = data.decode("utf-8", "replace")
        parsed = parse_link_message(text)
        if not parsed:
            hint = parse_hint(text)
            device = self.monitor.find_device_by_ip(addr[0]) if hint else None
            if not device:
                return
            if hint[0] == "macflap":
                self.monitor.apply_mac_flap(device, hint[1], hint[2], hint[3])
            elif hint[0] == "errdisable":
                self.monitor.apply_errdisable_hint(device, hint[1], hint[2])
            else:
                self.monitor.apply_config_hint(device, hint[1])
            return
        device = self.monitor.find_device_by_ip(addr[0])
        if not device:
            log.warning("syslog link message from unknown device %s: %s", addr[0], text.strip())
            return
        ifname, state = parsed
        self.monitor.apply_port_status(device, ifname, state, source="syslog")


async def start_syslog(monitor, host: str, port: int):
    loop = asyncio.get_running_loop()
    transport, _ = await loop.create_datagram_endpoint(lambda: _Proto(monitor), local_addr=(host, port))
    log.info("syslog listening on udp/%s", port)
    return transport
