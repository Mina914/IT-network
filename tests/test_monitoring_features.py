"""Tests for the features taken from the leading monitoring systems: loop / broadcast storm
detection, err-disabled ports, speed and duplex, discards, SFP light, spanning tree, config
change detection, maintenance windows, traffic baseline, capacity, unused ports and saved
reports. Local only: no network, mock data."""
import asyncio
import time

import pytest
from fastapi.testclient import TestClient

from netmon import compliance, reports
from netmon.app import create_app
from netmon.config import AlertsCfg, AuthCfg, Config, Device, HistoryCfg, ReportsCfg
from netmon.db import Database
from netmon.history import HOUR, History
from netmon.monitor import Monitor, Port
from netmon.syslog import parse_hint

PW = "correct-horse-battery"


class Notify:
    def __init__(self):
        self.sent = []

    async def send(self, alarm, ctx, recovered):
        self.sent.append((alarm["key"], recovered))


def make(tmp_path, **kw):
    kw.setdefault("alerts", AlertsCfg(notify_delay_seconds=0))
    kw.setdefault("confirm_polls", 1)
    cfg = Config(db_path=str(tmp_path / "t.db"), **kw)
    n = Notify()
    m = Monitor(cfg, Database(cfg.db_path), n)
    m.add_device(Device("CORE", "10.0.0.1", "core", 0))
    m.add_device(Device("F1-SW1", "10.0.1.11", "access", 1))
    return m, n


def up(**kw):
    d = dict(ifindex=61, name="Te1/1/1", descr="TenGigabitEthernet1/1/1", alias="UPLINK to CORE", oper="up",
             speed=10000, trunk=True, neighbor={"device": "CORE.corp.local", "port": "TenGigabitEthernet1/0/1"},
             in_discards=0, out_discards=0, in_bcast=0, duplex="full")
    d.update(kw)
    return Port(**d)


def pc(**kw):
    d = dict(ifindex=5, name="Gi1/0/5", descr="GigabitEthernet1/0/5", alias="Room 105 PC", oper="up",
             speed=1000, vlan=10, in_bcast=0, duplex="full")
    d.update(kw)
    return Port(**d)


def snap(*ports, uptime=86400, **extra):
    return {"sysname": "x", "sysdescr": "Cisco IOS (C9300-48P), Version 17.9.4", "uptime": uptime,
            "ports": list(ports), **extra}


def in_loop(fn):
    """Critical alarms schedule their email/Teams task: run the test inside an event loop."""
    import functools

    @functools.wraps(fn)
    def wrapper(*a, **k):
        async def go():
            fn(*a, **k)
        asyncio.run(go())
    return wrapper


# ================================================================ loops and storms
@in_loop
def test_broadcast_storm_on_a_pc_port_is_an_alarm(tmp_path):
    m, _ = make(tmp_path)
    m.apply_snapshot("F1-SW1", snap(up(), pc(in_bcast=0)))
    m.devices["F1-SW1"].last_poll -= 60
    m.apply_snapshot("F1-SW1", snap(up(), pc(in_bcast=600_000)))          # 10,000 pps
    a = m.active["F1-SW1|Gi1/0/5|storm"]
    assert a["severity"] == "critical" and "Broadcast storm" in a["message"] and "loop" in a["message"]
    m.devices["F1-SW1"].last_poll -= 60
    m.apply_snapshot("F1-SW1", snap(up(), pc(in_bcast=600_100)))
    assert "F1-SW1|Gi1/0/5|storm" not in m.active


def test_normal_broadcasts_and_reboot_are_not_a_storm(tmp_path):
    m, _ = make(tmp_path)
    m.apply_snapshot("F1-SW1", snap(up(), pc(in_bcast=5_000_000), uptime=86400))
    m.devices["F1-SW1"].last_poll -= 300
    m.apply_snapshot("F1-SW1", snap(up(), pc(in_bcast=5_003_000), uptime=86700))      # 10 pps
    assert m.devices["F1-SW1"].ports[5].bcast_pps == pytest.approx(10, rel=0.05)
    m.devices["F1-SW1"].last_poll -= 300
    m.apply_snapshot("F1-SW1", snap(up(), pc(in_bcast=99_000_000), uptime=10))         # restarted: no rate
    assert not any(k.endswith("|storm") for k in m.active)


