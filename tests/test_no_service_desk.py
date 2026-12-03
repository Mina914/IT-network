"""The Jitbit service desk was removed. Old configs and databases must keep working."""
from fastapi.testclient import TestClient

from netmon.app import create_app
from netmon.config import AuthCfg, Config, Device, load_config
from netmon.db import Database


def test_old_config_with_jitbit_section_still_loads(tmp_path, caplog):
    p = tmp_path / "config.yaml"
    p.write_text("devices:\n  - {name: SW1, host: 10.0.0.1}\n"
                 "jitbit:\n  enabled: true\n  url: https://helpdesk.local/helpdesk\n  token_file: t.txt\n")
    cfg = load_config(p)
    assert [d.name for d in cfg.devices] == ["SW1"]
    assert not hasattr(cfg, "jitbit")
    assert "service desk was removed" in caplog.text


def test_leftover_ticket_alarms_and_ticket_tables_are_removed(tmp_path):
    path = str(tmp_path / "old.db")
    db = Database(path)
    db.execute("CREATE TABLE tickets (id INTEGER PRIMARY KEY, subject TEXT)")
    db.execute("INSERT INTO tickets VALUES (1, 'no internet')")
    db.raise_alarm("Service desk|#tickets:floor2", "Service desk", None, "warning", "Ticket spike")
    cfg = Config(db_path=path, auth=AuthCfg(enabled=False))
    cfg.devices = [Device("SW1", "127.0.0.1")]
    app = create_app(cfg)
    assert not any(k.startswith("Service desk|") for k in app.state.monitor.active)
    tables = {r["name"] for r in app.state.monitor.db.query("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "tickets" not in tables
    c = TestClient(app)
    assert c.get("/tickets").status_code == 404
    assert c.get("/api/servicedesk/summary").status_code == 404
