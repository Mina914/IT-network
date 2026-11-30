"""Accuracy: a port or switch state only changes on confirmed SNMP readings."""
import asyncio
import time

import pytest

from netmon.app import PollScheduler
from netmon.config import AlertsCfg, Config, Device, load_config
from netmon.db import Database
from netmon.monitor import Monitor, Port
from netmon.snmp import COLUMNS, SnmpBackend, error_kind


class NoNotify:
    async def send(self, *a, **k):
        pass


def inloop(fn):
    """Alarms start notification tasks, so these tests run inside an event loop."""
    import functools
    import inspect

    @functools.wraps(fn)
    def wrapper(*a, **k):
        async def go():
            fn(*a, **k)
        asyncio.run(go())
    wrapper.__signature__ = inspect.signature(fn)
    return wrapper


def make(tmp_path, confirm=2, **kw):
    cfg = Config(db_path=str(tmp_path / "t.db"), confirm_polls=confirm,
                 alerts=AlertsCfg(notify_delay_seconds=0), **kw)
    m = Monitor(cfg, Database(cfg.db_path), NoNotify())
    m.add_device(Device("CORE", "10.0.0.1", "core", 0))
    m.add_device(Device("F1-SW1", "10.0.1.11", "access", 1))
    m.confirms = []
    m.polls = []
    m.confirm_request = m.confirms.append
    m.poll_request = m.polls.append
    return m


def uplink(oper="up", admin="up"):
    return Port(ifindex=61, name="Te1/1/1", descr="TenGigabitEthernet1/1/1", alias="UPLINK to CORE",
                oper=oper, admin=admin, speed=10000, trunk=True,
                neighbor={"device": "CORE.corp.local", "port": "TenGigabitEthernet1/0/1"} if oper == "up" else None)


def snap(*ports, uptime=1000):
    return {"sysname": "x", "sysdescr": "Cisco", "uptime": uptime, "ports": list(ports)}


def started(m):
    m.apply_snapshot("CORE", snap())
    m.apply_snapshot("F1-SW1", snap(uplink()))
    assert len(m.db.links()) == 1


def events(m):
    return [e["message"] for e in m.db.recent_events(100)]


@inloop
def test_one_bad_reading_is_not_enough(tmp_path):
    m = make(tmp_path)
    started(m)
    m.apply_snapshot("F1-SW1", snap(uplink("down")))
    assert not m.active                                       # not confirmed yet
    assert m.devices["F1-SW1"].ports[61].oper == "up"         # still shows the confirmed state
    assert m.confirms == ["F1-SW1"]                           # a confirming read was asked for
    assert m.device_dict(m.devices["F1-SW1"])["pending"] == 1
    m.apply_snapshot("F1-SW1", snap(uplink("down")))
    assert list(m.active) == ["F1-SW1|Te1/1/1"]
    assert m.devices["F1-SW1"].ports[61].oper == "down"
    assert m.device_dict(m.devices["F1-SW1"])["pending"] == 0


@inloop
def test_flap_is_logged_but_never_alarmed(tmp_path):
    m = make(tmp_path)
    started(m)
    m.apply_snapshot("F1-SW1", snap(uplink("down")))
    m.apply_snapshot("F1-SW1", snap(uplink("up")))
    assert not m.active
    assert any("did not confirm" in e for e in events(m))
    assert not m._pending


@inloop
def test_unknown_reading_never_changes_state(tmp_path):
    m = make(tmp_path)
    started(m)
    for _ in range(3):
        m.apply_snapshot("F1-SW1", snap(uplink("unknown")))
    assert not m.active and m.devices["F1-SW1"].ports[61].oper == "up"
    assert not m._pending


@inloop
def test_unknown_at_startup_is_not_an_alarm(tmp_path):
    m = make(tmp_path)
    m.apply_snapshot("CORE", snap())
    m.apply_snapshot("F1-SW1", snap(uplink("unknown")))
    assert not m.active
    assert m.devices["F1-SW1"].ports[61].oper == "unknown"


@inloop
def test_syslog_is_a_hint_confirmed_by_snmp(tmp_path):
    m = make(tmp_path)
    started(m)
    m.apply_port_status("F1-SW1", "TenGigabitEthernet1/1/1", "down")
    assert not m.active and m.polls == ["F1-SW1"]            # SNMP read requested at once
    m.apply_snapshot("F1-SW1", snap(uplink("down")))         # 1st SNMP reading agrees
    assert not m.active
    m.apply_status("F1-SW1", {"uptime": 1100, "status": {61: ("up", "down")}})   # 2nd (light) agrees
    assert list(m.active) == ["F1-SW1|Te1/1/1"]
    assert any("[syslog+snmp]" in e for e in events(m))


@inloop
def test_syslog_false_report_is_ignored(tmp_path):
    m = make(tmp_path)
    started(m)
    m.apply_port_status("F1-SW1", "Te1/1/1", "down")
    m.apply_snapshot("F1-SW1", snap(uplink("up")))
    assert not m.active
    assert any("briefly reported down [syslog+snmp]" in e for e in events(m))


@inloop
def test_light_check_and_recovery(tmp_path):
    m = make(tmp_path)
    started(m)
    for _ in range(2):
        m.apply_status("F1-SW1", {"uptime": 1100, "status": {61: ("up", "down")}})
    assert "F1-SW1|Te1/1/1" in m.active
    for _ in range(2):
        m.apply_status("F1-SW1", {"uptime": 1200, "status": {61: ("up", "up")}})
    assert not m.active