@in_loop
def test_mac_flap_raises_a_loop_alarm_that_closes_after_15_minutes(tmp_path):
    m, _ = make(tmp_path)
    m.apply_snapshot("F1-SW1", snap(up(), pc()))
    m.apply_mac_flap("F1-SW1", "0011.2233.4455", "10", ["Gi1/0/1", "Gi1/0/2"])
    a = m.active["F1-SW1|#loop"]
    assert a["severity"] == "critical" and "0011.2233.4455" in a["message"] and "Gi1/0/1 and Gi1/0/2" in a["message"]
    m.apply_snapshot("F1-SW1", snap(up(), pc()))
    assert "F1-SW1|#loop" in m.active                      # still flapping recently
    m.devices["F1-SW1"].loop_ts -= 1000
    m.apply_snapshot("F1-SW1", snap(up(), pc()))
    assert "F1-SW1|#loop" not in m.active


def test_spanning_tree_changes_keep_growing(tmp_path):
    m, _ = make(tmp_path)
    m.apply_snapshot("F1-SW1", snap(up(), stp={"changes": 100, "since_s": 5}))
    m.apply_snapshot("F1-SW1", snap(up(), stp={"changes": 102, "since_s": 5}))
    assert "F1-SW1|#stp" not in m.active                   # a couple of changes is normal
    m.apply_snapshot("F1-SW1", snap(up(), stp={"changes": 140, "since_s": 5}))
    assert "Spanning tree keeps changing" in m.active["F1-SW1|#stp"]["message"]
    for _ in range(3):
        m.apply_snapshot("F1-SW1", snap(up(), stp={"changes": 140, "since_s": 300}))
    assert "F1-SW1|#stp" not in m.active


def test_syslog_hints_are_parsed():
    assert parse_hint("<188>12: %SW_MATM-4-MACFLAP_NOTIF: Host 0011.2233.4455 in vlan 10 is flapping between "
                      "port Gi1/0/1 and port Gi1/0/2") == ("macflap", "0011.2233.4455", "10", ["Gi1/0/1", "Gi1/0/2"])
    assert parse_hint("%PM-4-ERR_DISABLE: bpduguard error detected on Gi1/0/5, putting Gi1/0/5 in "
                      "err-disable state") == ("errdisable", "Gi1/0/5", "bpduguard")
    assert parse_hint("%SYS-5-CONFIG_I: Configured from console by mina on vty0 (10.1.2.3)") == \
        ("config", "mina on vty0 (10.1.2.3)")
    assert parse_hint("%LINK-3-UPDOWN: Interface Gi1/0/5, changed state to down") is None


# ================================================================ err-disabled
@in_loop
def test_err_disabled_uplink_adds_the_reason_to_its_one_alarm(tmp_path):
    m, _ = make(tmp_path)
    m.apply_snapshot("F1-SW1", snap(up(), pc()))
    m.apply_snapshot("F1-SW1", snap(up(oper="down", errdisable="udld"), pc()))
    uplink = [a for a in m.active.values() if a["port"] == "Te1/1/1"]
    assert len(uplink) == 1 and "err-disabled (udld)" in uplink[0]["message"]
    m.apply_snapshot("F1-SW1", snap(up(), pc()))
    assert not [a for a in m.active.values() if a["port"] == "Te1/1/1"]


