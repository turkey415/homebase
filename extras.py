"""Weather (NWS), Star Citizen (RSI status, local build, last CSR session, Game.log),
package tracking links, and the TV backlight (WLED + HyperHDR) quick actions.
"""
import json
import os
import re
import subprocess
import time
import urllib.request
from pathlib import Path

from feeds import UA, cached


def _json(url, accept="application/json", data=None, timeout=15):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept,
                                               **({"Content-Type": "application/json"} if data else {})},
                                 data=json.dumps(data).encode() if data else None)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read(4_000_000))


# ---------- weather (api.weather.gov, US only, no key) ----------

def _c_to_f(c):
    return None if c is None else round(c * 9 / 5 + 32)


def _kmh_to_mph(k):
    return None if k is None else round(k / 1.609)


def _compass(deg):
    if deg is None:
        return ""
    return ["N", "NE", "E", "SE", "S", "SW", "W", "NW"][round(deg / 45) % 8]


def weather(loc):
    if not loc:
        return {"error": "set alerts.zip in settings"}
    key = f"{loc['lat']:.4f},{loc['lon']:.4f}"
    pt = cached("wxpt:" + key, 86400, lambda: _json(f"https://api.weather.gov/points/{key}", "application/geo+json")["properties"])
    if "error" in pt:
        return pt

    def fetch():
        hourly = _json(pt["forecastHourly"], "application/geo+json")["properties"]["periods"]
        daily = _json(pt["forecast"], "application/geo+json")["properties"]["periods"]
        now = {}
        try:
            st = _json(pt["observationStations"], "application/geo+json")["features"][0]["properties"]["stationIdentifier"]
            o = _json(f"https://api.weather.gov/stations/{st}/observations/latest", "application/geo+json")["properties"]
            v = lambda k: (o.get(k) or {}).get("value")
            now = {"temp": _c_to_f(v("temperature")), "text": o.get("textDescription"), "humidity": round(v("relativeHumidity") or 0) or None,
                   "wind": _kmh_to_mph(v("windSpeed")), "gust": _kmh_to_mph(v("windGust")), "dir": _compass(v("windDirection")),
                   "feels": _c_to_f(v("heatIndex") if v("heatIndex") is not None else v("windChill")),
                   "station": st, "t": o.get("timestamp")}
        except Exception:
            pass
        if now.get("temp") is None and hourly:   # station offline: use the forecast for this hour
            h = hourly[0]
            now = {"temp": h["temperature"], "text": h["shortForecast"], "wind": None, "dir": "", "forecast_only": True}
        hours = [{"t": h["startTime"], "temp": h["temperature"], "text": h["shortForecast"],
                  "pop": (h.get("probabilityOfPrecipitation") or {}).get("value") or 0, "icon": h.get("icon")} for h in hourly[:12]]
        days = [{"name": d["name"], "temp": d["temperature"], "day": d["isDaytime"], "text": d["shortForecast"],
                 "pop": (d.get("probabilityOfPrecipitation") or {}).get("value") or 0, "icon": d.get("icon")} for d in daily[:6]]
        radar = pt.get("radarStation") or ""
        return {"now": now, "hours": hours, "days": days, "place": loc.get("place"),
                "radar": radar, "radar_gif": f"https://radar.weather.gov/ridge/standard/{radar}_loop.gif" if radar else "",
                "radar_url": f"https://radar.weather.gov/station/{radar.lower()}/standard" if radar else "https://radar.weather.gov/",
                "t": time.time()}

    return cached("wx:" + key, 600, fetch)


# ---------- Star Citizen ----------

PATCH_NOTES = "https://robertsspaceindustries.com/spectrum/community/SC/forum/190048"


def _build(game_dir):
    out = {}
    for branch in ("LIVE", "PTU", "EPTU", "TECH-PREVIEW"):
        f = Path(game_dir) / branch / "build_manifest.id"
        try:
            d = json.loads(f.read_text())["Data"]
        except (OSError, ValueError, KeyError):
            continue
        log = Path(game_dir) / branch / "Game.log"
        out[branch] = {"version": d.get("Version"), "branch": d.get("Branch"), "date": d.get("BuildDateStamp"),
                       "log_t": log.stat().st_mtime if log.exists() else None}
    return out


def _last_session(archive):
    try:
        sessions = json.loads(Path(archive).read_text()).get("sessions", [])
    except (OSError, ValueError):
        return None
    real = [s for s in sessions if (s.get("dur") or 0) >= 300] or sessions   # skip menu-only blips
    if not real:
        return None
    s = max(real, key=lambda x: x.get("start", ""))
    return {"start": s.get("start"), "dur": s.get("dur"), "systems": s.get("systems") or [],
            "places": len(s.get("places") or []), "deaths": s.get("deaths", 0), "qt": s.get("qt", 0),
            "spend": s.get("spend") or 0, "haul_scu": s.get("haul_scu") or 0,
            "contracts": len(s.get("contracts_done") or {}), "crash": bool(s.get("crash")), "build": s.get("build")}


