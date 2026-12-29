"""Load and validate config.yaml.

config.yaml holds NO secrets. SNMPv3 keys, the SMTP password and the Teams webhook are
loaded at runtime by netmon.credentials from the approved secrets database. Any
secret-looking key in this file makes NetMon refuse to start.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

FORBIDDEN_KEYS = {"auth_key", "priv_key", "authkey", "privkey", "password", "passwd", "community",
                  "webhook_url", "secret", "token", "api_key"}


def _reject_secrets(node, path="config"):
    if isinstance(node, dict):
        for k, v in node.items():
            if str(k).lower() in FORBIDDEN_KEYS:
                raise ValueError(f"{path}.{k}: secrets are not allowed in config.yaml; "
                                 f"store them in the secrets database (see docs/secrets.md)")
            _reject_secrets(v, f"{path}.{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            _reject_secrets(v, f"{path}[{i}]")
    elif isinstance(node, str) and "${" in node:
        raise ValueError(f"{path}: ${{ENV}} values are not supported; secrets come from the secrets database")


@dataclass
class SnmpV3:
    """Transport settings only. Credentials live in Device.cred (runtime, in memory)."""
    port: int = 161
    timeout: float = 2.0
    retries: int = 1


@dataclass
class Device:
    name: str
    host: str
    role: str = "access"            # core | distribution | access
    floor: int = 0
    ssh_port: int = 22
    ssh_legacy: bool = False        # allow SHA-1 key exchange, CBC and ssh-rsa for this old switch only
    snmp: SnmpV3 = field(default_factory=SnmpV3)
    cred: object = field(default=None, repr=False, compare=False)   # credentials.SnmpCredential


@dataclass
class EmailCfg:
    enabled: bool = False
    smtp_host: str = ""
    smtp_port: int = 587
    starttls: bool = True
    use_ssl: bool = False
    username: str = ""
    password: object = field(default="", repr=False)    # credentials.Secret at runtime
    sender: str = ""
    to: list[str] = field(default_factory=list)


@dataclass
class TeamsCfg:
    enabled: bool = False
    webhook_url: object = field(default="", repr=False)  # credentials.Secret at runtime


@dataclass
class AlertsCfg:
    # "uplinks": alarm only on switch-to-switch links, ports whose description
    #            matches critical_description_regex, and device-down.
    # "all":     alarm on every port that goes down (noisy: PCs turn off!).
    # "core":    alarm on switch-to-switch links, every used port of the core switch,
    #            switches that stop answering, and errors/CRC increasing. PCs connecting or
    #            disconnecting on access switches only change the status (logged, no alarm).
    alert_on: str = "core"
    core_switches: list = field(default_factory=list)   # empty: role: core, else auto-detected
    critical_description_regex: str = r"(?i)uplink|trunk|core|server|ap-|wlc|firewall|fw"
    # Wait this long after a link goes down before sending email/Teams.
    notify_delay_seconds: int = 15
    send_recovery: bool = True
    notify_warnings: bool = False      # also send email/Teams for warnings (CPU, utilisation, ...)
    # Email and Teams send monitoring data off this server. They stay OFF unless a
    # security exception has been approved; put its reference here.
    security_exception: str = ""
    email: EmailCfg = field(default_factory=EmailCfg)
    teams: TeamsCfg = field(default_factory=TeamsCfg)


@dataclass
class AuthCfg:
    enabled: bool = True
    session_hours: int = 12
    secure_cookies: bool = False      # set true when the dashboard is served over HTTPS
    max_failures: int = 5             # failed logins before a lock-out
    lockout_minutes: int = 10


@dataclass
class Thresholds:
    cpu_percent: float = 90
    memory_percent: float = 90
    utilization_percent: float = 80          # warning when an uplink/server port is busier than this
    utilization_clear_percent: float = 70
    errors_per_poll: int = 50                # new in+out errors between two polls
    poe_budget_percent: float = 90
    discards_per_poll: int = 1000            # dropped packets between two polls on an uplink/core port
    broadcast_pps: float = 2000              # broadcast packets/s on any port = storm (loop?)
    stp_changes_per_poll: int = 10           # spanning tree topology changes between two polls
    sfp_rx_low_dbm: float = -20.0            # SFP receive level warning, when the switch gives no limit
    baseline_factor: float = 3.0             # uplink traffic this many times above (or far below) usual


@dataclass
class InventoryCfg:
    enabled: bool = True                     # MAC / ARP tables for "where is this device?"
    interval_seconds: int = 300
    new_device_events: bool = True
    learning_hours: float = 24               # MACs seen in the first hours of monitoring are the baseline, not "new"


@dataclass
class HistoryCfg:
    enabled: bool = True                     # traffic graphs
    keep_5min_days: int = 7
    keep_hourly_days: int = 90


@dataclass
class PingCfg:
    """ICMP availability, like Zabbix icmpping / icmppingloss / icmppingsec."""
    enabled: bool = True
    interval_seconds: int = 60
    count: int = 3                           # echo requests per check
    timeout_seconds: float = 1.0
    loss_warning_percent: float = 20         # warning when loss stays at/above this for 2 checks
    rtt_warning_ms: float = 100              # warning when the average reply time stays above this


@dataclass
class VerifyCfg:
    """Independent re-reading of every switch to check that NetMon shows the truth."""
    enabled: bool = True
    interval_seconds: int = 900              # automatic run every 15 minutes (0 = only on demand)
    concurrency: int = 4                     # switches verified at the same time


@dataclass
class SshCfg:
    """Web terminal and read-only collection. A person's switch password is never stored."""
    terminal: bool = False                   # admins may open a terminal from the dashboard
    idle_minutes: float = 15                 # closed after this long without typing
    max_per_user: int = 4
    max_total: int = 10
    connect_timeout_seconds: float = 15
    collect: bool = False                    # read fixed "show" commands with NetMon's own read-only account
    collect_hours: float = 6
    fallback: bool = True                    # with collect: read statuses over SSH while SNMP does not answer
    fallback_seconds: int = 120              # how often such a switch is read (each reading is one sign-in)