@in_loop
def test_err_disabled_core_port_alarms_but_pc_port_only_logs(tmp_path):
    m, _ = make(tmp_path)
    core_port = Port(ifindex=7, name="Gi1/0/7", descr="GigabitEthernet1/0/7", alias="SERVER", oper="up", speed=1000)
    m.apply_snapshot("CORE", snap(core_port))
    m.apply_snapshot("F1-SW1", snap(up(), pc()))
    m.apply_errdisable_hint("F1-SW1", "GigabitEthernet1/0/5", "psecure-violation")   # syslog: hint only
    assert not any("err" in k for k in m.active)
    m.apply_snapshot("F1-SW1", snap(up(), pc(oper="down")))                          # SNMP confirms down
    assert m.devices["F1-SW1"].ports[5].errdisable == "psecure-violation"
    assert not [a for a in m.active.values() if a["port"] == "Gi1/0/5"]
    ev = [e["message"] for e in m.db.recent_events(20)]
    assert any("err-disabled by the switch (psecure-violation)" in e for e in ev)
    # a used port of the core switch: its own link-down alarm carries the reason
    m.apply_snapshot("CORE", snap(Port(ifindex=7, name="Gi1/0/7", descr="GigabitEthernet1/0/7", alias="SERVER",
                                       oper="down", speed=1000, errdisable="bpduguard")))
    core = [a for a in m.active.values() if a["device"] == "CORE"]
    assert len(core) == 1 and "err-disabled (bpduguard)" in core[0]["message"]


# ================================================================ link quality
def test_speed_drop_on_an_uplink_warns_after_two_polls(tmp_path):
    m, _ = make(tmp_path)
    m.apply_snapshot("F1-SW1", snap(up(), pc()))
    m.apply_snapshot("F1-SW1", snap(up(speed=1000), pc(speed=100)))
    assert "F1-SW1|Te1/1/1|speed" not in m.active          # confirmed by a second poll
    m.apply_snapshot("F1-SW1", snap(up(speed=1000), pc(speed=100)))
    msg = m.active["F1-SW1|Te1/1/1|speed"]["message"]
    assert "1G, normally 10G" in msg
    assert "F1-SW1|Gi1/0/5|speed" not in m.active          # PC ports never alarm
    m.apply_snapshot("F1-SW1", snap(up(), pc()))
    assert "F1-SW1|Te1/1/1|speed" not in m.active


def test_learned_speed_survives_a_restart_and_a_day_makes_it_normal(tmp_path):
    m, _ = make(tmp_path)
    m.apply_snapshot("F1-SW1", snap(up(), pc()))
    m2 = Monitor(m.cfg, Database(m.cfg.db_path), Notify())
    m2.add_device(Device("F1-SW1", "10.0.1.11", "access", 1))
    m2.add_device(Device("CORE", "10.0.0.1", "core", 0))
    m2.apply_snapshot("F1-SW1", snap(up(speed=1000)))
    assert m2.devices["F1-SW1"].ports[61].usual_speed == 10000
    m2.apply_snapshot("F1-SW1", snap(up(speed=1000)))
    assert "F1-SW1|Te1/1/1|speed" in m2.active
    m2._speed_low_since["F1-SW1|Te1/1/1|speed"] -= 90000
    m2.apply_snapshot("F1-SW1", snap(up(speed=1000)))
    assert "F1-SW1|Te1/1/1|speed" not in m2.active and m2.devices["F1-SW1"].ports[61].usual_speed == 1000


def test_half_duplex_on_an_uplink(tmp_path):
    m, _ = make(tmp_path)
    for _ in range(2):
        m.apply_snapshot("F1-SW1", snap(up(duplex="half"), pc(duplex="half")))
    assert "Half duplex" in m.active["F1-SW1|Te1/1/1|duplex"]["message"]
    assert "F1-SW1|Gi1/0/5|duplex" not in m.active


def test_discards_rising_on_an_uplink(tmp_path):
    m, _ = make(tmp_path)
    m.apply_snapshot("F1-SW1", snap(up(in_discards=0, out_discards=0)))
    m.apply_snapshot("F1-SW1", snap(up(in_discards=10, out_discards=20)))
    assert "F1-SW1|Te1/1/1|disc" not in m.active
    m.apply_snapshot("F1-SW1", snap(up(in_discards=1010, out_discards=1020)))
    assert "+2000" in m.active["F1-SW1|Te1/1/1|disc"]["message"]
    for _ in range(3):
        m.apply_snapshot("F1-SW1", snap(up(in_discards=1010, out_discards=1020)))
    assert "F1-SW1|Te1/1/1|disc" not in m.active


