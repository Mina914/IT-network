"""NetMon desktop app for Windows (the NetMon.exe that the installer puts in the Start menu).

Each person who installs it gets their own settings folder, %LOCALAPPDATA%\\NetMon:
  config.yaml            switches and options (no secrets), created from a template on first start
  snmp-credentials.dat   SNMPv3 keys, encrypted with Windows DPAPI for that Windows user only
  netmon.db              history, alarms and dashboard users

    NetMon.exe                      first start: setup, then the monitor (opens the browser)
    NetMon.exe --demo               simulated building, no switches needed
    NetMon.exe setup                run the setup again
    NetMon.exe settings             open config.yaml in Notepad
    NetMon.exe folder               open the settings folder
    NetMon.exe snmp-credentials     save the SNMPv3 credentials
    NetMon.exe user add <name> --role admin|viewer    (and the other python -m netmon commands)
"""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

TEMPLATE = Path(__file__).with_name("config.template.yaml")


def app_home() -> Path:
    override = os.environ.get("NETMON_HOME")          # a folder path only, never a secret
    if override:
        return Path(override)
    base = os.environ.get("LOCALAPPDATA")
    return Path(base) / "NetMon" if base else Path.home() / ".netmon"


def ensure_home(home: Path) -> Path:
    home.mkdir(parents=True, exist_ok=True)
    cfg = home / "config.yaml"
    if not cfg.exists():
        shutil.copyfile(TEMPLATE, cfg)
    return cfg


def edit_file(path: Path, wait: bool = True):
    if os.name == "nt":
        p = subprocess.Popen(["notepad.exe", str(path)])
        if wait:
            p.wait()
    else:
        print(f"edit {path} and press Enter")
        if wait:
            input()


def open_folder(path: Path):
    if os.name == "nt":
        os.startfile(str(path))                # noqa: S606 - opens Explorer on our own folder
    else:
        print(path)


def port_in_use(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def open_when_ready(url: str, port: int, timeout: float = 90):
    def wait():
        end = time.time() + timeout
        while time.time() < end:
            if port_in_use(port):
                webbrowser.open(url)
                return
            time.sleep(0.5)
    threading.Thread(target=wait, daemon=True).start()


def problems(cfg_path: Path) -> list[str]:
    """What still has to be done before NetMon can monitor real switches."""
    from ..auth import Auth
    from ..config import load_config
    from ..credentials import WindowsProvider, windows_credentials_path
    from ..db import Database
    try:
        cfg = load_config(cfg_path)
    except Exception as e:
        return [f"config.yaml: {e}"]
    todo = []
    if (cfg.secrets.get("provider") or "").lower() == "windows":
        if not WindowsProvider(windows_credentials_path(cfg)).path.is_file():
            todo.append("snmp")
    if cfg.auth.enabled and not Auth(Database(cfg.db_path), cfg.auth).has_users():
        todo.append("user")
    return todo


def setup(cfg_path: Path, run=None) -> bool:
    """First-start setup in the console window. Returns True when NetMon can start."""
    from .. import __main__ as cli
    cli_main = run or cli.main

    def run(argv):
        try:
            cli_main(argv)
        except SystemExit as e:                    # e.g. passwords did not match: say so, keep going
            if e.code not in (None, 0):
                print(f"  {e.code}")
    print("\nNetMon setup  (settings folder: %s)\n" % cfg_path.parent)
    for _ in range(5):
        todo = problems(cfg_path)
        bad = [t for t in todo if t.startswith("config.yaml")]
        if not bad:
            break
        print(f"Step 1 - your switches. {bad[0]}")
        print("Notepad opens config.yaml: add your switches under 'devices:', save, then close Notepad.\n")
        edit_file(cfg_path)
    else:
        return False
    if "snmp" in todo:
        print("\nStep 2 - SNMPv3 credentials (the read-only user configured on the switches).")
        run(["-c", str(cfg_path), "snmp-credentials", "set"])
    if "user" in todo:
        print("\nStep 3 - your dashboard login (admin).")
        name = input("User name: ").strip() or "admin"
        run(["-c", str(cfg_path), "user", "add", name, "--role", "admin"])
    return not problems(cfg_path)


def _port_of(cfg_path: Path, args: list[str]) -> tuple[int, str]:
    from ..config import load_config
    if "--port" in args:
        port = int(args[args.index("--port") + 1])
    elif "--demo" in args:
        port = 8080
    else:
        port = load_config(cfg_path).web_port
    tls = False if "--demo" in args else bool(load_config(cfg_path).tls_cert)
    return port, f"{'https' if tls else 'http'}://localhost:{port}"


def main(argv: list[str] | None = None) -> int:
    from .. import __main__ as cli
    args = list(sys.argv[1:] if argv is None else argv)
    home = app_home()
    cfg_path = ensure_home(home)
    os.chdir(home)                                 # netmon.db and other relative paths live here
    if os.name == "nt":
        os.system("title NetMon - keep this window open while you use NetMon")   # noqa: S605,S607

    cmd = args[0] if args and not args[0].startswith("-") else "start"
    if cmd == "settings":
        edit_file(cfg_path, wait=False)
        return 0
    if cmd == "folder":
        open_folder(home)
        return 0
    if cmd == "setup":
        return 0 if setup(cfg_path) else 1
    if cmd != "start":                             # user, cert, snmp-credentials ...
        cli.main(["-c", str(cfg_path), *args])
        return 0

    if "--demo" not in args and problems(cfg_path):
        if not setup(cfg_path):
            print("\nSetup is not finished. Start NetMon again when you are ready.")
            return 1
    port, url = _port_of(cfg_path, args)
    if port_in_use(port):
        print(f"NetMon is already running: opening {url}")
        webbrowser.open(url)
        return 0
    if "--no-browser" in args:
        args.remove("--no-browser")
    else:
        open_when_ready(url, port)
    print(f"NetMon is starting: {url}\nClose this window to stop NetMon.\n")
    cli.main(["-c", str(cfg_path), *args])
    return 0


def run():
    """Entry point of NetMon.exe: show errors and wait, so the window does not just vanish."""
    try:
        code = main()
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else 1
        if e.code not in (None, 0) and not isinstance(e.code, int):
            print(f"\n{e.code}")
    except KeyboardInterrupt:
        code = 0
    except Exception as e:                         # last resort: never a silent crash
        import traceback
        traceback.print_exc()
        print(f"\nNetMon stopped: {e}")
        code = 1
    if code and sys.stdin and sys.stdin.isatty():
        input("\nPress Enter to close this window...")
    sys.exit(code)


if __name__ == "__main__":
    run()
