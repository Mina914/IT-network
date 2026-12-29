"""SSH collection: only fixed show commands, no lock-outs, no alarms. Local fake switches only."""
import asyncio
import logging
import re
import time

import pytest
from fastapi.testclient import TestClient

from fake_switch import PASSWORD, USER, FakeSwitch
from netmon.app import create_app
from netmon.config import AuthCfg, Config, Device, SshCfg
from netmon.credentials import (DatabaseProvider, Secret, SecretsError, SshCredential, WindowsProvider, WindowsSshStore,
                                load_ssh_credentials)
from netmon.monitor import Port
from netmon.ssh import SshError
from netmon.sshcollect import COMMANDS, SETUP, parse_arp, parse_mac_table

PW = "correct-horse-battery"
H = {"X-Requested-With": "netmon"}

MACS = """          Mac Address Table
-------------------------------------------

Vlan    Mac Address       Type        Ports
----    -----------       --------    -----
 All    0100.0ccc.cccc    STATIC      CPU
  10    0050.56aa.0001    DYNAMIC     Gi1/0/5
  20    0050.56AA.0002    DYNAMIC     Te1/1/1
Total Mac Addresses for this criterion: 3
"""
MACS_4500 = """*   10  0050.56aa.0003   dynamic  Yes          0   Gi3/7
*   10  0050.56aa.0004   static   No           -   Router
    30  0050.56aa.0005   dynamic ip,ipx                    Port-channel1
"""
ARP = """Protocol  Address          Age (min)  Hardware Addr   Type   Interface
Internet  192.0.2.1               -   0050.56bb.0001  ARPA   Vlan10
Internet  192.0.2.55             12   0050.56aa.0001  ARPA   Vlan10
Internet  192.0.2.77              0   Incomplete      ARPA
"""
CLI = {"show mac address-table": MACS, "show ip arp": ARP, "show version": "Cisco IOS Software\nSW1 uptime is 5 weeks",
       "show interfaces": "".join(f"GigabitEthernet1/0/{i} is up\n  text SW1> inside\n" for i in range(3000))}


def test_only_show_commands_can_ever_be_sent():
    for _, command in COMMANDS.values():
        assert re.fullmatch(r"show [a-z\- ]+", command), command
        assert "running" not in command and "startup" not in command and "tech" not in command
    assert SETUP == ("terminal length 0", "terminal width 0")


def test_parsers():
    assert parse_mac_table(MACS) == [("00:50:56:aa:00:01", 10, "Gi1/0/5"), ("00:50:56:aa:00:02", 20, "Te1/1/1")]
    assert parse_mac_table(MACS_4500) == [("00:50:56:aa:00:03", 10, "Gi3/7"), ("00:50:56:aa:00:05", 30, "Port-channel1")]
    assert parse_arp(ARP) == [("192.0.2.55", "00:50:56:aa:00:01")]
    assert parse_mac_table("% Invalid input") == [] and parse_arp("") == []


def make(tmp_path, ports, collect=True, cred=(USER, PASSWORD), **kw):
    cfg = Config(db_path=str(tmp_path / "c.db"), auth=AuthCfg(enabled=True), ssh=SshCfg(collect=collect), **kw)
    cfg.devices = [Device(f"SW{i + 1}", "127.0.0.1", ssh_port=p) for i, p in enumerate(ports)]
    app = create_app(cfg)
    app.state.collector.creds = {"*": SshCredential(cred[0], Secret(cred[1]))} if cred else {}
    for name, role in (("admin1", "admin"), ("viewer1", "viewer")):
        app.state.auth.add_user(name, PW, role)
    return app


async def trust(col, name):
    assert await col.read(name) == "hostkey"
    assert col.accept_key(name, col.key_problems[name].fingerprint, "admin1")


def test_reads_everything_in_one_login(tmp_path, caplog):
    caplog.set_level(logging.INFO)

    async def run():
        async with FakeSwitch(cli=CLI) as sw:
            app = make(tmp_path, [sw.port])
            col, mon = app.state.collector, app.state.monitor
            mon.devices["SW1"].ports = {1: Port(ifindex=1, name="Gi1/0/5", descr="GigabitEthernet1/0/5", alias="PC")}
            await trust(col, "SW1")
            assert sw.logins == []                         # no password before the key is accepted
            assert await col.read("SW1") == ""
            assert len(sw.logins) == 1
            assert sw.commands == [*SETUP, *(c for _, c in COMMANDS.values()), "exit"]
            assert col.output("SW1", "version")["output"] == CLI["show version"]
            assert col.output("SW1", "interfaces")["output"] == CLI["show interfaces"].strip("\n")
            states = {c["id"]: c["state"] for c in col.summary("SW1")["commands"]}
            assert states["version"] == "ok" and states["poe"] == "refused"
            assert col.summary("SW1")["last"]["code"] == "" and col.summary("SW1")["last"]["message"] == ""
            found = app.state.inventory.search("192.0.2.55")
            assert [(r["mac"], r["port"], r["vlan"], r["via"]) for r in found] == [("00:50:56:aa:00:01", "Gi1/0/5", 10, "ssh")]
            assert mon.db.active_alarms() == []
            assert PASSWORD not in "\n".join(mon.db._conn.iterdump()) + caplog.text
    asyncio.run(run())


def test_warns_when_the_account_can_change_the_switch(tmp_path):
    async def run():
        async with FakeSwitch(cli=CLI, prompt="SW1#") as sw:
            col = make(tmp_path, [sw.port]).state.collector
            await trust(col, "SW1")
            assert await col.read("SW1") == ""
            assert "can also change the switch" in col.summary("SW1")["last"]["message"]
    asyncio.run(run())


