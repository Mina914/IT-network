"""Web server: REST API + WebSocket live updates + background pollers."""
from __future__ import annotations

import asyncio
import logging
import re
import socket
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request, WebSocket
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import compliance, ops, reports
from .auth import COOKIE, Auth, AuthError
from .config import Config
from .db import Database
from .history import History
from .inventory import Inventory
from .monitor import Monitor
from .notify import Notifier
from .patchpanels import PatchPanels
from .savedlogins import SavedLogins
from .sshcollect import COMMANDS, SshCollector
from .terminal import TerminalManager, TerminalRefused
from .vlans import VlanStore

log = logging.getLogger("netmon")
STATIC = Path(__file__).parent / "static"

# Pages and files reachable without logging in (the login page itself, its styles and the
# bundled fonts under /static/fonts/, which hold no data).
PUBLIC = {"/login", "/api/login", "/api/auth/status", "/api/branding", "/brand/logo",
          "/static/login.js", "/static/login.css", "/static/ui.css", "/static/brand.js"}
PUBLIC_FONT = re.compile(r"/static/fonts/[A-Za-z0-9_-]+\.woff2")
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                               "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; "
                               "base-uri 'none'; form-action 'self'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


class Login(BaseModel):
    username: str
    password: str


class MaintenanceIn(BaseModel):
    devices: list[str] = []          # empty: every switch
    minutes: int = 60                # length of the window, starting now (or at start_ts)
    start_ts: float | None = None
    reason: str = ""


class VlanIn(BaseModel):
    vlan_id: int | str
    name: str = ""
    cidr: str = ""
    mask: str = ""
    gateway: str = ""
    mark: str = ""
    notes: str = ""


class StaticIpIn(BaseModel):
    ip: str
    device: str = ""
    notes: str = ""


class TerminalIn(BaseModel):
    device: str


class SshKeyIn(BaseModel):
    fingerprint: str


class CsvIn(BaseModel):
    csv: str
    replace: bool = False


REPORT_NAME = re.compile(r"netmon-(day|week|month)-report-\d{4}-\d{2}-\d{2}\.html")