def test_missing_discard_counters_never_alarm(tmp_path):
    m, _ = make(tmp_path)
    m.apply_snapshot("F1-SW1", snap(up(in_discards=None, out_discards=None)))
    m.apply_snapshot("F1-SW1", snap(up(in_discards=5_000_000, out_discards=None)))
    assert "F1-SW1|Te1/1/1|disc" not in m.active


def test_weak_sfp_light_uses_the_switch_limit(tmp_path):
    m, _ = make(tmp_path)
    optics = {"Te1/1/1": {"rx": -13.2, "tx": -2.1, "rx_low": -12.0}}
    for _ in range(2):
        m.apply_snapshot("F1-SW1", snap(up(), optics=optics))
    p = m.devices["F1-SW1"].ports[61]
    assert (p.rx_dbm, p.tx_dbm) == (-13.2, -2.1)
    assert "-13.2 dBm, limit -12.0 dBm" in m.active["F1-SW1|Te1/1/1|optic"]["message"]
    m.apply_snapshot("F1-SW1", snap(up(), optics={"Te1/1/1": {"rx": -4.0, "tx": -2.1, "rx_low": -12.0}}))
    assert "F1-SW1|Te1/1/1|optic" not in m.active


# ================================================================ config changes
def test_config_change_is_detected_with_who_and_unsaved(tmp_path):
    m, _ = make(tmp_path)
    m.apply_snapshot("F1-SW1", snap(up(), uptime=86400, config={"running_changed": 3600, "running_saved": 3700,
                                                                  "startup_changed": 3700}))
    d = m.devices["F1-SW1"]
    assert d.config["unsaved"] is False and d.config["changed_ts"] == pytest.approx(time.time() - 82800, abs=5)
    m.apply_config_hint("F1-SW1", "mina on vty0 (10.1.2.3)")
    m.apply_snapshot("F1-SW1", snap(up(), uptime=86700, config={"running_changed": 86650, "running_saved": 3700,
                                                                  "startup_changed": 3700}))
    assert d.config["unsaved"] is True and d.config["by"] == "mina on vty0 (10.1.2.3)"
    ev = [e["message"] for e in m.db.recent_events(10)]
    assert any("Configuration changed on F1-SW1" in e and "by mina" in e and "not saved" in e for e in ev)
    chk = {c["id"]: c for c in compliance.check_device(d, set(), {})}
    assert chk["config-saved"]["status"] == "warn"
    assert not any("config" in k for k in m.active)        # an event, never an alarm


def test_config_loaded_at_boot_is_not_a_change(tmp_path):
    m, _ = make(tmp_path)
    m.apply_snapshot("F1-SW1", snap(up(), uptime=600, config={"running_changed": 40, "running_saved": 0,
                                                               "startup_changed": 0}))
    assert m.devices["F1-SW1"].config["unsaved"] is False
    assert not any("Configuration changed" in e["message"] for e in m.db.recent_events(10))


# ================================================================ maintenance
def test_maintenance_silences_and_then_notifies_what_is_still_broken(tmp_path):
    async def go():
        m, n = make(tmp_path)
        now = time.time()
        w = m.db.add_maintenance(["F1-SW1"], now - 10, now + 3600, "IOS upgrade", "mina")
        m.maintenance_refresh()
        assert m.in_maintenance("F1-SW1") and not m.in_maintenance("CORE")
        m.apply_snapshot("F1-SW1", snap(up()))
        m.apply_snapshot("F1-SW1", snap(up(oper="down")))
        a = [a for a in m.active.values() if a["port"] == "Te1/1/1"][0]
        assert a["maint"] == 1
        await asyncio.sleep(0.05)
        assert n.sent == []                                   # no email/Teams during the window
        assert m.device_dict(m.devices["F1-SW1"])["maintenance"]["reason"] == "IOS upgrade"
        m.db.end_maintenance(w["id"])
        m.maintenance_refresh()
        m.maintenance_tick()
        await asyncio.sleep(0.05)
        assert a["maint"] == 0 and n.sent == [(a["key"], False)]
        assert any("Still a problem after maintenance ended" in e["message"] for e in m.db.recent_events(10))
    asyncio.run(go())


