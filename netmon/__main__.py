"""Run NetMon.

    python -m netmon --demo                         simulated building, http://localhost:8080
    python -m netmon -c config.yaml                 real monitoring
    python -m netmon -c config.yaml user add mina --role admin
    python -m netmon -c config.yaml user list | passwd <name> | role <name> <admin|viewer> | del <name>
    python -m netmon -c config.yaml cert --host 10.6.2.67 --host netmon.corp.local    HTTPS certificate
    python -m netmon -c config.yaml snmp-credentials [set|list|remove] [--device NAME]
                                                    (secrets.provider: windows, desktop app)
    python -m netmon -c config.yaml ssh-credentials [set|list|remove] [--device NAME]
                                                    (NetMon's read-only switch account, Windows only)
"""
import argparse
import getpass
import logging

from .config import AuthCfg, Config, load_config


def user_command(args):
    from .auth import Auth, AuthError
    from .db import Database
    if args.demo:
        raise SystemExit("user commands work on a real config: python -m netmon -c config.yaml user ...")
    cfg = load_config(args.config)
    auth = Auth(Database(cfg.db_path), cfg.auth)
    try:
        if args.action == "list":
            rows = auth.users()
            if not rows:
                print("no users yet")
            for u in rows:
                print(f"{u['username']:20} {u['role']}")
            return
        if not args.name:
            raise SystemExit("give a user name")
        if args.action in ("add", "passwd"):
            pw = getpass.getpass(f"Password for {args.name}: ")
            if pw != getpass.getpass("Repeat password: "):
                raise SystemExit("passwords do not match")
            if args.action == "add":
                auth.add_user(args.name, pw, args.role)
                print(f"user {args.name} created ({args.role})")
            else:
                auth.set_password(args.name, pw)
                print(f"password changed for {args.name}; their sessions were logged out")
        elif args.action == "role":
            auth.set_role(args.name, args.role_value or args.role)
            print(f"{args.name} is now {args.role_value or args.role}")
        elif args.action == "del":
            auth.delete_user(args.name)
            print(f"user {args.name} deleted")
    except AuthError as e:
        raise SystemExit(f"error: {e}")


def cert_command(args):
    """Self-signed HTTPS certificate (use your company CA's certificate instead when you have one)."""
    import datetime
    import ipaddress
    import os
    from pathlib import Path

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    hosts = args.host or ["localhost"]
    out = Path(args.config).resolve().parent
    cert_path, key_path = out / "netmon-cert.pem", out / "netmon-key.pem"
    if (cert_path.exists() or key_path.exists()) and not args.force:
        raise SystemExit(f"{cert_path.name} / {key_path.name} already exist (add --force to replace them)")
    key = ec.generate_private_key(ec.SECP256R1())
    sans = []
    for h in hosts + ["localhost", "127.0.0.1"]:
        try:
            sans.append(x509.IPAddress(ipaddress.ip_address(h)))
        except ValueError:
            sans.append(x509.DNSName(h))
    sans = list({str(s): s for s in sans}.values())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hosts[0]),
                      x509.NameAttribute(NameOID.ORGANIZATION_NAME, "NetMon")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5)).not_valid_after(now + datetime.timedelta(days=825))
            .add_extension(x509.SubjectAlternativeName(sans), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .sign(key, hashes.SHA256()))
    key_bytes = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                  serialization.NoEncryption())
    if key_path.exists():
        key_path.unlink()
    fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)   # only this user can read the key
    with os.fdopen(fd, "wb") as f:
        f.write(key_bytes)
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    print(f"created {cert_path.name} and {key_path.name} for: {', '.join(str(s.value) for s in sans)}")
    print("add to config.yaml under web:")
    print(f"  tls_cert: {cert_path.name}")
    print(f"  tls_key: {key_path.name}")
    print("Browsers will warn once because the certificate is self-signed; a certificate from your company CA avoids that.")


