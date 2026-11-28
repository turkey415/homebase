"""Smart locks: Wi-Fi signal from Deep Network Analysis (the WLC's RSSI/SNR for
the lock's MAC, plus the best AP that hears it) and battery + lock state from
Home Assistant when keys.json has ha_token and the lock has an "ha" entity.

settings.json:
  "locks": {"dna": "http://127.0.0.1:8780",
            "devices": [{"name": "Front door", "mac": "34:10:f4:..", "ha": "lock.front_door"}]}
Battery is read from sensor.<object id>_battery (Home Assistant's Schlage naming).
"""
import json
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from feeds import cached


def _get(url, headers=None, timeout=4):
    req = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read(4_000_000))


def _signal(base, mac):
    try:
        h = _get(f"{base}/api/host/{mac}")
    except Exception as e:
        return {"dna_error": str(e)[:80]}
    h = h.get("host", h)
    w = h.get("wifi") or h.get("wifi_last") or {}
    heard = sorted(w.get("heard") or [], key=lambda x: x.get("rssi") or -200, reverse=True)
    best = heard[0] if heard else None
    return {"ip": h.get("ip"), "online": bool(h.get("online")), "last": h.get("last"),
            "rssi": w.get("rssi", h.get("rssi")), "snr": w.get("snr"), "ap": w.get("ap", h.get("ap")),
            "band": w.get("band"), "ssid": w.get("ssid", h.get("ssid")),
            "best_ap": best.get("ap") if best else None, "best_rssi": best.get("rssi") if best else None,
            "hist": [r for _, r in (h.get("rssi_hist") or [])][-120:]}


def _num(v):
    try:
        return round(float(v))
    except (TypeError, ValueError):
        return None


def _ha(devs, token, url):
    want = [d["ha"] for d in devs if d.get("ha")]
    if not want or not token:
        return {}, "off" if not token else "no ha entities set"
    try:
        states = {s["entity_id"]: s for s in _get(f"{url.rstrip('/')}/api/states",
                                                  {"Authorization": f"Bearer {token}"}, timeout=6)}
    except Exception as e:
        return {}, str(e)[:120]
    out = {}
    for eid in want:
        obj = eid.split(".", 1)[-1]
        lock = states.get(eid, {})
        bat = states.get(f"sensor.{obj}_battery", {})
        out[eid] = {"state": lock.get("state"), "battery": _num(bat.get("state")),
                    "jammed": lock.get("state") == "jammed"}
    return out, "ok"


def read(cfg, ha_token=None, ha_url="http://homeassistant.local:8123"):
    def fetch():
        devs = cfg.get("devices", [])
        base = cfg.get("dna", "http://127.0.0.1:8780").rstrip("/")
        with ThreadPoolExecutor(4) as ex:
            sig = list(ex.map(lambda d: _signal(base, d["mac"]), devs))
        ha, ha_status = _ha(devs, ha_token, ha_url)
        rows = []
        for d, s in zip(devs, sig):
            rows.append({"name": d.get("name") or d["mac"], "mac": d["mac"], **s, **ha.get(d.get("ha"), {})})
        return {"locks": rows, "ha": ha_status}
    return cached("locks", 20, fetch)
