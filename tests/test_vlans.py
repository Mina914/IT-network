"""Tests for the VLAN and static IP reference page. Local only, made-up addresses."""
import pytest
from fastapi.testclient import TestClient

from netmon.app import create_app
from netmon.config import AuthCfg, Config, Device
from netmon.db import Database
from netmon.vlans import VlanStore, subnet

PW = "correct-horse-battery"
H = {"X-Requested-With": "netmon"}

VLAN_CSV = """﻿vlan_id,name,cidr,mask,gateway,mark,notes
10,Sales,192.168.10.0/24,255.255.255.0,192.168.10.254,,
11,Support,192.168.11.0/27,255.255.255.224,192.168.11.30,green,
12,No network,,255.255.255.224,192.168.11.94,,
13,No prefix,192.168.12.0,255.255.255.240,192.168.12.14,red,
11,Support again,,255.255.255.0,,,
14,Inside sales,192.168.10.64/27,,,,
"""


def test_subnet_maths():
    s = subnet("10.6.1.32/27")
    assert (s["mask_calc"], s["hosts"], s["first"], s["last"], s["broadcast"]) == \
        ("255.255.255.224", 30, "10.6.1.33", "10.6.1.62", "10.6.1.63")
    assert s["flags"] == []
    assert subnet("10.6.7.64/26")["hosts"] == 62
    assert subnet("10.6.2.128/25", "255.255.255.128")["flags"] == []


def test_subnet_flags_without_guessing():
    assert subnet("")["flags"] == ["No network address"] and subnet("")["network"] is None
    s = subnet("10.6.7.0", "255.255.255.240")
    assert s["network"] == "10.6.7.0/28" and "without /prefix" in s["flags"][0]
    assert "no /prefix and no mask" in subnet("10.6.7.0")["flags"][0]
    assert "not the start" in subnet("10.6.1.5/27")["flags"][0]
    assert "does not match" in subnet("10.6.1.0/27", "255.255.255.0")["flags"][0]


def test_list_flags_duplicates_overlap_gateway_and_suggests(tmp_path):
    v = VlanStore(Database(str(tmp_path / "v.db")))
    v.import_csv(VLAN_CSV, "t")
    rows = {(r["vlan_id"], r["name"]): r for r in v.list()["vlans"]}
    assert rows[(10, "Sales")]["hosts"] == 254
    assert any("overlaps VLAN 14" in f for f in rows[(10, "Sales")]["flags"])
    assert any("more than once" in f for f in rows[(11, "Support")]["flags"])
    no_net = rows[(12, "No network")]
    assert no_net["network"] is None and no_net["suggested"] == "192.168.11.64/27"
    assert rows[(13, "No prefix")]["network"] == "192.168.12.0/28" and rows[(13, "No prefix")]["mark"] == "red"
    v.add({"vlan_id": 20, "cidr": "192.168.20.0/24", "gateway": "192.168.21.1"}, "t")
    r20 = next(r for r in v.list()["vlans"] if r["vlan_id"] == 20)
    assert any("outside" in f for f in r20["flags"])


def test_validation():
    from netmon.vlans import check_static, check_vlan
    with pytest.raises(ValueError):
        check_vlan({"vlan_id": "abc"})
    with pytest.raises(ValueError):
        check_vlan({"vlan_id": 5000})
    with pytest.raises(ValueError):
        check_vlan({"vlan_id": 5, "mark": "purple"})
    with pytest.raises(ValueError):
        check_static({"ip": "10.6.3"})


def test_static_ips_matched_to_vlan(tmp_path):
    v = VlanStore(Database(str(tmp_path / "v.db")))
    v.import_csv(VLAN_CSV, "t")
    v.import_csv("ip,device,notes\n192.168.11.5,Printer,Floor 1\n172.16.0.1,Lost,\n192.168.11.5,Printer 2,\n", "t")
    st = {(r["ip"], r["device"]): r for r in v.list()["static"]}
    assert st[("192.168.11.5", "Printer")]["vlan_id"] == 11
    assert "Not inside any VLAN" in st[("172.16.0.1", "Lost")]["flags"][0]
    assert any("more than once" in f for f in st[("192.168.11.5", "Printer 2")]["flags"])


