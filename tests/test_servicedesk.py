"""Tests for the read-only Jitbit service desk integration: configuration and token rules,
the HTTP client (GET only, TLS, errors, rate limit), Arabic/English classification, location,
correlation with network problems, ticket spikes, recurring issues and the API.
Local only: a fake Jitbit server (httpx.MockTransport), no network."""
import asyncio
import inspect
import os
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from netmon import ops, servicedesk
from netmon.app import create_app
from netmon.config import AlertsCfg, AuthCfg, Config, Device, JitbitCfg, SpikeCfg, load_config
from netmon.credentials import MockProvider, Secret, SecretsError, apply_secrets
from netmon.db import Database
from netmon.monitor import Monitor
from netmon.servicedesk import (JitbitClient, JitbitError, RateLimited, ServiceDesk, classify, find_floor,
                                ips_in, macs_in, parse_jitbit_time)

TOKEN = "tok-SECRET-1234567890"
PW = "correct-horse-battery"


def run(coro):
    return asyncio.run(coro)


class NoNotify:
    async def send(self, *a, **k):
        pass


def make_monitor(tmp_path):
    cfg = Config(db_path=str(tmp_path / "sd.db"), alerts=AlertsCfg(notify_delay_seconds=0), confirm_polls=1)
    m = Monitor(cfg, Database(cfg.db_path), NoNotify())
    m.add_device(Device("CORE", "10.0.0.1", "core", 0))
    m.add_device(Device("F2-SW1", "10.0.2.11", "access", 2))
    m.add_device(Device("F3-SW1", "10.0.3.11", "access", 3))
    m.db.upsert_link("CORE", "Te1/0/2", "F2-SW1", "Te1/1/1")
    m.db.upsert_link("CORE", "Te1/0/3", "F3-SW1", "Te1/1/1")
    return m


def iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(ts))


class FakeJitbit:
    """Same calls as JitbitClient, from a list of ticket dicts."""

    def __init__(self, tickets, users=None, user_error=None):
        self.data = {t["IssueID"]: t for t in tickets}
        self.users = users or {}
        self.user_error = user_error
        self.calls = []

    async def tickets(self, updated_from, offset=0, count=100):
        self.calls.append(("tickets", updated_from, offset))
        rows = sorted(self.data.values(), key=lambda t: t["IssueID"])[offset:offset + count]
        return [{k: v for k, v in t.items() if k != "Body"} for t in rows]

    async def ticket(self, tid):
        self.calls.append(("ticket", tid))
        return self.data.get(tid, {})

    async def user(self, username):
        self.calls.append(("user", username))
        if self.user_error:
            raise self.user_error
        return self.users.get(username, {})

    async def aclose(self):
        pass


def ticket(tid, subject, created, body="", category="", user="user1", status="New", resolved=None):
    return {"IssueID": tid, "Subject": subject, "Body": body, "Category": category, "Status": status,
            "UserName": user, "FirstName": "Test", "LastName": user, "IssueDate": iso(created),
            "LastUpdated": iso(created), "ResolvedDate": iso(resolved) if resolved else None, "Priority": 0}


def desk(tmp_path, tickets, users=None, **cfg):
    m = make_monitor(tmp_path)
    j = JitbitCfg(enabled=True, url="https://helpdesk.corp.local/helpdesk", **cfg)
    return m, ServiceDesk(m, j, FakeJitbit(tickets, users))


# ================================================================ configuration and the token
def write_cfg(tmp_path, jitbit: str) -> Path:
    p = tmp_path / "config.yaml"
    p.write_text("demo: true\nsecrets:\n  provider: mock\n" + jitbit)
    return p


