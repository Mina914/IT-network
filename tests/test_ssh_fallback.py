"""When SNMP does not answer, the same information comes over SSH. Local fake switches only."""
import asyncio
import re

import pytest

import ios_output as ios
from fake_switch import PASSWORD, USER, FakeSwitch
from netmon import sshparse
from netmon.app import PollScheduler, create_app
from netmon.config import AlertsCfg, AuthCfg, Config, Device, SshCfg
from netmon.credentials import Secret, SshCredential
from netmon.monitor import SYSUPTIME_WRAP, Port
from netmon.sshcollect import COMMANDS, FALLBACK
from netmon.verify import Verifier


# ---------------------------------------------------------------- reading the text
def full(**kw):
    by_command = ios.cli(**kw)
    return {k: by_command[c] for k, (_, c) in COMMANDS.items() if c in by_command}


def test_snapshot_has_what_snmp_gives():
    s = sshparse.snapshot(full(octets=(1000, 2000), crc=3))
    assert (s["sysname"], s["uptime"]) == ("SW1", ios.UPTIME)
    assert s["sysdescr"].startswith("Cisco IOS Software [Gibraltar]")
    ports = {p.name: p for p in s["ports"]}
    assert list(ports) == ["Gi0/0", "Gi1/0/1", "Gi1/0/2", "Gi1/0/3", "Te1/1/1", "Po1"]        # no Vlan1
    p = ports["Gi1/0/1"]
    assert (p.alias, p.admin, p.oper, p.vlan, p.trunk, p.speed, p.duplex) == \
        ("connected 99 trunk", "up", "up", 10, False, 1000, "full")
    assert (p.in_octets, p.out_octets, p.in_discards, p.out_discards, p.in_bcast, p.missing) == (1000, 2000, 7, 42, 50, ())
    assert (ports["Gi0/0"].admin, ports["Gi0/0"].oper) == ("down", "down")
    assert (ports["Gi1/0/2"].oper, ports["Gi1/0/2"].duplex, ports["Gi1/0/2"].vlan) == ("down", None, 20)
    assert ports["Gi1/0/3"].errdisable == "bpduguard"
    up = ports["Te1/1/1"]
    assert (up.trunk, up.vlan, up.speed, up.crc, up.in_errors) == (True, None, 10000, 3, 3)
    assert up.neighbor == {"device": "CORE.corp.local", "port": "TenGigabitEthernet1/0/1", "platform": "cisco C9500-24Y4C"}
    assert s["poe"] == {"budget_w": 1480.0, "used_w": 30.8, "ports": {"Gi1/0/1": 15.4}}
    assert s["optics"] == {"Te1/1/1": {"tx": -2.4, "rx": -3.1}}
    h = s["health"]
    assert (h["cpu"], h["mem_pct"]) == (11, 45.0)
    assert h["fans"] == [{"name": "FAN PS-1", "state": 1}]
    assert [(t["name"], t["value"], t["state"]) for t in h["temps"]] == [("SYSTEM INLET", 25, 1), ("SYSTEM HOTSPOT", 98, 2)]
    assert h["psus"] == [{"name": "PSU 1A", "state": 1}, {"name": "PSU 1B", "state": 3}]


def test_older_layouts_and_missing_parts():
    h = sshparse.parse_health("", "", ios.ENV_2960)
    assert h == {"fans": [{"name": "FAN", "state": 1}], "temps": [{"name": "Temperature 1", "value": 33, "state": 1}]}
    assert sshparse.parse_poe("Available:370.0(w)  Used:15.4(w)  Remaining:354.6(w)\n")["budget_w"] == 370.0
    refused = "           ^\n% Invalid input detected at '^' marker."
    s = sshparse.snapshot({k: (v if k == "interfaces" else refused) for k, v in full().items()})
    assert s["health"] == {} and s["poe"] is None and "uptime" not in s
    assert {p.name: p.errdisable for p in s["ports"]}["Gi1/0/3"] == "unknown cause"
    with pytest.raises(ValueError):
        sshparse.snapshot({"interfaces": refused})


def test_a_counter_the_switch_did_not_show_is_missing_not_zero():
    text = "\n".join(l for l in ios.interfaces().splitlines() if "packets input" not in l)
    assert all("in_octets" in p.missing for p in sshparse.parse_interfaces(text))


def test_fallback_uses_only_the_fixed_commands():
    assert set(FALLBACK) <= set(COMMANDS)
    assert all(re.fullmatch(r"show [a-z\- ]+", COMMANDS[k][1]) for k in FALLBACK)


