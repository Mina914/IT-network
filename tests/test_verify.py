"""Verify page: an independent reading of every switch compared with what NetMon shows."""
import asyncio

import pytest

from netmon.config import AlertsCfg, Config, Device, load_config
from netmon.db import Database
from netmon.monitor import Monitor, Port
from netmon.verify import Verifier


class NoNotify:
    async def send(self, *a, **k):
        pass


class Fake:
    """Answers poll_status from a list of readings (one per call); None = timeout."""

    def __init__(self, *readings, uptime=1000):
        self.readings = list(readings)
        self.uptime = uptime
        self.calls = 0

    async def poll_status(self, dev):
        self.calls += 1
        r = self.readings[min(self.calls - 1, len(self.readings) - 1)]
        if r is None:
            raise TimeoutError("No SNMP response received before timeout")
        return {"uptime": self.uptime, "status": r}

    async def ping(self, dev):
        return {"sent": 3, "received": 3, "loss": 0.0, "rtt": 1.0}


UP = {61: ("up", "up"), 5: ("up", "up")}
UPLINK_DOWN = {61: ("up", "down"), 5: ("up", "up")}


def uplink(oper="up"):
    return Port(ifindex=61, name="Te1/1/1", descr="TenGigabitEthernet1/1/1", alias="UPLINK to CORE", oper=oper,
                speed=10000, trunk=True,
                neighbor={"device": "CORE.corp.local", "port": "Te1/0/1"} if oper == "up" else None)


def pc():
    return Port(ifindex=5, name="Gi1/0/5", descr="GigabitEthernet1/0/5", alias="PC", oper="up", vlan=10)


def make(tmp_path, confirm=2):
    cfg = Config(db_path=str(tmp_path / "t.db"), confirm_polls=confirm, alerts=AlertsCfg(notify_delay_seconds=0))
    m = Monitor(cfg, Database(cfg.db_path), NoNotify())
    m.add_device(Device("CORE", "10.0.0.1", "core", 0))
    m.add_device(Device("F1-SW1", "10.0.1.11", "access", 1))
    m.polls = []
    m.poll_request = m.polls.append
    m.apply_snapshot("CORE", {"sysname": "CORE", "sysdescr": "c", "uptime": 1000, "ports": []})
    m.apply_snapshot("F1-SW1", {"sysname": "F1", "sysdescr": "c", "uptime": 1000, "ports": [uplink(), pc()]})
    return m


def verify(m, backend, name="F1-SW1"):
    async def go():
        v = Verifier(m, backend, backend, confirm_delay=0.01)
        return await v.verify_device(m.devices[name].cfg), v
    return asyncio.run(go())


def kinds(res):
    return [d["kind"] for d in res["differences"]]


def test_everything_matches(tmp_path):
    m = make(tmp_path)
    res, v = verify(m, Fake(UP))
    assert res["ok"] and res["snmp_ok"] and not res["differences"]
    s = v.summary()
    assert s["accuracy"] == 100.0 and s["checked"] == 3          # 2 ports + uptime


def test_missed_problem_is_confirmed_and_netmon_re_reads(tmp_path):
    m = make(tmp_path)
    res, v = verify(m, Fake(UPLINK_DOWN, UPLINK_DOWN))
    assert kinds(res) == ["missed_problem"]
    assert res["differences"][0]["shown"] == "up" and res["differences"][0]["actual"] == "down"
    assert m.polls == ["F1-SW1"]                                 # NetMon is asked to correct itself
    assert v.summary()["counts"]["missed_problem"] == 1
    assert any("Verify: missed problem" in e["message"] for e in m.db.recent_events(10))


def test_false_alarm(tmp_path):
    def body():
        m = make(tmp_path, confirm=1)
        m.apply_snapshot("F1-SW1", {"sysname": "F1", "sysdescr": "c", "uptime": 1000, "ports": [uplink("down"), pc()]})
        assert "F1-SW1|Te1/1/1" in m.active
        return m
    async def mk():
        return body()
    m = asyncio.run(mk())
    res, _ = verify(m, Fake(UP, UP))
    assert kinds(res) == ["false_alarm"]


def test_change_during_check_is_not_blamed_on_netmon(tmp_path):
    m = make(tmp_path)
    res, _ = verify(m, Fake(UPLINK_DOWN, UP))
    assert res["ok"] and not res["differences"]
    assert len(res["changing"]) == 1


def test_change_netmon_is_still_confirming_is_expected(tmp_path):
    m = make(tmp_path)
    m.confirm_request = lambda name: None
    m.apply_status("F1-SW1", {"uptime": 1000, "status": UPLINK_DOWN})    # 1 of 2 readings: pending
    res, _ = verify(m, Fake(UPLINK_DOWN))
    assert kinds(res) == ["expected"] and res["ok"]


def test_switch_shown_up_but_silent(tmp_path):
    m = make(tmp_path)
    res, _ = verify(m, Fake(None, None))
    assert kinds(res) == ["missed_problem"] and res["differences"][0]["item"] == "SNMP availability"


def test_switch_shown_down_but_answers(tmp_path):
    async def go():
        m = make(tmp_path)
        for _ in range(3):
            m.apply_poll_failure("F1-SW1", "timeout", "timeout")
        return m
    m = asyncio.run(go())
    res, _ = verify(m, Fake(UP))
    assert "false_alarm" in kinds(res)


def test_switch_down_everywhere_agrees(tmp_path):
    async def go():
        m = make(tmp_path)
        for _ in range(3):
            m.apply_poll_failure("F1-SW1", "timeout", "timeout")
        return m
    m = asyncio.run(go())
    res, _ = verify(m, Fake(None))
    assert res["ok"] and not res["snmp_ok"]


def test_missed_restart(tmp_path):
    m = make(tmp_path)
    res, _ = verify(m, Fake(UP, uptime=20))
    assert kinds(res) == ["missed_restart"]


def test_external_source_hook(tmp_path):
    class Zab:
        name = "zabbix"

        async def port_states(self, dev):
            return {"Te1/1/1": ("up", "down"), "Gi1/0/5": ("up", "up")}

    m = make(tmp_path)

    async def go():
        v = Verifier(m, Fake(UP), None, confirm_delay=0.01)
        v.external.append(Zab())
        return await v.verify_device(m.devices["F1-SW1"].cfg)
    res = asyncio.run(go())
    assert res["external"]["zabbix"] == {"checked": 2, "differs": ["Te1/1/1"]}


def test_full_run_and_summary(tmp_path):
    m = make(tmp_path)

    async def go():
        v = Verifier(m, Fake(UP), None, confirm_delay=0.01)
        return await v.run()
    s = asyncio.run(go())
    assert s["switches"] == 2 and s["differences"] == 0 and s["last_run"] and not s["running"]


def test_verify_settings(tmp_path):
    f = tmp_path / "c.yaml"
    f.write_text("devices:\n  - {name: A, host: 10.0.0.1}\nverify:\n  interval_seconds: 600\n")
    assert load_config(f).verify.interval_seconds == 600
    for bad in ("  interval_seconds: 30\n", "  concurrency: 0\n", "  bogus: 1\n"):
        f.write_text("devices:\n  - {name: A, host: 10.0.0.1}\nverify:\n" + bad)
        with pytest.raises(ValueError):
            load_config(f)
