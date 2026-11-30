import asyncio

import pytest

from netmon.config import AlertsCfg, Config, Device
from netmon.db import Database
from netmon.monitor import Monitor, Port, short_hostname, short_ifname
from netmon.syslog import parse_link_message


class FakeNotifier:
    def __init__(self):
        self.sent = []

    async def send(self, alarm, ctx, recovered):
        self.sent.append(("recovered" if recovered else "alarm", alarm["message"]))


def make(tmp_path, delay=0, alert_on="uplinks", confirm=1):
    cfg = Config(db_path=str(tmp_path / "t.db"), confirm_polls=confirm, alerts=AlertsCfg(notify_delay_seconds=delay, alert_on=alert_on))
    n = FakeNotifier()
    m = Monitor(cfg, Database(cfg.db_path), n)
    m.add_device(Device("CORE", "10.0.0.1", "core", 0))
    m.add_device(Device("F1-SW1", "10.0.1.11", "access", 1))
    return m, n


def snap(*ports):
    return {"sysname": "x", "sysdescr": "Cisco", "uptime": 100, "ports": list(ports)}


def uplink(oper="up", nb=True):
    return Port(ifindex=61, name="Te1/1/1", descr="TenGigabitEthernet1/1/1", alias="UPLINK to CORE",
                oper=oper, speed=10000, trunk=True,
                neighbor={"device": "CORE.corp.local", "port": "TenGigabitEthernet1/0/1"} if nb else None)


def pc(oper="up"):
    return Port(ifindex=5, name="Gi1/0/5", descr="GigabitEthernet1/0/5", alias="Room 101 PC", oper=oper, vlan=10)


async def settle():
    await asyncio.sleep(0.05)


def test_names():
    assert short_ifname("GigabitEthernet1/0/5") == "Gi1/0/5"
    assert short_ifname("TenGigabitEthernet1/1/1") == "Te1/1/1"
    assert short_ifname("Port-channel1") == "Po1"
    assert short_hostname("F1-SW1.corp.local") == "f1-sw1"
    assert short_hostname("N9K(FDO1234)") == "n9k"


@pytest.mark.parametrize("msg,expected", [
    ("%LINK-3-UPDOWN: Interface GigabitEthernet1/0/5, changed state to down", ("GigabitEthernet1/0/5", "down")),
    ("<187>12: *Nov 4: %LINEPROTO-5-UPDOWN: Line protocol on Interface Te1/1/1, changed state to up", ("Te1/1/1", "up")),
    ("%LINK-5-CHANGED: Interface Gi1/0/2, changed state to administratively down", ("Gi1/0/2", "admin_down")),
    ("%LINK-3-UPDOWN: Interface Gi1/0/5, changed state to up", None),     # wait for LINEPROTO up
    ("%SYS-5-CONFIG_I: Configured from console", None),
])
def test_syslog_parse(msg, expected):
    assert parse_link_message(msg) == expected


def test_uplink_down_raises_alarm_and_notifies(tmp_path):
    async def run():
        m, n = make(tmp_path)
        m.apply_snapshot("CORE", snap())
        m.apply_snapshot("F1-SW1", snap(uplink(), pc()))
        assert len(m.db.links()) == 1                      # learned from CDP
        m.apply_port_status("F1-SW1", "TenGigabitEthernet1/1/1", "down")
        assert list(m.active) == ["F1-SW1|Te1/1/1"]
        await settle()
        assert n.sent == [("alarm", "Link down: F1-SW1 Te1/1/1 (UPLINK to CORE) ⇄ CORE Te1/0/1")]
        # link comes back (CDP neighbour returns)
        m.apply_snapshot("F1-SW1", snap(uplink("up"), pc()))
        assert not m.active
        await settle()
        assert n.sent[-1][0] == "recovered"
    asyncio.run(run())


def test_pc_port_down_is_only_an_event(tmp_path):
    async def run():
        m, n = make(tmp_path)
        m.apply_snapshot("F1-SW1", snap(uplink(), pc()))
        m.apply_snapshot("F1-SW1", snap(uplink(), pc("down")))
        await settle()
        assert not m.active and not n.sent
        assert any("Gi1/0/5" in (e["port"] or "") for e in m.db.recent_events())
    asyncio.run(run())


