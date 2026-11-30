"""ICMP availability check (like Zabbix icmpping / icmppingloss / icmppingsec).

Uses the operating system's own `ping` command, so NetMon needs no raw-socket
privilege. Read-only: it only sends echo requests to the switch management IP.
Arguments are passed as a list (never through a shell).
"""
from __future__ import annotations

import asyncio
import re
import shutil
import sys

# one reply line: Linux "64 bytes from 10.0.0.1: icmp_seq=1 ttl=255 time=0.42 ms"
#                 Windows "Reply from 10.0.0.1: bytes=32 time<1ms TTL=255" (any language: TTL= stays)
_REPLY = re.compile(r"ttl[=:]\s*\d+", re.I)
_TIME = re.compile(r"[=<]\s*(\d+(?:[.,]\d+)?)\s*ms", re.I)


class PingError(Exception):
    pass


def ping_command(host: str, count: int, timeout: float, windows: bool | None = None) -> list[str]:
    if not host or host.startswith("-") or any(c.isspace() for c in host):
        raise PingError(f"invalid host {host!r}")
    windows = sys.platform.startswith("win") if windows is None else windows
    if windows:
        return ["ping", "-n", str(count), "-w", str(int(timeout * 1000)), host]
    return ["ping", "-n", "-c", str(count), "-W", str(max(1, round(timeout))), "-i", "0.2", host]


def parse_ping(output: str, count: int) -> dict:
    """-> {"loss": percent 0..100, "rtt": average ms or None, "sent", "received"}"""
    times = []
    received = 0
    for line in output.splitlines():
        if not _REPLY.search(line):
            continue
        received += 1
        m = _TIME.search(line)
        if m:
            times.append(float(m.group(1).replace(",", ".")))
    received = min(received, count)
    return {"sent": count, "received": received,
            "loss": round(100 * (count - received) / count, 1) if count else 100.0,
            "rtt": round(sum(times) / len(times), 2) if times else None}


class Pinger:
    def __init__(self, count: int = 3, timeout: float = 1.0):
        self.count = count
        self.timeout = timeout
        self.available = shutil.which("ping") is not None

    async def ping(self, dev) -> dict:
        if not self.available:
            raise PingError("the 'ping' command is not installed on this server")
        cmd = ping_command(dev.host, self.count, self.timeout)
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=self.count * (self.timeout + 1) + 5)
        except asyncio.TimeoutError:
            proc.kill()
            raise PingError("ping did not finish")
        return parse_ping(out.decode("utf-8", "replace"), self.count)