def test_jitbit_is_off_by_default_and_url_is_checked(tmp_path):
    assert load_config(write_cfg(tmp_path, "")).jitbit.enabled is False
    cfg = load_config(write_cfg(tmp_path, "jitbit:\n  enabled: true\n  url: https://hd.corp.local/helpdesk/api/\n"))
    assert cfg.jitbit.url == "https://hd.corp.local/helpdesk"
    for bad in ("http://hd.corp.local", "hd.corp.local", "https://user:pw@hd.corp.local", "https://hd/x?a=1"):
        with pytest.raises(ValueError):
            load_config(write_cfg(tmp_path, f"jitbit:\n  enabled: true\n  url: {bad}\n"))
    # plain http only when explicitly allowed
    cfg = load_config(write_cfg(tmp_path, "jitbit:\n  enabled: true\n  url: http://hd.corp.local\n  allow_http: true\n"))
    assert cfg.jitbit.url == "http://hd.corp.local"
    with pytest.raises(ValueError, match="ca_bundle"):
        load_config(write_cfg(tmp_path, "jitbit:\n  enabled: true\n  url: https://hd\n  ca_bundle: missing.pem\n"))
    with pytest.raises(ValueError, match="unknown setting"):
        load_config(write_cfg(tmp_path, "jitbit:\n  enabled: true\n  url: https://hd\n  colour: red\n"))


def test_token_is_never_accepted_in_config_yaml(tmp_path):
    for key in ("token", "api_key", "password"):
        with pytest.raises(ValueError, match="secrets are not allowed"):
            load_config(write_cfg(tmp_path, f"jitbit:\n  enabled: true\n  url: https://hd\n  {key}: abc\n"))


def test_token_comes_from_token_file_or_secrets_database(tmp_path):
    tf = tmp_path / "jitbit-token.txt"
    tf.write_text(f"Bearer {TOKEN}\n")
    os.chmod(tf, 0o600)
    cfg = load_config(write_cfg(tmp_path, f"jitbit:\n  enabled: true\n  url: https://hd\n  token_file: {tf.name}\n"))
    apply_secrets(cfg, MockProvider())
    assert isinstance(cfg.jitbit.token, Secret) and cfg.jitbit.token.reveal() == TOKEN
    assert TOKEN not in repr(cfg.jitbit) and TOKEN not in str(cfg.jitbit.token)

    class DbLike(MockProvider):
        def named_secrets(self):
            return {"jitbit_token": Secret("from-db")}
    cfg = load_config(write_cfg(tmp_path, "jitbit:\n  enabled: true\n  url: https://hd\n"))
    apply_secrets(cfg, DbLike())
    assert cfg.jitbit.token.reveal() == "from-db"
    cfg = load_config(write_cfg(tmp_path, "jitbit:\n  enabled: true\n  url: https://hd\n"))
    with pytest.raises(SecretsError, match="no API token"):
        apply_secrets(cfg, MockProvider())          # the mock provider has no Jitbit token on purpose


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
def test_token_file_readable_by_others_is_refused(tmp_path):
    tf = tmp_path / "t.txt"
    tf.write_text(TOKEN)
    os.chmod(tf, 0o644)
    cfg = load_config(write_cfg(tmp_path, f"jitbit:\n  enabled: true\n  url: https://hd\n  token_file: {tf}\n"))
    with pytest.raises(SecretsError, match="chmod 600"):
        apply_secrets(cfg, MockProvider())


# ================================================================ the HTTP client
def client_with(handler, **kw):
    return JitbitClient("https://hd.corp.local/helpdesk", Secret(TOKEN), max_per_minute=kw.pop("rpm", 6000),
                        transport=httpx.MockTransport(handler), **kw)


def test_client_only_makes_get_requests_with_bearer_token():
    seen = []

    def handler(req: httpx.Request):
        seen.append(req)
        if req.url.path.endswith("/Tickets"):
            return httpx.Response(200, json=[{"IssueID": 1, "Subject": "x"}])
        if req.url.path.endswith("/ticket"):
            return httpx.Response(200, json={"TicketID": 1, "Body": "b"})
        return httpx.Response(200, json={"Location": "Floor 2"})

    async def go():
        c = client_with(handler)
        await c.tickets("2026-11-01", offset=100, count=100)
        await c.ticket(1)
        await c.user("ali")
        await c.aclose()
    run(go())
    assert [r.method for r in seen] == ["GET", "GET", "GET"]
    assert all(r.headers["authorization"] == f"Bearer {TOKEN}" for r in seen)
    assert seen[0].url.path == "/helpdesk/api/Tickets"
    assert dict(seen[0].url.params) == {"mode": "all", "updatedFrom": "2026-11-01", "count": "100", "offset": "100"}
    assert dict(seen[2].url.params) == {"username": "ali"}
    # nothing in the module can change a ticket
    src = inspect.getsource(servicedesk)
    for verb in (".post(", ".put(", ".patch(", ".delete(", "method=\"POST\"", "'POST'"):
        assert verb not in src, verb