# ---------------------------------------------------------------- polling
class Snmp:
    """SNMP that answers only when `ok`."""
    def __init__(self):
        self.ok, self.ports, self.uptime = False, [], 5000

    async def poll(self, dev):
        if not self.ok:
            raise TimeoutError("No SNMP response received before timeout")
        return {"sysname": "SW1.corp.local", "sysdescr": "Cisco IOS Software", "uptime": self.uptime,
                "ports": [Port(**vars(p)) for p in self.ports]}

    async def poll_status(self, dev):
        s = await self.poll(dev)
        return {"uptime": s["uptime"], "status": {p.ifindex: (p.admin, p.oper) for p in s["ports"]}}


def snmp_ports(uplink="up", octets=10 ** 9):
    return [Port(ifindex=9, name="Gi1/0/1", descr="GigabitEthernet1/0/1", oper="up", speed=1000, vlan=10,
                 in_octets=octets, out_octets=octets, in_errors=10 ** 6),
            Port(ifindex=61, name="Te1/1/1", descr="TenGigabitEthernet1/1/1", oper=uplink, speed=10000, trunk=True,
                 in_octets=octets, out_octets=octets, in_errors=10 ** 6)]


def make(tmp_path, ports, password=PASSWORD, confirm=1, **ssh):
    cfg = Config(db_path=str(tmp_path / "f.db"), auth=AuthCfg(enabled=True), confirm_polls=confirm, fail_threshold=2,
                 ssh=SshCfg(collect=True, **ssh), alerts=AlertsCfg(alert_on="core", notify_delay_seconds=0))
    cfg.devices = [Device(f"SW{i + 1}", "127.0.0.1", "core" if i == 0 else "access", 1, ssh_port=p)
                   for i, p in enumerate(ports)]
    app = create_app(cfg)
    col, mon = app.state.collector, app.state.monitor
    col.creds = {"*": SshCredential(USER, Secret(password))}
    col.min_gap = 0
    sch = PollScheduler(mon, Snmp(), 300, 0)
    sch.fallback = col.fallback
    for d in cfg.devices:
        sch.locks[d.name] = asyncio.Lock()
    return cfg.devices, sch, col, mon


async def trust(col, *names):
    for n in names:
        assert await col.read(n) == "hostkey"
        p = col.key_problems.pop(n)
        col.keys.accept(n, p.key, "admin1")


def test_ssh_takes_over_and_snmp_takes_back(tmp_path):
    async def run():
        async with FakeSwitch(cli=ios.cli()) as sw:
            (dev,), sch, col, mon = make(tmp_path, [sw.port])
            await trust(col, "SW1")
            snmp, st = sch.backend, mon.devices["SW1"]
            snmp.ok, snmp.ports = True, snmp_ports()
            assert await sch._read(dev, True)
            snmp.ok = False
            assert not await sch._read(dev, True) and sw.logins == []        # one lost answer is not "SNMP is down"
            assert await sch._read(dev, True) and len(sw.logins) == 1
            assert (st.source, st.reachable, st.fail_count) == ("ssh", True, 0)
            by = {p.name: p for p in st.ports.values()}
            assert by["Gi1/0/1"].ifindex == 9 and by["Te1/1/1"].ifindex == 61           # same port, same history
            assert by["Te1/1/1"].oper == "up" and by["Gi1/0/1"].in_bps == 0             # other counters: no false rate
            assert [(a["key"], a["severity"]) for a in mon.active.values() if a["port"] is None and "SNMP" in a["message"]] \
                == [("SW1|#snmp", "warning")]
            assert "Te1/1/1" not in " ".join(k for k in mon.active)                     # no false port or error alarm
            d = mon.device_dict(st)
            assert d["source"] == "ssh" and "No SNMP response" in d["snmp_error"]
            # a real change seen over SSH alarms like one seen over SNMP
            sw.cli = ios.cli(uplink=("down", "down", "notconnect"))
            assert await sch._read(dev, True)
            assert mon.port_alarmed("SW1", "Te1/1/1")
            # SNMP answers again
            snmp.ok, snmp.ports, snmp.uptime = True, snmp_ports(), ios.UPTIME % SYSUPTIME_WRAP
            n = len(sw.logins)
            assert await sch._read(dev, True) and len(sw.logins) == n
            assert st.source == "snmp" and "SW1|#snmp" not in mon.active and not mon.port_alarmed("SW1", "Te1/1/1")
            assert not [e for e in mon.db.recent_events(200) if "restarted" in e["message"] or "VLAN changed" in e["message"]]
    asyncio.run(run())