@dataclass
class ReportsCfg:
    """Availability report saved to a folder on a schedule (no email needed)."""
    schedule: str = "weekly"                 # daily | weekly | monthly | off
    folder: str = "reports"                  # relative to the folder of config.yaml
    hour: int = 7                            # local hour the report is written
    weekday: int = 6                         # weekly: 0 = Monday ... 6 = Sunday
    keep: int = 52                           # saved reports to keep (oldest deleted)


@dataclass
class BrandingCfg:
    name: str = "NetMon"
    subtitle: str = "Building network monitor"
    accent: str = ""                         # company colour, e.g. "#e30613"
    logo: str = ""                           # path to a .png/.jpg/.svg file


def _dc(cls, d: dict | None, name: str):
    obj = cls()
    for k, v in (d or {}).items():
        if not hasattr(obj, k):
            raise ValueError(f"unknown setting {name}.{k}")
        setattr(obj, k, v)
    return obj


@dataclass
class Config:
    environment: str = "development"     # development | production
    web_host: str = "0.0.0.0"
    web_port: int = 8080
    demo: bool = False
    poll_interval: int = 300             # full SNMP refresh of every switch (seconds)
    status_interval: int = 30            # light check of port up/down only (0 = off)
    confirm_polls: int = 2               # identical SNMP readings needed before a port change counts
    confirm_delay: float = 5.0           # seconds between those confirming readings
    fail_threshold: int = 3
    syslog_enabled: bool = True
    syslog_port: int = 5514
    db_path: str = "netmon.db"
    allow_weak_crypto: bool = False      # permit MD5 / DES for very old switches
    secrets: dict = field(default_factory=dict)
    auth: AuthCfg = field(default_factory=AuthCfg)
    thresholds: Thresholds = field(default_factory=Thresholds)
    inventory: InventoryCfg = field(default_factory=InventoryCfg)
    history: HistoryCfg = field(default_factory=HistoryCfg)
    ping: PingCfg = field(default_factory=PingCfg)
    verify: VerifyCfg = field(default_factory=VerifyCfg)
    ssh: SshCfg = field(default_factory=SshCfg)
    patch_panels_csv: str = ""
    branding: BrandingCfg = field(default_factory=BrandingCfg)
    reports: ReportsCfg = field(default_factory=ReportsCfg)
    alerts: AlertsCfg = field(default_factory=AlertsCfg)
    devices: list[Device] = field(default_factory=list)
    dashboard_url: str = ""
    tls_cert: str = ""                   # HTTPS certificate (PEM)
    tls_key: str = ""                    # HTTPS private key (PEM), readable only by NetMon
    config_dir: str = ""                 # folder of config.yaml: relative paths in it start here


def _snmp_from(d: dict | None, base: SnmpV3 | None = None) -> SnmpV3:
    s = SnmpV3(**vars(base)) if base else SnmpV3()
    for k, v in (d or {}).items():
        if not hasattr(s, k):
            raise ValueError(f"unknown snmp setting: {k} (credentials belong in the secrets database)")
        setattr(s, k, v)
    return s