PROTOCOLS_AUTH = ["SHA", "SHA256", "SHA384", "SHA512"]
PROTOCOLS_PRIV = ["AES", "AES192", "AES256"]


def _ask(prompt: str, default: str = "", choices: list[str] | None = None) -> str:
    while True:
        hint = f" [{default}]" if default else ""
        v = input(f"{prompt}{hint}: ").strip() or default
        if choices and v.upper() not in choices:
            print(f"  choose one of: {', '.join(choices)}")
            continue
        if v:
            return v.upper() if choices else v


def _ask_key(label: str) -> str:
    while True:
        k = getpass.getpass(f"{label} (not shown): ")
        if len(k) < 8:
            print("  at least 8 characters")
            continue
        if k == getpass.getpass("Repeat it: "):
            return k
        print("  they do not match, try again")


def snmp_credentials_command(args):
    """Save SNMPv3 credentials on this PC, encrypted for this Windows user (DPAPI)."""
    from pathlib import Path

    import yaml

    from .config import Config
    from .credentials import Secret, SecretsError, SnmpCredential, WindowsProvider, windows_credentials_path

    path = Path(args.config)
    raw = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}) if path.is_file() else {}
    secrets = dict(raw.get("secrets") or {})
    if (secrets.get("provider") or "").lower() != "windows":
        raise SystemExit("snmp-credentials is for secrets.provider: windows (set it in config.yaml)")
    cfg = Config(secrets=secrets, config_dir=str(path.resolve().parent))
    prov = WindowsProvider(windows_credentials_path(cfg))
    device = args.device or "*"
    try:
        if args.action == "list":
            names = prov.saved_names()
            print("\n".join(("all switches (default)" if n == "*" else n) for n in names) or "nothing saved yet")
            return
        if args.action == "remove":
            print("removed" if prov.remove(device) else "nothing saved for that")
            return
        print(f"SNMPv3 credentials for {'every switch' if device == '*' else device}. They are saved on this PC,")
        print("encrypted for your Windows account only; NetMon never shows or sends them.")
        user = _ask("SNMPv3 user name")
        auth_p = _ask("Auth protocol", "SHA256", PROTOCOLS_AUTH)
        auth_k = _ask_key("Auth key")
        priv_p = _ask("Privacy protocol", "AES", PROTOCOLS_PRIV)
        priv_k = _ask_key("Privacy key")
        prov.save(device, SnmpCredential(user, auth_p, Secret(auth_k), priv_p, Secret(priv_k)),
                  bool(raw.get("allow_weak_crypto", False)))
        print("saved")
    except SecretsError as e:
        raise SystemExit(f"error: {e}")


