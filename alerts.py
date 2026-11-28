"""Emergency status board: free public alert feeds, merged into one condition level.

  NWS (api.weather.gov)       weather warnings plus civil alerts the Weather Service relays:
                              civil emergency, shelter in place, evacuation, hazmat, nuclear,
                              law enforcement, AMBER/Blue alerts, 911 outages
  DHS NTAS (dhs.gov)          National Terrorism Advisory System bulletins and alerts
  USGS (earthquake.usgs.gov)  earthquakes near you, and significant ones anywhere
  NHC (nhc.noaa.gov)          active tropical storms and hurricanes
  NOAA SWPC                   space weather: radio blackouts, radiation storms, geomagnetic storms
  OpenFEMA                    disaster declarations for your state, last 30 days

There is no public "wartime" or DEFCON feed; DEFCON is classified. NTAS is the closest
official public threat level.

Location comes from settings.alerts.zip, turned into a point once via zippopotam.us.
"""
import json
import math
import time
import urllib.parse
import xml.etree.ElementTree as ET

from feeds import _get, cached

CIVIL = {"Civil Emergency Message", "Civil Danger Warning", "Shelter In Place Warning", "Evacuation Immediate",
         "Law Enforcement Warning", "Hazardous Materials Warning", "Nuclear Power Plant Warning",
         "Radiological Hazard Warning", "Child Abduction Emergency", "Blue Alert", "Local Area Emergency",
         "911 Telephone Outage", "Fire Warning", "Earthquake Warning", "Volcano Warning", "Avalanche Warning"}
LEVELS = ["GREEN", "BLUE", "YELLOW", "ORANGE", "RED"]   # index = how bad


def _json(url, accept="application/json"):
    import urllib.request
    from feeds import UA
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read(8_000_000))


def where(cfg):
    """{zip, lat, lon, place, state} for the configured ZIP, or None."""
    z = str(cfg.get("zip") or "").strip()
    if not z:
        return None

    def fetch():
        d = _json("https://api.zippopotam.us/us/" + urllib.parse.quote(z))
        p = d["places"][0]
        return {"zip": z, "lat": float(p["latitude"]), "lon": float(p["longitude"]),
                "place": f'{p["place name"]}, {p["state abbreviation"]}', "state": p["state abbreviation"]}
    loc = cached("zip:" + z, 30 * 86400, fetch)
    return None if "error" in loc else loc


def _km(a_lat, a_lon, b_lat, b_lon):
    r = math.radians
    h = (math.sin(r(b_lat - a_lat) / 2) ** 2 +
         math.cos(r(a_lat)) * math.cos(r(b_lat)) * math.sin(r(b_lon - a_lon) / 2) ** 2)
    return 12742 * math.asin(math.sqrt(h))


def _nws(loc, state):
    def fetch():
        q = f"point={loc['lat']:.4f},{loc['lon']:.4f}" if loc else f"area={state}"
        d = _json("https://api.weather.gov/alerts/active?" + q, "application/geo+json")
        out = []
        for f in d.get("features", []):
            p = f["properties"]
            sev, ev = p.get("severity") or "Unknown", p.get("event") or "Alert"
            # Warning / Extreme or Severe -> red; Watch -> orange; Advisory / Statement -> yellow
            lvl = 4 if (ev.endswith("Warning") and sev in ("Extreme", "Severe")) or ev in CIVIL and sev in ("Extreme", "Severe") \
                else 3 if ev.endswith("Warning") or ev.endswith("Watch") or ev in CIVIL else 2
            out.append({"event": ev, "level": lvl, "civil": ev in CIVIL, "severity": sev, "headline": p.get("headline"),
                        "area": p.get("areaDesc"), "ends": p.get("ends") or p.get("expires"),
                        "url": p.get("@id") or f.get("id"), "sender": p.get("senderName")})
        out.sort(key=lambda a: -a["level"])
        return {"items": out}
    return cached("nws:" + (f"{loc['lat']:.3f},{loc['lon']:.3f}" if loc else state), 120, fetch)


def _ntas():
    def fetch():
        root = ET.fromstring(_get("https://www.dhs.gov/ntas/1.1/alerts.xml"))
        items = []
        for a in root.iter("alert"):
            kind = (a.get("type") or a.findtext("type") or "Bulletin").strip()
            items.append({"type": kind, "summary": (a.findtext("summary") or "").strip(),
                          "start": a.get("start"), "end": a.get("end"), "url": a.get("link") or "https://www.dhs.gov/ntas"})
        return {"items": items}
    return cached("ntas", 1800, fetch)


