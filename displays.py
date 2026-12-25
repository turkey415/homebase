"""Displays: the T-Display and CYD screens running TDisplay_Suite (t-display-progs 1.13.0+), switched over the LAN.

They are found by asking every address on the subnet for /api/state, remembered by MAC in the cache dir, and looked
for again every hour, or sooner when one stops answering at its old address. One not seen for a week is dropped.

settings.json: "displays": {"subnet": "10.2.1.0/24"}. Without it power.subnet is used; "" = don't look.
"""
import ipaddress
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

SUITE = "t-display-progs"
FRESH_S = 5            # the page may poll from several tabs
RESCAN_S = 3600
RETRY_S = 300          # rescan this soon while one is missing
FORGET_S = 7 * 86400
ACTIONS = {"app": "name", "key": "k", "bright": "v", "screen": "on", "name": "v", "restart": None}


def _ask(host, path, post=False, timeout=6.0):
    req = urllib.request.Request(f"http://{host}{path}", data=b"" if post else None,
                                 headers={"X-Display": "1"} if post else {}, method="POST" if post else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.loads(r.read(20_000))
    except urllib.error.HTTPError as e:
        try:
            why = json.loads(e.read(2000)).get("error")
        except (ValueError, AttributeError):
            why = None
        raise ValueError(f"display said: {why or e.code}") from None
    if not isinstance(d, dict) or d.get("suite") != SUITE or not d.get("mac"):
        raise ValueError("not a display")
    return d


class Displays:
    def __init__(self, cache_dir):
        self.file = cache_dir / "displays.json"
        self.lock = threading.Lock()
        self.reading = threading.Lock()    # a second reader waits for the first one's answers
        self.scanning = False
        self.scanned = self.read_at = 0
        try:
            self.devs = json.loads(self.file.read_text())     # mac -> {host, seen, state}
        except (OSError, ValueError):
            self.devs = {}

    def _keep(self, host, d):
        with self.lock:
            self.devs[d["mac"].lower()] = {"host": host, "seen": time.time(), "state": d}

    def _save(self):
        with self.lock:
            now = time.time()
            self.devs = {m: d for m, d in self.devs.items() if now - d["seen"] < FORGET_S}
            text = json.dumps(self.devs, indent=1)
            self.file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.file.with_suffix(".tmp")
            tmp.write_text(text)
            tmp.replace(self.file)

    def scan(self, subnet):
        def probe(ip):
            try:
                self._keep(ip, _ask(ip, "/api/state", timeout=3.0))
            except Exception:      # nothing there, or some other web server
                pass
        try:
            with ThreadPoolExecutor(64) as ex:
                list(ex.map(probe, [str(a) for a in ipaddress.ip_network(subnet, strict=False).hosts()]))
            self._save()
        finally:
            self.scanned, self.scanning = time.time(), False

    def _maybe_scan(self, subnet, missing):
        with self.lock:
            if not subnet or self.scanning or time.time() - self.scanned < (RETRY_S if missing else RESCAN_S):
                return
            self.scanning = True
        threading.Thread(target=self.scan, args=(subnet,), daemon=True).start()

    def _refresh(self, item):
        mac, d = item
        try:
            s = _ask(d["host"], "/api/state")
            if s["mac"].lower() == mac:      # else another display has this address now
                self._keep(d["host"], s)
        except Exception:
            pass

    def read(self, subnet):
        with self.reading:
            if time.time() - self.read_at >= FRESH_S:
                items = list(self.devs.items())
                if items:
                    with ThreadPoolExecutor(8) as ex:
                        list(ex.map(self._refresh, items))
                self.read_at = time.time()
        rows = [{**d["state"], "mac": m, "ip": d["host"], "seen": d["seen"], "up": time.time() - d["seen"] < 45}
                for m, d in list(self.devs.items())]
        self._maybe_scan(subnet, any(not r["up"] for r in rows))
        return {"displays": sorted(rows, key=lambda r: r["name"].lower()), "scanning": self.scanning}

    def screens(self, on):
        """Every display that answers, off or on at once. Returns the names of those that didn't do it."""
        def one(mac):
            try:
                self.act(mac, "screen", 1 if on else 0)
            except ValueError:
                return self.devs[mac]["state"]["name"]
        macs = [m for m, d in list(self.devs.items()) if "screen" in d["state"] and time.time() - d["seen"] < 45]
        with ThreadPoolExecutor(8) as ex:
            return [n for n in ex.map(one, macs) if n]

    def act(self, mac, action, value=None):
        """Send one change to a known display; returns its new state."""
        d = self.devs.get(str(mac).lower())
        if not d:
            raise ValueError("unknown display")
        if action not in ACTIONS:
            raise ValueError("bad action")
        arg = ACTIONS[action]
        q = f"?{arg}={urllib.parse.quote(str(value if value is not None else '')[:60])}" if arg else ""
        try:
            s = _ask(d["host"], f"/api/{action}{q}", post=True, timeout=12.0)   # it may be busy fetching something
        except OSError:
            raise ValueError(f"{d['state']['name']} is not answering") from None
        self._keep(d["host"], s)
        return {**s, "up": True}
