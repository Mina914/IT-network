"""Independent verification: is what NetMon shows really true?

For every switch the verifier takes its OWN fresh reading (a separate SNMP engine from
the poller, plus ping), compares it with what NetMon currently displays and alarms, and
reports every difference:

  * false alarm     - NetMon alarms on a port/switch that is actually fine
  * missed problem  - an important port or the switch is down, but NetMon shows it OK
  * state differs   - any other port whose shown state is not the real one
  * missed restart  - the switch restarted but NetMon still shows the old uptime
  * expected        - a change NetMon has seen and is still confirming (not an error)

A difference is only reported after a SECOND fresh reading agrees with the first (taken
`confirm_delay` seconds later), so a port that changes while we look is reported as
"changing", not as a NetMon mistake.

Read-only toward devices: only SNMP GET/GETBULK (ifAdminStatus, ifOperStatus, sysUpTime)
and ICMP echo.

External sources (e.g. Zabbix) can be compared later by adding an object with
`name` and `async def port_states(device) -> {port_name: (admin, oper)}` to
`Verifier.external`; nothing is configured by default and no data leaves the server.
"""
from __future__ import annotations

import asyncio
import logging
import time

from .monitor import _is_down, _is_up

log = logging.getLogger("netmon.verify")

KINDS = ("false_alarm", "missed_problem", "state_differs", "missed_restart")


