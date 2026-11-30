"""Real-switch cases: an unused (notconnect) port is plain Down, and graphs never show
traffic that did not happen (missing counters, resets, counter jumps on a down port)."""
import asyncio

from netmon.config import AlertsCfg, Config, Device
from netmon.db import Database
from netmon.monitor import Monitor, Port


class NoNotify:
    async def send(self, *a, **k):
        pass


class Hist:
    def __init__(self):
        self.samples = []

    def add(self, device, port, i, o, ts=None):
        self.samples.append((port, i, o))


def make(tmp_path, alert_on="all", confirm=1):
    cfg = Config(db_path=str(tmp_path / "t.db"), confirm_polls=confirm,
                 alerts=AlertsCfg(notify_delay_seconds=0, alert_on=alert_on))
    m = Monitor(cfg, Database(cfg.db_path), NoNotify())
    m.add_device(Device("OC-F2-SW2", "10.6.4.7", "access", 2))
    m.history = Hist()
    m.poll_request = lambda n: None
    return m


def gi3(oper="down", octets=1_000_000_000, **kw):
    """Gi1/0/3: no description, notconnect, counters from before 'clear counters'."""
    d = dict(ifindex=10103, name="Gi1/0/3", descr="GigabitEthernet1/0/3", alias="", oper=oper, speed=10,
             vlan=1029, in_octets=octets, out_octets=octets, crc=2)
    d.update(kw)
    return Port(**d)


def poll(m, *ports, uptime=1000, ago=300):
    d = m.devices["OC-F2-SW2"]
    if d.last_poll:
        d.last_poll -= ago                  # pretend the previous poll was `ago` seconds earlier
    m.apply_snapshot("OC-F2-SW2", {"sysname": "x", "sysdescr": "C3750", "uptime": uptime, "ports": list(ports)})
    return d.ports[10103]


def run(fn):
    async def go():
        return fn()
    return asyncio.run(go())


def test_never_connected_port_is_down_without_alarm(tmp_path):
    def body():
        m = make(tmp_path)
        poll(m, gi3(oper="unknown"))         # state unreadable on the first poll
        poll(m, gi3(oper="down"))            # then readable: down (notconnect)
        assert not m.active
        assert m.devices["OC-F2-SW2"].ports[10103].oper == "down"
    run(body)


def test_used_port_going_down_still_alarms_with_alert_on_all(tmp_path):
    def body():
        m = make(tmp_path)
        poll(m, gi3(oper="up"))
        poll(m, gi3(oper="down"))
        assert "OC-F2-SW2|Gi1/0/3" in m.active
    run(body)


def test_important_port_unknown_then_down_still_alarms(tmp_path):
    def body():
        m = make(tmp_path, alert_on="uplinks")
        up = dict(alias="UPLINK to CORE")
        poll(m, gi3(oper="unknown", **up))
        poll(m, gi3(oper="down", **up))
        assert "OC-F2-SW2|Gi1/0/3" in m.active
    run(body)


def test_no_phantom_traffic_from_a_missing_counter(tmp_path):
    m = make(tmp_path)
    poll(m, gi3(oper="up"))
    p = poll(m, gi3(oper="up", octets=0, missing=("in_octets", "out_octets")))   # walk came back short
    assert p.in_octets == 1_000_000_000 and p.in_bps == 0 and not p.counters_ok
    p = poll(m, gi3(oper="up", octets=1_000_000_000))                            # complete again
    assert p.in_bps == 0                                                          # still no rate (previous was missing)
    p = poll(m, gi3(oper="up", octets=1_000_037_500))
    assert round(p.in_bps) == 1000                                                # 37 500 B in 300 s
    assert [s for s in m.history.samples if s[1] > 1000] == []


def test_counter_jump_on_a_down_port_is_not_traffic(tmp_path):
    m = make(tmp_path)
    poll(m, gi3(oper="down", octets=0))
    p = poll(m, gi3(oper="down", octets=135_000_000))     # the 3.6 Mbps "peak" of the screenshot
    assert p.in_bps == 0 and p.out_bps == 0
    assert all(s[1] == 0 and s[2] == 0 for s in m.history.samples)


def test_impossible_rate_and_reboot_are_ignored(tmp_path):
    m = make(tmp_path)
    poll(m, gi3(oper="up", octets=0))
    p = poll(m, gi3(oper="up", octets=10_000_000_000))     # 266 Mbps on a 10 Mbps port
    assert p.in_bps == 0
    p = poll(m, gi3(oper="up", octets=10_000_037_500), uptime=10)     # switch restarted
    assert p.in_bps == 0


def test_crc_missing_does_not_raise_an_error_alarm(tmp_path):
    def body():
        m = make(tmp_path)
        poll(m, gi3(oper="up"))
        poll(m, gi3(oper="up", missing=("crc",)))
        poll(m, gi3(oper="up", crc=5000))
        assert not any(k.endswith("|err") for k in m.active)
    run(body)