class PollScheduler:
    """Per switch:
      * a FULL refresh every `interval` seconds (all ports, counters, CDP, health, PoE);
      * a LIGHT check every `status_interval` seconds (only port up/down + uptime);
      * a CONFIRM read `confirm_delay` seconds after any unconfirmed change, so a port
        state only changes after identical readings (see Monitor._confirmed).
    A failed reading is retried after 10 s; `fail_threshold` failures in a row make the
    switch "unreachable". With `fallback` set (SshCollector.fallback), SSH takes over at that
    point: SNMP is still tried first every time, and used again as soon as it answers."""

    def __init__(self, monitor: Monitor, backend, interval: int, status_interval: int = 0,
                 confirm_delay: float = 5.0):
        self.monitor = monitor
        self.backend = backend
        self.interval = interval
        self.status_interval = status_interval if 0 < status_interval < interval else 0
        if not hasattr(backend, "poll_status"):
            self.status_interval = 0
        self.confirm_delay = confirm_delay
        self.fallback = None                # async (device, SNMP error, kind) -> "" when SSH read it
        self.fallback_seconds = 120
        self.pinger = None                  # set_pinger()
        self.ping_interval = 60
        self.wake: dict[str, asyncio.Event] = {}
        self.wake_status: dict[str, asyncio.Event] = {}
        self.locks: dict[str, asyncio.Lock] = {}
        self.tasks: list[asyncio.Task] = []
        self._confirm_timers: dict[str, asyncio.TimerHandle] = {}

    def set_pinger(self, pinger, interval: int):
        self.pinger, self.ping_interval = pinger, interval

    def poll_now(self, name: str):
        if name in self.wake:
            self.wake[name].set()

    def confirm_soon(self, name: str):
        """Read this switch again after confirm_delay (one timer per switch)."""
        if name in self._confirm_timers or name not in self.wake:
            return
        loop = asyncio.get_running_loop()

        def fire():
            self._confirm_timers.pop(name, None)
            light = self.status_interval and self.monitor.devices[name].source == "snmp"
            (self.wake_status if light else self.wake)[name].set()
        self._confirm_timers[name] = loop.call_later(self.confirm_delay, fire)

    def _timeout(self, dev, full: bool) -> float:
        # enough for every SNMP retry of a big switch, but a hung poll never blocks for long
        per_req = dev.snmp.timeout * (dev.snmp.retries + 1)
        return min(240.0, max(20.0, per_req * 40)) if full else max(10.0, per_req * 10)

    async def _read(self, dev, full: bool) -> bool:
        from .snmp import error_kind
        async with self.locks[dev.name]:        # never two readings of one switch at once
            try:
                if full:
                    snap = await asyncio.wait_for(self.backend.poll(dev), timeout=self._timeout(dev, True))
                    self.monitor.apply_snapshot(dev.name, snap)
                else:
                    res = await asyncio.wait_for(self.backend.poll_status(dev), timeout=self._timeout(dev, False))
                    self.monitor.apply_status(dev.name, res)
                return True
            except asyncio.CancelledError:
                raise
            except Exception as e:
                msg = str(e) or e.__class__.__name__
                kind = "timeout" if isinstance(e, (asyncio.TimeoutError, TimeoutError)) else error_kind(msg)
                log.warning("%s poll %s (%s) failed [%s]: %s", "full" if full else "status",
                            dev.name, dev.host, kind, msg)
                st, note = self.monitor.devices[dev.name], ""
                if self.fallback is not None and (st.source == "ssh" or st.fail_count + 1 >= self.monitor.cfg.fail_threshold):
                    note = await self.fallback(dev.name, msg, kind)
                    if not note:
                        return True
                self.monitor.apply_poll_failure(dev.name, msg, kind, note)
                return False

    async def _wait(self, ev: asyncio.Event, seconds: float, debounce: float = 0) -> bool:
        try:
            await asyncio.wait_for(ev.wait(), timeout=seconds)
            if debounce:
                await asyncio.sleep(debounce)
            return True
        except asyncio.TimeoutError:
            return False

    async def _loop(self, dev, offset: float):
        await asyncio.sleep(offset)          # spread polls out
        ev = self.wake[dev.name]
        while True:
            ev.clear()
            ok = await self._read(dev, full=True)
            # 1 s debounce: a burst of syslog messages becomes one reading
            every = self.fallback_seconds if self.monitor.devices[dev.name].source == "ssh" else self.interval
            await self._wait(ev, every if ok else min(self.interval, 10), debounce=1)

    async def _status_loop(self, dev, offset: float):
        ev = self.wake_status[dev.name]
        await self._wait(ev, offset + self.status_interval)     # a confirm request may come first
        while True:
            ev.clear()
            ok = True
            st = self.monitor.devices[dev.name]
            if st.last_poll is not None and st.reachable is not False and st.source == "snmp":
                ok = await self._read(dev, full=False)
            await self._wait(ev, self.status_interval if ok else min(self.status_interval, 10))

    def start(self, devices):
        n = max(len(devices), 1)
        for i, dev in enumerate(devices):
            self.wake[dev.name] = asyncio.Event()
            self.wake_status[dev.name] = asyncio.Event()
            self.locks[dev.name] = asyncio.Lock()
            offset = i * min(self.interval, 10) / n
            self.tasks.append(asyncio.create_task(self._loop(dev, offset)))
            if self.status_interval:
                self.tasks.append(asyncio.create_task(self._status_loop(dev, offset)))
            if self.pinger is not None:
                self.tasks.append(asyncio.create_task(self._ping_loop(dev, offset)))
        self.tasks.append(asyncio.create_task(self._stale_watch()))
        self.monitor.poll_request = self.poll_now
        self.monitor.confirm_request = self.confirm_soon

    async def _ping_loop(self, dev, offset: float):
        from .ping import PingError
        await asyncio.sleep(offset)
        while True:
            try:
                res = await self.pinger.ping(dev)
                self.monitor.apply_ping(dev.name, res)
            except asyncio.CancelledError:
                raise
            except PingError as e:
                log.warning("ping %s: %s", dev.name, e)
                if not getattr(self.pinger, "available", True):
                    return                      # no ping command on this server: stop trying
            except Exception as e:
                log.warning("ping %s failed: %s", dev.name, e)
            await asyncio.sleep(self.ping_interval)

    async def _stale_watch(self):
        """Re-publish a switch the moment its data goes stale (or fresh again)."""
        seen: dict[str, bool] = {}
        while True:
            await asyncio.sleep(15)
            for name, dev in self.monitor.devices.items():
                stale = self.monitor.is_stale(dev)
                if seen.get(name, False) != stale:
                    seen[name] = stale
                    if stale:
                        log.warning("%s: no successful reading for %ds, shown as stale", name,
                                    int(self.monitor.stale_after()))
                    self.monitor._publish_device(dev)

    def stop(self):
        for h in self._confirm_timers.values():
            h.cancel()
        for t in self.tasks:
            t.cancel()


