"""UPS: read a NUT (Network UPS Tools) server for battery state, and upsmon's journal for past outages.

settings.ups = {"name": "goldenmate", "host": "127.0.0.1", "port": 3493}. Without a reachable upsd the page hides the strip.
Some UPSes (the Goldenmate) report a placeholder runtime while on line power, so the last runtime seen on battery is
remembered in the cache dir and shown as the estimate instead.
"""
import json
import re
import socket
import subprocess
import time

from feeds import cached

PLACEHOLDER_S = 86400       # a runtime longer than a day is the "on line" placeholder, not an estimate


def _nut_vars(host, port, name, timeout=2.0):
    out = {}
    with socket.create_connection((host, port), timeout=timeout) as s:
        s.sendall(f"LIST VAR {name}\n".encode())
        buf = b""
        while b"END LIST VAR" not in buf and b"ERR " not in buf:
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
        try:
            s.sendall(b"LOGOUT\n")
        except OSError:
            pass
    text = buf.decode(errors="replace")
    if text.startswith("ERR"):
        raise RuntimeError(text.strip())
    for m in re.finditer(r'^VAR \S+ (\S+) "(.*)"$', text, re.M):
        out[m.group(1)] = m.group(2)
    return out


def _outages(name, days=30):
    """[{start, end, s}] from upsmon's 'on battery' / 'on line power' journal lines, newest first."""
    try:
        r = subprocess.run(["journalctl", "-u", "nut-monitor", "--since", f"-{days}d", "-o", "json", "--no-pager",
                            "--output-fields=MESSAGE,__REALTIME_TIMESTAMP"],
                           capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return []
    events = []
    for line in r.stdout.splitlines():
        try:
            j = json.loads(line)
        except ValueError:
            continue
        msg = j.get("MESSAGE")
        if not isinstance(msg, str) or f"UPS {name}" not in msg:
            continue
        t = int(j["__REALTIME_TIMESTAMP"]) / 1e6
        if msg.endswith("on battery"):
            events.append(("ob", t))
        elif msg.endswith("on line power"):
            events.append(("ol", t))
    out, start = [], None
    for kind, t in events:
        if kind == "ob" and start is None:
            start = t
        elif kind == "ol" and start is not None:
            out.append({"start": round(start), "end": round(t), "s": round(t - start)})
            start = None
    if start is not None:
        out.append({"start": round(start), "end": None, "s": round(time.time() - start)})
    return out[::-1]


class Ups:
    def __init__(self, cache_dir):
        self.file = cache_dir / "ups_last.json"
        try:
            self.last = json.loads(self.file.read_text())     # {"runtime": s, "charge": %, "t": when seen on battery}
        except (OSError, ValueError):
            self.last = {}

    def read(self, cfg):
        def fetch():
            name = cfg.get("name", "goldenmate")
            host, port = cfg.get("host", "127.0.0.1"), int(cfg.get("port", 3493))
            try:
                v = _nut_vars(host, port, name)
            except (OSError, RuntimeError) as e:
                return {"ok": False, "error": str(e)}
            num = lambda k: float(v[k]) if re.fullmatch(r"-?[\d.]+", v.get(k, "")) else None
            status = v.get("ups.status", "").split()
            rt = num("battery.runtime")
            on_batt = "OB" in status
            if on_batt and rt is not None and rt < PLACEHOLDER_S:
                self.last = {"runtime": rt, "charge": num("battery.charge"), "t": round(time.time())}
                try:
                    self.file.parent.mkdir(parents=True, exist_ok=True)
                    self.file.write_text(json.dumps(self.last))
                except OSError:
                    pass
            return {
                "ok": True, "name": name, "status": status, "on_batt": on_batt, "low": "LB" in status,
                "charging": "CHRG" in status, "charge": num("battery.charge"),
                "runtime": rt if rt is not None and rt < PLACEHOLDER_S else None,
                "last_batt": self.last or None,
                "charge_low": num("battery.charge.low"), "runtime_low": num("battery.runtime.low"),
                "model": " ".join(x for x in (v.get("device.mfr"), v.get("device.model")) if x and x != "-BMS-") or v.get("ups.model"),
                "type": v.get("battery.type"), "load": num("ups.load"), "in_v": num("input.voltage"),
                "outages": _outages(name),
            }
        return cached("ups", 4, fetch)
