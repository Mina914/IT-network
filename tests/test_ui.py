"""Tests for the web interface files: every page is served, every file a page references exists,
nothing is loaded from another site, and the login page works before signing in.
Local only: no network, no switches."""
import re

import pytest
from fastapi.testclient import TestClient

from netmon.app import STATIC, create_app
from netmon.config import AuthCfg, Config, Device

PW = "correct-horse-battery"
PAGES = {"/": "index.html", "/login": "login.html", "/problems": "problems.html", "/latest": "latest.html",
         "/verify": "verify.html", "/report": "report.html", "/m": "mobile.html",
         "/maintenance": "maintenance.html", "/vlans": "vlans.html", "/terminal": "terminal.html"}


@pytest.fixture
def client(tmp_path):
    cfg = Config(db_path=str(tmp_path / "ui.db"), auth=AuthCfg(enabled=True))
    cfg.devices = [Device("SW1", "127.0.0.1")]
    app = create_app(cfg)                      # no lifespan: nothing is polled
    app.state.auth.add_user("admin1", PW, "admin")
    return TestClient(app)


def login(c):
    r = c.post("/api/login", json={"username": "admin1", "password": PW}, headers={"X-Requested-With": "netmon"})
    assert r.status_code == 200


def refs(html: str) -> list[str]:
    return re.findall(r'(?:src|href)="(/static/[^"]+)"', html)


def test_every_page_is_served_and_its_files_exist(client):
    login(client)
    for path, name in PAGES.items():
        r = client.get(path)
        assert r.status_code == 200, path
        assert r.content == (STATIC / name).read_bytes()
        for ref in refs(r.text):
            assert client.get(ref).status_code == 200, f"{path} -> {ref}"


def test_pages_load_nothing_from_other_sites():
    # the CSP only allows our own origin, and NetMon must work without internet access
    for f in [*STATIC.glob("*.html"), *STATIC.glob("*.css"), *STATIC.glob("*.js")]:
        text = f.read_text(encoding="utf-8")
        assert not re.search(r'(?:src|href)="(?:https?:)?//', text), f.name
        assert not re.search(r"url\(\s*['\"]?(?:https?:)?//", text), f.name
        assert "@import" not in text, f.name


def test_login_page_and_fonts_work_before_signing_in(client):
    r = client.get("/login")
    assert r.status_code == 200
    for ref in refs(r.text):
        assert client.get(ref).status_code == 200, ref
    for font in ("host-grotesk.woff2", "host-grotesk-ext.woff2", "atkinson-mono.woff2", "atkinson-mono-ext.woff2"):
        assert client.get(f"/static/fonts/{font}").status_code == 200
    # everything else still needs a session
    for path in ("/static/app.js", "/static/shell.js", "/static/ops.js", "/api/state"):
        assert client.get(path, follow_redirects=False).status_code in (303, 401), path
    for sneaky in ("/static/fonts/%2e%2e/app.js", "/static/fonts/..%2fapp.js", "/static/fonts/x.woff2/../../app.js"):
        r = client.get(sneaky, follow_redirects=False)
        assert r.status_code in (303, 401, 404), sneaky
        assert "NetMon dashboard" not in r.text, sneaky


def test_shell_lists_every_page():
    shell = (STATIC / "shell.js").read_text(encoding="utf-8")
    for path in ("/problems", "/latest", "/verify", "/report", "/m", "/terminal", "/#finder", "/#health", "/#compliance"):
        assert f'"{path}"' in shell, path


def test_port_configuration_types_only_the_fixed_commands():
    """NetMon may type into the terminal only what CLAUDE.md allows, for a port and VLAN from its own list."""
    js = (STATIC / "portconfig.js").read_text(encoding="utf-8")
    block = js.split("const COMMANDS = {")[1].split("};")[0]
    assert re.findall(r'=> ["`]([^"`]+)["`]', block) == [
        "configure terminal", "interface ${p}", "switchport access vlan ${v}", "end", "write memory"]
    assert js.count("this.send(") == 1 and "location" not in js
    page = (STATIC / "terminal.js").read_text(encoding="utf-8")
    assert "ports.find((p) => p.name === q.get(\"port\"))" in page
