"""Windows desktop app: per-PC settings folder, template config, DPAPI credential store.
DPAPI itself only exists on Windows, so it is replaced by a reversible stand-in here."""
import re
import pytest
import yaml

from netmon import desktop
from netmon.config import load_config
from netmon.credentials import (Secret, SecretsError, SnmpCredential, WindowsProvider, apply_secrets,
                                build_provider)


@pytest.fixture
def fake_dpapi(monkeypatch):
    monkeypatch.setattr(WindowsProvider, "protect", staticmethod(lambda b: b"DPAPI" + b[::-1]))
    monkeypatch.setattr(WindowsProvider, "unprotect", staticmethod(lambda b: b[5:][::-1]))


def cred(user="netmon-ro"):
    return SnmpCredential(user, "SHA256", Secret("auth-key-12345"), "AES", Secret("priv-key-12345"))


def with_devices(cfg_path):
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    raw["devices"] = [{"name": "CORE", "host": "10.0.0.1", "role": "core"}, {"name": "F1", "host": "10.0.1.1"}]
    cfg_path.write_text(yaml.safe_dump(raw), encoding="utf-8")


def test_template_is_safe_and_needs_switches(tmp_path):
    cfg_path = desktop.ensure_home(tmp_path / "NetMon")
    text = cfg_path.read_text(encoding="utf-8")
    assert not re.search(r"\bmina\b", text.lower()) and "C:\\Users" not in text      # nothing personal or machine-specific
    with pytest.raises(ValueError, match="no devices"):
        load_config(cfg_path)
    with_devices(cfg_path)
    cfg = load_config(cfg_path)
    assert cfg.web_host == "127.0.0.1" and cfg.auth.enabled and cfg.environment == "production"
    assert cfg.secrets["provider"] == "windows" and cfg.config_dir == str(cfg_path.parent)
    assert desktop.ensure_home(tmp_path / "NetMon").read_text(encoding="utf-8") != text   # never overwritten


def test_windows_provider_round_trip_and_never_plain_text(tmp_path, fake_dpapi):
    cfg_path = desktop.ensure_home(tmp_path)
    with_devices(cfg_path)
    cfg = load_config(cfg_path)
    prov = build_provider(cfg)
    assert isinstance(prov, WindowsProvider) and prov.path == tmp_path / "snmp-credentials.dat"
    with pytest.raises(SecretsError, match="snmp-credentials"):
        prov.snmp_credentials()
    prov.save("*", cred())
    prov.save("F1", cred("f1-user"))
    assert b"auth-key-12345" not in prov.path.read_bytes()
    assert prov.saved_names() == ["*", "F1"]
    apply_secrets(cfg, prov)
    by = {d.name: d.cred for d in cfg.devices}
    assert by["CORE"].user == "netmon-ro" and by["F1"].user == "f1-user"
    assert by["CORE"].auth_key.reveal() == "auth-key-12345"
    assert prov.remove("F1") and not prov.remove("F1")


def test_windows_provider_refuses_weak_or_short_keys(tmp_path, fake_dpapi):
    prov = WindowsProvider(tmp_path / "c.dat")
    with pytest.raises(SecretsError):
        prov.save("*", SnmpCredential("u", "MD5", Secret("auth-key-12345"), "DES", Secret("priv-key-12345")))
    with pytest.raises(SecretsError):
        prov.save("*", SnmpCredential("u", "SHA", Secret("short"), "AES", Secret("priv-key-12345")))
    assert not prov.path.exists()


def test_dpapi_is_windows_only(tmp_path, monkeypatch):
    monkeypatch.setattr("os.name", "posix")
    with pytest.raises(SecretsError, match="only on Windows"):
        WindowsProvider(tmp_path / "c.dat").save("*", cred())


def test_problems_lists_what_setup_still_needs(tmp_path, fake_dpapi, monkeypatch):
    cfg_path = desktop.ensure_home(tmp_path)
    assert desktop.problems(cfg_path)[0].startswith("config.yaml")
    with_devices(cfg_path)
    monkeypatch.chdir(tmp_path)
    assert desktop.problems(cfg_path) == ["snmp", "user"]
    WindowsProvider(tmp_path / "snmp-credentials.dat").save("*", cred())
    assert desktop.problems(cfg_path) == ["user"]


def test_commands_pass_through_with_the_settings_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NETMON_HOME", str(tmp_path / "home"))
    seen = []
    monkeypatch.setattr("netmon.__main__.main", lambda argv=None: seen.append(argv))
    assert desktop.main(["user", "list"]) == 0
    assert seen == [["-c", str(tmp_path / "home" / "config.yaml"), "user", "list"]]


def test_demo_starts_without_setup_and_reuses_a_running_netmon(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NETMON_HOME", str(tmp_path))
    seen, opened = [], []
    monkeypatch.setattr("netmon.__main__.main", lambda argv=None: seen.append(argv))
    monkeypatch.setattr(desktop.webbrowser, "open", opened.append)
    monkeypatch.setattr(desktop, "port_in_use", lambda port: False)
    assert desktop.main(["--demo", "--no-browser"]) == 0
    assert seen[-1][-1] == "--demo" and "--no-browser" not in seen[-1]
    monkeypatch.setattr(desktop, "port_in_use", lambda port: True)
    assert desktop.main(["--demo"]) == 0
    assert opened == ["http://localhost:8080"] and len(seen) == 1


def test_old_config_without_desktop_keys_still_loads(tmp_path):
    p = tmp_path / "config.yaml"
    p.write_text("\ufeffdevices:\n  - {name: SW1, host: 10.0.0.1}\n", encoding="utf-8")   # Notepad BOM
    assert load_config(p).devices[0].name == "SW1"