def test_alert_on_all(tmp_path):
    async def run():
        m, _ = make(tmp_path, alert_on="all")
        m.apply_snapshot("F1-SW1", snap(pc()))
        m.apply_snapshot("F1-SW1", snap(pc("down")))
        assert "F1-SW1|Gi1/0/5" in m.active
    asyncio.run(run())


def test_flap_within_delay_sends_nothing(tmp_path):
    async def run():
        m, n = make(tmp_path, delay=0.2)
        m.apply_snapshot("CORE", snap())
        m.apply_snapshot("F1-SW1", snap(uplink(), pc()))
        m.apply_port_status("F1-SW1", "Te1/1/1", "down")
        m.apply_port_status("F1-SW1", "Te1/1/1", "up")
        await asyncio.sleep(0.3)
        assert not m.active and not n.sent
    asyncio.run(run())


def test_known_link_stays_critical_after_cdp_ages_out(tmp_path):
    async def run():
        m, _ = make(tmp_path)
        m.apply_snapshot("CORE", snap())
        m.apply_snapshot("F1-SW1", snap(uplink(), pc()))
        # next poll: link is down and CDP neighbour has disappeared
        m.apply_snapshot("F1-SW1", snap(uplink("down", nb=False), pc()))
        assert "F1-SW1|Te1/1/1" in m.active
        assert m.links()[0]["status"] == "down"
    asyncio.run(run())


def test_admin_shutdown_clears_alarm(tmp_path):
    async def run():
        m, _ = make(tmp_path)
        m.apply_snapshot("CORE", snap())
        m.apply_snapshot("F1-SW1", snap(uplink(), pc()))
        m.apply_port_status("F1-SW1", "Te1/1/1", "down")
        assert m.active
        m.apply_port_status("F1-SW1", "Te1/1/1", "admin_down")
        assert not m.active
    asyncio.run(run())


def test_device_unreachable_after_threshold(tmp_path):
    async def run():
        m, n = make(tmp_path)
        m.apply_snapshot("F1-SW1", snap(uplink(), pc()))
        for _ in range(m.cfg.fail_threshold - 1):
            m.apply_poll_failure("F1-SW1", "timeout")
        assert not m.active
        m.apply_poll_failure("F1-SW1", "timeout")
        assert "F1-SW1|*" in m.active
        assert m.device_dict(m.devices["F1-SW1"])["status"] == "down"
        await settle()
        m.apply_snapshot("F1-SW1", snap(uplink(), pc()))
        assert not m.active
        await settle()
        assert [k for k, _ in n.sent] == ["alarm", "recovered"]
    asyncio.run(run())


def test_alarm_survives_restart_without_duplicate(tmp_path):
    async def run():
        m, _ = make(tmp_path)
        m.apply_snapshot("CORE", snap())
        m.apply_snapshot("F1-SW1", snap(uplink(), pc()))
        m.apply_port_status("F1-SW1", "Te1/1/1", "down")
        # restart: new monitor on the same database, link still down
        m2, _ = make(tmp_path)
        assert "F1-SW1|Te1/1/1" in m2.active
        m2.apply_snapshot("CORE", snap())
        m2.apply_snapshot("F1-SW1", snap(uplink("down", nb=False), pc()))
        assert len(m2.db.active_alarms()) == 1
    asyncio.run(run())


def core_end(oper="up"):
    return Port(ifindex=1, name="Te1/0/1", descr="TenGigabitEthernet1/0/1", alias="to F1-SW1",
                oper=oper, speed=10000, trunk=True,
                neighbor={"device": "F1-SW1.corp.local", "port": "TenGigabitEthernet1/1/1"})


