"""The web terminal: who may open it, tickets, limits, closing, and that nothing private is kept.
Everything runs against a fake switch on 127.0.0.1."""
import asyncio
import logging
import threading
import time

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from fake_switch import PASSWORD, USER, FakeSwitch
from netmon.app import create_app
from netmon.config import AuthCfg, Config, Device, SshCfg

PW = "correct-horse-battery"
H = {"X-Requested-With": "netmon"}
ORIGIN = {"origin": "http://testserver"}


@pytest.fixture
def switch():
    """A FakeSwitch in its own thread and event loop."""
    loop = asyncio.new_event_loop()
    t = threading.Thread(target=loop.run_forever, daemon=True)
    t.start()
    sw = FakeSwitch()
    asyncio.run_coroutine_threadsafe(sw.__aenter__(), loop).result(10)
    yield sw
    asyncio.run_coroutine_threadsafe(sw.__aexit__(), loop).result(10)
    loop.call_soon_threadsafe(loop.stop)
    t.join(5)


def make(tmp_path, port, client=("127.0.0.1", 50000), base="http://testserver", **ssh):
    cfg = Config(db_path=str(tmp_path / "t.db"), auth=AuthCfg(enabled=True),
                 ssh=SshCfg(**{"terminal": True, **ssh}))
    cfg.devices = [Device("SW1", "127.0.0.1", ssh_port=port)]
    app = create_app(cfg)
    for name, role in (("admin1", "admin"), ("admin2", "admin"), ("viewer1", "viewer")):
        app.state.auth.add_user(name, PW, role)
    c = TestClient(app, client=client, base_url=base)
    c.app_ = app
    return c


def login(c, user="admin1"):
    assert c.post("/api/login", json={"username": user, "password": PW}, headers=H).status_code == 200
    return c


def use_test_encryption(c):
    from cryptography.fernet import Fernet
    f = Fernet(Fernet.generate_key())
    s = c.app_.state.terminals.saved
    s.available, s._protect, s._unprotect = True, f.encrypt, f.decrypt
    return s


def ticket(c, device="SW1"):
    r = c.post("/api/terminal", json={"device": device}, headers=H)
    assert r.status_code == 200, r.text
    return r.json()["ticket"]


def hello(t, password=PASSWORD, **kw):
    return {"type": "open", "ticket": t, "username": USER, "password": password, "cols": 80, "rows": 24, **kw}


def until(ws, what: bytes):
    out = b""
    while what not in out:
        m = ws.receive()
        assert m["type"] == "websocket.send", (m, out)
        out += m.get("bytes") or b""
    return out


def opened(ws, t, accept=True, **kw):
    ws.send_json(hello(t, **kw))
    m = ws.receive_json()
    if m["type"] == "hostkey" and accept:
        ws.send_json({"type": "accept_key", "fingerprint": m["fingerprint"]})
        m = ws.receive_json()
    return m


def final(ws):
    """Read to the end; returns the last control message."""
    last = None
    while True:
        try:
            m = ws.receive()
        except WebSocketDisconnect:
            return last
        if m["type"] == "websocket.close":
            return last
        if m.get("text"):
            import json
            last = json.loads(m["text"])


def events(c):
    return [e["message"] for e in c.app_.state.monitor.db.recent_events()]


def wait_for(cond, seconds=5):
    end = time.time() + seconds
    while not cond():
        assert time.time() < end, "timed out"
        time.sleep(0.02)


def test_admin_works_on_the_switch(tmp_path, switch, caplog):
    caplog.set_level(logging.DEBUG)
    logging.getLogger("asyncssh").setLevel(logging.WARNING)
    c = login(make(tmp_path, switch.port))
    with c.websocket_connect("/ws/terminal", headers=ORIGIN) as ws:
        m = opened(ws, ticket(c))
        assert m["type"] == "ready"
        until(ws, b"SW1#")
        ws.send_json({"type": "resize", "cols": 132, "rows": 50})
        ws.send_json({"type": "data", "data": "conf t\rhostname SECRET-NAME\r"})
        until(ws, b"SECRET-NAME")
        assert c.get("/api/terminal").json()["active"] == 1
        ws.send_json({"type": "data", "data": "exit\r"})
        assert final(ws) == {"type": "closed", "reason": "The switch closed the session."}
    assert (132, 50) in switch.sizes
    wait_for(lambda: c.get("/api/terminal").json()["active"] == 0)
    ev = events(c)
    assert any("Terminal opened by admin1 from 127.0.0.1" in e for e in ev)
    assert any("Terminal closed" in e and "admin1" in e for e in ev)
    assert any("SSH key" in e and "accepted by admin1" in e for e in ev)
    # neither the password nor anything typed is logged or stored
    dump = "\n".join(c.app_.state.monitor.db._conn.iterdump()) + caplog.text
    for private in (PASSWORD, "SECRET-NAME", "conf t"):
        assert private not in dump