def test_works_when_snmp_never_answered(tmp_path):
    async def run():
        async with FakeSwitch(cli=ios.cli()) as sw:
            (dev,), sch, col, mon = make(tmp_path, [sw.port], confirm=2)
            await trust(col, "SW1")
            await sch._read(dev, True)
            assert await sch._read(dev, True)
            st = mon.devices["SW1"]
            assert [p.name for p in sorted(st.ports.values(), key=lambda p: p.ifindex)][:2] == ["Gi0/0", "Gi1/0/1"]
            ids = {p.name: i for i, p in st.ports.items()}
            sw.cli = ios.cli(uplink=("down", "down", "notconnect"))
            await sch._read(dev, True)
            assert mon.devices["SW1"].port_by_name("Te1/1/1").oper == "up"         # needs a second reading, as with SNMP
            await sch._read(dev, True)
            assert mon.devices["SW1"].port_by_name("Te1/1/1").oper == "down"
            assert {p.name: i for i, p in mon.devices["SW1"].ports.items()} == ids
    asyncio.run(run())


def test_both_down_is_a_switch_down(tmp_path):
    async def run():
        async with FakeSwitch(cli=ios.cli()) as sw:
            (dev,), sch, col, mon = make(tmp_path, [sw.port])
            await trust(col, "SW1")
            await sch._read(dev, True)
            assert await sch._read(dev, True)
        assert not await sch._read(dev, True)
        assert mon.devices["SW1"].reachable is True
        await sch._read(dev, True)
        assert mon.devices["SW1"].reachable is False
        assert "SW1|*" in mon.active and "SW1|#snmp" not in mon.active
    asyncio.run(run())


def test_wrong_account_is_tried_twice_in_total(tmp_path):
    async def run():
        switches = [FakeSwitch(cli=ios.cli()) for _ in range(5)]
        for s in switches:
            await s.__aenter__()
        devs, sch, col, mon = make(tmp_path, [s.port for s in switches], password="bad-Pass-000")
        await trust(col, *[d.name for d in devs])
        for _ in range(4):
            await asyncio.gather(*(sch._read(d, True) for d in devs))
        assert sum(len(s.logins) for s in switches) == 2
        assert all(mon.devices[d.name].reachable is False for d in devs)
        assert mon.device_dict(mon.devices["SW5"])["ssh_note"] == "login"
        for s in switches:
            await s.__aexit__()
    asyncio.run(run())


def test_unknown_key_waits_for_a_person(tmp_path):
    async def run():
        async with FakeSwitch(cli=ios.cli()) as sw:
            (dev,), sch, col, mon = make(tmp_path, [sw.port])
            for _ in range(4):
                assert not await sch._read(dev, True)
            assert sw.logins == [] and col.summary("SW1")["key"]
            assert mon.device_dict(mon.devices["SW1"])["ssh_note"] == "hostkey"
    asyncio.run(run())


def test_can_be_switched_off(tmp_path):
    async def run():
        async with FakeSwitch(cli=ios.cli()) as sw:
            (dev,), sch, col, mon = make(tmp_path, [sw.port], fallback=False)
            await trust(col, "SW1")
            for _ in range(3):
                assert not await sch._read(dev, True)
            assert sw.logins == [] and mon.devices["SW1"].reachable is False
    asyncio.run(run())


def test_mac_and_arp_feed_find_device(tmp_path):
    async def run():
        out = {**ios.cli(), "show mac address-table": "  10    0050.56aa.0001    DYNAMIC     Gi1/0/1\n",
               "show ip arp": "Internet  192.0.2.55   12   0050.56aa.0001  ARPA   Vlan10\n"}
        async with FakeSwitch(cli=out) as sw:
            (dev,), sch, col, mon = make(tmp_path, [sw.port])
            await trust(col, "SW1")
            for _ in range(3):
                await sch._read(dev, True)
            assert [(r["port"], r["via"]) for r in col.inventory.search("192.0.2.55")] == [("Gi1/0/1", "ssh")]
            assert sw.commands.count("show mac address-table") == 1            # not at every reading
    asyncio.run(run())


def test_verify_does_not_call_an_ssh_switch_a_mistake(tmp_path):
    async def run():
        async with FakeSwitch(cli=ios.cli()) as sw:
            (dev,), sch, col, mon = make(tmp_path, [sw.port])
            await trust(col, "SW1")
            await sch._read(dev, True)
            await sch._read(dev, True)
            r = await Verifier(mon, sch.backend, None, 0).verify_device(dev)
            assert r["differences"] == [] and r["ok"]
    asyncio.run(run())