@pytest.mark.parametrize("status,body,match", [
    (401, "bad token " + TOKEN, "token was refused"),
    (403, "", "token was refused"),
    (404, "", "check jitbit.url"),
    (302, "", "redirected"),
    (500, "boom " + TOKEN, "helpdesk error 500"),
])
def test_client_errors_are_clear_and_never_show_the_token(status, body, match):
    def handler(req):
        return httpx.Response(status, text=body, headers={"location": "https://evil.example/"} if status == 302 else {})

    async def go():
        c = client_with(handler)
        try:
            await c.tickets("2026-11-01")
        finally:
            await c.aclose()
    with pytest.raises(JitbitError, match=match) as e:
        run(go())
    assert TOKEN not in str(e.value)


def test_client_rate_limit_html_and_tls_errors():
    async def call(handler):
        c = client_with(handler)
        try:
            return await c.tickets("2026-11-01")
        finally:
            await c.aclose()
    with pytest.raises(RateLimited):
        run(call(lambda r: httpx.Response(429)))
    with pytest.raises(JitbitError, match="web page"):
        run(call(lambda r: httpx.Response(200, text="<html>login</html>")))

    def tls(req):
        raise httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: self-signed certificate")
    with pytest.raises(JitbitError, match="ca_bundle"):
        run(call(tls))

    def slow(req):
        raise httpx.ReadTimeout("timed out")
    with pytest.raises(JitbitError, match="did not answer"):
        run(call(slow))


def test_client_spaces_out_requests():
    async def go():
        c = client_with(lambda r: httpx.Response(200, json=[]), rpm=1200)     # 50 ms apart
        t0 = time.monotonic()
        for _ in range(4):
            await c.tickets("2026-11-01")
        await c.aclose()
        return time.monotonic() - t0
    assert run(go()) >= 0.14


def test_client_uses_a_custom_ca_bundle(tmp_path):
    import ssl
    import subprocess
    pem = tmp_path / "ca.pem"
    r = subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
                        "-keyout", str(tmp_path / "k.pem"), "-out", str(pem), "-days", "1", "-subj", "/CN=Test CA"],
                       capture_output=True)
    if r.returncode:
        pytest.skip("openssl not available")
    c = JitbitClient("https://hd", Secret(TOKEN), ca_bundle=str(pem))
    ctx = c._client._transport._pool._ssl_context
    assert isinstance(ctx, ssl.SSLContext) and ctx.verify_mode == ssl.CERT_REQUIRED
    assert any("Test CA" in str(x.get("subject")) for x in ctx.get_ca_certs())
    run(c.aclose())


def test_jitbit_dates():
    assert parse_jitbit_time("/Date(1700000000000)/") == 1700000000
    assert parse_jitbit_time("2023-11-14T22:13:20Z") == 1700000000
    assert parse_jitbit_time("2023-11-14T22:13:20+00:00") == 1700000000
    assert abs(parse_jitbit_time("2023-11-14T22:13:20") - time.mktime((2023, 11, 14, 22, 13, 20, 0, 0, -1))) < 1
    assert parse_jitbit_time(None) is None and parse_jitbit_time("rubbish") is None