def test_long_paste_arrives_complete_and_in_order(tmp_path, switch):
    c = login(make(tmp_path, switch.port))
    text = "".join(f"interface Gi1/0/{i}\r description line {i}\r" for i in range(1500))
    with c.websocket_connect("/ws/terminal", headers=ORIGIN) as ws:
        assert opened(ws, ticket(c))["type"] == "ready"
        for i in range(0, len(text), 4000):
            ws.send_json({"type": "data", "data": text[i:i + 4000]})
        until(ws, b"description line 1499\r")
    assert switch.received.decode() == text


def test_wrong_switch_password_is_one_attempt(tmp_path, switch):
    c = login(make(tmp_path, switch.port))
    with c.websocket_connect("/ws/terminal", headers=ORIGIN) as ws:
        m = opened(ws, ticket(c), password="bad-Pass-000")
        assert m["type"] == "error" and m["code"] == "login"
        assert "bad-Pass-000" not in str(m)
    assert switch.logins == [(USER, "bad-Pass-000")]
    assert any("sign-in was rejected" in e for e in events(c))


def test_refusing_the_key_sends_no_password(tmp_path, switch):
    c = login(make(tmp_path, switch.port))
    with c.websocket_connect("/ws/terminal", headers=ORIGIN) as ws:
        ws.send_json(hello(ticket(c)))
        m = ws.receive_json()
        assert m["type"] == "hostkey" and not m["changed"]
        ws.send_json({"type": "accept_key", "fingerprint": "SHA256:something-else"})
        assert final(ws)["code"] == "hostkey"
    assert switch.logins == []


def test_who_may_open_a_terminal(tmp_path, switch):
    c = make(tmp_path, switch.port)
    assert c.post("/api/terminal", json={"device": "SW1"}, headers=H).status_code == 401
    login(c, "viewer1")
    assert c.get("/api/terminal").json()["allowed"] is False
    assert c.post("/api/terminal", json={"device": "SW1"}, headers=H).status_code == 403
    c.cookies.clear()
    login(c)
    assert c.post("/api/terminal", json={"device": "10.0.0.9"}, headers=H).status_code == 404
    assert c.post("/api/terminal", json={"device": "SW1"}).status_code == 403      # no X-Requested-With


@pytest.mark.parametrize("headers", [{}, {"origin": "http://evil.example"}])
def test_other_websites_cannot_connect(tmp_path, switch, headers):
    c = login(make(tmp_path, switch.port))
    with pytest.raises(WebSocketDisconnect):
        with c.websocket_connect("/ws/terminal", headers=headers) as ws:
            ws.receive_json()


def test_off_by_default_and_needs_a_safe_connection(tmp_path, switch):
    c = login(make(tmp_path, switch.port, terminal=False))
    assert c.get("/api/terminal").json()["enabled"] is False
    assert c.post("/api/terminal", json={"device": "SW1"}, headers=H).status_code == 409
    (tmp_path / "b").mkdir()
    c = login(make(tmp_path / "b", switch.port, client=("10.1.2.3", 5555)))        # plain http from another PC
    r = c.post("/api/terminal", json={"device": "SW1"}, headers=H)
    assert r.status_code == 403 and "HTTPS" in r.json()["detail"]
    with pytest.raises(WebSocketDisconnect):
        with c.websocket_connect("/ws/terminal", headers=ORIGIN) as ws:
            ws.receive_json()
    (tmp_path / "c").mkdir()
    c = login(make(tmp_path / "c", switch.port, client=("10.1.2.3", 5555), base="https://testserver"))
    assert c.post("/api/terminal", json={"device": "SW1"}, headers=H).status_code == 200