def star_citizen(cfg):
    game = os.path.expanduser(cfg.get("game_dir", ""))
    status = cached("rsi", 300, lambda: (lambda d: {"summary": d.get("summaryStatus"),
                                                     "systems": [{"name": s["name"], "status": s["status"]} for s in d.get("systems", [])]})(
        _json("https://status.robertsspaceindustries.com/index.json")))
    return {"status": status, "builds": _build(game) if game else {},
            "session": _last_session(os.path.expanduser(cfg.get("csr_archive", ""))) if cfg.get("csr_archive") else None,
            "patch_notes": PATCH_NOTES, "status_url": "https://status.robertsspaceindustries.com/"}


def game_log(cfg, lines=150):
    f = Path(os.path.expanduser(cfg.get("game_dir", ""))) / "LIVE" / "Game.log"
    try:
        with open(f, "rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - 200_000))
            text = fh.read().decode("utf-8", "replace")
    except OSError as e:
        return f"no Game.log: {e}"
    return "\n".join(text.splitlines()[-lines:])


# ---------- package tracking ----------
# No free carrier API works without signing up for keys, so this detects the carrier
# from the number and links to its tracking page.

CARRIERS = [
    ("UPS", r"^1Z[0-9A-Z]{16}$", "https://www.ups.com/track?tracknum={n}"),
    ("Amazon", r"^TBA\d{9,15}$", "https://track.amazon.com/tracking/{n}"),
    ("USPS", r"^(9[1-5]\d{18,24}|[A-Z]{2}\d{9}US|82\d{8})$", "https://tools.usps.com/go/TrackConfirmAction?tLabels={n}"),
    ("FedEx", r"^(\d{12}|\d{15}|\d{20}|\d{22})$", "https://www.fedex.com/fedextrack/?trknbr={n}"),
    ("DHL", r"^(\d{10}|JD\d{18}|GM\d{16,18})$", "https://www.dhl.com/us-en/home/tracking/tracking-express.html?tracking-id={n}"),
]


def carrier(number):
    n = re.sub(r"\s+", "", number).upper()
    for name, pat, url in CARRIERS:
        if re.match(pat, n):
            return name, url.format(n=n)
    return "Unknown", f"https://parcelsapp.com/en/tracking/{n}"


def clean_packages(rows):
    out = []
    for r in rows[:50]:
        num = re.sub(r"\s+", "", str(r.get("number", ""))).upper()[:40]
        if not re.match(r"^[A-Z0-9]{6,40}$", num):
            continue
        name, url = carrier(num)
        out.append({"number": num, "label": str(r.get("label", ""))[:60], "carrier": name, "url": url,
                    "added": r.get("added") or time.time(), "delivered": bool(r.get("delivered"))})
    return out


# ---------- TV backlight ----------

def _wled(host, data=None):
    return _json(f"http://{host}/json/{'state' if data else 'si'}", data=data, timeout=3)


def _svc(action, unit):
    r = subprocess.run(["systemctl", "--user", action, unit], capture_output=True, text=True, timeout=20)
    return r.stdout.strip() if action == "is-active" else r.returncode == 0


def backlight(cfg):
    host, unit = cfg.get("wled"), cfg.get("service", "hyperhdr.service")
    if not host:
        return {"configured": False}
    res = {"configured": True, "host": host, "service": unit, "sync": _svc("is-active", unit) == "active"}
    try:
        d = _wled(host)
        st, info = d["state"], d["info"]
        res.update({"up": True, "on": st.get("on"), "bri": st.get("bri"), "live": info.get("live"),
                    "live_from": info.get("lip"), "name": info.get("name")})
    except Exception as e:
        res.update({"up": False, "error": str(e)[:120]})
    return res


def backlight_action(cfg, action, value=None):
    host, unit = cfg["wled"], cfg.get("service", "hyperhdr.service")
    if action == "off":
        # stop screen sync first: HyperHDR puts WLED back the way it found it when it stops
        _svc("stop", unit)
        time.sleep(1.2)
        _wled(host, {"on": False})
    elif action == "on":
        _wled(host, {"on": True})
        _svc("start", unit)
    elif action == "sync_off":
        _svc("stop", unit)
    elif action == "sync_on":
        _svc("start", unit)
    elif action == "bri":
        _wled(host, {"bri": max(1, min(255, int(value)))})
    else:
        raise ValueError("bad action")
    time.sleep(0.5)
    return backlight(cfg)