def ssh_credentials_command(args):
    """Save NetMon's read-only switch account on this PC, encrypted for this Windows user (DPAPI)."""
    from pathlib import Path

    import yaml

    from .credentials import Secret, SecretsError, SshCredential, WindowsSshStore, ssh_credentials_path

    path = Path(args.config)
    raw = (yaml.safe_load(path.read_text(encoding="utf-8-sig")) or {}) if path.is_file() else {}
    store = WindowsSshStore(ssh_credentials_path(Config(secrets=dict(raw.get("secrets") or {}),
                                                        config_dir=str(path.resolve().parent))))
    device = args.device or "*"
    try:
        if args.action == "list":
            print("\n".join(("all switches (default)" if n == "*" else n) for n in store.saved_names()) or "nothing saved yet")
            return
        if args.action == "remove":
            print("removed" if store.remove(device) else "nothing saved for that")
            return
        print(f"NetMon's own switch account for {'every switch' if device == '*' else device}. Use a READ-ONLY account")
        print("(privilege 1), not your own. It is saved on this PC, encrypted for your Windows account only.")
        user = _ask("SSH user name")
        pw = getpass.getpass("Password (not shown): ")
        if pw != getpass.getpass("Repeat it: "):
            raise SystemExit("passwords do not match")
        store.save_ssh(device, SshCredential(user, Secret(pw)))
        print("saved. Set ssh.collect: true in config.yaml and restart NetMon.")
    except SecretsError as e:
        raise SystemExit(f"error: {e}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="netmon", description="Live network monitor for Cisco switches")
    ap.add_argument("-c", "--config", default="config.yaml", help="path to config.yaml")
    ap.add_argument("--demo", action="store_true", help="run with simulated switches (no config needed)")
    ap.add_argument("--port", type=int, help="override web port")
    sub = ap.add_subparsers(dest="cmd")
    u = sub.add_parser("user", help="manage dashboard users")
    u.add_argument("action", choices=["add", "list", "passwd", "role", "del"])
    u.add_argument("name", nargs="?")
    u.add_argument("role_value", nargs="?", choices=["admin", "viewer"])
    u.add_argument("--role", choices=["admin", "viewer"], default="viewer")
    c = sub.add_parser("cert", help="create a self-signed HTTPS certificate")
    c.add_argument("--host", action="append", help="IP or DNS name people use to open NetMon (repeatable)")
    c.add_argument("--force", action="store_true", help="replace an existing certificate")
    s = sub.add_parser("snmp-credentials", help="save SNMPv3 credentials on this PC (secrets.provider: windows)")
    s.add_argument("action", nargs="?", choices=["set", "list", "remove"], default="set")
    s.add_argument("--device", help="one switch's name (default: every switch)")
    h = sub.add_parser("ssh-credentials", help="save NetMon's read-only switch account for SSH collection (Windows)")
    h.add_argument("action", nargs="?", choices=["set", "list", "remove"], default="set")
    h.add_argument("--device", help="one switch's name (default: every switch)")
    args = ap.parse_args(argv)

    if args.cmd == "user":
        return user_command(args)
    if args.cmd == "cert":
        return cert_command(args)
    if args.cmd == "snmp-credentials":
        return snmp_credentials_command(args)
    if args.cmd == "ssh-credentials":
        return ssh_credentials_command(args)

    import uvicorn

    from .app import create_app
    from .credentials import SecretsError, apply_secrets

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")

    if args.demo:
        # simulated switches only: no credentials, no network devices, no alerts sent.
        # Only reachable from this computer, so no login is needed.
        cfg = Config(demo=True, db_path="netmon-demo.db", poll_interval=60, status_interval=10,
                     confirm_delay=3, web_host="127.0.0.1",
                     auth=AuthCfg(enabled=False))
    else:
        try:
            cfg = load_config(args.config)
        except FileNotFoundError:
            raise SystemExit(f"NetMon not started: config file {args.config} not found "
                             f"(run the command inside the IT-network folder)")
        except (ValueError, KeyError, TypeError) as e:
            raise SystemExit(f"NetMon not started: problem in {args.config}: {e}")
        except Exception as e:                       # YAML syntax errors
            raise SystemExit(f"NetMon not started: {args.config} is not valid YAML ({e.__class__.__name__}): {e}")
        try:
            apply_secrets(cfg)
        except SecretsError as e:
            raise SystemExit(f"NetMon not started: {e}")
    if args.port:
        cfg.web_port = args.port

    tls = {"ssl_certfile": cfg.tls_cert, "ssl_keyfile": cfg.tls_key} if cfg.tls_cert else {}
    scheme = "https" if tls else "http"
    logging.getLogger("netmon").info("dashboard: %s://%s:%s", scheme,
                                     "localhost" if cfg.web_host in ("127.0.0.1", "0.0.0.0") else cfg.web_host, cfg.web_port)
    try:
        app = create_app(cfg)
    except (ValueError, OSError) as e:               # e.g. a mistake in the patch panel CSV
        raise SystemExit(f"NetMon not started: {e}")
    uvicorn.run(app, host=cfg.web_host, port=cfg.web_port, log_level="warning", **tls)


if __name__ == "__main__":
    main()