def test_ticket_works_once_and_only_for_its_owner(tmp_path, switch):
    c = login(make(tmp_path, switch.port))
    t = ticket(c)
    with c.websocket_connect("/ws/terminal", headers=ORIGIN) as ws:
        assert opened(ws, t)["type"] == "ready"
    with c.websocket_connect("/ws/terminal", headers=ORIGIN) as ws:
        assert opened(ws, t)["code"] == "ticket"
    t = ticket(c)
    c.cookies.clear()
    login(c, "admin2")
    with c.websocket_connect("/ws/terminal", headers=ORIGIN) as ws:
        assert opened(ws, t)["code"] == "ticket"
    t = ticket(c)
    c.app_.state.terminals.tickets[t].expires = time.time() - 1
    with c.websocket_connect("/ws/terminal", headers=ORIGIN) as ws:
        assert opened(ws, t)["code"] == "ticket"


def test_limits(tmp_path, switch):
    c = login(make(tmp_path, switch.port, max_per_user=1))
    t2 = None
    with c.websocket_connect("/ws/terminal", headers=ORIGIN) as ws:
        t1, t2 = ticket(c), ticket(c)
        assert opened(ws, t1)["type"] == "ready"
        assert c.post("/api/terminal", json={"device": "SW1"}, headers=H).status_code == 429
        with c.websocket_connect("/ws/terminal", headers=ORIGIN) as ws2:            # an older ticket does not help
            assert opened(ws2, t2)["code"] == "limit"


@pytest.mark.parametrize("how", ["logout", "role", "password"])
def test_closes_when_the_netmon_session_ends(tmp_path, switch, how):
    c = login(make(tmp_path, switch.port))
    c.app_.state.terminals.check_seconds = 0.05
    with c.websocket_connect("/ws/terminal", headers=ORIGIN) as ws:
        assert opened(ws, ticket(c))["type"] == "ready"
        auth = c.app_.state.auth
        if how == "logout":
            c.post("/api/logout", headers=H)
        elif how == "role":
            auth.set_role("admin1", "viewer")
        else:
            auth.set_password("admin1", "another-long-phrase")
        assert "sign-in ended" in final(ws)["reason"]


def test_closes_when_idle(tmp_path, switch):
    c = login(make(tmp_path, switch.port))
    c.app_.state.terminals.check_seconds = 0.05
    c.app_.state.terminals.idle_seconds = 0.3
    with c.websocket_connect("/ws/terminal", headers=ORIGIN) as ws:
        assert opened(ws, ticket(c))["type"] == "ready"
        assert "idle" in final(ws)["reason"]


@pytest.mark.parametrize("bad", ["not json", "[]", '{"type":"open"}', '{"type":"open","ticket":5,"username":[],"password":{}}'])
def test_bad_first_message(tmp_path, switch, bad):
    c = login(make(tmp_path, switch.port))
    with c.websocket_connect("/ws/terminal", headers=ORIGIN) as ws:
        ws.send_text(bad)
        assert final(ws)["type"] == "error"
    assert switch.connections == 0


def test_bad_messages_later_do_not_break_the_session(tmp_path, switch):
    c = login(make(tmp_path, switch.port))
    with c.websocket_connect("/ws/terminal", headers=ORIGIN) as ws:
        assert opened(ws, ticket(c), cols="x", rows=-5)["type"] == "ready"
        for bad in ("nope", "7", '{"type":"resize","cols":"a","rows":null}', '{"type":"data","data":5}', '{"type":"?"}'):
            ws.send_text(bad)
        ws.send_json({"type": "data", "data": "still here"})
        until(ws, b"still here")


def test_demo_terminal_touches_no_network(tmp_path, monkeypatch):
    import asyncssh

    def refuse(*a, **k):
        raise AssertionError("the demo must not open SSH connections")
    monkeypatch.setattr(asyncssh, "connect", refuse)
    monkeypatch.setattr(asyncssh, "get_server_host_key", refuse)
    app = create_app(Config(demo=True, db_path=str(tmp_path / "d.db"), auth=AuthCfg(enabled=False)))
    c = TestClient(app, client=("127.0.0.1", 50000))
    assert c.get("/api/terminal").json()["allowed"] is True
    t = c.post("/api/terminal", json={"device": "F1-SW1"}, headers=H).json()["ticket"]
    with c.websocket_connect("/ws/terminal", headers=ORIGIN) as ws:
        assert opened(ws, t, password="anything")["type"] == "ready"
        until(ws, b"F1-SW1#")
        ws.send_json({"type": "data", "data": "show interfaces status\r"})
        until(ws, b"Status")
        until(ws, b"F1-SW1#")
        ws.send_json({"type": "data", "data": "conf t\rhostname LAB\rend\r"})
        until(ws, b"LAB#")
        ws.send_json({"type": "data", "data": "exit\r"})
        assert final(ws)["type"] == "closed"


