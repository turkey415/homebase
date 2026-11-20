"""World watch sources that need a free account or key. Each is off until its key is set.

Keys live in keys.json next to settings.json (never in settings, never sent to the page):

  firms_key                          NASA FIRMS map key: wildfire hotspots near watch places
  cloudflare_token                   Cloudflare API token with Radar read: verified internet outages
  otx_key                            AlienVault OTX: new threat-intel pulses you subscribe to
  acled_email, acled_password        ACLED (OAuth password grant): political violence and protests
  spacetrack_user, spacetrack_password   Space-Track: satellite / debris reentry predictions (TIP)
"""
import csv
import http.cookiejar
import io
import math
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from alerts import _km
from feeds import UA, cached

DAY = 86400

KEYS = {   # source id -> (key names, sign-up page, what you need)
    "firms": (["firms_key"], "https://firms.modaps.eosdis.nasa.gov/api/map_key/",
              "MAP_KEY: enter your email, the key arrives right away"),
    "cfradar": (["cloudflare_token"], "https://dash.cloudflare.com/profile/api-tokens",
                "API token: Create Token > Custom, permission Account · Radar · Read (free account)"),
    "otx": (["otx_key"], "https://otx.alienvault.com/",
            "Sign up, then Settings > OTX Key. Follow a few pulse authors so your feed has something in it"),
    "acled": (["acled_email", "acled_password"], "https://acleddata.com/register/",
              "Your myACLED login (email + password). Free access level depends on your account type"),
    "spacetrack": (["spacetrack_user", "spacetrack_password"], "https://www.space-track.org/auth/createAccount",
                   "Space-Track login; new accounts are approved by hand, usually within a day"),
}
NAMES = [k for ks, _u, _h in KEYS.values() for k in ks]


def has(keys, sid):
    return all(keys.get(k) for k in KEYS[sid][0])


def _req(url, headers=None, data=None, opener=None, timeout=30, limit=20_000_000):
    h = {"User-Agent": UA, "Accept": "application/json", **(headers or {})}
    body = urllib.parse.urlencode(data).encode() if isinstance(data, dict) else data
    req = urllib.request.Request(url, headers=h, data=body)
    try:
        with (opener or urllib.request.build_opener()).open(req, timeout=timeout) as r:
            return r.read(limit)
    except urllib.error.HTTPError as e:   # say what the service said ("Invalid MAP_KEY", "credentials incorrect")
        text = e.read(600).decode("utf-8", "replace")
        try:
            j = json.loads(text)
            text = j.get("error_description") or j.get("detail") or j.get("message") or \
                "; ".join(x.get("message", "") for x in j.get("errors") or []) or text
        except (ValueError, AttributeError):
            pass
        raise RuntimeError(f"HTTP {e.code}: {' '.join(str(text).split())[:160]}") from None


def _iso(s):
    from watch import _iso as f
    return f(s)


# ---------- NASA FIRMS ----------

def firms(keys, pl, item):
    """One summary item per watch place, plus every hotspot for the map."""
    key = keys["firms_key"]
    items, points = [], []
    for p in pl:
        dlat = p["km"] / 111.0
        dlon = p["km"] / (111.0 * max(0.2, abs(math.cos(math.radians(p["lat"])))))
        box = f'{p["lon"] - dlon:.3f},{p["lat"] - dlat:.3f},{p["lon"] + dlon:.3f},{p["lat"] + dlat:.3f}'

        def fetch(box=box):
            rows = []
            for sensor in ("VIIRS_SNPP_NRT", "VIIRS_NOAA20_NRT"):
                raw = _req(f"https://firms.modaps.eosdis.nasa.gov/api/area/csv/{key}/{sensor}/{box}/2",
                           headers={"Accept": "text/csv"}).decode("utf-8", "replace")
                if not raw.lstrip().startswith("latitude"):
                    raise RuntimeError(raw.strip()[:120] or "empty answer")
                rows += list(csv.DictReader(io.StringIO(raw)))
            return {"rows": rows}
        r = cached(f'w:firms:{box}', 900, fetch)
        if r.get("error"):
            raise RuntimeError(r["error"])
        near = []
        for x in r["rows"]:
            if x.get("confidence") == "l":
                continue
            lat, lon = float(x["latitude"]), float(x["longitude"])
            km = _km(p["lat"], p["lon"], lat, lon)
            if km > p["km"]:
                continue
            t = _iso(f'{x["acq_date"]}T{x["acq_time"][:2]}:{x["acq_time"][2:]}:00')
            frp = float(x.get("frp") or 0)
            near.append((km, lat, lon, frp, t))
            points.append([round(lat, 4), round(lon, 4), frp, t])
        if not near:
            continue
        near.sort()
        km0 = near[0][0]
        close = sum(1 for n in near if n[0] <= 25)
        lvl = 3 if km0 <= 10 and close >= 3 else 2 if km0 <= 25 else 1
        items.append(item("firms", "fire", 2, lvl, f'{len(near)} fire hotspots within {round(p["km"])} km of {p["name"]}',
                          detail=f'nearest {km0:.0f} km · {close} within 25 km · strongest {max(n[3] for n in near):.0f} MW '
                                 '(satellite heat detections; includes farm and controlled burns)',
                          lat=near[0][1], lon=near[0][2], km=round(km0), near=p["name"], local=True,
                          t=max(n[4] or 0 for n in near) or None, key=p["name"],
                          url=f'https://firms.modaps.eosdis.nasa.gov/map/#d:24hrs;@{p["lon"]:.2f},{p["lat"]:.2f},8.0z'))
    return items, points[:3000]