def test_one_broken_link_is_one_alarm(tmp_path):
    """Both ends of the same cable report down: one problem, not two."""
    async def run():
        m, n = make(tmp_path)
        m.apply_snapshot("CORE", snap(core_end()))
        m.apply_snapshot("F1-SW1", snap(uplink(), pc()))
        m.apply_port_status("F1-SW1", "TenGigabitEthernet1/1/1", "down")
        m.apply_port_status("CORE", "TenGigabitEthernet1/0/1", "down")
        assert list(m.active) == ["F1-SW1|Te1/1/1"]
        assert m.active["F1-SW1|Te1/1/1"]["also"] == ["CORE|Te1/0/1"]
        assert m.port_alarmed("CORE", "Te1/0/1") and m.port_alarmed("F1-SW1", "Te1/1/1")
        await settle()
        assert len([s for s in n.sent if s[0] == "alarm"]) == 1
        # the access end comes back first, the core end is still down: still one open problem
        m.apply_port_status("F1-SW1", "TenGigabitEthernet1/1/1", "up")
        assert list(m.active) == ["CORE|Te1/0/1"]
        m.apply_port_status("CORE", "TenGigabitEthernet1/0/1", "up")
        assert not m.active and not m._aliases
    asyncio.run(run())


def _err_port(errors):
    p = pc()
    p.in_errors = errors
    return p


def test_errors_alarm_counts_up_and_clears_after_clean_polls(tmp_path):
    async def run():
        m, _ = make(tmp_path, alert_on="all")
        m.cfg.thresholds.errors_per_poll = 10
        m.apply_snapshot("F1-SW1", snap(_err_port(0)))
        m.apply_snapshot("F1-SW1", snap(_err_port(50)))
        key = "F1-SW1|Gi1/0/5|err"
        assert key in m.active and "+50 in the last poll" in m.active[key]["message"]
        m.apply_snapshot("F1-SW1", snap(_err_port(80)))
        assert "+30 in the last poll" in m.active[key]["message"]
        assert "+80 since the problem started" in m.active[key]["message"]
        assert "+80 since" in m.db.active_alarms()[0]["message"]
        for _ in range(3):
            m.apply_snapshot("F1-SW1", snap(_err_port(80)))
        assert key not in m.active
    asyncio.run(run())


def test_port_up_by_light_check_asks_for_full_reading(tmp_path):
    """UTIL must not stay empty for 5 minutes after an uplink returns."""
    async def run():
        m, _ = make(tmp_path)
        asked = []
        m.poll_request = asked.append
        m.apply_snapshot("CORE", snap())
        m.apply_snapshot("F1-SW1", snap(uplink("down"), pc()))
        m.apply_status("F1-SW1", {"uptime": 200, "status": {61: ("up", "up"), 5: ("up", "up")}})
        assert m.devices["F1-SW1"].ports[61].oper == "up"
        assert "F1-SW1" in asked
    asyncio.run(run())


def _trunk_desc_port(oper="down", octets=0, ifindex=48, name="Fa0/48"):
    return Port(ifindex=ifindex, name=name, descr="FastEthernet0/48", alias="TRUNK-PORT",
                oper=oper, speed=100, in_octets=octets, out_octets=octets)


def make_desc(tmp_path):
    cfg = Config(db_path=str(tmp_path / "d.db"), confirm_polls=1,
                 alerts=AlertsCfg(alert_on="uplinks", notify_delay_seconds=0, critical_description_regex="(?i)trunk|uplink"))
    m = Monitor(cfg, Database(cfg.db_path), FakeNotifier())
    m.add_device(Device("SW", "10.0.0.9", "access", 1))
    return m


def test_never_used_described_port_does_not_alarm(tmp_path):
    """Fa0/48 'TRUNK-PORT': notconnect, 0 packets since boot -> Down (never used), no alarm."""
    async def run():
        m = make_desc(tmp_path)
        m.apply_snapshot("SW", snap(_trunk_desc_port()))
        assert not m.active
        p = {x["name"]: x for x in m.device_dict(m.devices["SW"])["ports"]}["Fa0/48"]
        assert p["never_used"] is True and p["watch"] is None
    asyncio.run(run())


def test_described_port_with_traffic_still_alarms(tmp_path):
    async def run():
        m = make_desc(tmp_path)
        m.apply_snapshot("SW", snap(_trunk_desc_port(octets=12345)))
        assert list(m.active) == ["SW|Fa0/48"]
    asyncio.run(run())


def test_described_port_that_was_up_alarms_when_it_goes_down(tmp_path):
    async def run():
        m = make_desc(tmp_path)
        m.apply_snapshot("SW", snap(_trunk_desc_port(oper="up")))
        # counters stay 0 (e.g. nothing sent yet) but NetMon saw it up: a real failure
        m.apply_snapshot("SW", snap(_trunk_desc_port(oper="down")))
        assert list(m.active) == ["SW|Fa0/48"]
    asyncio.run(run())