def run_once(c, **kw):
    with c.websocket_connect("/ws/terminal", headers=ORIGIN) as ws:
        return opened(ws, ticket(c), **kw)


def test_saved_sign_in_is_used_without_typing_it(tmp_path, switch, caplog):
    caplog.set_level(logging.DEBUG)
    c = login(make(tmp_path, switch.port))
    use_test_encryption(c)
    assert run_once(c)["type"] == "ready"                                  # not asked: not saved
    assert c.get("/api/terminal").json()["saved"] == []
    assert run_once(c, save="all")["type"] == "ready"
    st = c.get("/api/terminal")
    assert st.json()["saved"] == [{"device": "*", "username": USER}] and PASSWORD not in st.text
    assert run_once(c, saved=True, username="", password="")["type"] == "ready"
    assert switch.logins == [(USER, PASSWORD)] * 3
    dump = "\n".join(c.app_.state.monitor.db._conn.iterdump())
    assert PASSWORD not in dump + caplog.text and PASSWORD.encode().hex() not in dump.lower()
    assert c.delete("/api/terminal/saved?device=*", headers=H).status_code == 200
    m = run_once(c, saved=True)
    assert m["type"] == "error" and "no saved sign-in" in m["message"]


def test_rejected_sign_in_is_not_saved(tmp_path, switch):
    c = login(make(tmp_path, switch.port))
    use_test_encryption(c)
    assert run_once(c, save="all", password="bad-Pass-000")["code"] == "login"
    assert c.get("/api/terminal").json()["saved"] == []


def test_saved_sign_ins_belong_to_one_user(tmp_path, switch):
    c = login(make(tmp_path, switch.port))
    s = use_test_encryption(c)
    run_once(c, save="switch")
    assert [x["device"] for x in s.list("admin1")] == ["SW1"]
    c.cookies.clear()
    login(c, "admin2")
    assert c.get("/api/terminal").json()["saved"] == []
    assert run_once(c, saved=True)["code"] == "input"
    c.delete("/api/terminal/saved?device=SW1", headers=H)                    # removes only their own
    assert s.get("admin1", "SW1")
    db = c.app_.state.monitor.db
    db.execute("INSERT INTO ssh_logins SELECT 'admin2', device, data, saved_ts FROM ssh_logins")     # a copied row
    assert s.get("admin2", "SW1") is None and s.list("admin2") == []


def test_one_switch_wins_over_every_switch(tmp_path):
    from netmon.credentials import Secret, SshCredential
    s = use_test_encryption(make(tmp_path, 1))
    s.save("admin1", "*", SshCredential("general", Secret("general-pass")))
    s.save("admin1", "SW1", SshCredential("special", Secret("special-pass")))
    assert s.get("admin1", "SW1").user == "special" and s.get("admin1", "SW2").user == "general"


@pytest.mark.parametrize("how", ["password", "delete"])
def test_saved_sign_ins_go_with_the_netmon_user(tmp_path, how):
    from netmon.credentials import Secret, SshCredential
    c = make(tmp_path, 1)
    s = use_test_encryption(c)
    for u in ("admin1", "admin2"):
        s.save(u, "*", SshCredential("x", Secret("some-pass")))
    a = c.app_.state.auth
    a.set_password("admin1", "another-long-phrase") if how == "password" else a.delete_user("admin1")
    assert s.get("admin1", "SW1") is None and s.get("admin2", "SW1")


def test_not_offered_without_windows_encryption(tmp_path, switch):
    c = login(make(tmp_path, switch.port))
    c.app_.state.terminals.saved.available = False
    assert c.get("/api/terminal").json()["can_save"] is False
    m = run_once(c, save="all")
    assert m["type"] == "ready" and "not saved" in m["note"]
    assert c.app_.state.monitor.db.query("SELECT * FROM ssh_logins") == []


@pytest.mark.skipif(__import__("os").name != "nt", reason="Windows DPAPI only exists on Windows")
def test_real_windows_encryption_round_trip(tmp_path):
    from netmon.credentials import Secret, SshCredential
    from netmon.db import Database
    from netmon.savedlogins import SavedLogins
    db = Database(str(tmp_path / "w.db"))
    SavedLogins(db).save("admin1", "*", SshCredential("netadmin", Secret(PASSWORD)))
    assert PASSWORD.encode() not in db.query("SELECT data FROM ssh_logins")[0]["data"]
    assert SavedLogins(db).get("admin1", "SW1").password.reveal() == PASSWORD