# ================================================================ classification and location
@pytest.mark.parametrize("text,topic", [
    ("No internet on my PC", "No internet / connection"),
    ("ماكو انترنت بالطابق الثاني", "No internet / connection"),
    ("ماكو نت", "No internet / connection"),
    ("النت ثكيل كلش", "Slow network"),
    ("الإنترنت بطيء جداً", "Slow network"),
    ("Internet very slow since morning", "Slow network"),
    ("Wi-Fi keeps disconnecting", "Wi-Fi"),
    ("الوايرلس يفصل", "Wi-Fi"),
    ("Network cable unplugged message", "Cable / port"),
    ("IP conflict on my laptop", "IP / DHCP / DNS"),
    ("VPN not working from home", "VPN / remote"),
    ("انقطاع الشبكة بالقسم", "No internet / connection"),
])
def test_network_tickets_in_english_and_arabic(text, topic):
    c = classify(text)
    assert c["is_network"], text
    assert c["topic"] == topic, (text, c)


@pytest.mark.parametrize("text", ["Printer not printing", "طابعة ما تطبع", "Password reset", "كانت الطابعة عاطلة",
                                  "Need new mouse", "Excel crashes", "network printer offline", "تغيير رمز الدخول"])
def test_other_tickets_are_not_network(text):
    assert not classify(text)["is_network"], text


def test_network_category_counts():
    assert classify("Please help", category="Network")["is_network"]
    assert classify("Please help", category="الشبكة")["is_network"]
    assert classify("Please help", category="Infra-LAN-Team", network_categories=["infra-lan"])["is_network"]
    assert not classify("Please help", category="Hardware")["is_network"]


def test_floor_ip_and_mac_extraction():
    assert find_floor("No internet on floor 2") == 2
    assert find_floor("3rd floor meeting room") == 3
    assert find_floor("second floor") == 2
    assert find_floor("ماكو انترنت بالطابق الثاني") == 2
    assert find_floor("الطابق 4 قسم المالية") == 4
    assert find_floor("الطابق الأرضي") == 0
    assert find_floor("F5 reception") == 5
    assert find_floor("nothing here") is None
    assert ips_in("my IP is 10.22.20.132. thanks, also 8.8.8.8 and 999.1.1.1") == ["10.22.20.132"]
    assert macs_in("MAC 00-1B-44-11-3A-B7 and 001b.4411.3ab8") == ["00:1b:44:11:3a:b7", "00:1b:44:11:3a:b8"]


# ================================================================ sync, correlation, spikes, recurring
def test_sync_stores_tickets_reads_details_and_users(tmp_path):
    now = time.time()
    m, sd = desk(tmp_path, [ticket(1, "Help", now - 600, body="<p>ماكو انترنت</p>", category="General"),
                            ticket(2, "Printer jam", now - 500, user="user2", status="Closed", resolved=now - 100)],
                 users={"user1": {"Location": "Floor 3 - Finance", "IPAddress": None, "HostName": "PC1"}})
    stats = run(sd.sync(now))
    assert stats["read"] == 2 and stats["new"] == 2 and stats["details"] == 2 and stats["users"] == 2
    rows = {t["id"]: t for t in sd.tickets(hours=24, now=now)}
    assert rows[1]["is_network"] and rows[1]["floor"] == 3 and "Floor 3" in rows[1]["located_by"]
    assert not rows[2]["is_network"] and rows[2]["is_open"] == 0
    assert "body" not in rows[1]                      # ticket text stays on the server
    assert rows[1]["url"] == "https://helpdesk.corp.local/helpdesk/Ticket/1"
    # second sync: unchanged tickets are not read again
    sd.client.calls.clear()
    run(sd.sync(now + 60))
    assert not [c for c in sd.client.calls if c[0] == "ticket"]


def test_user_lookup_refused_keeps_tickets_working(tmp_path):
    now = time.time()
    m, sd = desk(tmp_path, [ticket(1, "No internet floor 2", now - 60)])
    sd.client.user_error = JitbitError("the API token was refused (403)")
    run(sd.sync(now))
    assert sd.users_allowed is False and sd.last_error == ""
    assert sd.tickets(now=now)[0]["floor"] == 2


