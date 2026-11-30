"""Alarm dependencies (Zabbix-style): a switch behind a failed switch or uplink is not
reported as a Disaster of its own and sends no email/Teams message."""
import asyncio

from netmon import ops
from netmon.config import AlertsCfg, Config, Device
from netmon.db import Database
from netmon.monitor import Monitor, Port


class Recorder:
    def __init__(self):
        self.sent = []

    async def send(self, alarm, ctx, recovered=False):
        self.sent.append((alarm["key"], recovered))


def port(ifindex, name, oper="up"):
    return Port(ifindex=ifindex, name=name, descr=name, alias="", oper=oper, speed=1000)


def make(tmp_path, dual_uplink=False):
    cfg = Config(db_path=str(tmp_path / "t.db"), alerts=AlertsCfg(notify_delay_seconds=0))
    notifier = Recorder()
    m = Monitor(cfg, Database(cfg.db_path), notifier)
    m.add_device(Device("CORE", "10.0.0.1", "core", 0))
    m.add_device(Device("CORE2", "10.0.0.2", "core", 0))
    m.add_device(Device("DIST", "10.0.1.1", "distribution", 1))
    m.add_device(Device("ACC", "10.0.1.11", "access", 1))
    m.polls = []
    m.poll_request = m.polls.append
    for name, ports in {"CORE": [port(1, "Te1/0/1")], "CORE2": [port(1, "Te1/0/1")],
                        "DIST": [port(1, "Gi1/0/49"), port(2, "Gi1/0/1"), port(3, "Gi1/0/50")],
                        "ACC": [port(1, "Gi1/0/49")]}.items():
        m.apply_snapshot(name, {"sysname": name, "sysdescr": "Cisco", "uptime": 100, "ports": ports})
    m.db.upsert_link("CORE", "Te1/0/1", "DIST", "Gi1/0/49")
    m.db.upsert_link("DIST", "Gi1/0/1", "ACC", "Gi1/0/49")
    if dual_uplink:
        m.db.upsert_link("CORE2", "Te1/0/1", "DIST", "Gi1/0/50")
    return m, notifier


def fail(m, name):
    m.devices[name].ping = {"loss": 100.0, "rtt": None, "ts": 0}
    for _ in range(m.cfg.fail_threshold):
        m.apply_poll_failure(name, "No SNMP response received before timeout", "timeout")


def run(coro_fn):
    async def go():
        await coro_fn()
        await asyncio.sleep(0.05)              # let notification tasks run
    asyncio.run(go())


def test_parents_follow_the_core(tmp_path):
    m, _ = make(tmp_path)
    assert m._parents("DIST") == {"CORE": "Te1/0/1"}
    assert m._parents("ACC") == {"DIST": "Gi1/0/1"}
    assert m._parents("CORE") == {}


def test_switch_behind_a_down_switch_is_information_only(tmp_path):
    state = {}

    async def body():
        m, n = make(tmp_path)
        fail(m, "DIST")
        fail(m, "ACC")
        state.update(m=m, n=n)
    run(body)
    m, n = state["m"], state["n"]
    assert m.active["DIST|*"]["severity"] == "critical"
    a = m.active["ACC|*"]
    assert a["severity"] == "info" and "behind DIST is down" in a["message"]
    assert ops.problem_level(a) == "information"
    assert m.device_dict(m.devices["ACC"])["blocked_by"] == "DIST is down"
    assert ("ACC|*", False) not in n.sent and ("DIST|*", False) in n.sent


def test_child_failing_first_is_downgraded_when_parent_fails(tmp_path):
    state = {}

    async def body():
        m, n = make(tmp_path)
        fail(m, "ACC")                           # access switch noticed first
        assert m.active["ACC|*"]["severity"] == "critical"
        fail(m, "DIST")                          # then its distribution switch
        state.update(m=m, n=n)
    run(body)
    m = state["m"]
    assert m.active["ACC|*"]["severity"] == "info"
    assert m.active["DIST|*"]["severity"] == "critical"


def test_uplink_port_down_hides_the_switch_behind_it(tmp_path):
    state = {}

    async def body():
        m, n = make(tmp_path)
        m.cfg.confirm_polls = 1
        m.apply_port_status("DIST", "Gi1/0/1", "down")
        fail(m, "ACC")
        state.update(m=m, n=n)
    run(body)
    m = state["m"]
    assert "DIST|Gi1/0/1" in m.active
    assert m.active["ACC|*"]["severity"] == "info"
    assert "DIST Gi1/0/1 is down" in m.active["ACC|*"]["message"]


def test_parent_recovers_child_still_down_becomes_disaster(tmp_path):
    state = {}

    async def body():
        m, n = make(tmp_path)
        fail(m, "DIST")
        fail(m, "ACC")
        m.polls.clear()
        m.apply_snapshot("DIST", {"sysname": "DIST", "sysdescr": "Cisco", "uptime": 200,
                                  "ports": [port(1, "Gi1/0/49"), port(2, "Gi1/0/1"), port(3, "Gi1/0/50")]})
        state.update(m=m, n=n)
        # path is back: no instant Disaster (QA: a 0-second false "Switch DOWN")
        assert m.active["ACC|*"]["severity"] == "info"
        assert "ACC" in m.polls                           # re-read at once
        fail(m, "ACC")                                    # fresh failures after the path returned
        state.update(m=m, n=n)
    run(body)
    m, n = state["m"], state["n"]
    assert "DIST|*" not in m.active
    assert m.active["ACC|*"]["severity"] == "critical"   # now it is a real problem of its own
    assert ("ACC|*", True) not in n.sent                  # no false "RECOVERED"


def test_parent_recovers_child_answers_never_a_disaster(tmp_path):
    state = {}

    async def body():
        m, n = make(tmp_path)
        fail(m, "DIST")
        fail(m, "ACC")
        m.apply_snapshot("DIST", {"sysname": "DIST", "sysdescr": "Cisco", "uptime": 200,
                                  "ports": [port(1, "Gi1/0/49"), port(2, "Gi1/0/1"), port(3, "Gi1/0/50")]})
        m.apply_poll_failure("ACC", "No SNMP response received before timeout", "timeout")   # one slow answer
        m.apply_snapshot("ACC", {"sysname": "ACC", "sysdescr": "Cisco", "uptime": 200, "ports": [port(1, "Gi1/0/49")]})
        state.update(m=m, n=n)
    run(body)
    m, n = state["m"], state["n"]
    assert not m.active
    rows = m.db.alarm_history(50)
    assert not [r for r in rows if r["key"] == "ACC|*" and r["severity"] == "critical"]
    assert not [k for k, rec in n.sent if k == "ACC|*"]


def test_redundant_uplink_keeps_the_alarm(tmp_path):
    state = {}

    async def body():
        m, n = make(tmp_path, dual_uplink=True)
        fail(m, "CORE")                          # one of two cores fails
        fail(m, "DIST")
        state.update(m=m)
    run(body)
    m = state["m"]
    assert m.active["DIST|*"]["severity"] == "critical"   # CORE2 path was fine: DIST itself is down
