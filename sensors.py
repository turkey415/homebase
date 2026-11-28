"""House temperature sensors: Shelly Gen2+ devices read directly over the LAN
(temperature:/humidity: components, e.g. a Plus add-on or an H&T that is awake),
plus Home Assistant temperature sensors when keys.json has ha_token
(covers battery H&Ts that sleep and can't be polled).
"""
import json
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from feeds import cached


def _get(url, headers=None, timeout=3):
    req = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read(2_000_000))


def _f(c):
    return None if c is None else round(c * 9 / 5 + 32, 1)


def _shelly(dev):
    host = dev["host"]
    try:
        st = _get(f"http://{host}/rpc/Shelly.GetStatus")
    except Exception as e:
        return [{"name": dev.get("name", host), "src": "shelly", "host": host, "up": False, "error": str(e)[:80]}]
    hums = [v.get("rh") for k, v in st.items() if k.startswith("humidity:")]
    temps = [(k, v) for k, v in st.items() if k.startswith("temperature:") and v.get("tC") is not None]
    volts = [v.get("xvoltage", v.get("voltage")) for k, v in st.items() if k.startswith("voltmeter:")]
    names = dev.get("names", {})
    out = []
    for i, (k, v) in enumerate(temps):
        out.append({"name": names.get(k) or (dev.get("name", host) + (f" {i + 1}" if len(temps) > 1 else "")),
                    "src": "shelly", "host": host, "up": True, "f": _f(v["tC"]), "c": round(v["tC"], 1),
                    "rh": hums[i] if i < len(hums) else None,
                    "v": volts[i] if i < len(volts) else None,
                    "battery": None if (st.get("devicepower:0") or {}).get("external", {}).get("present")
                    else (st.get("devicepower:0") or {}).get("battery", {}).get("percent")})
    if not out:
        out.append({"name": dev.get("name", host), "src": "shelly", "host": host, "up": True, "error": "no temperature probe"})
    return out


def _ha(cfg, token):
    base = cfg.get("url", "http://homeassistant.local:8123").rstrip("/")
    states = _get(f"{base}/api/states", {"Authorization": f"Bearer {token}"}, timeout=6)
    want, skip = set(cfg.get("entities") or []), set(cfg.get("exclude") or [])
    by_id = {s["entity_id"]: s for s in states}
    out = []
    for s in states:
        eid, a = s["entity_id"], s.get("attributes", {})
        if want:
            if eid not in want:
                continue
        elif not (eid.startswith("sensor.") and a.get("device_class") == "temperature") or eid in skip:
            continue
        try:
            t = float(s["state"])
        except (TypeError, ValueError):
            out.append({"name": a.get("friendly_name", eid), "src": "ha", "id": eid, "up": False, "error": s["state"]})
            continue
        c = (t - 32) * 5 / 9 if "F" in (a.get("unit_of_measurement") or "") else t
        stem = eid[len("sensor."):].rsplit("_temperature", 1)[0]
        hum = by_id.get(f"sensor.{stem}_humidity", {}).get("state")
        bat = by_id.get(f"sensor.{stem}_battery", {}).get("state")
        if by_id.get(f"binary_sensor.{stem}_external_power", {}).get("state") == "on":
            bat = None  # USB-powered H&T reports 0 % with no batteries in
        name = (cfg.get("names") or {}).get(eid) or a.get("friendly_name", eid)
        out.append({"name": name[:-12] if name.endswith(" Temperature") else name, "src": "ha", "id": eid, "up": True,
                    "f": _f(c), "c": round(c, 1), "rh": _num(hum), "battery": _num(bat), "t": s.get("last_updated")})
    return out


def _num(v):
    try:
        return round(float(v))
    except (TypeError, ValueError):
        return None


def read(cfg, keys):
    def fetch():
        devs = cfg.get("shelly", [])
        rows = []
        with ThreadPoolExecutor(8) as ex:
            for r in ex.map(_shelly, devs):
                rows += r
        res = {"sensors": rows, "ha": "off"}
        if keys.get("ha_token"):
            try:
                rows += _ha(cfg.get("homeassistant", {}), keys["ha_token"])
                res["ha"] = "ok"
            except Exception as e:
                res["ha"] = str(e)[:120]
        return res
    return cached("sensors", 25, fetch)
