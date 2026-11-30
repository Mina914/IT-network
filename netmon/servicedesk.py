"""Service desk: read-only Jitbit Helpdesk integration.

What it does
  * Reads tickets from Jitbit's REST API every few minutes and keeps a copy in NetMon's
    database. Only GET requests are made: NetMon never creates, changes or closes a ticket.
  * Classifies each ticket as network-related or not, with English and Arabic (including
    Iraqi) keywords plus the Jitbit category.
  * Works out where the user is: switch / port from an IP or MAC in the ticket or the
    submitter's last known IP (via NetMon's MAC/ARP tables), a switch name in the text,
    a floor in the text ("floor 2", "الطابق الثاني"), or the user's Jitbit Location.
  * Links tickets to NetMon problems that were active around the time the ticket was
    opened, on the same port, switch, uplink or floor.
  * Raises a "ticket spike" problem when many network tickets arrive in a short time,
    from one floor or from everywhere.
  * Finds recurring issues: the same category, user, location, topic or switch port again
    and again.

Security
  * The API token is a credentials.Secret, read at start-up from the secrets database
    ('jitbit_token') or a token file. It is never logged, stored or shown.
  * TLS is always verified. A company / Fortinet root CA is added with jitbit.ca_bundle.
  * Redirects are not followed, so the token is only ever sent to jitbit.url.
  * Requests are rate limited (jitbit.max_requests_per_minute) and time out.
  * Demo mode uses synthetic tickets; a real configuration only ever shows real tickets.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import random
import re
import ssl
import time
import unicodedata
from datetime import datetime, timedelta

import httpx

from .inventory import normalize_mac

log = logging.getLogger("netmon.servicedesk")
logging.getLogger("httpx").setLevel(logging.WARNING)       # httpx logs URLs at INFO
logging.getLogger("httpcore").setLevel(logging.WARNING)

SD_DEVICE = "Service desk"          # "device" of ticket-spike problems
BODY_KEEP = 1000                    # characters of the ticket text kept for classification

SCHEMA = """
CREATE TABLE IF NOT EXISTS tickets (
    id           INTEGER PRIMARY KEY,      -- Jitbit IssueID
    subject      TEXT NOT NULL,
    body         TEXT,                     -- first characters only (classification)
    category     TEXT,
    status       TEXT,
    priority     INTEGER,
    username     TEXT,
    user_name    TEXT,
    technician   TEXT,
    created_ts   REAL NOT NULL,
    updated_ts   REAL,
    resolved_ts  REAL,
    is_open      INTEGER NOT NULL DEFAULT 1,
    is_network   INTEGER NOT NULL DEFAULT 0,
    net_score    INTEGER NOT NULL DEFAULT 0,
    topic        TEXT,
    keywords     TEXT,                     -- JSON list of matched keywords
    floor        INTEGER,
    device       TEXT,
    port         TEXT,
    mac          TEXT,
    ip           TEXT,
    located_by   TEXT,                     -- how the location was found
    details      INTEGER NOT NULL DEFAULT 0,   -- 1 = body read from /api/ticket
    demo         INTEGER NOT NULL DEFAULT 0,
    fetched_ts   REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS tickets_created ON tickets(created_ts);

CREATE TABLE IF NOT EXISTS ticket_links (
    ticket_id INTEGER NOT NULL,
    alarm_id  INTEGER NOT NULL,
    score     INTEGER NOT NULL,
    reason    TEXT NOT NULL,
    PRIMARY KEY (ticket_id, alarm_id)
);
CREATE INDEX IF NOT EXISTS ticket_links_alarm ON ticket_links(alarm_id);

CREATE TABLE IF NOT EXISTS ticket_users (
    username   TEXT PRIMARY KEY,
    location   TEXT,
    department TEXT,
    company    TEXT,
    ip         TEXT,
    host       TEXT,
    fetched_ts REAL NOT NULL
);
"""


# ====================================================================== text classification
_AR_DIACRITICS = re.compile(r"[ؐ-ًؚ-ٰٟۖ-ۭـ]")
_AR_MAP = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ة": "ه", "ى": "ي", "ئ": "ي", "ؤ": "و",
                         "گ": "ك", "چ": "ج", "ڤ": "ف", "پ": "ب", "ک": "ك", "ی": "ي",
                         "٠": "0", "١": "1", "٢": "2", "٣": "3", "٤": "4", "٥": "5", "٦": "6",
                         "٧": "7", "٨": "8", "٩": "9"})


def normalize(text: str) -> str:
    """Lower case, Arabic letter variants unified (أ/إ/آ→ا, ة→ه, ى→ي, گ→ك, چ→ج), no diacritics."""
    t = unicodedata.normalize("NFKC", text or "").lower()
    t = _AR_DIACRITICS.sub("", t).translate(_AR_MAP)
    return re.sub(r"\s+", " ", t)


def _words(t: str) -> set[str]:
    words = set(re.findall(r"[\w\-]+", t))
    # Arabic attached prefixes: "بالشبكه" -> "شبكه", "والنت" -> "نت", "للانترنت" -> "انترنت"
    for w in list(words):
        for pre in ("وال", "بال", "فال", "كال", "لل", "ال", "و", "ب", "ف", "ل"):
            if w.startswith(pre) and len(w) - len(pre) >= 2:
                words.add(w[len(pre):])
    return words


# topic -> (phrases matched anywhere, single words matched as whole words); weight 2 = strong
TOPICS: dict[str, list[tuple[int, list[str], list[str]]]] = {
    "Wi-Fi": [
        (2, ["wi-fi", "wifi", "wireless", "access point", "واي فاي", "وايفاي", "الوايرلس", "وايرلس",
             "الواي فاي", "اكسس بوينت"],
         ["ssid", "ap"]),
    ],
    "Slow network": [
        (2, ["slow internet", "internet slow", "slow network", "network slow", "internet is slow",
             "network is slow", "internet very slow", "very slow internet", "high latency", "packet loss",
             "النت بطيء", "النت بطي", "النت ثقيل", "النت ثكيل", "الانترنت بطيء", "الانترنت ثقيل",
             "الشبكه بطيئه", "الشبكه ثقيله", "بطء الانترنت", "بطء الشبكه", "بطئ النت", "ضعف الانترنت", "ضعف النت"],
         ["slow", "latency", "lag", "timeout", "timeouts", "بطيء", "بطي", "بطء", "بطئ", "ثقيل", "ثكيل"]),
    ],
    "Cable / port": [
        (2, ["network cable", "lan cable", "ethernet cable", "network port", "lan port", "wall port",
             "patch cord", "switch port", "cable unplugged", "كيبل الشبكه", "كابل الشبكه", "كيبل النت",
             "كابل النت", "بورت الشبكه", "منفذ الشبكه"],
         ["ethernet", "lan", "switch", "port", "cable", "كيبل", "كابل", "بورت", "منفذ", "سويج", "سويتش", "سوج"]),
    ],
    "IP / DHCP / DNS": [
        (2, ["ip conflict", "ip address conflict", "no ip", "169.254", "dhcp", "dns", "duplicate ip",
             "تعارض ip", "تعارض الايبي", "تعارض العنوان"],
         ["dhcp", "dns", "gateway", "ايبي"]),
    ],
    "VPN / remote": [
        (2, ["vpn", "forticlient", "remote desktop", "في بي ان"],
         ["vpn", "rdp"]),
    ],
    "Shared folders / servers": [
        (1, ["shared folder", "network drive", "mapped drive", "file server", "cannot access server",
             "can't access server", "المجلد المشترك", "الفولدر المشترك", "السيرفر ما يفتح"],
         ["server", "سيرفر", "السيرفر"]),
    ],
    # last: the generic topic, used when nothing more specific matches
    "No internet / connection": [
        (2, ["no internet", "no network", "no connection", "not connected", "cannot connect", "can't connect",
             "cant connect", "unable to connect", "network down", "internet down", "lost connection",
             "connection lost", "network is down", "internet is down", "disconnect", "limited connectivity",
             "unidentified network", "ماكو انترنت", "ماكو نت", "ماكو شبكه", "ماكو اتصال", "ما بيه نت",
             "مابيه نت", "ما بي نت", "ما يشتغل النت", "ما دا يشتغل النت", "انقطاع الانترنت", "انقطاع النت",
             "انقطاع الشبكه", "قطع بالنت", "قطع النت", "النت مقطوع", "الانترنت مقطوع", "الشبكه مقطوعه",
             "النت طافي", "لا يوجد انترنت", "لا يوجد اتصال", "لا توجد شبكه", "عدم الاتصال",
             "عدم وجود انترنت", "فصل الشبكه", "النت يقطع", "النت ينقطع", "الشبكه تقطع"],
         ["offline", "disconnected", "connectivity", "مقطوع", "انقطاع", "ينقطع", "يقطع"]),
    ],
}
# words that make a ticket network-related but say nothing about the kind of problem
GENERIC = ["internet", "network", "connection", "انترنت", "نت", "شبكه", "اتصال"]


def classify(subject: str, body: str = "", category: str = "",
             network_categories: list[str] | None = None) -> dict:
    """Is this ticket about the network? Returns {is_network, score, topic, keywords}."""
    text = normalize(f"{subject}\n{body}")
    cat = normalize(category)
    padded = f" {text} "
    words = _words(text)
    score, hits, topic_scores = 0, [], {}
    for topic, rules in TOPICS.items():
        for weight, phrases, singles in rules:
            for ph in phrases:
                n = normalize(ph)
                found = (f" {n} " in padded or n in text) if len(n) > 4 else n in words
                if found:
                    score += weight
                    hits.append(ph)
                    topic_scores[topic] = topic_scores.get(topic, 0) + weight
            for w in singles:
                if normalize(w) in words:
                    score += 1
                    hits.append(w)
                    topic_scores[topic] = topic_scores.get(topic, 0) + 1
    for w in GENERIC:
        if normalize(w) in words:
            score += 1
            hits.append(w)
    # IP / MAC addresses in a ticket are a strong hint
    if _IP_RE.search(text) or _MAC_RE.search(text):
        score += 1
    netcats = [normalize(c) for c in (network_categories or []) if str(c).strip()]
    if cat and (any(c and c in cat for c in netcats) or any(k in cat for k in (
            "network", "internet", "wifi", "wi-fi", "wireless", "lan", "شبكه", "انترنت", "نت"))):
        score += 3
        hits.append(f"category: {category}")
    # words that are about something else win over a lone "network" (e.g. "network printer")
    other = {"printer", "toner", "password", "outlook", "excel", "word", "طابعه", "حبر", "باسورد", "رمز"}
    lone = score <= 2 and words & other
    is_net = score >= 2 and not lone
    # the most specific topic wins a tie (TOPICS lists specific topics first)
    topic = max(topic_scores, key=lambda k: topic_scores[k]) if is_net and topic_scores else None
    if topic == "No internet / connection":
        specific = {k: v for k, v in topic_scores.items() if k != topic}
        if specific and max(specific.values()) >= 2:
            topic = max(specific, key=lambda k: specific[k])
    if is_net and topic is None:
        topic = "Network (other)"
    seen = []
    for h in hits:
        if h not in seen:
            seen.append(h)
    return {"is_network": is_net, "score": score, "topic": topic, "keywords": seen[:12]}


# ====================================================================== location
_IP_RE = re.compile(r"(?<![\d.])((?:25[0-5]|2[0-4]\d|1?\d?\d)(?:\.(?:25[0-5]|2[0-4]\d|1?\d?\d)){3})(?!\d|\.\d)")
_MAC_RE = re.compile(r"(?<![0-9a-f])([0-9a-f]{2}(?:[:\-][0-9a-f]{2}){5}|[0-9a-f]{4}\.[0-9a-f]{4}\.[0-9a-f]{4})(?![0-9a-f])")
_AR_ORD = {"الارضي": 0, "ارضي": 0, "الاول": 1, "الثاني": 2, "الثالث": 3, "الرابع": 4, "الخامس": 5,
           "السادس": 6, "السابع": 7, "الثامن": 8, "التاسع": 9, "العاشر": 10}
_EN_ORD = {"ground": 0, "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6,
           "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10}


def find_floor(text: str) -> int | None:
    t = normalize(text)
    m = re.search(r"\bfloor\s*(?:no\.?\s*|#\s*)?(\d{1,2})\b", t) or re.search(r"\b(\d{1,2})\s*(?:st|nd|rd|th)?\s+floor\b", t) \
        or re.search(r"(?:الطابق|طابق|الطابك|طابك)\s*(?:رقم\s*)?(\d{1,2})", t) or re.search(r"\bf(\d{1,2})\b", t)
    if m:
        return int(m.group(1))
    m = re.search(r"\b(ground|first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth)\s+floor\b", t)
    if m:
        return _EN_ORD[m.group(1)]
    m = re.search(r"(?:الطابق|طابق|الطابك|طابك)\s+(ال\S+|ارضي)", t)
    if m and m.group(1) in _AR_ORD:
        return _AR_ORD[m.group(1)]
    return None


def ips_in(text: str) -> list[str]:
    out = []
    for ip in _IP_RE.findall(text or ""):
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            continue
        if a.is_private and not a.is_loopback and ip not in out:
            out.append(ip)
    return out


def macs_in(text: str) -> list[str]:
    out = []
    for raw in _MAC_RE.findall((text or "").lower()):
        m = normalize_mac(raw)
        if m and m not in out:
            out.append(m)
    return out


# ====================================================================== Jitbit API client
class JitbitError(Exception):
    """Messages never contain the token."""


class RateLimited(JitbitError):
    pass


def parse_jitbit_time(v) -> float | None:
    """Jitbit dates: '2026-11-30T10:15:00', '...Z', '...+03:00' or '/Date(1700000000000)/'.
    A date without a time zone is in the helpdesk server's local time (= this PC's, same office)."""
    if v in (None, ""):
        return None
    if isinstance(v, (int, float)):
        return float(v) / (1000 if v > 1e11 else 1)
    s = str(v).strip()
    m = re.fullmatch(r"/Date\((-?\d+)([+-]\d{4})?\)/", s)
    if m:
        return int(m.group(1)) / 1000
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.timestamp()


class JitbitClient:
    """Read-only Jitbit REST API client. It has no method that changes anything."""

    def __init__(self, url: str, token, ca_bundle: str = "", timeout: float = 15,
                 max_per_minute: int = 30, transport=None):
        self.base = url.rstrip("/") + "/api"
        self._token = token                          # credentials.Secret
        self.min_gap = 60.0 / max(1, int(max_per_minute))
        self._last = 0.0
        self._lock = asyncio.Lock()
        self.requests = 0
        verify: object = True
        if ca_bundle:
            ctx = ssl.create_default_context()       # system roots + the company CA
            ctx.load_verify_locations(cafile=ca_bundle)
            verify = ctx
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout), verify=verify, follow_redirects=False, transport=transport,
            headers={"Accept": "application/json", "User-Agent": "NetMon (read-only)"})

    def _scrub(self, text: str) -> str:
        tok = self._token.reveal() if hasattr(self._token, "reveal") else str(self._token or "")
        return text.replace(tok, "***") if tok else text

    async def _get(self, path: str, params: dict | list | None = None):
        async with self._lock:                       # one request at a time, spaced out
            wait = self._last + self.min_gap - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._last = time.monotonic()
            self.requests += 1
            try:
                r = await self._client.get(f"{self.base}/{path}", params=params, headers={
                    "Authorization": f"Bearer {self._token.reveal() if hasattr(self._token, 'reveal') else self._token}"})
            except httpx.ConnectError as e:
                msg = str(e)
                if "CERTIFICATE_VERIFY_FAILED" in msg or "certificate" in msg.lower():
                    raise JitbitError("the helpdesk's HTTPS certificate is not trusted: put your company "
                                      "(or Fortinet) root CA in a .pem file and set jitbit.ca_bundle") from None
                raise JitbitError(f"cannot connect to the helpdesk: {self._scrub(msg)[:200]}") from None
            except httpx.TimeoutException:
                raise JitbitError("the helpdesk did not answer in time (jitbit.timeout_seconds)") from None
            except httpx.HTTPError as e:
                raise JitbitError(f"request failed ({type(e).__name__}): {self._scrub(str(e))[:200]}") from None
        if r.status_code == 429:
            raise RateLimited("Jitbit rate limit reached (429); waiting before the next request")
        if r.status_code in (401, 403):
            raise JitbitError(f"the API token was refused ({r.status_code}): create a new token in Jitbit "
                              f"(it stops working when that user's password changes)")
        if r.status_code == 404:
            raise JitbitError(f"not found ({path}): check jitbit.url (it often ends in /helpdesk)")
        if 300 <= r.status_code < 400:
            raise JitbitError(f"the helpdesk redirected the request ({r.status_code}): check jitbit.url "
                              f"(https, and /helpdesk if Jitbit is in a sub-folder)")
        if r.status_code >= 400:
            raise JitbitError(f"helpdesk error {r.status_code}: {self._scrub(r.text)[:200]}")
        try:
            return r.json()
        except ValueError:
            raise JitbitError("the helpdesk answered with a web page, not API data: check jitbit.url") from None

    async def tickets(self, updated_from: str, offset: int = 0, count: int = 100) -> list[dict]:
        data = await self._get("Tickets", {"mode": "all", "updatedFrom": updated_from,
                                           "count": count, "offset": offset})
        return data if isinstance(data, list) else []

    async def ticket(self, ticket_id: int) -> dict:
        data = await self._get("ticket", {"id": int(ticket_id)})
        return data if isinstance(data, dict) else {}

    async def user(self, username: str) -> dict:
        data = await self._get("UserByUsername", {"username": username})
        return data if isinstance(data, dict) else {}

    async def aclose(self):
        await self._client.aclose()


# ====================================================================== the service
class ServiceDesk:
    def __init__(self, monitor, cfg, client=None, demo: bool = False):
        self.monitor = monitor
        self.db = monitor.db
        self.cfg = cfg                                # JitbitCfg
        self.client = client
        self.demo = demo
        self.enabled = bool(demo or (cfg.enabled and client is not None))
        self.last_sync: float | None = None
        self.last_ok: float | None = None
        self.last_error = ""
        self.users_allowed = bool(cfg.fetch_user_info)
        self.syncing = False
        self.backoff_until = 0.0
        with self.db._lock:
            self.db._conn.executescript(SCHEMA)
            self.db._conn.commit()
        if not demo:
            # a real helpdesk never shows synthetic tickets (e.g. a database copied from demo mode)
            self.db.execute("DELETE FROM ticket_links WHERE ticket_id IN (SELECT id FROM tickets WHERE demo=1)")
            self.db.execute("DELETE FROM tickets WHERE demo=1")

    # ------------------------------------------------------------------ status
    def status(self) -> dict:
        return {"enabled": self.enabled, "demo": self.demo, "configured": bool(self.cfg.enabled or self.demo),
                "url": "" if self.demo else self.cfg.url, "last_sync": self.last_sync, "last_ok": self.last_ok,
                "error": self.last_error, "syncing": self.syncing,
                "interval": 30 if self.demo else int(self.cfg.poll_interval_seconds),
                "user_info": self.users_allowed}

    # ------------------------------------------------------------------ sync
    async def loop(self, first_delay: float = 20):
        await asyncio.sleep(first_delay)
        interval = 30 if self.demo else int(self.cfg.poll_interval_seconds)
        while True:
            try:
                await self.sync()
            except asyncio.CancelledError:
                raise
            except Exception as e:                  # never let the loop die
                log.error("service desk sync failed: %s", e)
            await asyncio.sleep(max(interval, self.backoff_until - time.time()))

    async def sync(self, now: float | None = None) -> dict:
        """Read new and changed tickets, then classify, locate, correlate and check for spikes."""
        if not self.enabled or self.syncing or time.time() < self.backoff_until:
            return {"skipped": True}
        self.syncing = True
        now = now or time.time()
        self.last_sync = now
        stats = {"read": 0, "new": 0, "details": 0, "users": 0}
        try:
            stats.update(await self._fetch(now))
            self.last_ok, self.last_error = time.time(), ""
        except JitbitError as e:
            self.last_error = str(e)
            log.warning("Jitbit: %s", e)
            if isinstance(e, RateLimited):
                self.backoff_until = time.time() + 180
        finally:
            self.syncing = False
            try:
                self.analyse(now)
            finally:
                self.monitor._publish({"type": "servicedesk", "data": self.summary(now)})
        return stats

    async def _fetch(self, now: float) -> dict:
        c = self.client
        last = self.db.query("SELECT MAX(updated_ts) AS u FROM tickets WHERE demo=?", (int(self.demo),))[0]["u"]
        since = (last - 86400) if last else now - int(self.cfg.lookback_days) * 86400
        since_date = datetime.fromtimestamp(since).strftime("%Y-%m-%d")
        read = new = 0
        changed: list[int] = []
        for page in range(30):                       # at most 3000 tickets per poll
            rows = await c.tickets(since_date, offset=page * 100, count=100)
            for t in rows:
                read += 1
                st = self._upsert_summary(t, now)
                if st == "new":
                    new += 1
                if st in ("new", "changed"):
                    changed.append(int(t["IssueID"]))
            if len(rows) < 100:
                break
        # ticket text: open and recent tickets first, the rest on the next polls
        pending = self.db.query(
            "SELECT id FROM tickets WHERE details=0 AND demo=? ORDER BY is_open DESC, created_ts DESC LIMIT ?",
            (int(self.demo), int(self.cfg.max_details_per_poll)))
        details = 0
        for r in pending:
            full = await c.ticket(r["id"])
            if full:
                body = _plain(full.get("Body") or "")[:BODY_KEEP]
                tags = " ".join(str(t.get("Name", "")) for t in (full.get("Tags") or []) if isinstance(t, dict))
                self.db.execute("UPDATE tickets SET body=?, details=1 WHERE id=?",
                                (f"{body}\n{tags}".strip(), r["id"]))
                details += 1
        users = 0
        if self.users_allowed:
            names = self.db.query(
                "SELECT DISTINCT t.username FROM tickets t LEFT JOIN ticket_users u ON u.username=t.username "
                "WHERE t.username IS NOT NULL AND t.username <> '' AND t.demo=? AND "
                "(u.username IS NULL OR u.fetched_ts < ?) ORDER BY t.created_ts DESC LIMIT 20",
                (int(self.demo), now - 86400))
            for r in names:
                try:
                    u = await c.user(r["username"])
                except JitbitError as e:
                    if "refused" in str(e) or "not found" in str(e):
                        # needs a technician / admin token; tickets still work without it
                        self.users_allowed = False
                        log.info("Jitbit user details are not available with this token; using ticket text only")
                        break
                    raise
                self.db.execute(
                    "INSERT OR REPLACE INTO ticket_users(username, location, department, company, ip, host, fetched_ts) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (r["username"], _s(u.get("Location")), _s(u.get("Department")), _s(u.get("CompanyName")),
                     _s(u.get("IPAddress")), _s(u.get("HostName")), now))
                users += 1
        return {"read": read, "new": new, "details": details, "users": users}

    def _upsert_summary(self, t: dict, now: float) -> str:
        tid = int(t["IssueID"])
        created = parse_jitbit_time(t.get("IssueDate")) or now
        updated = parse_jitbit_time(t.get("LastUpdated")) or created
        resolved = parse_jitbit_time(t.get("ResolvedDate"))
        status = _s(t.get("Status"))
        is_open = 0 if (resolved or status.lower() in ("closed", "resolved", "مغلق", "مغلقه")) else 1
        name = " ".join(x for x in (_s(t.get("FirstName")), _s(t.get("LastName"))) if x) or _s(t.get("UserName"))
        tech = " ".join(x for x in (_s(t.get("TechFirstName")), _s(t.get("TechLastName"))) if x) or _s(t.get("Technician"))
        old = self.db.query("SELECT updated_ts FROM tickets WHERE id=?", (tid,))
        vals = (_s(t.get("Subject"))[:300] or f"Ticket {tid}", _s(t.get("Category"))[:100], status[:50],
                _int(t.get("Priority")), _s(t.get("UserName"))[:100], name[:100], tech[:100],
                created, updated, resolved, is_open)
        if not old:
            self.db.execute(
                "INSERT INTO tickets(subject, category, status, priority, username, user_name, technician, created_ts, "
                "updated_ts, resolved_ts, is_open, id, demo, fetched_ts) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (*vals, tid, int(self.demo), now))
            return "new"
        if old[0]["updated_ts"] == updated:
            return "same"
        self.db.execute(
            "UPDATE tickets SET subject=?, category=?, status=?, priority=?, username=?, user_name=?, technician=?, "
            "created_ts=?, updated_ts=?, resolved_ts=?, is_open=?, details=0, fetched_ts=? WHERE id=?",
            (*vals, now, tid))
        return "changed"

    # ------------------------------------------------------------------ analysis
    def analyse(self, now: float | None = None):
        now = now or time.time()
        self._classify_and_locate()
        self._correlate(now)
        self._check_spikes(now)

    def _classify_and_locate(self):
        users = {u["username"]: u for u in self.db.query("SELECT * FROM ticket_users")}
        rows = self.db.query("SELECT * FROM tickets WHERE demo=?", (int(self.demo),))
        updates = []
        for t in rows:
            c = classify(t["subject"], t["body"] or "", t["category"] or "", self.cfg.network_categories)
            loc = self.locate(t, users.get(t["username"]))
            updates.append((int(c["is_network"]), c["score"], c["topic"], json.dumps(c["keywords"], ensure_ascii=False),
                            loc["floor"], loc["device"], loc["port"], loc["mac"], loc["ip"], loc["by"], t["id"]))
        if updates:
            self.db.executemany(
                "UPDATE tickets SET is_network=?, net_score=?, topic=?, keywords=?, floor=?, device=?, port=?, mac=?, "
                "ip=?, located_by=? WHERE id=?", updates)

    def locate(self, t: dict, user: dict | None = None) -> dict:
        """Where is the person who opened the ticket? Best evidence first."""
        text = f"{t['subject']}\n{t.get('body') or ''}"
        out = {"floor": None, "device": None, "port": None, "mac": None, "ip": None, "by": None}
        mon = self.monitor

        def from_mac_row(row, how):
            d = mon.devices.get(row["device"])
            out.update(device=row["device"], port=row["port"], mac=row["mac"], ip=row.get("ip") or out["ip"], by=how,
                       floor=d.cfg.floor if d else None)
            return out

        for mac in macs_in(text):
            rows = self.db.query("SELECT * FROM macs WHERE mac=?", (mac,))
            if rows:
                return from_mac_row(rows[0], f"MAC {mac} in the ticket")
        for ip in ips_in(text):
            if mon.find_device_by_ip(ip):            # the ticket names a switch by its IP
                name = mon.find_device_by_ip(ip)
                out.update(device=name, floor=mon.devices[name].cfg.floor, by=f"switch IP {ip} in the ticket")
                return out
            rows = self.db.query("SELECT * FROM macs WHERE ip=? ORDER BY last_seen DESC LIMIT 1", (ip,))
            if rows:
                return from_mac_row(rows[0], f"IP {ip} in the ticket")
            out["ip"] = out["ip"] or ip
        ntext = normalize(text)
        for name in sorted(mon.devices, key=len, reverse=True):
            if re.search(rf"(?<![\w-]){re.escape(name.lower())}(?![\w-])", ntext):
                out.update(device=name, floor=mon.devices[name].cfg.floor, by=f"switch {name} named in the ticket")
                return out
        if user and user.get("ip"):
            rows = self.db.query("SELECT * FROM macs WHERE ip=? ORDER BY last_seen DESC LIMIT 1", (user["ip"],))
            if rows:
                return from_mac_row(rows[0], f"user's PC {user.get('host') or ''} {user['ip']}".replace("  ", " "))
        where = " ".join(_s(user.get(k)) for k in ("location", "department", "company")) if user else ""
        for loc in self.cfg.locations:
            m = normalize(str(loc.get("match", "")))
            if m and (m in ntext or m in normalize(where)):
                sw = loc.get("switch")
                if sw and sw in mon.devices:
                    out.update(device=sw, floor=loc.get("floor", mon.devices[sw].cfg.floor))
                elif loc.get("floor") is not None:
                    out["floor"] = int(loc["floor"])
                out["by"] = f"location \"{loc['match']}\""
                return out
        f = find_floor(text)
        if f is not None:
            out.update(floor=f, by="floor named in the ticket")
            return out
        if where:
            f = find_floor(where)
            if f is not None:
                out.update(floor=f, by=f"user location \"{(_s(user.get('location')) or where).strip()[:40]}\"")
        return out

    def _alarm_floor(self, a) -> int | None:
        d = self.monitor.devices.get(a["device"])
        return d.cfg.floor if d else None

    def _correlate(self, now: float):
        """Link each network ticket to the NetMon problems around it (same port, switch, uplink or floor)."""
        before = int(self.cfg.correlate_before_minutes) * 60
        after = int(self.cfg.correlate_after_minutes) * 60
        tickets = self.db.query(
            "SELECT * FROM tickets WHERE is_network=1 AND demo=? AND created_ts >= ?",
            (int(self.demo), now - max(30, int(self.cfg.lookback_days)) * 86400))
        if not tickets:
            return
        lo = min(t["created_ts"] for t in tickets) - before
        alarms = [a for a in self.db.alarms_between(lo, now + after)
                  if a["device"] != SD_DEVICE and a["severity"] in ("critical", "warning")]
        cores = self.monitor.core_names()
        existing = {(r["ticket_id"], r["alarm_id"]) for r in self.db.query("SELECT ticket_id, alarm_id FROM ticket_links")}
        new_links = []
        for t in tickets:
            c = t["created_ts"]
            for a in alarms:
                if a["raised_ts"] > c + after or (a["cleared_ts"] is not None and a["cleared_ts"] < c - before):
                    continue
                score, reason = self._match(t, a, cores)
                if score <= 0:
                    continue
                if (t["id"], a["id"]) in existing:
                    self.db.execute("UPDATE ticket_links SET score=?, reason=? WHERE ticket_id=? AND alarm_id=?",
                                    (score, reason, t["id"], a["id"]))
                    continue
                new_links.append((t["id"], a["id"], score, reason))
                existing.add((t["id"], a["id"]))
        if new_links:
            self.db.executemany("INSERT INTO ticket_links(ticket_id, alarm_id, score, reason) VALUES (?,?,?,?)", new_links)
            by_alarm: dict[int, list] = {}
            for tid, aid, _, _ in new_links:
                by_alarm.setdefault(aid, []).append(tid)
            amap = {a["id"]: a for a in alarms}
            for aid, tids in by_alarm.items():
                a = amap[aid]
                if a["cleared_ts"] is None:
                    ids = ", ".join(f"#{i}" for i in sorted(tids)[:6])
                    self.monitor._event("info", a["device"], a["port"],
                                        f"Service desk: ticket{'s' if len(tids) > 1 else ''} {ids} linked to: {a['message']}")

    def _match(self, t: dict, a: dict, cores: set) -> tuple[int, str]:
        """How strongly does problem `a` explain ticket `t`? (score, reason); 0 = not related."""
        devs = self.monitor.devices
        dev, port = a["device"], a["port"]
        whole = a["key"] == f"{dev}|*"
        peer = self.monitor._link_peer(dev, port) if port else None
        crit = a["severity"] == "critical"
        if t["device"] == dev and t["port"] and port == t["port"]:
            return (10 if crit else 8), f"same port {dev} {port}"
        if not (whole or peer or dev in cores):
            return 0, ""                       # one PC's port elsewhere does not explain other users' tickets
        ends = [dev] + ([peer[0]] if peer else [])
        weak = 0 if crit else 2                # errors / utilisation explain less than a link that is down
        if t["device"] and t["device"] in ends:
            what = "the user's switch" if t["device"] == dev and whole else f"uplink of the user's switch {t['device']}"
            return 8 - weak, what
        edge = [e for e in ends if e not in cores and e in devs]
        if not edge:                            # a core switch or core link: everyone depends on it
            return (4, f"core {dev} (everyone depends on it)") if crit else (0, "")
        floors = {devs[e].cfg.floor for e in edge}
        if t["floor"] is not None:
            return (6 - weak, f"same floor {t['floor']}") if t["floor"] in floors else (0, "")
        return (1, "at the same time") if crit else (0, "")

    def _check_spikes(self, now: float):
        sp = self.cfg.spike
        win = int(sp.window_minutes) * 60
        rows = self.db.query("SELECT id, floor, device, subject FROM tickets WHERE is_network=1 AND demo=? AND created_ts >= ?",
                             (int(self.demo), now - win))
        groups: dict[str, list] = {}
        for r in rows:
            if r["floor"] is not None:
                groups.setdefault(f"floor{r['floor']}", []).append(r)
        want: dict[str, str] = {}
        for g, items in groups.items():
            if len(items) >= int(sp.floor_threshold):
                fl = g[5:]
                why = self._likely_cause(items)
                want[f"{SD_DEVICE}|#tickets:{g}"] = (f"Ticket spike: {len(items)} network tickets from floor {fl} "
                                                    f"in {sp.window_minutes} min{why}")
        if len(rows) >= int(sp.total_threshold):
            want[f"{SD_DEVICE}|#tickets:all"] = (f"Ticket spike: {len(rows)} network tickets in {sp.window_minutes} min"
                                                f"{self._likely_cause(rows)}")
        for key, msg in want.items():
            if key in self.monitor.active:
                if self.monitor.active[key]["message"] != msg:
                    self.monitor.active[key]["message"] = msg
                    self.db.update_alarm_message(self.monitor.active[key]["id"], msg)
                    self.monitor._publish({"type": "alarm_updated", "data": self.monitor.active[key]})
                continue
            self.monitor._raise(key, SD_DEVICE, None, "warning", msg)
            self.monitor._event("warning", SD_DEVICE, None, msg)
        for key in [k for k in self.monitor.active if k.startswith(f"{SD_DEVICE}|#tickets:") and k not in want]:
            self.monitor._event("recovery", SD_DEVICE, None, f"OK again: {self.monitor.active[key]['message']}")
            self.monitor._clear(key, "ticket rate back to normal")

    def _likely_cause(self, items) -> str:
        ids = [r["id"] for r in items]
        if not ids:
            return ""
        q = ",".join("?" * len(ids))
        rows = self.db.query(
            f"SELECT a.message, COUNT(*) AS n FROM ticket_links l JOIN alarms a ON a.id=l.alarm_id "
            f"WHERE l.ticket_id IN ({q}) AND l.score >= 3 GROUP BY a.id ORDER BY n DESC LIMIT 1", ids)
        return f" (likely cause: {rows[0]['message']})" if rows else ""

    # ------------------------------------------------------------------ queries for the dashboard
    def _ticket_url(self, tid) -> str:
        return "" if self.demo or not self.cfg.url else f"{self.cfg.url}/Ticket/{int(tid)}"

    def _rows(self, rows: list[dict]) -> list[dict]:
        if not rows:
            return []
        ids = [r["id"] for r in rows]
        links: dict[int, list] = {}
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            for l in self.db.query(
                    f"SELECT l.ticket_id, l.score, l.reason, a.id, a.device, a.port, a.message, a.severity, a.raised_ts, "
                    f"a.cleared_ts FROM ticket_links l JOIN alarms a ON a.id=l.alarm_id "
                    f"WHERE l.ticket_id IN ({','.join('?' * len(chunk))}) ORDER BY l.score DESC", chunk):
                links.setdefault(l.pop("ticket_id"), []).append(l)
        out = []
        for r in rows:
            r = dict(r)
            r.pop("body", None)                       # ticket text stays on the server
            r["keywords"] = json.loads(r["keywords"] or "[]")
            r["links"] = links.get(r["id"], [])
            r["url"] = self._ticket_url(r["id"])
            out.append(r)
        return out

    def tickets(self, hours: float = 24, network: bool | None = None, open_only: bool = False,
                floor: int | None = None, q: str = "", linked: bool = False, limit: int = 500,
                now: float | None = None) -> list[dict]:
        now = now or time.time()
        sql = "SELECT * FROM tickets WHERE demo=? AND (created_ts >= ? OR (is_open=1 AND ?))"
        args: list = [int(self.demo), now - hours * 3600, int(open_only)]
        if network is not None:
            sql += " AND is_network=?"
            args.append(int(network))
        if open_only:
            sql += " AND is_open=1"
        if floor is not None:
            sql += " AND floor=?"
            args.append(floor)
        if q:
            sql += " AND (subject LIKE ? OR username LIKE ? OR user_name LIKE ? OR category LIKE ? OR device LIKE ? OR CAST(id AS TEXT)=?)"
            like = f"%{q}%"
            args += [like, like, like, like, like, q.lstrip("#")]
        if linked:
            sql += " AND id IN (SELECT ticket_id FROM ticket_links)"
        sql += " ORDER BY created_ts DESC LIMIT ?"
        args.append(limit)
        return self._rows(self.db.query(sql, args))

    def for_alarm(self, alarm_id: int) -> list[dict]:
        return self._rows(self.db.query(
            "SELECT t.* FROM tickets t JOIN ticket_links l ON l.ticket_id=t.id WHERE l.alarm_id=? AND t.demo=? "
            "ORDER BY t.created_ts", (alarm_id, int(self.demo))))

    def recurring(self, days: float | None = None, min_count: int | None = None, now: float | None = None) -> dict:
        now = now or time.time()
        days = float(days or self.cfg.recurring_days)
        n = int(min_count or self.cfg.recurring_min_count)
        since = now - days * 86400
        base = "FROM tickets WHERE demo=? AND created_ts >= ?"

        def grp(expr, where="", min_n=n, label=None):
            rows = self.db.query(
                f"SELECT {expr} AS k, COUNT(*) AS n, SUM(is_open) AS open, SUM(is_network) AS network, "
                f"MAX(created_ts) AS last_ts, GROUP_CONCAT(id) AS ids {base} {where} GROUP BY k HAVING k IS NOT NULL "
                f"AND k <> '' AND n >= ? ORDER BY n DESC, last_ts DESC LIMIT 15", (int(self.demo), since, min_n))
            for r in rows:
                r["ids"] = sorted((int(x) for x in (r["ids"] or "").split(",") if x), reverse=True)[:12]
                r["label"] = label(r["k"]) if label else str(r["k"])
            return rows

        return {
            "days": days, "min_count": n,
            "categories": grp("category"),
            "topics": grp("topic", "AND is_network=1"),
            "users": grp("username", label=lambda k: self._user_label(k)),
            "floors": grp("floor", "AND is_network=1", label=lambda k: f"Floor {k}"),
            "ports": grp("device || ' ' || port", "AND port IS NOT NULL AND is_network=1", min_n=2),
        }

    def _user_label(self, username: str) -> str:
        r = self.db.query("SELECT user_name FROM tickets WHERE username=? AND user_name <> '' LIMIT 1", (username,))
        name = r[0]["user_name"] if r else ""
        return f"{name} ({username})" if name and name != username else username

    def summary(self, now: float | None = None) -> dict:
        now = now or time.time()
        d = int(self.demo)
        one = lambda sql, *a: self.db.query(sql, (d, *a))[0]["n"] or 0   # noqa: E731
        win = int(self.cfg.spike.window_minutes) * 60
        floors = self.db.query(
            "SELECT floor, COUNT(*) AS n FROM tickets WHERE demo=? AND is_network=1 AND created_ts >= ? "
            "AND floor IS NOT NULL GROUP BY floor ORDER BY floor", (d, now - 86400))
        by_alarm = {r["alarm_id"]: r["n"] for r in self.db.query(
            "SELECT l.alarm_id, COUNT(*) AS n FROM ticket_links l JOIN alarms a ON a.id=l.alarm_id "
            "WHERE a.cleared_ts IS NULL GROUP BY l.alarm_id")}
        latest = self.tickets(hours=24, network=True, limit=6, now=now)
        return {
            **self.status(),
            "open": one("SELECT COUNT(*) AS n FROM tickets WHERE demo=? AND is_open=1"),
            "open_network": one("SELECT COUNT(*) AS n FROM tickets WHERE demo=? AND is_open=1 AND is_network=1"),
            "today": one("SELECT COUNT(*) AS n FROM tickets WHERE demo=? AND created_ts >= ?", now - 86400),
            "network_24h": one("SELECT COUNT(*) AS n FROM tickets WHERE demo=? AND is_network=1 AND created_ts >= ?",
                               now - 86400),
            "network_window": one("SELECT COUNT(*) AS n FROM tickets WHERE demo=? AND is_network=1 AND created_ts >= ?",
                                  now - win),
            "linked_24h": one("SELECT COUNT(DISTINCT t.id) AS n FROM tickets t JOIN ticket_links l ON l.ticket_id=t.id "
                              "WHERE t.demo=? AND t.created_ts >= ?", now - 86400),
            "window_minutes": int(self.cfg.spike.window_minutes),
            "floors_24h": floors,
            "alarm_tickets": by_alarm,
            "spikes": [a for a in self.monitor.active.values() if a["key"].startswith(f"{SD_DEVICE}|#tickets:")],
            "latest": latest,
        }


def _s(v) -> str:
    return "" if v is None else str(v).strip()


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _plain(html_text: str) -> str:
    t = re.sub(r"(?is)<(script|style).*?</\1>", " ", html_text)
    t = re.sub(r"(?s)<br\s*/?>|</p>|</div>", "\n", t)
    t = re.sub(r"(?s)<[^>]+>", " ", t)
    t = (t.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
         .replace("&quot;", '"').replace("&#39;", "'"))
    return re.sub(r"[ \t]+", " ", t).strip()


# ====================================================================== demo mode (synthetic tickets only)
class DemoJitbit:
    """Pretends to be a Jitbit server, for demo mode only. Users of a floor open "no internet"
    tickets a few minutes after a switch or uplink there fails; other tickets arrive at random."""

    USERS = [(f"user{i:02d}", n) for i, n in enumerate(
        ["Ali Hassan", "Sara Ahmed", "Omar Khalid", "Noor Salim", "Zaid Kareem", "Huda Jassim", "Mustafa Adel",
         "Rana Faisal", "Hayder Ali", "Zainab Qasim", "Ahmed Saad", "Mariam Hadi", "Yasir Majid", "Shahad Amer",
         "Ammar Fadhil", "Doaa Ibrahim", "Karrar Hussein", "Fatima Raad", "Mohammed Nabil", "Aya Sabah"], start=1)]
    NET = [("No internet on my PC", "Network"), ("ماكو انترنت بالطابق {f}", "الشبكة"),
           ("Internet very slow since morning", "Network"), ("النت ثكيل كلش", "الشبكة"),
           ("Cannot connect to shared folder", "Network"), ("Network cable unplugged message", "Network"),
           ("Wi-Fi keeps disconnecting floor {f}", "Network"), ("انقطاع الشبكة بالقسم", "الشبكة"),
           ("Outlook says disconnected, no network", "Email")]
    OTHER = [("Printer not printing", "Hardware"), ("Password reset for system", "Accounts"),
             ("طابعة ما تطبع", "Hardware"), ("Excel crashes when saving", "Software"),
             ("Need new mouse", "Hardware"), ("Outlook calendar not syncing", "Email"),
             ("تغيير رمز الدخول", "Accounts"), ("Monitor flickering", "Hardware")]
    LOCS = ["Finance", "HR", "Sales", "Operations", "Customer Service", "IT"]

    def __init__(self, monitor, seed_history: bool = True):
        self.monitor = monitor
        self.db = monitor.db
        self.tickets_by_id: dict[int, dict] = {}
        self.next_id = 1000
        self.done_alarms: set[int] = set()
        self.queue: list[tuple[float, dict]] = []
        self.user_floor = {u: (i % 5) + 1 for i, (u, _) in enumerate(self.USERS)}
        if seed_history:
            self._history()

    def _new(self, created: float, subject: str, category: str, user: str, body: str = "", closed: bool = False):
        self.next_id += 1
        name = dict(self.USERS).get(user, user).split()
        iso = datetime.fromtimestamp(created).strftime("%Y-%m-%dT%H:%M:%S")
        t = {"IssueID": self.next_id, "Subject": subject, "Body": body, "Category": category, "Priority": 0,
             "Status": "Closed" if closed else "New", "UserName": user, "FirstName": name[0],
             "LastName": name[-1] if len(name) > 1 else "", "Technician": "it-support" if closed else "",
             "IssueDate": iso, "LastUpdated": iso,
             "ResolvedDate": datetime.fromtimestamp(created + 3600).strftime("%Y-%m-%dT%H:%M:%S") if closed else None}
        self.tickets_by_id[self.next_id] = t
        return t

    def _history(self):
        now = time.time()
        rnd = random.Random(7)
        for _ in range(36):
            ts = now - rnd.uniform(3600 * 3, 7 * 86400)
            user = rnd.choice(self.USERS)[0]
            subj, cat = rnd.choice(self.OTHER + self.NET)
            self._new(ts, subj.format(f=self.user_floor[user]), cat, user, closed=rnd.random() < 0.8)
        # recurring patterns: one user's printer, Wi-Fi on floor 3
        for i in range(3):
            self._new(now - (i + 1) * 86400 * 1.7, "Printer jam again", "Hardware", "user04", closed=i > 0)
        for i in range(4):
            self._new(now - (i + 1) * 86400 * 1.3 - 4000, "Wi-Fi drops in meeting room, floor 3", "Network",
                      ["user03", "user08", "user13", "user18"][i], closed=i > 0)

    def _ip_on(self, device: str) -> str | None:
        rows = self.db.query("SELECT ip FROM macs WHERE device=? AND ip IS NOT NULL ORDER BY RANDOM() LIMIT 1", (device,))
        return rows[0]["ip"] if rows else None

    def tick(self, now: float):
        """React to NetMon's active problems like real users would."""
        for a in list(self.monitor.active.values()):
            if a["id"] in self.done_alarms or a["severity"] != "critical" or a["device"] == SD_DEVICE:
                continue
            if a["key"] == f"{a['device']}|*":
                ends = [a["device"]]
            else:
                peer = self.monitor._link_peer(a["device"], a["port"]) if a["port"] else None
                ends = [a["device"], peer[0]] if peer else []
            access = [e for e in ends if e in self.monitor.devices and self.monitor.devices[e].cfg.role == "access"]
            if not access:
                continue
            self.done_alarms.add(a["id"])
            victim = access[0]
            fl = self.monitor.devices[victim].cfg.floor
            users = [u for u, f in self.user_floor.items() if f == fl] or [u for u, _ in self.USERS]
            for k in range(random.randint(4, 6)):
                user = random.choice(users)
                subj, cat = random.choice(self.NET[:4] + self.NET[6:8])
                ip = self._ip_on(victim)
                body = f"My PC IP is {ip}. " if ip and random.random() < 0.6 else ""
                body += random.choice(["Please help urgently.", "الرجاء المساعدة", "Since a few minutes.",
                                       f"{random.choice(self.LOCS)}, floor {fl}"])
                self.queue.append((now + random.uniform(5, 40),
                                   {"subject": subj.format(f=fl), "cat": cat, "user": user, "body": body}))
        if random.random() < 0.15:
            user = random.choice(self.USERS)[0]
            subj, cat = random.choice(self.OTHER)
            self.queue.append((now, {"subject": subj, "cat": cat, "user": user, "body": ""}))
        due = [x for x in self.queue if x[0] <= now]
        self.queue = [x for x in self.queue if x[0] > now]
        for ts, t in due:
            self._new(ts, t["subject"], t["cat"], t["user"], t["body"])

    # --- the same calls as JitbitClient
    async def tickets(self, updated_from: str, offset: int = 0, count: int = 100) -> list[dict]:
        if offset == 0:
            self.tick(time.time())
        lo = datetime.strptime(updated_from, "%Y-%m-%d").timestamp()
        rows = [t for t in self.tickets_by_id.values() if parse_jitbit_time(t["LastUpdated"]) >= lo]
        rows.sort(key=lambda t: t["IssueID"])
        return [{k: v for k, v in t.items() if k != "Body"} for t in rows[offset:offset + count]]

    async def ticket(self, ticket_id: int) -> dict:
        return dict(self.tickets_by_id.get(int(ticket_id), {}))

    async def user(self, username: str) -> dict:
        f = self.user_floor.get(username, 1)
        i = int(username[-2:]) if username[-2:].isdigit() else 0
        return {"Username": username, "Location": f"Floor {f} - {self.LOCS[i % len(self.LOCS)]}",
                "Department": self.LOCS[i % len(self.LOCS)], "CompanyName": "Demo", "IPAddress": None,
                "HostName": f"PC-{username.upper()}"}

    async def aclose(self):
        pass


def build(monitor, cfg, demo: bool) -> ServiceDesk:
    """The service desk for this configuration: demo tickets, the real Jitbit API, or off."""
    j = cfg.jitbit
    if demo:
        return ServiceDesk(monitor, j, DemoJitbit(monitor), demo=True)
    if j.enabled and j.token:
        client = JitbitClient(j.url, j.token, j.ca_bundle, float(j.timeout_seconds), int(j.max_requests_per_minute))
        return ServiceDesk(monitor, j, client)
    return ServiceDesk(monitor, j, None)
