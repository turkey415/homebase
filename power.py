"""Power: every Shelly on the LAN that measures current (plugs, 1PM relays), read directly over HTTP.

Shellys are found by asking every address on the subnet for /shelly (several don't announce themselves over mDNS),
remembered by MAC in the cache dir, and looked for again every hour or when one stops answering at its old address.
Names come from the device itself (Sys config device.name); renaming from the page writes the name onto the device,
so Home Assistant, the Shelly app on the LAN and Deep Network Analysis see it too.
"""
import ipaddress
import json
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from feeds import cached

MODELS = {"PlugUS": "Plug US", "PlugUSG4": "Plug G4", "Mini1PMG3": "Mini 1PM", "Plus1PM": "Plus 1PM", "Pro1PM": "Pro 1PM",
          "Plus1": "Plus 1", "Pro4PM": "Pro 4PM", "Plus2PM": "Plus 2PM", "Pro2PM": "Pro 2PM", "PlugS": "Plug S", "PlusPlugS": "Plus Plug S"}

_lock = threading.Lock()
_scan = {"t": 0, "running": False}


def _get(url, timeout=3.0, data=None):
    req = urllib.request.Request(url, data=json.dumps(data).encode() if data is not None else None,
                                 headers={"Content-Type": "application/json"} if data is not None else {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read(2_000_000))


class Power:
    HIST_KEEP_S = 7 * 86400

    def __init__(self, cache_dir):
        self.file = cache_dir / "shellys.json"
        self.hfile = cache_dir / "power_hist.json"
        try:
            self.hist = json.loads(self.hfile.read_text())      # [[t, house V, total A], ...] once a minute
        except (OSError, ValueError):
            self.hist = []
        try:
            self.devs = json.loads(self.file.read_text())     # mac -> {host, gen, app, model, id}
        except (OSError, ValueError):
            self.devs = {}

    def _save(self):
        self.file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.devs, indent=1))
        tmp.replace(self.file)

    # ---------- finding them ----------
    def scan(self, subnet):
        with _lock:
            if _scan["running"]:
                return
            _scan["running"] = True

        def probe(ip):
            try:
                d = _get(f"http://{ip}/shelly", timeout=1.5)
            except Exception:
                return None
            mac = (d.get("mac") or "").lower()
            if not mac or not (d.get("gen") or d.get("type")):
                return None
            mac = ":".join(mac.replace(":", "")[i:i + 2] for i in range(0, 12, 2))
            return mac, {"host": ip, "gen": d.get("gen") or 1, "app": d.get("app") or d.get("type"), "model": d.get("model"), "id": d.get("id")}

        try:
            ips = [str(a) for a in ipaddress.ip_network(subnet, strict=False).hosts()]
            with ThreadPoolExecutor(64) as ex:
                found = [r for r in ex.map(probe, ips) if r]
            with _lock:
                for mac, info in found:
                    self.devs[mac] = info
                self._save()
        finally:
            with _lock:
                _scan.update(running=False, t=time.time())

    def _maybe_scan(self, cfg, force=False):
        subnet = cfg.get("subnet", "10.2.1.0/24")   # "" = don't look for Shellys at all
        if subnet and (force or time.time() - _scan["t"] > cfg.get("rescan_s", 3600)):
            threading.Thread(target=self.scan, args=(subnet,), daemon=True).start()

    # ---------- reading them ----------
    def _read_one(self, mac, d):
        host, gen = d["host"], d.get("gen", 1)
        model = MODELS.get(d.get("app"), d.get("app") or "Shelly")
        base = {"mac": mac, "host": host, "model": model, "gen": gen}
        try:
            if gen >= 2:
                st = _get(f"http://{host}/rpc/Shelly.GetStatus")
                name = (_get(f"http://{host}/rpc/Sys.GetConfig").get("device") or {}).get("name")
                chans = [(k, v) for k, v in st.items() if k.split(":")[0] in ("switch", "pm1", "cover") and ("current" in v or "apower" in v)]
                rows = []
                for k, v in chans:
                    rows.append({**base, "ch": k, "on": v.get("output"), "a": v.get("current"), "w": v.get("apower"), "v": v.get("voltage"),
                                 "kwh": round(v["aenergy"]["total"] / 1000, 2) if (v.get("aenergy") or {}).get("total") is not None else None})
            else:
                st = _get(f"http://{host}/status")
                name = (_get(f"http://{host}/settings").get("name"))
                rows = []
                for i, m in enumerate(st.get("meters") or []):
                    relay = (st.get("relays") or [{}])[i] if i < len(st.get("relays") or []) else {}
                    rows.append({**base, "ch": f"meter:{i}", "on": relay.get("ison"), "a": None, "w": m.get("power"), "v": None,
                                 "kwh": round(m.get("total", 0) / 60000, 2)})
            # a device with several channels gets "name 1", "name 2"
            for i, r in enumerate(rows):
                r["named"] = bool(name)
                r["name"] = (name or f"{model} {mac.replace(':', '')[-4:].upper()}") + (f" {i + 1}" if len(rows) > 1 else "")
                r["up"] = True
            return rows, True
        except Exception as e:
            return [{**base, "up": False, "error": str(e)[:80], "name": mac}], False

    def cloud(self, keys):
        """Names and rooms from Shelly Cloud (keys.json shelly_cloud_key + shelly_cloud_server), refreshed every 6 hours.
        Used for a device that has no name stored on itself, and for its room."""
        if not keys.get("shelly_cloud_key") or not keys.get("shelly_cloud_server"):
            return {}

        def fetch():
            req = urllib.request.Request(keys["shelly_cloud_server"].rstrip("/") + "/interface/device/get_all_lists",
                                         data=urllib.parse.urlencode({"auth_key": keys["shelly_cloud_key"]}).encode())
            with urllib.request.urlopen(req, timeout=15) as r:
                d = json.loads(r.read())["data"]
            rooms = {str(k): v.get("name") for k, v in (d.get("rooms") or {}).items()}
            out = {}
            for did, v in (d.get("devices") or {}).items():
                mac, _, ch = did.partition("_")
                if len(mac) != 12:
                    continue
                mac = ":".join(mac[i:i + 2] for i in range(0, 12, 2)).lower()
                out.setdefault(mac, {})[int(ch or 0)] = {"name": v.get("name"), "room": rooms.get(str(v.get("room_id")))}
            return {"devices": out}
        return cached("shelly-cloud", 6 * 3600, fetch).get("devices", {})

    def read(self, cfg, keys=None):
        def fetch():
            try:
                cl = self.cloud(keys or {})
            except Exception:
                cl = {}
            self._maybe_scan(cfg)
            with _lock:
                devs = dict(self.devs)
            rows, lost = [], False
            with ThreadPoolExecutor(16) as ex:
                for r, ok in ex.map(lambda kv: self._read_one(*kv), devs.items()):
                    for i, x in enumerate(r):
                        c = (cl.get(x["mac"]) or {}).get(i) or (cl.get(x["mac"]) or {}).get(0) or {}
                        x["room"] = c.get("room")
                        if not x.get("named") and c.get("name"):
                            x["name"], x["named"], x["cloud_name"] = c["name"], True, True
                    rows += r
                    lost |= not ok
            if lost and time.time() - _scan["t"] > 300:     # one moved to another IP (or is unplugged): look again
                self._maybe_scan(cfg, force=True)
            meters = [r for r in rows if r.get("up") and (r.get("a") is not None or r.get("w") is not None)]
            down = [r for r in rows if not r.get("up")]
            # house voltage: the middle reading; a plug far from it (or reading 0) has a meter worth checking
            vs = sorted(r["v"] for r in meters if r.get("v"))
            house_v = vs[len(vs) // 2] if vs else None
            for r in meters:
                if house_v and r.get("v") is not None and abs(r["v"] - house_v) > 6:
                    r["v_odd"] = True
            meters.sort(key=lambda r: -(r.get("a") or 0))
            # a meter plugged into another meter (settings.power.fed_by: child mac -> parent mac) is already inside the parent's
            # reading, so it is shown under the parent and left out of the totals. If the parent isn't answering, it counts alone.
            fed_by = {str(k).lower(): str(v).lower() for k, v in (cfg.get("fed_by") or {}).items()}
            live = {r["mac"] for r in meters}
            for r in meters:
                p = fed_by.get(r["mac"])
                if p and p != r["mac"] and p in live:
                    r["fed_by"] = p
            top = [r for r in meters if not r.get("fed_by")]
            return {"meters": meters, "down": down, "house_v": house_v, "total_a": round(sum(r.get("a") or 0 for r in top), 2),
                    "total_w": round(sum(max(0, r.get("w") or 0) for r in top)), "scanning": _scan["running"], "scanned": _scan["t"],
                    "off": not cfg.get("subnet", "10.2.1.0/24")}
        return cached("power", 10, fetch)

    # ---------- history: sampled once a minute whether or not the page is open ----------
    def start(self, cfg_fn, keys_fn):
        def loop():
            n = 0
            while True:
                try:
                    from feeds import _cache, _lock as flock
                    with flock:
                        _cache.pop("power", None)            # a fresh reading, not the 10 s cached one
                    r = self.read(cfg_fn(), keys_fn())
                    if r.get("house_v") is not None:
                        now = time.time()
                        with _lock:
                            self.hist.append([round(now), r["house_v"], r["total_a"]])
                            self.hist = [h for h in self.hist if h[0] > now - self.HIST_KEEP_S]
                        n += 1
                        if n % 10 == 1:
                            self.hfile.parent.mkdir(parents=True, exist_ok=True)
                            tmp = self.hfile.with_suffix(".tmp")
                            with _lock:
                                tmp.write_text(json.dumps(self.hist))
                            tmp.replace(self.hfile)
                except Exception as e:
                    print(f"power sample: {e}", flush=True)
                time.sleep(60)
        threading.Thread(target=loop, daemon=True, name="power-hist").start()

    def history(self, hours=24, bucket_s=600):
        """[[bucket start, min V, avg V, max V, avg A], ...] for the last `hours`."""
        since = time.time() - hours * 3600
        out = {}
        with _lock:
            rows = [h for h in self.hist if h[0] >= since]
        for t, v, a in rows:
            out.setdefault(int(t // bucket_s * bucket_s), []).append((v, a))
        return [[b, round(min(x[0] for x in xs), 1), round(sum(x[0] for x in xs) / len(xs), 1), round(max(x[0] for x in xs), 1),
                 round(sum(x[1] for x in xs) / len(xs), 2)] for b, xs in sorted(out.items())]

    def set_parent(self, mac, parent, conf_file):
        """Record that `mac` is plugged into the meter `parent` (None = into the wall). Saved in settings.json power.fed_by."""
        mac, parent = mac.lower(), (parent or "").lower() or None
        if mac not in self.devs or (parent and (parent not in self.devs or parent == mac)):
            raise KeyError(mac)
        data = json.loads(conf_file.read_text()) if conf_file.exists() else {}
        fb = data.setdefault("power", {}).setdefault("fed_by", {})
        # no loops: walking up from the new parent must not reach this meter
        p = parent
        while p:
            if p == mac:
                raise ValueError("that would make a loop")
            p = fb.get(p)
        if parent:
            fb[mac] = parent
        else:
            fb.pop(mac, None)
        tmp = conf_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2) + "\n")
        tmp.replace(conf_file)
        from feeds import _cache, _lock as flock
        with flock:
            _cache.pop("power", None)

    def rename(self, mac, name):
        with _lock:
            d = self.devs.get(mac)
        if not d:
            raise KeyError(mac)
        name = str(name or "").strip()[:60] or None
        if d.get("gen", 1) >= 2:
            _get(f"http://{d['host']}/rpc/Sys.SetConfig", data={"config": {"device": {"name": name}}})
        else:
            _get(f"http://{d['host']}/settings?name={urllib.request.quote(name or '')}")
        from feeds import _cache, _lock as flock
        with flock:
            _cache.pop("power", None)