def test_unreadable_counters_are_not_never_used(tmp_path):
    async def run():
        m = make_desc(tmp_path)
        p = _trunk_desc_port()
        p.missing = ("in_octets", "out_octets")
        m.apply_snapshot("SW", snap(p))
        assert list(m.active) == ["SW|Fa0/48"]       # don't guess: keep alarming
    asyncio.run(run())


def test_old_alarm_on_never_used_port_is_cleared(tmp_path):
    async def run():
        m = make_desc(tmp_path)
        m._raise("SW|Fa0/48", "SW", "Fa0/48", "critical", "Link down: SW Fa0/48 (TRUNK-PORT)")
        m.apply_snapshot("SW", snap(_trunk_desc_port()))
        assert not m.active
    asyncio.run(run())


# ---------------------------------------------------------------- core alarm policy
def make_core(tmp_path, core_switches=None, core_role=True):
    cfg = Config(db_path=str(tmp_path / "c.db"), confirm_polls=1,
                 alerts=AlertsCfg(alert_on="core", notify_delay_seconds=0, core_switches=core_switches or []))
    m = Monitor(cfg, Database(cfg.db_path), FakeNotifier())
    m.add_device(Device("CORE", "10.0.0.1", "core" if core_role else "access", 0))
    m.add_device(Device("F1-SW1", "10.0.1.11", "access", 1))
    return m


def test_core_policy_access_pc_port_is_status_only(tmp_path):
    async def run():
        m = make_core(tmp_path)
        m.apply_snapshot("CORE", snap(core_end()))
        printer = Port(ifindex=7, name="Gi1/0/7", alias="SERVER room printer trunk", oper="up", vlan=10)
        m.apply_snapshot("F1-SW1", snap(uplink(), pc(), printer))
        m.apply_port_status("F1-SW1", "GigabitEthernet1/0/5", "down")
        m.apply_port_status("F1-SW1", "GigabitEthernet1/0/7", "down")   # description alone: no alarm
        assert not m.active
        assert any("went down" in e["message"] for e in m.db.recent_events(20, "F1-SW1"))   # still in history
        m.apply_port_status("F1-SW1", "TenGigabitEthernet1/1/1", "down")                      # uplink: alarm
        assert "F1-SW1|Te1/1/1" in m.active
    asyncio.run(run())


def test_core_policy_any_used_core_port_alarms(tmp_path):
    async def run():
        m = make_core(tmp_path)
        server = Port(ifindex=20, name="Gi1/0/20", alias="", oper="up", vlan=10)
        m.apply_snapshot("CORE", snap(core_end(), server))
        m.apply_port_status("CORE", "GigabitEthernet1/0/20", "down")
        assert "CORE|Gi1/0/20" in m.active
        # an empty core port (never used) does not
        empty = Port(ifindex=21, name="Gi1/0/21", oper="down")
        m.apply_snapshot("CORE", snap(core_end(), Port(ifindex=20, name="Gi1/0/20", oper="down", in_octets=5), empty))
        assert "CORE|Gi1/0/21" not in m.active
    asyncio.run(run())


def test_core_switch_from_config_and_auto_detect(tmp_path):
    assert make_core(tmp_path, core_switches=["F1-SW1"]).core_names() == {"F1-SW1"}
    (tmp_path / "r").mkdir()
    assert make_core(tmp_path / "r").core_names() == {"CORE"}
    (tmp_path / "b").mkdir()
    cfg = Config(db_path=str(tmp_path / "b" / "a.db"), alerts=AlertsCfg(alert_on="core"))
    m = Monitor(cfg, Database(cfg.db_path), FakeNotifier())
    for i, n in enumerate(("HUB", "A1", "A2")):
        m.add_device(Device(n, f"10.0.0.{i + 1}", "access", 1))
    assert m.core_names() == set()                    # no links learned yet: nothing guessed
    m.db.upsert_link("HUB", "Te1/0/1", "A1", "Te1/1/1")
    m.db.upsert_link("HUB", "Te1/0/2", "A2", "Te1/1/1")
    assert m.core_names() == {"HUB"}                  # the CDP hub