def test_import_is_all_or_nothing_and_replace(tmp_path):
    v = VlanStore(Database(str(tmp_path / "v.db")))
    with pytest.raises(ValueError, match="line 3"):
        v.import_csv("vlan_id,name\n10,A\nxx,B\n", "t")
    assert v.list()["count"] == 0
    v.import_csv("vlan_id,name\n10,A\n", "t")
    v.import_csv("vlan_id,name\n20,B\n", "t")
    assert v.list()["count"] == 2
    v.import_csv("VLAN ID,Dep.,Network ( CIDR )\n30,C,10.0.0.0/24\n", "t", replace=True)
    rows = v.list()["vlans"]
    assert [(r["vlan_id"], r["name"], r["network"]) for r in rows] == [(30, "C", "10.0.0.0/24")]


def test_seed_once_from_config_folder(tmp_path):
    (tmp_path / "vlans.csv").write_text(VLAN_CSV, encoding="utf-8")
    (tmp_path / "static-ips.csv").write_text("ip,device\n192.168.11.5,Printer\n", encoding="utf-8")
    db = Database(str(tmp_path / "v.db"))
    v = VlanStore(db)
    assert len(v.seed_from(str(tmp_path))) == 2
    assert v.list()["count"] == 6
    for r in v.list()["vlans"]:
        v.delete(r["id"])
    assert v.seed_from(str(tmp_path)) == []           # deleting everything does not bring them back
    assert v.list()["count"] == 0


def test_export_round_trip(tmp_path):
    v = VlanStore(Database(str(tmp_path / "v.db")))
    v.import_csv(VLAN_CSV, "t")
    out = v.export_csv("vlans")
    w = VlanStore(Database(str(tmp_path / "w.db")))
    w.import_csv(out, "t")
    strip = lambda rows: [{k: r[k] for k in ("vlan_id", "name", "cidr", "mask", "gateway", "mark")} for r in rows]
    assert strip(w.list()["vlans"]) == strip(v.list()["vlans"])


def test_switch_vlans_named_from_the_reference(tmp_path):
    from netmon.monitor import Port
    v = VlanStore(Database(str(tmp_path / "v.db")))
    v.import_csv(VLAN_CSV, "t")
    ports = [Port(1, "Gi1/0/1", vlan=10, oper="up"), Port(2, "Gi1/0/2", vlan=10),
             Port(3, "Gi1/0/3", vlan=11), Port(4, "Gi1/0/4", vlan=99),
             Port(5, "Gi1/0/5", vlan=12, trunk=True), Port(6, "Gi1/0/6")]
    r = v.for_switch(ports, [10, 13, 99])
    got = {x["vlan_id"]: x for x in r["vlans"]}
    assert list(got) == [10, 11, 13, 99]                 # trunk VLAN 12 is not counted
    assert got[10]["name"] == "Sales" and got[10]["network"] == "192.168.10.0/24"
    assert got[10]["gateway"] == "192.168.10.254" and got[10]["ports"] == ["Gi1/0/1", "Gi1/0/2"]
    assert got[10]["ports_up"] == 1 and got[10]["on_switch"]
    assert got[11]["name"] == "Support / Support again"   # listed twice: both names, the subnet of the one with a network
    assert got[11]["network"] == "192.168.11.0/27" and got[11]["mark"] == "green"
    assert got[13]["ports"] == [] and got[13]["network"] == "192.168.12.0/28"   # on the switch, no access port
    assert not got[99]["described"] and got[99]["name"] == "" and r["undescribed"] == 1
    assert v.for_switch(ports)["switch_list"] is False