@inloop
def test_light_check_new_port_asks_for_full_refresh(tmp_path):
    m = make(tmp_path)
    started(m)
    m.apply_status("F1-SW1", {"uptime": 1100, "status": {61: ("up", "up"), 99: ("up", "up")}})
    assert m.polls == ["F1-SW1"]


@inloop
def test_admin_shutdown_needs_confirmation_too(tmp_path):
    m = make(tmp_path)
    started(m)
    m.apply_snapshot("F1-SW1", snap(uplink("down", admin="down")))
    assert m.devices["F1-SW1"].ports[61].admin == "up"
    m.apply_snapshot("F1-SW1", snap(uplink("down", admin="down")))
    assert m.devices["F1-SW1"].ports[61].admin == "down"
    assert not m.active                                       # an admin shutdown is not an outage


@inloop
def test_confirm_polls_1_is_instant(tmp_path):
    m = make(tmp_path, confirm=1)
    started(m)
    m.apply_snapshot("F1-SW1", snap(uplink("down")))
    assert "F1-SW1|Te1/1/1" in m.active


@inloop
def test_reboot_detected(tmp_path):
    m = make(tmp_path)
    started(m)
    m.apply_snapshot("F1-SW1", snap(uplink(), uptime=30))
    assert any("Switch restarted" in e for e in events(m))


@inloop
def test_stale_data_is_not_shown_as_up(tmp_path):
    m = make(tmp_path, poll_interval=300, status_interval=30)
    started(m)
    dev = m.devices["F1-SW1"]
    assert m.device_status(dev) == "up"
    dev.last_status = time.time() - m.stale_after() - 1
    assert m.is_stale(dev) and m.device_status(dev) == "unknown"
    assert m.device_dict(dev)["stale"] is True


@inloop
def test_unreachable_says_why(tmp_path):
    m = make(tmp_path)
    started(m)
    for _ in range(3):
        m.apply_poll_failure("F1-SW1", "unknownUserName", "auth")
    alarm = m.active["F1-SW1|*"]
    assert "SNMP login rejected" in alarm["message"]
    assert m.device_dict(m.devices["F1-SW1"])["error_kind"] == "auth"


@pytest.mark.parametrize("msg,kind", [
    ("No SNMP response received before timeout", "timeout"),
    ("unknownUserName", "auth"),
    ("Wrong SNMP PDU digest", "auth"),
    ("decryptionError", "auth"),
    ("something else", "error"),
])
def test_error_kind(msg, kind):
    assert error_kind(msg) == kind


def test_missing_status_rows_are_fetched_again():
    b = SnmpBackend()
    calls = []

    async def fake_get_optional(dev, target, *oids):
        calls.append(oids)
        return [1 if oid.endswith(".2") else None for oid in oids]    # ifindex 2 answers, 3 does not

    b._get_optional = fake_get_optional
    cols = {"type": {(1,): 6, (2,): 6, (3,): 6, (4,): 24},          # 4 = loopback, ignored
            "admin": {(1,): 1, (2,): 1, (3,): 1}, "oper": {(1,): 1}}
    asyncio.run(b._complete_status(Device("X", "10.0.0.9"), None, cols))
    assert calls == [(COLUMNS["oper"] + ".2", COLUMNS["oper"] + ".3")]
    assert cols["oper"] == {(1,): 1, (2,): 1}                          # 3 stays missing -> "unknown"


def test_polling_settings(tmp_path):
    base = "devices:\n  - {name: A, host: 10.0.0.1}\npolling:\n"
    f = tmp_path / "c.yaml"
    f.write_text(base + "  interval_seconds: 300\n  status_interval_seconds: 30\n  confirm_polls: 3\n"
                        "  confirm_delay_seconds: 4\n")
    c = load_config(f)
    assert (c.poll_interval, c.status_interval, c.confirm_polls, c.confirm_delay) == (300, 30, 3, 4.0)
    for bad in ("  confirm_polls: 0\n", "  interval_seconds: 5\n", "  status_interval_seconds: 2\n",
                "  confirm_delay_seconds: 0\n", "  intervall_seconds: 300\n"):
        f.write_text(base + bad)
        with pytest.raises(ValueError):
            load_config(f)


class FakeBackend:
    """Uplink is down on the switch; counts how often each kind of reading runs."""

    def __init__(self):
        self.full = self.light = 0
        self.oper = "up"

    async def poll(self, dev):
        self.full += 1
        return snap(uplink(self.oper)) if dev.name == "F1-SW1" else snap()

    async def poll_status(self, dev):
        self.light += 1
        return {"uptime": 2000, "status": {61: ("up", self.oper)} if dev.name == "F1-SW1" else {}}


def test_scheduler_confirms_quickly(tmp_path):
    async def go():
        cfg = Config(db_path=str(tmp_path / "t.db"), alerts=AlertsCfg(notify_delay_seconds=0))
        m = Monitor(cfg, Database(cfg.db_path), NoNotify())
        devs = [Device("F1-SW1", "10.0.1.11", "access", 1), Device("CORE", "10.0.0.1", "core", 0)]
        for d in devs:
            m.add_device(d)
        be = FakeBackend()
        s = PollScheduler(m, be, interval=300, status_interval=30, confirm_delay=0.05)
        s.start(devs)
        await asyncio.sleep(0.2)
        assert be.full == 1 and not m.active                   # F1-SW1 read at once, CORE 5 s later
        be.oper = "down"
        m.apply_port_status("F1-SW1", "Te1/1/1", "down")      # syslog hint
        await asyncio.sleep(1.6)                               # 1 s debounce + full read + confirm read
        s.stop()
        assert "F1-SW1|Te1/1/1" in m.active
        assert be.light >= 1                                   # confirmed with the light check
    asyncio.run(go())