def load_config(path: str | Path) -> Config:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8-sig")) or {}
    _reject_secrets(raw)

    cfg = Config()
    cfg.environment = raw.get("environment", "development")
    if cfg.environment not in ("development", "production"):
        raise ValueError("environment must be 'development' or 'production'")
    web = raw.get("web", {})
    cfg.web_host = web.get("host", cfg.web_host)
    cfg.web_port = int(web.get("port", cfg.web_port))
    cfg.dashboard_url = web.get("dashboard_url", "")
    base = Path(path).resolve().parent
    cfg.config_dir = str(base)
    for attr in ("tls_cert", "tls_key"):
        v = web.get(attr, "") or ""
        if v:
            fp = Path(v) if Path(v).is_absolute() else base / v
            if not fp.is_file():
                raise ValueError(f"web.{attr}: {fp} not found (create one with: python -m netmon -c <config> cert)")
            v = str(fp)
        setattr(cfg, attr, v)
    if bool(cfg.tls_cert) != bool(cfg.tls_key):
        raise ValueError("web.tls_cert and web.tls_key must be set together")
    cfg.demo = bool(raw.get("demo", False))
    cfg.db_path = raw.get("db_path", cfg.db_path)
    cfg.allow_weak_crypto = bool(raw.get("allow_weak_crypto", False))
    cfg.secrets = dict(raw.get("secrets") or {})
    cfg.auth = _dc(AuthCfg, raw.get("auth"), "auth")
    cfg.thresholds = _dc(Thresholds, raw.get("thresholds"), "thresholds")
    cfg.inventory = _dc(InventoryCfg, raw.get("inventory"), "inventory")
    cfg.history = _dc(HistoryCfg, raw.get("history"), "history")
    cfg.ping = _dc(PingCfg, raw.get("ping"), "ping")
    cfg.verify = _dc(VerifyCfg, raw.get("verify"), "verify")
    cfg.ssh = _dc(SshCfg, raw.get("ssh"), "ssh")
    for name in ("terminal", "collect", "fallback"):
        if getattr(cfg.ssh, name) not in (True, False):
            raise ValueError(f"ssh.{name} must be true or false")
    if not 1 <= float(cfg.ssh.collect_hours) <= 168:
        raise ValueError("ssh.collect_hours must be between 1 and 168")
    if not 60 <= int(cfg.ssh.fallback_seconds) <= 3600:
        raise ValueError("ssh.fallback_seconds must be between 60 and 3600")
    if cfg.ssh.terminal and not cfg.auth.enabled:
        raise ValueError("ssh.terminal needs auth.enabled: true (only signed-in admins may open a terminal)")
    if not 1 <= float(cfg.ssh.idle_minutes) <= 240 or not 1 <= int(cfg.ssh.max_per_user) <= 20 \
            or not 1 <= int(cfg.ssh.max_total) <= 50 or not 3 <= float(cfg.ssh.connect_timeout_seconds) <= 60:
        raise ValueError("ssh: idle_minutes 1-240, max_per_user 1-20, max_total 1-50, connect_timeout_seconds 3-60")
    if int(cfg.verify.interval_seconds) and int(cfg.verify.interval_seconds) < 60:
        raise ValueError("verify.interval_seconds must be 0 (on demand only) or at least 60")
    if not 1 <= int(cfg.verify.concurrency) <= 16:
        raise ValueError("verify.concurrency must be between 1 and 16")
    if not 1 <= int(cfg.ping.count) <= 10 or int(cfg.ping.interval_seconds) < 10 \
            or not 0.2 <= float(cfg.ping.timeout_seconds) <= 5:
        raise ValueError("ping: count 1-10, interval_seconds >= 10, timeout_seconds 0.2-5")
    cfg.patch_panels_csv = raw.get("patch_panels_csv", "") or ""
    cfg.reports = _dc(ReportsCfg, raw.get("reports"), "reports")
    r = cfg.reports
    if r.schedule not in ("daily", "weekly", "monthly", "off"):
        raise ValueError("reports.schedule must be daily, weekly, monthly or off")
    if not 0 <= int(r.hour) <= 23 or not 0 <= int(r.weekday) <= 6 or int(r.keep) < 1:
        raise ValueError("reports: hour 0-23, weekday 0-6 (0 = Monday), keep at least 1")
    r.folder = str(Path(r.folder) if Path(str(r.folder)).is_absolute() else base / str(r.folder))
    cfg.branding = _dc(BrandingCfg, raw.get("branding"), "branding")
    b = cfg.branding
    b.name, b.subtitle = str(b.name)[:40], str(b.subtitle)[:80]
    if b.accent and not re.fullmatch(r"#[0-9a-fA-F]{6}", str(b.accent)):
        raise ValueError("branding.accent must be a colour like \"#0284c7\"")
    if b.logo:
        lp = Path(b.logo)
        if not lp.is_absolute():
            lp = Path(path).resolve().parent / lp
        if lp.suffix.lower() not in (".png", ".jpg", ".jpeg", ".svg") or not lp.is_file():
            raise ValueError(f"branding.logo: {lp} must be an existing .png, .jpg or .svg file")
        b.logo = str(lp)
    if raw.get("jitbit"):
        # the Jitbit service desk was removed; an old config section is ignored, not an error
        logging.getLogger("netmon.config").warning(
            "config.yaml still has a 'jitbit:' section; the service desk was removed from NetMon, so it is ignored")
    if cfg.environment == "production" and not cfg.auth.enabled:
        raise ValueError("auth.enabled must be true in production")
    if cfg.tls_cert:
        cfg.auth.secure_cookies = True          # the session cookie never travels over plain HTTP

    polling = raw.get("polling", {})
    cfg.poll_interval = int(polling.get("interval_seconds", cfg.poll_interval))
    cfg.fail_threshold = int(polling.get("fail_threshold", cfg.fail_threshold))
    cfg.status_interval = int(polling.get("status_interval_seconds", cfg.status_interval))
    cfg.confirm_polls = int(polling.get("confirm_polls", cfg.confirm_polls))
    cfg.confirm_delay = float(polling.get("confirm_delay_seconds", cfg.confirm_delay))
    unknown = set(polling) - {"interval_seconds", "fail_threshold", "status_interval_seconds",
                              "confirm_polls", "confirm_delay_seconds"}
    if unknown:
        raise ValueError(f"unknown setting polling.{sorted(unknown)[0]}")
    if cfg.poll_interval < 10:
        raise ValueError("polling.interval_seconds must be at least 10")
    if cfg.status_interval and cfg.status_interval < 5:
        raise ValueError("polling.status_interval_seconds must be 0 (off) or at least 5")
    # (a light check that is not more frequent than the full refresh is simply not used)
    if not 1 <= cfg.confirm_polls <= 5:
        raise ValueError("polling.confirm_polls must be between 1 and 5")
    if not 1 <= cfg.confirm_delay <= 60:
        raise ValueError("polling.confirm_delay_seconds must be between 1 and 60")
    if cfg.fail_threshold < 1:
        raise ValueError("polling.fail_threshold must be at least 1")

    syslog = raw.get("syslog", {})
    cfg.syslog_enabled = bool(syslog.get("enabled", True))
    cfg.syslog_port = int(syslog.get("port", cfg.syslog_port))

    a = raw.get("alerts", {})
    cfg.alerts = AlertsCfg(
        alert_on=a.get("alert_on", "core"),
        core_switches=[str(x) for x in (a.get("core_switches") or [])],
        critical_description_regex=a.get("critical_description_regex", AlertsCfg.critical_description_regex),
        notify_delay_seconds=int(a.get("notify_delay_seconds", 15)),
        send_recovery=bool(a.get("send_recovery", True)),
        notify_warnings=bool(a.get("notify_warnings", False)),
        security_exception=str(a.get("security_exception", "") or ""),
        email=EmailCfg(**{("sender" if k == "from" else k): v for k, v in (a.get("email") or {}).items()}),
        teams=TeamsCfg(**(a.get("teams") or {})),
    )
    if cfg.alerts.alert_on not in ("core", "uplinks", "all"):
        raise ValueError("alerts.alert_on must be 'core', 'uplinks' or 'all'")
    if (cfg.alerts.email.enabled or cfg.alerts.teams.enabled) and not cfg.alerts.security_exception:
        raise ValueError("email/Teams alerts send monitoring data off this server and are disabled by policy; "
                         "set alerts.security_exception to the approved exception reference to enable them")

    defaults = _snmp_from(raw.get("snmp_defaults"))
    names = set()
    for d in raw.get("devices") or []:
        if d["name"] in names:
            raise ValueError(f"duplicate device name: {d['name']}")
        names.add(d["name"])
        cfg.devices.append(Device(
            name=d["name"],
            host=str(d["host"]),
            role=d.get("role", "access"),
            floor=int(d.get("floor", 0)),
            ssh_port=int(d.get("ssh_port", 22)),
            ssh_legacy=d.get("ssh_legacy", False) is True,
            snmp=_snmp_from(d.get("snmp"), defaults),
        ))
    if not cfg.demo and not cfg.devices:
        raise ValueError("no devices in config (or set demo: true)")
    return cfg