class Verifier:
    def __init__(self, monitor, backend, pinger=None, confirm_delay: float = 5.0, concurrency: int = 4):
        self.monitor = monitor
        self.backend = backend          # its own backend instance: no cached state shared with the poller
        self.pinger = pinger
        self.confirm_delay = confirm_delay
        self.sem = asyncio.Semaphore(concurrency)
        self.results: dict[str, dict] = {}
        self.running = False
        self.last_run: float | None = None
        self.external: list = []        # e.g. a future read-only Zabbix source

    # ------------------------------------------------------------------ reading
    async def _read(self, dev) -> dict:
        res = await asyncio.wait_for(self.backend.poll_status(dev), timeout=30)
        return res

    async def _ping(self, dev) -> dict | None:
        if self.pinger is None:
            return None
        try:
            return await self.pinger.ping(dev)
        except Exception as e:                      # ping is extra evidence only
            log.info("verify ping %s: %s", dev.name, e)
            return None

    # ------------------------------------------------------------------ comparison
    def _shown(self, name: str) -> dict:
        """Snapshot of what NetMon shows right now for one switch."""
        st = self.monitor.devices[name]
        return {
            "reachable": st.reachable,
            "uptime": st.uptime,
            "last_status": st.last_status or st.last_poll,
            "ports": {p.ifindex: (p.name, p.alias, p.admin, p.oper) for p in st.ports.values()},
        }

    def _compare(self, name: str, shown: dict, fresh: dict, elapsed: float) -> tuple[list, int]:
        """-> (differences, number of items checked)"""
        m = self.monitor
        diffs, checked = [], 0
        dev = m.devices[name]
        link_ports = m._link_ports()
        for ifindex, (admin, oper) in fresh["status"].items():
            if ifindex not in shown["ports"] or "unknown" in (admin, oper):
                continue
            checked += 1
            pname, alias, s_admin, s_oper = shown["ports"][ifindex]
            if (s_admin, s_oper) == (admin, oper):
                continue
            p = dev.ports.get(ifindex)
            label = f"{pname} ({alias})" if alias else pname
            pending = m._pending.get(f"{name}|{ifindex}")
            if pending and (pending["admin"], pending["oper"]) == (admin, oper):
                kind = "expected"
            else:
                alarmed = m.port_alarmed(name, pname)
                important = p is not None and m._is_critical(dev, p, link_ports, use_all=False)
                if alarmed and admin == "up" and _is_up(oper):
                    kind = "false_alarm"
                elif admin == "up" and _is_down(oper) and important and not alarmed:
                    kind = "missed_problem"
                else:
                    kind = "state_differs"
            diffs.append({"kind": kind, "port": pname, "item": f"{label}",
                          "shown": _state(s_admin, s_oper), "actual": _state(admin, oper)})
        checked += 1
        up = fresh.get("uptime")
        if up is not None and shown["uptime"] and up + elapsed + 120 < shown["uptime"]:
            diffs.append({"kind": "missed_restart", "port": None, "item": "Uptime",
                          "shown": f"{shown['uptime']} s", "actual": f"{up} s"})
        return diffs, checked

    async def verify_device(self, dev) -> dict:
        name = dev.name
        started = time.time()
        shown = self._shown(name)
        alarm = self.monitor.active.get(f"{name}|*")
        ping = await self._ping(dev)
        result = {"device": name, "host": dev.host, "ts": started, "ping": ping, "snmp_ok": False,
                  "checked": 0, "differences": [], "changing": [], "error": ""}
        try:
            first = await self._read(dev)
        except Exception as e:
            result["error"] = str(e) or e.__class__.__name__
            result["checked"] = 1
            if self.monitor.devices[name].source == "ssh":
                return self._done(result)       # NetMon already says SNMP is down and reads over SSH
            # NetMon shows it reachable, but we cannot read it either
            if shown["reachable"] is True and not alarm:
                try:                                       # one retry before calling it a miss
                    await asyncio.sleep(self.confirm_delay)
                    first = await self._read(dev)
                except Exception:
                    result["differences"].append({
                        "kind": "missed_problem", "port": None, "item": "SNMP availability",
                        "shown": "reachable", "actual": "no SNMP answer"
                        + (" and no ping" if ping and ping["loss"] >= 100 else "")})
                    return self._done(result)
                result["error"] = ""
            else:
                return self._done(result)       # NetMon already says unreachable: agrees
        result["snmp_ok"] = True
        if shown["reachable"] is False and alarm:
            result["checked"] += 1
            result["differences"].append({"kind": "false_alarm", "port": None, "item": "SNMP availability",
                                          "shown": "unreachable", "actual": "answers SNMP"})
        diffs, checked = self._compare(name, shown, first, time.time() - started)
        result["checked"] += checked
        real = [d for d in diffs if d["kind"] != "expected"]
        if real:
            # confirm with a second fresh reading before blaming NetMon
            await asyncio.sleep(self.confirm_delay)
            try:
                second = await self._read(dev)
            except Exception as e:
                result["error"] = f"second reading failed: {e}"
                second = None
            confirmed = []
            for d in diffs:
                if d["kind"] == "expected" or d["port"] is None:
                    confirmed.append(d)
                    continue
                again = _port_state(second, self.monitor.devices[name], d["port"]) if second else None
                if again == d["actual"]:
                    confirmed.append(d)
                else:
                    result["changing"].append({**d, "actual": f"{d['actual']} → {again or '?'}"})
            diffs = confirmed
        result["differences"].extend(diffs)
        for src in self.external:
            await self._compare_external(src, dev, result)
        return self._done(result)

    async def _compare_external(self, src, dev, result):
        """Hook for a future read-only external source (e.g. Zabbix)."""
        try:
            states = await src.port_states(dev)
        except Exception as e:
            result.setdefault("external", {})[src.name] = {"error": str(e)}
            return
        st = self.monitor.devices[dev.name]
        diff = [p.name for p in st.ports.values() if p.name in states and states[p.name] != (p.admin, p.oper)]
        result.setdefault("external", {})[src.name] = {"checked": len(states), "differs": diff}

    def _done(self, result: dict) -> dict:
        result["duration"] = round(time.time() - result["ts"], 2)
        bad = [d for d in result["differences"] if d["kind"] != "expected"]
        result["ok"] = not bad
        self.results[result["device"]] = result
        for d in bad:
            self.monitor._event("warning", result["device"], d["port"],
                                f"Verify: {d['kind'].replace('_', ' ')} on {result['device']} {d['item']}: "
                                f"NetMon shows {d['shown']}, switch says {d['actual']}")
            if d["port"]:
                self.monitor.poll_request(result["device"])     # let NetMon correct itself now
        return result

    # ------------------------------------------------------------------ runs
    async def run(self, names: list[str] | None = None) -> dict:
        if self.running:
            return self.summary()
        self.running = True
        try:
            devs = [d.cfg for d in self.monitor.devices.values() if not names or d.cfg.name in names]

            async def one(dev):
                async with self.sem:
                    try:
                        await self.verify_device(dev)
                    except Exception as e:                       # never let one switch stop the run
                        log.warning("verify %s failed: %s", dev.name, e)
            await asyncio.gather(*(one(d) for d in devs))
            self.last_run = time.time()
        finally:
            self.running = False
        return self.summary()

    async def loop(self, interval: int, first_delay: float = 120):
        await asyncio.sleep(first_delay)
        while True:
            try:
                await self.run()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("verify run failed: %s", e)
            await asyncio.sleep(interval)

    def summary(self) -> dict:
        rows = list(self.results.values())
        checked = sum(r["checked"] for r in rows)
        bad = [d for r in rows for d in r["differences"] if d["kind"] != "expected"]
        counts = {k: sum(1 for d in bad if d["kind"] == k) for k in KINDS}
        return {
            "running": self.running,
            "last_run": self.last_run,
            "switches": len(rows),
            "checked": checked,
            "differences": len(bad),
            "counts": counts,
            "accuracy": round(100 * (checked - len(bad)) / checked, 2) if checked else None,
            "results": sorted(rows, key=lambda r: (r["ok"], r["device"])),
        }


def _state(admin: str, oper: str) -> str:
    return "admin down" if admin != "up" else oper


def _port_state(fresh: dict, st, port_name: str) -> str | None:
    p = st.port_by_name(port_name)
    if p is None or p.ifindex not in fresh["status"]:
        return None
    return _state(*fresh["status"][p.ifindex])
