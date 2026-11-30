"""Run NetMon.

    python -m netmon --demo                         simulated building, http://localhost:8080
    python -m netmon -c config.yaml                 real monitoring
    python -m netmon -c config.yaml user add mina --role admin
    python -m netmon -c config.yaml user list | passwd <name> | role <name> <admin|viewer> | del <name>
    python -m netmon -c config.yaml cert --host 10.6.2.67 --host netmon.corp.local    HTTPS certificate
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


def main():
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
    args = ap.parse_args()

    if args.cmd == "user":
        return user_command(args)
    if args.cmd == "cert":
        return cert_command(args)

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