def test_tickets_link_to_the_uplink_of_their_floor_only(tmp_path):
    async def go():
        now = time.time()
        m, sd = desk(tmp_path, [ticket(1, "No internet floor 2", now - 120),
                                ticket(2, "ماكو انترنت بالطابق الثالث", now - 100),
                                ticket(3, "Printer jam floor 2", now - 90)])
        m._raise("CORE|Te1/0/2", "CORE", "Te1/0/2", "critical", "Link down: CORE Te1/0/2 ⇄ F2-SW1 Te1/1/1")
        await sd.sync(now)
        rows = {t["id"]: t for t in sd.tickets(now=now)}
        assert [l["reason"] for l in rows[1]["links"]] == ["same floor 2"]
        assert rows[2]["links"] == []                 # floor 3 is not behind that uplink
        assert rows[3]["links"] == []                 # not a network ticket
        alarm_id = m.active["CORE|Te1/0/2"]["id"]
        assert [t["id"] for t in sd.for_alarm(alarm_id)] == [1]
        assert sd.summary(now)["alarm_tickets"] == {alarm_id: 1}
        assert any("Service desk: ticket #1 linked" in e["message"] for e in m.db.recent_events(20))
    run(go())


def test_ticket_with_ip_is_located_on_its_switch_port(tmp_path):
    async def go():
        now = time.time()
        m, sd = desk(tmp_path, [ticket(1, "Network down", now - 60, body="My IP is 10.20.30.40.")])
        m.db.execute("INSERT INTO macs(mac, ip, device, port, vlan, first_seen, last_seen) VALUES (?,?,?,?,?,?,?)",
                     ("00:11:22:33:44:55", "10.20.30.40", "F3-SW1", "Gi1/0/7", 10, now, now))
        m._raise("F3-SW1|Gi1/0/7", "F3-SW1", "Gi1/0/7", "critical", "Link down: F3-SW1 Gi1/0/7")
        m._raise("F2-SW1|*", "F2-SW1", None, "critical", "Switch down: F2-SW1")
        await sd.sync(now)
        t = sd.tickets(now=now)[0]
        assert (t["device"], t["port"], t["mac"], t["floor"]) == ("F3-SW1", "Gi1/0/7", "00:11:22:33:44:55", 3)
        assert [l["reason"] for l in t["links"]] == ["same port F3-SW1 Gi1/0/7"]   # not the other floor's switch
    run(go())


def test_core_problem_links_every_floor_and_old_problems_do_not(tmp_path):
    async def go():
        now = time.time()
        m, sd = desk(tmp_path, [ticket(1, "No internet floor 3", now - 60)])
        m._raise("CORE|*", "CORE", None, "critical", "Switch down: CORE")
        old = m.db.raise_alarm("F3-SW1|*", "F3-SW1", None, "critical", "old outage")
        m.db.execute("UPDATE alarms SET raised_ts=?, cleared_ts=? WHERE id=?", (now - 9000, now - 8000, old["id"]))
        await sd.sync(now)
        assert [l["message"] for l in sd.tickets(now=now)[0]["links"]] == ["Switch down: CORE"]
    run(go())


def test_ticket_spike_raises_and_clears_a_problem(tmp_path):
    async def go():
        now = time.time()
        tickets = [ticket(i, f"ماكو انترنت بالطابق الثاني {i}", now - 60 * i) for i in range(1, 5)]
        m, sd = desk(tmp_path, tickets, spike=SpikeCfg(window_minutes=30, floor_threshold=4, total_threshold=10))
        m._raise("CORE|Te1/0/2", "CORE", "Te1/0/2", "critical", "Link down: CORE Te1/0/2 ⇄ F2-SW1 Te1/1/1")
        await sd.sync(now)
        spike = m.active.get("Service desk|#tickets:floor2")
        assert spike and spike["severity"] == "warning"
        assert "4 network tickets from floor 2" in spike["message"]
        assert "likely cause: Link down: CORE Te1/0/2" in spike["message"]
        assert ops.problem_level(spike) == "average"
        assert "Service desk|#tickets:all" not in m.active
        # half an hour later the window has moved on: the problem closes
        sd.analyse(now + 3600)
        assert "Service desk|#tickets:floor2" not in m.active
        assert m.db.get_alarm(spike["id"])["cleared_ts"]
    run(go())