async def _fdb_loop(backend, devices, inventory: Inventory, interval: int, first_delay: float):
    await asyncio.sleep(first_delay)
    while True:
        for dev in devices:
            st = inventory.monitor.devices[dev.name]
            if st.reachable is not True or st.source == "ssh":      # SSH brings the tables itself
                continue
            try:
                res = await asyncio.wait_for(backend.poll_fdb(dev), timeout=180)
                inventory.apply(dev.name, res["macs"], res["arp"])
                inventory.record_scan(dev.name, res)
                for note in res.get("notes", []):
                    log.warning("MAC/ARP table of %s: %s", dev.name, note)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                msg = str(e) or e.__class__.__name__
                inventory.record_scan(dev.name, error=msg)
                log.warning("MAC/ARP table of %s failed: %s", dev.name, msg)
        await asyncio.sleep(interval)


def _drop_service_desk(monitor):
    """The Jitbit service desk was removed from NetMon. Close ticket-spike problems left
    from older versions and delete the stored ticket copies (they held ticket text)."""
    for key in [k for k in monitor.active if k.startswith("Service desk|")]:
        monitor._clear(key, "the service desk was removed from NetMon", quiet=True)
    for table in ("ticket_links", "ticket_users", "tickets"):
        monitor.db.execute(f"DROP TABLE IF EXISTS {table}")