def test_maintenance_api(tmp_path):
    cfg = Config(db_path=str(tmp_path / "api.db"), auth=AuthCfg(enabled=True))
    cfg.devices = [Device("SW1", "127.0.0.1")]
    app = create_app(cfg)
    app.state.auth.add_user("admin1", PW, "admin")
    app.state.auth.add_user("viewer1", PW, "viewer")
    c = TestClient(app)
    H = {"X-Requested-With": "netmon"}
    c.post("/api/login", json={"username": "viewer1", "password": PW}, headers=H)
    assert c.post("/api/maintenance", json={"devices": ["SW1"], "minutes": 60}, headers=H).status_code == 403
    c.post("/api/login", json={"username": "admin1", "password": PW}, headers=H)
    assert c.post("/api/maintenance", json={"devices": ["NOPE"], "minutes": 60}, headers=H).status_code == 400
    assert c.post("/api/maintenance", json={"minutes": 1}, headers=H).status_code == 400
    w = c.post("/api/maintenance", json={"devices": ["SW1"], "minutes": 60, "reason": "reboot"}, headers=H).json()
    assert w["devices"] == ["SW1"] and w["created_by"] == "admin1"
    assert app.state.monitor.in_maintenance("SW1")
    lst = c.get("/api/maintenance").json()["windows"]
    assert lst[0]["state"] == "active"
    c.post(f"/api/maintenance/{w['id']}/end", headers=H)
    assert c.get("/api/maintenance").json()["windows"][0]["state"] == "ended"
    assert not app.state.monitor.in_maintenance("SW1")


def test_old_database_gets_the_maintenance_column(tmp_path):
    import sqlite3
    path = str(tmp_path / "old.db")
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE alarms (id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL, device TEXT NOT NULL, "
                "port TEXT, severity TEXT NOT NULL, message TEXT NOT NULL, raised_ts REAL NOT NULL, cleared_ts REAL, "
                "acked_by TEXT, acked_ts REAL, notified INTEGER NOT NULL DEFAULT 0)")
    con.commit()
    con.close()
    db = Database(path)
    assert db.raise_alarm("a|b", "a", "b", "critical", "x")["maint"] == 0