def test_recurring_issues(tmp_path):
    now = time.time()
    tickets = [ticket(i, "Printer jam", now - i * 86400, category="Hardware", user="ali") for i in range(1, 4)]
    tickets += [ticket(10 + i, "Wi-Fi drops floor 3", now - i * 3600, category="Network", user=f"u{i}") for i in range(3)]
    tickets += [ticket(20, "Old one", now - 40 * 86400, category="Hardware", user="ali")]
    m, sd = desk(tmp_path, tickets, lookback_days=60)
    run(sd.sync(now))
    r = sd.recurring(7, 3, now=now)
    assert {(x["k"], x["n"]) for x in r["categories"]} == {("Hardware", 3), ("Network", 3)}
    assert [(x["label"], x["n"]) for x in r["users"]] == [("Test ali (ali)", 3)]
    assert [(x["k"], x["n"]) for x in r["topics"]] == [("Wi-Fi", 3)]
    assert [(x["label"], x["n"]) for x in r["floors"]] == [("Floor 3", 3)]


def test_real_helpdesk_never_keeps_demo_tickets(tmp_path):
    m = make_monitor(tmp_path)
    demo = ServiceDesk(m, JitbitCfg(), servicedesk.DemoJitbit(m), demo=True)
    run(demo.sync())
    assert m.db.query("SELECT COUNT(*) AS n FROM tickets WHERE demo=1")[0]["n"] > 30
    real = ServiceDesk(m, JitbitCfg(enabled=True, url="https://hd"), FakeJitbit([]))
    assert m.db.query("SELECT COUNT(*) AS n FROM tickets")[0]["n"] == 0
    assert real.tickets(hours=24 * 30) == []
    # without a token the service desk is simply off
    cfg = Config(db_path=str(tmp_path / "x.db"))
    assert servicedesk.build(m, cfg, demo=False).enabled is False


def test_demo_users_report_a_failed_uplink(tmp_path):
    async def go():
        m = make_monitor(tmp_path)
        sd = ServiceDesk(m, JitbitCfg(), servicedesk.DemoJitbit(m, seed_history=False), demo=True)
        m._raise("CORE|Te1/0/2", "CORE", "Te1/0/2", "critical", "Link down: CORE Te1/0/2 ⇄ F2-SW1 Te1/1/1")
        sd.client.tick(time.time())
        sd.client.tick(time.time() + 100)            # the queued tickets are now due
        await sd.sync(time.time() + 100)
        rows = sd.tickets(now=time.time() + 100)
        assert len(rows) >= 4 and all(t["is_network"] for t in rows if t["category"] in ("Network", "الشبكة"))
        assert any(t["links"] for t in rows)
    run(go())


# ================================================================ API and pages
@pytest.fixture
def api(tmp_path):
    cfg = Config(db_path=str(tmp_path / "api.db"), auth=AuthCfg(enabled=True))
    cfg.devices = [Device("SW1", "127.0.0.1")]
    app = create_app(cfg)
    app.state.auth.add_user("admin1", PW, "admin")
    app.state.auth.add_user("view1", PW, "viewer")
    return TestClient(app)


def login(c, user):
    assert c.post("/api/login", json={"username": user, "password": PW},
                  headers={"X-Requested-With": "netmon"}).status_code == 200


def test_api_when_not_connected(api):
    assert api.get("/api/servicedesk/summary").status_code == 401
    login(api, "admin1")
    s = api.get("/api/servicedesk/summary").json()
    assert s["configured"] is False and s["enabled"] is False and s["open"] == 0
    assert api.get("/api/servicedesk/tickets").json() == []
    assert api.get("/api/servicedesk/recurring").json()["categories"] == []
    assert api.get("/api/servicedesk/tickets?network=x").status_code == 400
    assert api.post("/api/servicedesk/sync", headers={"X-Requested-With": "netmon"}).status_code == 409
    page = api.get("/tickets")
    assert page.status_code == 200 and "Connect Jitbit" in page.text and "token_file" in page.text


def test_viewer_cannot_start_a_sync(api):
    login(api, "view1")
    assert api.post("/api/servicedesk/sync", headers={"X-Requested-With": "netmon"}).status_code == 403
    assert api.get("/api/servicedesk/summary").status_code == 200