def _quakes(loc, radius_km):
    def fetch():
        d = _json("https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/2.5_day.geojson")
        near, big = [], []
        for f in d.get("features", []):
            p, (lon, lat, _depth) = f["properties"], f["geometry"]["coordinates"]
            q = {"mag": p.get("mag"), "place": p.get("place"), "t": (p.get("time") or 0) / 1000, "url": p.get("url"),
                 "tsunami": bool(p.get("tsunami")), "sig": p.get("sig")}
            if loc:
                q["km"] = round(_km(loc["lat"], loc["lon"], lat, lon))
                if q["km"] <= radius_km:
                    near.append(q)
            # USGS significance >= 600 is their own "significant" bar: catches a felt M5 under a city, not an M5 at sea
            if (p.get("mag") or 0) >= 6.5 or p.get("alert") in ("orange", "red") or (p.get("sig") or 0) >= 600:
                big.append(q)
        near.sort(key=lambda q: -(q["mag"] or 0))
        big.sort(key=lambda q: -(q["mag"] or 0))
        return {"near": near[:5], "big": big[:5]}
    return cached("quakes:" + (loc["zip"] if loc else "-"), 600, fetch)


def _tropical(loc):
    def fetch():
        d = _json("https://www.nhc.noaa.gov/CurrentStorms.json")
        out = []
        for s in d.get("activeStorms", []):
            st = {"name": s.get("name"), "kind": s.get("classification"), "wind_mph": s.get("intensity"),
                  "url": (s.get("publicAdvisory") or {}).get("url") or "https://www.nhc.noaa.gov/"}
            try:
                if loc:
                    st["km"] = round(_km(loc["lat"], loc["lon"], float(s["latitudeNumeric"]), float(s["longitudeNumeric"])))
            except (KeyError, TypeError, ValueError):
                pass
            out.append(st)
        return {"items": out}
    return cached("nhc", 1800, fetch)


def _space():
    def fetch():
        d = _json("https://services.swpc.noaa.gov/products/noaa-scales.json")["0"]
        g = {k: int(d[k]["Scale"] or 0) for k in ("R", "S", "G")}
        return {"now": g, "text": {k: d[k]["Text"] for k in ("R", "S", "G")}}
    return cached("swpc", 900, fetch)


def _fema(state):
    def fetch():
        since = time.strftime("%Y-%m-%dT00:00:00.000Z", time.gmtime(time.time() - 30 * 86400))
        q = urllib.parse.quote(f"state eq '{state}' and declarationDate ge '{since}'")
        d = _json(f"https://www.fema.gov/api/open/v2/DisasterDeclarationsSummaries?$filter={q}"
                  "&$orderby=declarationDate%20desc&$top=40")
        seen, out = set(), []
        for r in d.get("DisasterDeclarationsSummaries", []):
            if r["femaDeclarationString"] in seen:
                continue
            seen.add(r["femaDeclarationString"])
            out.append({"id": r["femaDeclarationString"], "title": r.get("declarationTitle"),
                        "kind": r.get("incidentType"), "date": r.get("declarationDate", "")[:10],
                        "url": f"https://www.fema.gov/disaster/{r.get('disasterNumber')}"})
        return {"items": out[:5]}
    return cached("fema:" + state, 3600, fetch)


def board(cfg):
    """Everything the page needs, with one overall condition and a level per channel."""
    loc = where(cfg)
    state = (loc or {}).get("state") or cfg.get("state") or ""
    radius = cfg.get("quake_km", 400)
    ch = {}

    nws = _nws(loc, state) if (loc or state) else {"items": [], "error": "set alerts.zip in settings"}
    items = nws.get("items", [])
    wx = [a for a in items if not a["civil"]]
    civ = [a for a in items if a["civil"]]
    ch["weather"] = {"level": max([a["level"] for a in wx], default=0), "items": wx, "error": nws.get("error")}
    ch["civil"] = {"level": max([a["level"] for a in civ], default=0), "items": civ, "error": nws.get("error")}

    nt = _ntas()
    kinds = [i["type"].lower() for i in nt.get("items", [])]
    ch["terror"] = {"level": 4 if any("imminent" in k for k in kinds) else 3 if any("elevated" in k for k in kinds)
                    else 2 if kinds else 0, "items": nt.get("items", []), "error": nt.get("error")}

    qk = _quakes(loc, radius)
    near = qk.get("near", [])
    ql = max([4 if (q["mag"] or 0) >= 6 else 3 if (q["mag"] or 0) >= 5 else 2 if (q["mag"] or 0) >= 4 else 1
              for q in near], default=0)
    ch["quake"] = {"level": ql, "near": near, "big": qk.get("big", []), "radius_km": radius, "error": qk.get("error")}

    tr = _tropical(loc)
    ts = tr.get("items", [])
    tl = max([3 if s.get("km") is not None and s["km"] < 800 else 1 for s in ts], default=0)
    ch["tropical"] = {"level": tl, "items": ts, "error": tr.get("error")}

    sp = _space()
    worst = max((sp.get("now") or {}).values(), default=0)
    # G1-G2 storms are routine (auroras, minor GPS/radio effects); G3+ starts to matter
    ch["space"] = {"level": 4 if worst >= 5 else 3 if worst >= 4 else 2 if worst >= 3 else 1 if worst >= 1 else 0, **sp}

    fe = _fema(state) if state else {"items": []}
    ch["fema"] = {"level": 1 if fe.get("items") else 0, "items": fe.get("items", []), "error": fe.get("error")}

    overall = max(c["level"] for c in ch.values())
    return {"where": loc, "state": state, "level": LEVELS[overall], "level_n": overall, "channels": ch, "t": time.time()}