# ================================================================ baseline, capacity, unused ports
def _fill_hours(db, device, port, start, hours, value_fn):
    db.executemany("INSERT INTO traffic(device, port, res, ts, in_avg, out_avg, in_max, out_max) VALUES (?,?,?,?,?,?,?,?)",
                   [(device, port, HOUR, int(start // HOUR) * HOUR + i * HOUR, value_fn(i), 0, value_fn(i), 0)
                    for i in range(hours)])


def test_usual_traffic_and_unusual_alarm(tmp_path):
    m, _ = make(tmp_path)
    h = History(m.db, HistoryCfg())
    m.history = h
    now = time.time()
    _fill_hours(m.db, "F1-SW1", "Te1/1/1", now - 29 * 86400, 29 * 24, lambda i: 100e6)    # 100 Mbps, always
    assert h.usual("F1-SW1", "Te1/1/1", now) == pytest.approx(100e6)
    assert h.usual("F1-SW1", "Gi1/0/9", now) is None                                     # no history
    for i in range(4):                                                                   # ~3 Gbps
        m.apply_snapshot("F1-SW1", snap(up(in_octets=10**12 + int(i * 3e9 / 8), out_octets=10**12)))
        m.devices["F1-SW1"].last_poll -= 1
    msg = m.active["F1-SW1|Te1/1/1|base"]["message"]
    assert "Unusual high traffic" in msg and "usually about 100 Mbps" in msg


def test_capacity_trend_and_forecast(tmp_path):
    db = Database(str(tmp_path / "c.db"))
    h = History(db, HistoryCfg())
    now = time.time()
    # 30 days, growing from 10% to 40% of a 1G link
    _fill_hours(db, "CORE", "Te1/0/1", now - 30 * 86400, 30 * 24, lambda i: 1e9 * (0.10 + 0.30 * i / 720))
    rows = h.capacity({("CORE", "Te1/0/1"): 1000}, now - 30 * 86400, now)
    r = rows[0]
    assert 30 < r["p95_pct"] < 41 and r["trend_pct_per_week"] == pytest.approx(7, rel=0.1)
    assert 40 < r["days_to_limit"] < 60


def test_unused_ports_need_30_days_of_monitoring(tmp_path):
    m, _ = make(tmp_path)
    free = pc(ifindex=9, name="Gi1/0/9", descr="GigabitEthernet1/0/9", alias="", oper="down")
    m.apply_snapshot("F1-SW1", snap(up(), pc(), free))
    r = reports.unused_ports(m)
    assert r["ready"] is False and r["switches"] == []
    m.db.execute("UPDATE meta SET value=? WHERE key='monitoring_since'", (str(time.time() - 40 * 86400),))
    m.db.execute("UPDATE port_seen SET last_up=?", (time.time() - 35 * 86400,))
    r = reports.unused_ports(m)
    ports = [p["port"] for s in r["switches"] for p in s["ports"]]
    assert r["ready"] is True and ports == ["Gi1/0/9"]                # up ports and uplinks never count


# ================================================================ scheduled reports
def test_report_schedule_and_saved_html(tmp_path):
    cfg = ReportsCfg(schedule="weekly", folder=str(tmp_path / "rep"), hour=7, weekday=6, keep=2)
    sunday8 = time.mktime((2026, 12, 6, 8, 0, 0, 0, 0, -1))
    assert reports.due(cfg, None, sunday8)
    assert not reports.due(cfg, sunday8 - 3600, sunday8)              # already written today
    assert not reports.due(cfg, None, sunday8 - 2 * 3600)             # before 07:00
    assert not reports.due(cfg, None, sunday8 + 86400)                # Monday
    assert not reports.due(ReportsCfg(schedule="off"), None, sunday8)
    m, _ = make(tmp_path)
    m.apply_snapshot("F1-SW1", snap(up(), pc()))
    h = History(m.db, HistoryCfg())
    for i in range(3):
        path = reports.save_report(m, h, cfg, sunday8 + i * 7 * 86400)
    html = path.read_text(encoding="utf-8")
    assert html.startswith("<!doctype html>") and "Weekly network availability report" in html
    assert "<script" not in html and "Capacity of uplinks" in html
    assert len(reports.saved_reports(cfg)) == 2                       # keep: 2


def test_saved_report_api_rejects_other_paths(tmp_path):
    cfg = Config(db_path=str(tmp_path / "api.db"), auth=AuthCfg(enabled=False))
    cfg.devices = [Device("SW1", "127.0.0.1")]
    cfg.reports = ReportsCfg(folder=str(tmp_path / "rep"))
    c = TestClient(create_app(cfg))
    r = c.post("/api/reports/save-now", headers={"X-Requested-With": "netmon"})
    name = r.json()["name"]
    assert c.get("/api/reports/saved").json()["files"][0]["name"] == name
    assert c.get(f"/reports/saved/{name}").status_code == 200
    assert c.get("/reports/saved/..%2Fapi.db").status_code == 404
    assert c.get("/reports/saved/netmon.db").status_code == 404


def test_demo_simulator_reports_the_new_values(tmp_path):
    from netmon.simulator import Simulator
    m, _ = make(tmp_path, demo=True)
    sim = Simulator(m)
    dev = sim.devices[0]
    s = asyncio.run(sim.poll(dev))
    assert s["stp"]["changes"] >= 0 and s["config"]["running_changed"] > 0
    assert s["optics"] and all("rx" in o for o in s["optics"].values())