def test_a_wrong_account_is_not_tried_everywhere_or_again(tmp_path):
    async def run():
        switches = [FakeSwitch(cli=CLI) for _ in range(5)]
        for s in switches:
            await s.__aenter__()
        col = make(tmp_path, [s.port for s in switches], cred=(USER, "bad-Pass-000")).state.collector
        for i in range(5):
            await trust(col, f"SW{i + 1}")
        later = time.time() + 7 * 3600
        await col.read_due(later)
        await col.read_due(later + 7 * 3600)
        assert sum(len(s.logins) for s in switches) == 2
        assert "Not tried" in col.summary("SW5")["last"]["message"]
        for s in switches:
            await s.__aexit__()
    asyncio.run(run())


def test_schedule_reads_when_due_only(tmp_path):
    async def run():
        async with FakeSwitch(cli=CLI) as a, FakeSwitch(cli=CLI) as b:
            col = make(tmp_path, [a.port, b.port]).state.collector
            for n in ("SW1", "SW2"):
                await trust(col, n)
            await col.read_due(time.time() + 60)                 # the key question just counted as a try
            assert (len(a.logins), len(b.logins)) == (0, 0)
            await col.read_due(time.time() + 7 * 3600)
            assert (len(a.logins), len(b.logins)) == (1, 1)
    asyncio.run(run())


def test_failed_reading_keeps_the_last_good_output(tmp_path):
    async def run():
        async with FakeSwitch(cli=CLI) as sw:
            col = make(tmp_path, [sw.port]).state.collector
            await trust(col, "SW1")
            await col.read("SW1")
        assert await col.read("SW1") == "unreachable"
        s = col.summary("SW1")
        assert s["last"]["code"] == "unreachable" and s["last"]["ok_ts"]
        assert col.output("SW1", "version")["output"] == CLI["show version"]
        assert col.monitor.db.active_alarms() == []
    asyncio.run(run())


def test_api_is_for_admins_and_takes_no_command(tmp_path):
    app = make(tmp_path, [1])
    c = TestClient(app)
    login = lambda u: c.post("/api/login", json={"username": u, "password": PW}, headers=H)
    assert c.get("/api/devices/SW1/ssh").status_code == 401
    login("viewer1")
    for r in (c.get("/api/devices/SW1/ssh"), c.get("/api/devices/SW1/ssh/log"),
              c.post("/api/devices/SW1/ssh", headers=H),
              c.post("/api/devices/SW1/ssh-key", json={"fingerprint": "x"}, headers=H)):
        assert r.status_code == 403
    login("admin1")
    assert c.get("/api/devices/SW1/ssh").json()["account"] is True
    assert c.get("/api/devices/SW1/ssh/reload").status_code == 404
    assert c.get("/api/devices/SW1/ssh/version").status_code == 404            # nothing read yet
    assert c.get("/api/devices/NOPE/ssh").status_code == 404
    assert c.post("/api/devices/SW1/ssh-key", json={"fingerprint": "x"}, headers=H).status_code == 409


def test_off_or_without_account(tmp_path):
    app = make(tmp_path, [1], collect=False)
    assert asyncio.run(app.state.collector.read("SW1")) == "off"
    (tmp_path / "b").mkdir()
    app = make(tmp_path / "b", [1], cred=None)
    assert asyncio.run(app.state.collector.read("SW1")) == "account"
    c = TestClient(app)
    c.post("/api/login", json={"username": "admin1", "password": PW}, headers=H)
    assert c.post("/api/devices/SW1/ssh", headers=H).status_code == 409


def test_accounts_from_windows_store_and_database(tmp_path, monkeypatch):
    monkeypatch.setattr(WindowsProvider, "protect", staticmethod(lambda b: b"DPAPI" + b[::-1]))
    monkeypatch.setattr(WindowsProvider, "unprotect", staticmethod(lambda b: b[5:][::-1]))
    cfg = Config(config_dir=str(tmp_path), secrets={"provider": "windows"})
    assert load_ssh_credentials(cfg) == {}                       # nothing saved: logged, not raised
    store = WindowsSshStore(tmp_path / "ssh-credentials.dat")
    store.save_ssh("*", SshCredential("netmon-ro", Secret("ro-Pass-1234")))
    store.save_ssh("SW2", SshCredential("other", Secret("ro-Pass-5678")))
    assert b"ro-Pass-1234" not in store.path.read_bytes()
    got = load_ssh_credentials(cfg)
    assert got["*"].user == "netmon-ro" and got["SW2"].password.reveal() == "ro-Pass-5678"
    assert "ro-Pass" not in repr(got)
    with pytest.raises(SecretsError):
        store.save_ssh("*", SshCredential("", Secret("x")))

    import sqlite3
    db = sqlite3.connect(tmp_path / "s.db")
    db.execute("CREATE TABLE netmon_ssh_credentials (device_name, ssh_user, ssh_password, enabled)")
    db.execute("INSERT INTO netmon_ssh_credentials VALUES ('*', 'netmon-ro', 'db-Pass-1234', 1)")
    db.commit()
    prov = DatabaseProvider({"driver": "sqlite3", "connect": {"database": str(tmp_path / "s.db")}, "password_file": ""})
    assert prov.ssh_credentials()["*"].password.reveal() == "db-Pass-1234"


def test_demo_reading_touches_no_network(tmp_path, monkeypatch):
    import asyncssh
    monkeypatch.setattr(asyncssh, "connect", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no SSH in the demo")))
    app = create_app(Config(demo=True, db_path=str(tmp_path / "d.db"), auth=AuthCfg(enabled=False)))
    assert asyncio.run(app.state.collector.read("CORE-SW1")) == ""
    assert "Internet" in app.state.collector.output("CORE-SW1", "arp")["output"]