def test_switch_vlans_api(client):
    login(client, "admin1")
    client.post("/api/vlans", json={"vlan_id": 10, "name": "Sales", "cidr": "192.168.10.0/24"}, headers=H)
    from netmon.monitor import Port
    client.app.state.monitor.devices["SW1"].ports = {1: Port(1, "Gi1/0/1", vlan=10), 2: Port(2, "Gi1/0/2", vlan=20)}
    client.post("/api/logout", headers=H)
    login(client, "view1")
    body = client.get("/api/devices/SW1/vlans").json()
    assert [(x["vlan_id"], x["name"], x["described"]) for x in body["vlans"]] == [(10, "Sales", True), (20, "", False)]
    assert client.get("/api/devices/NOPE/vlans").status_code == 404


@pytest.fixture
def client(tmp_path):
    cfg = Config(db_path=str(tmp_path / "api.db"), auth=AuthCfg(enabled=True))
    cfg.devices = [Device("SW1", "127.0.0.1")]
    app = create_app(cfg)
    app.state.auth.add_user("admin1", PW, "admin")
    app.state.auth.add_user("view1", PW, "viewer")
    return TestClient(app)


def login(c, user):
    assert c.post("/api/login", json={"username": user, "password": PW}, headers=H).status_code == 200


def test_api_admin_can_change_viewer_cannot(client):
    login(client, "admin1")
    r = client.post("/api/vlans", json={"vlan_id": 10, "name": "Sales", "cidr": "192.168.10.0/24"}, headers=H)
    assert r.status_code == 200
    vid = r.json()["id"]
    assert client.put(f"/api/vlans/{vid}", json={"vlan_id": 10, "name": "Sales 2", "cidr": "192.168.10.0/24"},
                      headers=H).status_code == 200
    assert client.post("/api/vlans", json={"vlan_id": "x"}, headers=H).status_code == 400
    sid = client.post("/api/static-ips", json={"ip": "192.168.10.5", "device": "Printer"}, headers=H).json()["id"]
    body = client.get("/api/vlans").json()
    assert body["vlans"][0]["name"] == "Sales 2" and body["vlans"][0]["hosts"] == 254
    assert body["static"][0]["vlan_id"] == 10
    csv = client.get("/api/vlans/export/vlans.csv")
    assert csv.status_code == 200 and "Sales 2" in csv.text and csv.headers["content-type"].startswith("text/csv")
    assert client.post("/api/vlans/import", json={"csv": "vlan_id,name\n11,B\n"}, headers=H).json()["imported"] == 1

    client.post("/api/logout", headers=H)
    login(client, "view1")
    assert client.get("/api/vlans").status_code == 200
    assert client.post("/api/vlans", json={"vlan_id": 12}, headers=H).status_code == 403
    assert client.put(f"/api/vlans/{vid}", json={"vlan_id": 12}, headers=H).status_code == 403
    assert client.delete(f"/api/vlans/{vid}", headers=H).status_code == 403
    assert client.delete(f"/api/static-ips/{sid}", headers=H).status_code == 403
    assert client.post("/api/vlans/import", json={"csv": "vlan_id\n1\n"}, headers=H).status_code == 403

    client.post("/api/logout", headers=H)
    login(client, "admin1")
    assert client.delete(f"/api/vlans/{vid}", headers=H).status_code == 200
    assert client.delete(f"/api/vlans/{vid}", headers=H).status_code == 404


def test_no_company_vlan_data_shipped():
    """The VLAN list is company data: it is loaded from a local CSV, never shipped in the code or installer."""
    import subprocess
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    assert "vlans.csv" in (root / ".gitignore").read_text() and "static-ips.csv" in (root / ".gitignore").read_text()
    tracked = subprocess.run(["git", "ls-files"], cwd=root, capture_output=True, text=True).stdout.split()
    assert not [f for f in tracked if f.endswith(("vlans.csv", "static-ips.csv"))]