def create_app(cfg: Config) -> FastAPI:
    db = Database(cfg.db_path)
    notifier = Notifier(cfg.alerts, cfg.dashboard_url)
    monitor = Monitor(cfg, db, notifier)
    auth = Auth(db, cfg.auth)
    history = History(db, cfg.history)
    inventory = Inventory(db, monitor, cfg.inventory)
    monitor.history = history
    vlans = VlanStore(db)
    try:
        for msg in vlans.seed_from(cfg.config_dir):
            log.info("VLAN reference loaded from %s", msg)
    except (OSError, ValueError) as e:
        log.error("could not load the VLAN reference CSV: %s", e)

    sim = None
    if cfg.demo:
        from .simulator import Simulator
        sim = Simulator(monitor)
        devices = sim.devices
        monitor.panels = PatchPanels(sim.patch_rows(), {d.name: d.floor for d in devices})
    else:
        devices = cfg.devices
        monitor.panels = PatchPanels.load(cfg.patch_panels_csv, {d.name for d in devices},
                                          {d.name: d.floor for d in devices})
    for d in devices:
        monitor.add_device(d)
    _drop_service_desk(monitor)

    def session_user(token: str | None) -> dict | None:
        """The signed-in user of a session cookie (demo and auth.enabled: false: a local admin)."""
        if cfg.auth.enabled:
            return auth.session(token)
        return {"username": "demo" if cfg.demo else "local", "role": "admin"}

    if cfg.demo:
        from .demo_shell import DemoConnector, DemoReader
        connector = DemoConnector(monitor)
        reader = DemoReader(monitor, sim)
    else:
        from .ssh import HostKeys, SshConnector
        from .sshcollect import SshReader
        connector = SshConnector(HostKeys(db), cfg.ssh.connect_timeout_seconds)
        reader = SshReader(connector)
    collector = SshCollector(db, monitor, inventory, reader, connector.keys, cfg.demo or cfg.ssh.collect,
                             cfg.ssh.collect_hours)
    collector.fallback_on = cfg.ssh.fallback and not cfg.demo
    if cfg.demo:
        from .credentials import MockProvider
        collector.creds = MockProvider().ssh_credentials()
    elif cfg.ssh.collect:
        from .credentials import load_ssh_credentials
        collector.creds = load_ssh_credentials(cfg)
    saved_logins = SavedLogins.for_demo(db) if cfg.demo else SavedLogins(db)
    terminals = TerminalManager(cfg.ssh, monitor, connector, session_user, saved_logins, cfg.demo)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        background = []
        if sim is not None:
            backend = sim
            background.append(asyncio.create_task(sim.run()))
            await asyncio.to_thread(sim.backfill_history, history)
            log.info("DEMO MODE: simulating %d switches", len(devices))
        else:
            from .snmp import SnmpBackend
            backend = SnmpBackend()
        for d in devices:
            try:
                d.resolved_ip = socket.gethostbyname(d.host)
            except OSError:
                d.resolved_ip = d.host

        scheduler = PollScheduler(monitor, backend, cfg.poll_interval, cfg.status_interval, cfg.confirm_delay)
        if collector.enabled and collector.creds and collector.fallback_on:
            scheduler.fallback, scheduler.fallback_seconds = collector.fallback, cfg.ssh.fallback_seconds
        if cfg.ping.enabled:
            if sim is not None:
                scheduler.set_pinger(sim, 15)
            else:
                from .ping import Pinger
                pinger = Pinger(cfg.ping.count, cfg.ping.timeout_seconds)
                if pinger.available:
                    scheduler.set_pinger(pinger, cfg.ping.interval_seconds)
                else:
                    log.warning("ping.enabled but the 'ping' command is not installed: ICMP checks are off")
        scheduler.start(devices)
        app.state.scheduler = scheduler

        if cfg.verify.enabled:
            from .verify import Verifier
            if sim is not None:
                vbackend, vpinger = sim, sim
            else:
                from .ping import Pinger
                from .snmp import SnmpBackend
                vbackend = SnmpBackend()            # own SNMP engines: nothing shared with the poller
                vpinger = Pinger(cfg.ping.count, cfg.ping.timeout_seconds) if cfg.ping.enabled else None
                if vpinger is not None and not vpinger.available:
                    vpinger = None
            verifier = Verifier(monitor, vbackend, vpinger, cfg.confirm_delay, cfg.verify.concurrency)
            app.state.verifier = verifier
            if cfg.verify.interval_seconds:
                background.append(asyncio.create_task(
                    verifier.loop(cfg.verify.interval_seconds, 30 if cfg.demo else 120)))
        if cfg.inventory.enabled:
            interval = 60 if cfg.demo else cfg.inventory.interval_seconds
            background.append(asyncio.create_task(
                _fdb_loop(backend, devices, inventory, interval, 8 if cfg.demo else 45)))

        if collector.enabled and collector.creds and not cfg.demo:      # the demo reads when asked
            background.append(asyncio.create_task(collector.loop(90)))

        syslog_transport = None
        if cfg.syslog_enabled and not cfg.demo:
            from .syslog import start_syslog
            try:
                syslog_transport = await start_syslog(monitor, "0.0.0.0", cfg.syslog_port)
            except OSError as e:
                log.error("could not start syslog on udp/%s: %s", cfg.syslog_port, e)

        if cfg.auth.enabled and not auth.has_users():
            log.warning("no dashboard users yet: create one with  python -m netmon -c <config> user add <name> --role admin")

        async def maintenance_and_reports():
            """Every 30 s: start/end maintenance windows; write the scheduled report when due."""
            while True:
                await asyncio.sleep(30)
                try:
                    monitor.maintenance_refresh()
                    monitor.maintenance_tick()
                    rows = db.query("SELECT value FROM meta WHERE key='last_report'")
                    last = float(rows[0]["value"]) if rows else None
                    if reports.due(cfg.reports, last):
                        history.flush()
                        path = await asyncio.to_thread(reports.save_report, monitor, history, cfg.reports)
                        db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('last_report', ?)", (str(time.time()),))
                        monitor._event("info", None, None, f"Scheduled report saved: {path}")
                except Exception as e:
                    log.error("maintenance/report task failed: %s", e)
        background.append(asyncio.create_task(maintenance_and_reports()))

        async def housekeeping():
            while True:
                await asyncio.sleep(600)
                try:
                    history.rollup()
                    db.prune_events(90)
                except Exception as e:
                    log.error("housekeeping failed: %s", e)
        background.append(asyncio.create_task(housekeeping()))

        yield
        scheduler.stop()
        for t in background:
            t.cancel()
        history.flush()
        if syslog_transport:
            syslog_transport.close()

    app = FastAPI(title="NetMon", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.monitor = monitor
    app.state.verifier = None
    app.state.auth = auth
    app.state.sim = sim
    app.state.terminals = terminals
    app.state.collector = collector
    app.state.inventory = inventory

    def user_of(request: Request) -> dict:
        return request.state.user

    def require_admin(request: Request):
        if user_of(request)["role"] != "admin":
            raise HTTPException(403, "admin role required")

    @app.middleware("http")
    async def security(request: Request, call_next):
        path = request.url.path
        user = session_user(request.cookies.get(COOKIE))
        if cfg.auth.enabled:
            if user is None and path not in PUBLIC and not PUBLIC_FONT.fullmatch(path):
                resp = (JSONResponse({"detail": "login required"}, 401) if path.startswith("/api/")
                        else RedirectResponse("/login", 303))
                resp.headers.update(SECURITY_HEADERS)
                return resp
        request.state.user = user           # None only on the public pages (login)
        # every state-changing request must come from our own pages (blocks cross-site requests)
        if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("x-requested-with") != "netmon":
            resp = JSONResponse({"detail": "missing X-Requested-With header"}, 403)
        else:
            resp = await call_next(request)
        resp.headers.update(SECURITY_HEADERS)
        if cfg.tls_cert:
            resp.headers["Strict-Transport-Security"] = "max-age=31536000"
        return resp

    # ------------------------------------------------------------------ pages
    @app.get("/")
    async def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/login")
    async def login_page():
        return FileResponse(STATIC / "login.html")

    @app.get("/m")
    async def mobile_page():
        return FileResponse(STATIC / "mobile.html")

    @app.get("/problems")
    async def problems_page():
        return FileResponse(STATIC / "problems.html")

    @app.get("/verify")
    async def verify_page():
        return FileResponse(STATIC / "verify.html")

    @app.get("/latest")
    async def latest_page():
        return FileResponse(STATIC / "latest.html")

    @app.get("/report")
    async def report_page():
        return FileResponse(STATIC / "report.html")

    @app.get("/vlans")
    async def vlans_page():
        return FileResponse(STATIC / "vlans.html")

    @app.get("/maintenance")
    async def maintenance_page():
        return FileResponse(STATIC / "maintenance.html")

    @app.get("/terminal")
    async def terminal_page():
        return FileResponse(STATIC / "terminal.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    # ------------------------------------------------------------------ branding
    @app.get("/api/branding")
    async def branding():
        b = cfg.branding
        return {"name": b.name, "subtitle": b.subtitle, "accent": b.accent, "has_logo": bool(b.logo)}

    @app.get("/brand/logo")
    async def brand_logo():
        if not cfg.branding.logo:
            raise HTTPException(404, "no logo configured")
        return FileResponse(cfg.branding.logo)

    # ------------------------------------------------------------------ auth
    @app.get("/api/auth/status")
    async def auth_status():
        return {"enabled": cfg.auth.enabled, "has_users": auth.has_users() if cfg.auth.enabled else True}

    @app.post("/api/login")
    async def login(body: Login, request: Request):
        if not cfg.auth.enabled:
            return {"ok": True}
        client = request.client.host if request.client else ""
        try:
            token = await asyncio.to_thread(auth.login, body.username.strip(), body.password, client)
        except AuthError as e:
            raise HTTPException(429, str(e))
        if not token:
            log.warning("failed login for %r from %s", body.username[:50], client)
            raise HTTPException(401, "wrong username or password")
        log.info("login: %s from %s", body.username, client)
        resp = JSONResponse({"ok": True})
        resp.set_cookie(COOKIE, token, max_age=cfg.auth.session_hours * 3600, httponly=True,
                        samesite="strict", secure=cfg.auth.secure_cookies, path="/")
        return resp

    @app.post("/api/logout")
    async def logout(request: Request):
        auth.logout(request.cookies.get(COOKIE))
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(COOKIE, path="/")
        return resp

    @app.get("/api/me")
    async def me(request: Request):
        return {**user_of(request), "auth_enabled": cfg.auth.enabled, "demo": cfg.demo}

    # ------------------------------------------------------------------ monitoring
    @app.get("/api/state")
    async def state():
        return monitor.state()

    @app.get("/api/devices/{name}")
    async def device(name: str):
        d = monitor.devices.get(name)
        if not d:
            raise HTTPException(404, "unknown device")
        return monitor.device_dict(d)

    @app.get("/api/devices/{name}/vlans")
    async def device_vlans(name: str):
        """The switch's VLANs with their names and subnets from the VLAN reference list."""
        d = monitor.devices.get(name)
        if not d:
            raise HTTPException(404, "unknown device")
        scan = inventory.scans.get(name, {})
        return await asyncio.to_thread(vlans.for_switch, list(d.ports.values()), scan.get("vlan_ids"))

    @app.post("/api/devices/{name}/poll")
    async def poll(name: str, request: Request):
        require_admin(request)
        if name not in monitor.devices:
            raise HTTPException(404, "unknown device")
        app.state.scheduler.poll_now(name)
        return {"ok": True}

    # ---- information read over SSH (admins only: logs and tables can name people and addresses)
    def _ssh_device(name: str, request: Request):
        require_admin(request)
        if name not in monitor.devices:
            raise HTTPException(404, "unknown device")

    @app.get("/api/devices/{name}/ssh")
    async def ssh_summary(name: str, request: Request):
        _ssh_device(name, request)
        return collector.summary(name)

    @app.post("/api/devices/{name}/ssh")
    async def ssh_read(name: str, request: Request):
        _ssh_device(name, request)
        if not collector.enabled or collector.cred(name) is None:
            raise HTTPException(409, "SSH collection is off or has no switch account")
        if name not in collector.running:
            collector.start(name)
        return {"started": True}

    @app.get("/api/devices/{name}/ssh/{command}")
    async def ssh_output(name: str, command: str, request: Request):
        _ssh_device(name, request)
        found = await asyncio.to_thread(collector.output, name, command) if command in COMMANDS else None
        if found is None:
            raise HTTPException(404, "nothing read yet")
        return found

    @app.post("/api/devices/{name}/ssh-key")
    async def ssh_accept_key(name: str, body: SshKeyIn, request: Request):
        _ssh_device(name, request)
        if not collector.accept_key(name, body.fingerprint, user_of(request)["username"]):
            raise HTTPException(409, "the key changed again; read the switch once more")
        collector.start(name)
        return {"started": True}

    @app.get("/api/events")
    async def events(limit: int = 200, device: str | None = None, port: str | None = None):
        return db.recent_events(min(limit, 2000), device, port)

    @app.get("/api/alarms")
    async def alarms(history: bool = False):
        return db.alarm_history(500) if history else db.active_alarms()

    @app.post("/api/alarms/{alarm_id}/ack")
    async def ack(alarm_id: int, request: Request):
        require_admin(request)
        alarm = monitor.ack(alarm_id, user_of(request)["username"])
        if not alarm:
            raise HTTPException(404, "unknown alarm")
        return alarm

    @app.get("/api/problems")
    async def problems_api(status: str = "active", hours: float = 24, device: str | None = None,
                           min_level: str = "information"):
        if status not in ("active", "all"):
            raise HTTPException(400, "status must be active or all")
        try:
            return ops.problems(db, status, min(max(hours, 1), 24 * 90), device, min_level)
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.get("/api/latest")
    async def latest_api(device: str | None = None):
        return {"polling": {"interval": cfg.poll_interval, "status_interval": cfg.status_interval,
                            "confirm_polls": cfg.confirm_polls}, "now": time.time(), "items": ops.latest(monitor, device)}

    @app.get("/api/verify")
    async def verify_get():
        v = app.state.verifier
        if v is None:
            return {"enabled": False}
        return {"enabled": True, "interval": cfg.verify.interval_seconds, **v.summary()}

    @app.post("/api/verify")
    async def verify_run(request: Request, device: str | None = None):
        require_admin(request)
        v = app.state.verifier
        if v is None:
            raise HTTPException(409, "verification is off (verify.enabled: false)")
        if device and device not in monitor.devices:
            raise HTTPException(404, "unknown switch")
        if not v.running:
            monitor._spawn(v.run([device] if device else None))
        return {"started": True}

    @app.get("/api/links")
    async def links():
        return monitor.links()

    @app.delete("/api/links/{link_id}")
    async def delete_link(link_id: int, request: Request):
        require_admin(request)
        db.delete_link(link_id)
        monitor._publish({"type": "links", "data": monitor.links()})
        return {"ok": True}

    @app.get("/api/history")
    async def port_history(device: str, port: str, range: str = "day"):
        try:
            return await asyncio.to_thread(history.query, device, port, range)
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.get("/api/find")
    async def find(q: str):
        return await asyncio.to_thread(inventory.search, q[:100])

    @app.get("/api/inventory/switches")
    async def inventory_switches():
        return await asyncio.to_thread(inventory.per_switch)

    @app.get("/api/inventory/macs")
    async def inventory_macs(device: str, port: str | None = None):
        return await asyncio.to_thread(inventory.on_switch, device[:100], port[:100] if port else None)

    @app.get("/api/inventory/new")
    async def new_devices(hours: int = 24):
        return {"total": inventory.count(), "new": await asyncio.to_thread(inventory.recent_new, min(hours, 24 * 30))}

    @app.get("/api/compliance")
    async def compliance_report():
        return compliance.report(monitor)

    @app.get("/api/report")
    async def report(range: str = "week"):
        try:
            return await asyncio.to_thread(reports.build, monitor, history, range)
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.get("/api/reports/saved")
    async def saved_reports():
        return {"schedule": cfg.reports.schedule, "folder": cfg.reports.folder,
                "files": await asyncio.to_thread(reports.saved_reports, cfg.reports)}

    @app.get("/reports/saved/{name}")
    async def saved_report_file(name: str):
        if not REPORT_NAME.fullmatch(name):
            raise HTTPException(404, "no such report")
        path = Path(cfg.reports.folder) / name
        if not path.is_file():
            raise HTTPException(404, "no such report")
        return FileResponse(path, media_type="text/html")

    @app.post("/api/reports/save-now")
    async def save_report_now(request: Request):
        require_admin(request)
        if cfg.reports.schedule == "off":
            raise HTTPException(409, "scheduled reports are off (reports.schedule)")
        history.flush()
        path = await asyncio.to_thread(reports.save_report, monitor, history, cfg.reports)
        return {"name": path.name}

    # ------------------------------------------------------------------ maintenance windows
    @app.get("/api/maintenance")
    async def maintenance_list():
        now = time.time()
        rows = db.maintenance_windows(since=now - 7 * 86400)
        for r in rows:
            r["state"] = ("ended" if r["ended_ts"] is not None or r["end_ts"] <= now
                          else "active" if r["start_ts"] <= now else "planned")
        return {"now": now, "windows": rows}

    @app.post("/api/maintenance")
    async def maintenance_add(body: MaintenanceIn, request: Request):
        require_admin(request)
        unknown = [d for d in body.devices if d not in monitor.devices]
        if unknown:
            raise HTTPException(400, f"unknown switch: {unknown[0]}")
        if not 5 <= body.minutes <= 7 * 24 * 60:
            raise HTTPException(400, "a maintenance window is 5 minutes to 7 days long")
        now = time.time()
        start = body.start_ts if body.start_ts and body.start_ts > now else now
        if start > now + 30 * 86400:
            raise HTTPException(400, "start within the next 30 days")
        w = db.add_maintenance(sorted(set(body.devices)), start, start + body.minutes * 60,
                               body.reason.strip()[:200], user_of(request)["username"])
        monitor.maintenance_refresh()
        monitor.maintenance_tick()
        monitor._event("info", None, None, f"Maintenance window planned by {user_of(request)['username']}: "
                       f"{', '.join(w['devices']) or 'all switches'}, "
                       f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(w['start_ts']))} to "
                       f"{time.strftime('%H:%M', time.localtime(w['end_ts']))}"
                       + (f" ({w['reason']})" if w["reason"] else ""))
        return w

    @app.post("/api/maintenance/{window_id}/end")
    async def maintenance_end(window_id: int, request: Request):
        require_admin(request)
        w = db.end_maintenance(window_id)
        if not w:
            raise HTTPException(404, "unknown maintenance window")
        monitor.maintenance_refresh()
        monitor.maintenance_tick()
        return w

    # ------------------------------------------------------------------ VLAN / static IP reference
    def _bad(e: ValueError):
        return HTTPException(400, str(e))

    @app.get("/api/vlans")
    async def vlan_list():
        return vlans.list()

    @app.post("/api/vlans")
    async def vlan_add(body: VlanIn, request: Request):
        require_admin(request)
        try:
            return {"id": vlans.add(body.model_dump(), user_of(request)["username"])}
        except ValueError as e:
            raise _bad(e) from None

    @app.put("/api/vlans/{row_id}")
    async def vlan_edit(row_id: int, body: VlanIn, request: Request):
        require_admin(request)
        try:
            ok = vlans.update(row_id, body.model_dump(), user_of(request)["username"])
        except ValueError as e:
            raise _bad(e) from None
        if not ok:
            raise HTTPException(404, "unknown VLAN row")
        return {"id": row_id}

    @app.delete("/api/vlans/{row_id}")
    async def vlan_delete(row_id: int, request: Request):
        require_admin(request)
        if not vlans.delete(row_id):
            raise HTTPException(404, "unknown VLAN row")
        return {"deleted": row_id}

    @app.post("/api/static-ips")
    async def static_add(body: StaticIpIn, request: Request):
        require_admin(request)
        try:
            return {"id": vlans.add_static(body.model_dump(), user_of(request)["username"])}
        except ValueError as e:
            raise _bad(e) from None

    @app.put("/api/static-ips/{row_id}")
    async def static_edit(row_id: int, body: StaticIpIn, request: Request):
        require_admin(request)
        try:
            ok = vlans.update_static(row_id, body.model_dump(), user_of(request)["username"])
        except ValueError as e:
            raise _bad(e) from None
        if not ok:
            raise HTTPException(404, "unknown static IP row")
        return {"id": row_id}

    @app.delete("/api/static-ips/{row_id}")
    async def static_delete(row_id: int, request: Request):
        require_admin(request)
        if not vlans.delete_static(row_id):
            raise HTTPException(404, "unknown static IP row")
        return {"deleted": row_id}

    @app.post("/api/vlans/import")
    async def vlan_import(body: CsvIn, request: Request):
        require_admin(request)
        if len(body.csv) > 1_000_000:
            raise HTTPException(413, "CSV file too large")
        try:
            return vlans.import_csv(body.csv, user_of(request)["username"], body.replace)
        except ValueError as e:
            raise _bad(e) from None

    @app.get("/api/vlans/export/{kind}.csv")
    async def vlan_export(kind: str):
        if kind not in ("vlans", "static-ips"):
            raise HTTPException(404, "no such list")
        name = "netmon-vlans.csv" if kind == "vlans" else "netmon-static-ips.csv"
        return Response(vlans.export_csv("static" if kind == "static-ips" else "vlans"), media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @app.post("/api/test-notify")
    async def test_notify(request: Request):
        require_admin(request)
        return await notifier.test()

    @app.post("/api/demo/fail")
    async def demo_fail(request: Request):
        require_admin(request)
        if not sim:
            raise HTTPException(400, "only available in demo mode")
        return sim.fail_random_uplink(60) or {"device": None}

    # ------------------------------------------------------------------ terminal
    def _from(request: Request) -> tuple[str, bool]:
        return request.client.host if request.client else "", request.url.scheme == "https"

    @app.get("/api/terminal")
    async def terminal_status(request: Request):
        return terminals.status(user_of(request), *_from(request))

    @app.post("/api/terminal")
    async def terminal_ticket(body: TerminalIn, request: Request):
        try:
            return {"ticket": terminals.issue(user_of(request), request.cookies.get(COOKIE), body.device, *_from(request))}
        except TerminalRefused as e:
            raise HTTPException(e.status, str(e))

    @app.delete("/api/terminal/saved")
    async def terminal_forget(device: str, request: Request):
        """Forget one of the signed-in user's own saved switch sign-ins."""
        saved_logins.remove(user_of(request)["username"], device)
        return {"ok": True}

    @app.websocket("/ws/terminal")
    async def terminal_ws(sock: WebSocket):
        await terminals.serve(sock, sock.cookies.get(COOKIE))

    @app.websocket("/ws")
    async def ws(sock: WebSocket):
        origin = sock.headers.get("origin")
        if origin and urlparse(origin).netloc != sock.headers.get("host"):
            await sock.close(code=4403)          # another website trying to read our live feed
            return
        if cfg.auth.enabled and auth.session(sock.cookies.get(COOKIE)) is None:
            await sock.close(code=4401)
            return
        await sock.accept()
        q = monitor.subscribe()
        try:
            await sock.send_json({"type": "state", "data": monitor.state()})
            while True:
                msg = await q.get()
                await sock.send_json(msg)
        except Exception:  # client went away
            pass
        finally:
            monitor.unsubscribe(q)

    return app