# ---------- Cloudflare Radar ----------

def cfradar(keys, w, item):
    def fetch():
        d = json.loads(_req("https://api.cloudflare.com/client/v4/radar/annotations/outages?dateRange=7d&limit=100&format=json",
                            headers={"Authorization": f'Bearer {keys["cloudflare_token"]}'}))
        if not d.get("success"):
            raise RuntimeError("; ".join(e.get("message", "") for e in d.get("errors", [])) or "failed")
        return {"rows": (d.get("result") or {}).get("annotations", [])}
    r = cached("w:cfradar", 900, fetch)
    if r.get("error"):
        raise RuntimeError(r["error"])
    mine = {c.lower() for c in w.get("countries", [])} | {"us", "united states"}
    out = []
    for a in r["rows"]:
        end = _iso(a.get("endDate"))
        if end and time.time() - end > 2 * DAY:
            continue
        locs = a.get("locationsDetails") or [{"code": c, "name": c} for c in a.get("locations") or []]
        where = ", ".join(l.get("name") or l.get("code") for l in locs) or "?"
        asns = ", ".join(f'AS{x.get("asn")} {x.get("name", "")}'.strip() for x in a.get("asnsDetails") or [])
        local = any((l.get("code") or "").lower() in mine or (l.get("name") or "").lower() in mine for l in locs)
        o = a.get("outage") or {}
        cause = (o.get("outageCause") or "").replace("_", " ")
        out.append(item("cf-radar", "internet", 2, 0 if end else (2 if local else 1), f'Internet outage · {where}',
                        detail=" · ".join(x for x in (a.get("description"), cause, asns, "ended" if end else "ongoing") if x),
                        t=_iso(a.get("startDate")), ends=end, local=local, key=a.get("id"),
                        url=a.get("linkedUrl") or "https://radar.cloudflare.com/outage-center"))
    return out


# ---------- AlienVault OTX ----------

def otx(keys, w, item, kw):
    def fetch():
        since = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - 7 * DAY))
        d = json.loads(_req(f"https://otx.alienvault.com/api/v1/pulses/subscribed?limit=50&modified_since={since}",
                            headers={"X-OTX-API-KEY": keys["otx_key"]}))
        return {"rows": [{k: p.get(k) for k in ("id", "name", "description", "author_name", "created", "modified", "tags",
                                                 "targeted_countries", "adversary")} |
                         {"malware": [m.get("display_name") for m in p.get("malware_families") or [] if isinstance(m, dict)]}
                         for p in d.get("results", [])]}
    r = cached("w:otx", 1800, fetch)
    if r.get("error"):
        raise RuntimeError(r["error"])
    out = []
    for p in r["rows"]:
        hit = kw(f'{p["name"]} {" ".join(p.get("tags") or [])} {" ".join(p.get("malware") or [])}', w.get("keywords", []))
        bits = [f'by {p.get("author_name")}']
        if p.get("adversary"):
            bits.append(f'adversary {p["adversary"]}')
        if p.get("malware"):
            bits.append(", ".join(p["malware"][:4]))
        if hit:
            bits.append(f'matches "{hit}"')
        out.append(item("otx", "cyber", 2, 3 if hit else 1, p["name"], detail=" · ".join(bits), t=_iso(p.get("modified")),
                        local=bool(hit), key=p["id"], url=f'https://otx.alienvault.com/pulse/{p["id"]}'))
    return out[:40]


# ---------- ACLED ----------

_acled_tok, _acled_lock = {}, threading.Lock()


def _acled_token(keys):
    with _acled_lock:
        if _acled_tok.get("who") == keys["acled_email"] and _acled_tok.get("exp", 0) > time.time() + 60:
            return _acled_tok["access"]
        d = json.loads(_req("https://acleddata.com/oauth/token", data={
            "username": keys["acled_email"], "password": keys["acled_password"],
            "grant_type": "password", "client_id": "acled"}))
        if not d.get("access_token"):
            raise RuntimeError(d.get("error_description") or "login failed")
        _acled_tok.update(who=keys["acled_email"], access=d["access_token"], exp=time.time() + int(d.get("expires_in") or 3600))
        return d["access_token"]


