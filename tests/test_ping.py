"""ICMP checks: parsing, and how ping and SNMP together decide a switch's state."""
import asyncio

import pytest

from netmon.config import AlertsCfg, Config, Device, PingCfg
from netmon.db import Database
from netmon.monitor import Monitor
from netmon.ping import PingError, parse_ping, ping_command

LINUX_OK = """PING 10.0.0.1 (10.0.0.1) 56(84) bytes of data.
64 bytes from 10.0.0.1: icmp_seq=1 ttl=255 time=0.412 ms
64 bytes from 10.0.0.1: icmp_seq=2 ttl=255 time=0.588 ms

--- 10.0.0.1 ping statistics ---
3 packets transmitted, 2 received, 33.3333% packet loss, time 402ms
rtt min/avg/max/mdev = 0.412/0.500/0.588/0.088 ms
"""
LINUX_DOWN = """PING 10.0.0.9 (10.0.0.9) 56(84) bytes of data.

--- 10.0.0.9 ping statistics ---
3 packets transmitted, 0 received, 100% packet loss, time 2050ms
"""
WINDOWS_OK = """Pinging 10.0.0.1 with 32 bytes of data:
Reply from 10.0.0.1: bytes=32 time<1ms TTL=255
Reply from 10.0.0.1: bytes=32 time=2ms TTL=255
Reply from 10.0.0.1: bytes=32 time=3ms TTL=255

Ping statistics for 10.0.0.1:
    Packets: Sent = 3, Received = 3, Lost = 0 (0% loss),
"""
WINDOWS_UNREACH = """Pinging 10.0.0.9 with 32 bytes of data:
Reply from 10.0.0.50: Destination host unreachable.
Request timed out.
Request timed out.
"""


def test_parse_linux():
    assert parse_ping(LINUX_OK, 3) == {"sent": 3, "received": 2, "loss": 33.3, "rtt": 0.5}
    assert parse_ping(LINUX_DOWN, 3) == {"sent": 3, "received": 0, "loss": 100.0, "rtt": None}


def test_parse_windows():
    assert parse_ping(WINDOWS_OK, 3) == {"sent": 3, "received": 3, "loss": 0.0, "rtt": 2.0}
    # "Destination host unreachable" comes from a router, not the switch: not a reply
    assert parse_ping(WINDOWS_UNREACH, 3)["loss"] == 100.0


def test_command_is_safe():
    assert ping_command("10.0.0.1", 3, 1, windows=False) == ["ping", "-n", "-c", "3", "-W", "1", "-i", "0.2", "10.0.0.1"]
    assert ping_command("10.0.0.1", 3, 1, windows=True) == ["ping", "-n", "3", "-w", "1000", "10.0.0.1"]
    for bad in ("-f", "10.0.0.1 -f", ""):
        with pytest.raises(PingError):
            ping_command(bad, 3, 1)


class NoNotify:
    async def send(self, *a, **k):
        pass


def make(tmp_path):
    cfg = Config(db_path=str(tmp_path / "t.db"), alerts=AlertsCfg(notify_delay_seconds=0),
                 ping=PingCfg(loss_warning_percent=20, rtt_warning_ms=100))
    m = Monitor(cfg, Database(cfg.db_path), NoNotify())
    m.add_device(Device("SW", "10.0.0.1", "access", 1))
    m.polls = []
    m.poll_request = m.polls.append
    m.apply_snapshot("SW", {"sysname": "SW", "sysdescr": "Cisco", "uptime": 100, "ports": []})
    return m


OK = {"sent": 3, "received": 3, "loss": 0.0, "rtt": 1.0}
DEAD = {"sent": 3, "received": 0, "loss": 100.0, "rtt": None}


def run(fn):
    async def go():
        fn()
    asyncio.run(go())


def test_snmp_down_but_ping_ok_is_a_warning(tmp_path):
    def body():
        m = make(tmp_path)
        m.apply_ping("SW", OK)
        for _ in range(3):
            m.apply_poll_failure("SW", "No SNMP response received before timeout", "timeout")
        a = m.active["SW|*"]
        assert a["severity"] == "warning" and "SNMP not answering" in a["message"]
        assert m.device_status(m.devices["SW"]) == "warning"
        # then ping stops as well: now the switch itself is down
        m.apply_ping("SW", DEAD)
        a = m.active["SW|*"]
        assert a["severity"] == "critical" and "Switch DOWN" in a["message"]
        assert m.device_status(m.devices["SW"]) == "down"
    run(body)


def test_ping_stop_triggers_snmp_check(tmp_path):
    def body():
        m = make(tmp_path)
        m.apply_ping("SW", OK)
        m.apply_ping("SW", DEAD)
        assert m.polls == ["SW"]
        assert "SW|#loss" not in m.active              # total loss is the "down" check's job
    run(body)


def test_packet_loss_and_slow_ping_warnings(tmp_path):
    def body():
        m = make(tmp_path)
        lossy = {"sent": 3, "received": 2, "loss": 33.3, "rtt": 1.0}
        m.apply_ping("SW", lossy)
        assert "SW|#loss" not in m.active               # one bad check is not enough
        m.apply_ping("SW", lossy)
        assert "SW|#loss" in m.active
        m.apply_ping("SW", OK)
        assert "SW|#loss" not in m.active
        slow = {"sent": 3, "received": 3, "loss": 0.0, "rtt": 250.0}
        m.apply_ping("SW", slow)
        m.apply_ping("SW", slow)
        assert "Slow ping" in m.active["SW|#rtt"]["message"]
        assert m.device_dict(m.devices["SW"])["ping"]["rtt"] == 250.0
    run(body)