ACLED_LVL = {"Battles": 3, "Explosions/Remote violence": 3, "Violence against civilians": 3, "Riots": 2,
             "Protests": 1, "Strategic developments": 1}


def acled(keys, pl, w, item, locate):
    countries = ["United States"] + [c for c in w.get("countries", []) if c != "United States"]

    def fetch():
        tok = _acled_token(keys)
        start = time.strftime("%Y-%m-%d", time.gmtime(time.time() - 21 * DAY))
        end = time.strftime("%Y-%m-%d")
        rows = []
        for c in countries:
            q = urllib.parse.urlencode({"_format": "json", "country": c, "event_date": f"{start}|{end}",
                                        "event_date_where": "BETWEEN", "limit": 5000,
                                        "fields": "event_id_cnty|event_date|event_type|sub_event_type|actor1|country|"
                                                  "admin1|location|latitude|longitude|fatalities|notes"})
            d = json.loads(_req("https://acleddata.com/api/acled/read?" + q, headers={"Authorization": f"Bearer {tok}"}))
            if d.get("success") is False or (d.get("status") and int(d["status"]) >= 400):
                raise RuntimeError(str(d.get("error") or d.get("message") or "ACLED refused the request")[:200])
            rows += d.get("data") or []
        return {"rows": rows}
    r = cached("w:acled", 6 * 3600, fetch)   # ACLED updates weekly; no need to ask often
    if r.get("error"):
        raise RuntimeError(r["error"])
    out = []
    for e in r["rows"]:
        try:
            lat, lon = float(e["latitude"]), float(e["longitude"])
        except (KeyError, TypeError, ValueError):
            continue
        fat = int(e.get("fatalities") or 0)
        it = locate(item("acled", "unrest", 2, ACLED_LVL.get(e.get("event_type"), 1),
                         f'{e.get("sub_event_type") or e.get("event_type")} · {e.get("location")}, {e.get("admin1")}',
                         detail=(f'{fat} killed · ' if fat else "") + (e.get("notes") or "")[:400], lat=lat, lon=lon,
                         t=_iso(e.get("event_date")), country=e.get("country"), key=e.get("event_id_cnty"),
                         url="https://acleddata.com/dashboard/"), pl)
        if not it["local"] and fat < 5:
            continue   # far-away protests are noise; keep deadly events
        out.append(it)
    out.sort(key=lambda i: -(i.get("t") or 0))
    return out[:200]


# ---------- Space-Track reentries ----------

def spacetrack(keys, pl, item, locate):
    def fetch():
        jar = http.cookiejar.CookieJar()
        op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        r = _req("https://www.space-track.org/ajaxauth/login", opener=op,
                 data={"identity": keys["spacetrack_user"], "password": keys["spacetrack_password"]})
        if b"Failed" in r[:200] or b'"Login"' in r[:200]:
            raise RuntimeError(r[:160].decode("utf-8", "replace"))
        base = "https://www.space-track.org/basicspacedata/query/class/"
        tip = json.loads(_req(base + "tip/DECAY_EPOCH/%3Enow-2/orderby/MSG_EPOCH%20desc/limit/300/format/json", opener=op))
        latest = {}
        for t in tip:
            latest.setdefault(t["NORAD_CAT_ID"], t)   # newest message per object comes first
        names = {}
        if latest:
            ids = ",".join(list(latest)[:100])
            for s in json.loads(_req(base + f"satcat/NORAD_CAT_ID/{ids}/format/json", opener=op)):
                names[s["NORAD_CAT_ID"]] = s
        _req("https://www.space-track.org/ajaxauth/logout", opener=op)
        return {"rows": [{**t, "name": (names.get(k) or {}).get("OBJECT_NAME"), "rcs": (names.get(k) or {}).get("RCS_SIZE")}
                         for k, t in latest.items()]}
    r = cached("w:spacetrack", 3600, fetch)   # Space-Track asks for at most hourly TIP queries
    if r.get("error"):
        raise RuntimeError(r["error"])
    out = []
    for t in r["rows"]:
        when = _iso(t.get("DECAY_EPOCH"))
        try:
            lat, lon = float(t["LAT"]), float(t["LON"])
        except (KeyError, TypeError, ValueError):
            lat = lon = None
        high = t.get("HIGH_INTEREST") == "Y"
        it = locate(item("space-track", "space", 1, 2 if high else 1,
                         f'Reentry · {t.get("name") or "object"} (NORAD {t["NORAD_CAT_ID"]})',
                         detail=f'predicted ±{t.get("WINDOW")} min' + (f' · {t["rcs"].lower()} object' if t.get("rcs") else "")
                                + (" · high interest" if high else "") + " · point is the predicted center of a long ground track",
                         lat=lat, lon=lon, t=when, key=t["NORAD_CAT_ID"],
                         url=f'https://www.space-track.org/#/tip'), pl)
        if it["local"]:
            it["lvl"] = 3
        out.append(it)
    return out
