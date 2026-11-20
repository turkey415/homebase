"""World watch: many free public alert feeds, normalized into one list for the /alerts page.

Every source becomes the same kind of item (loosely CAP 1.2):

  id, src, cat, tier, lvl, title, detail, t, ends, lat, lon, url, also, near, km, local

  lvl    0-4 = GREEN, BLUE (info), YELLOW (advisory), ORANGE (watch), RED (warning)
  tier   1 = official alerts, 2 = curated / aggregated, 3 = raw signals (never colour the tile)
  local  True when it touches you: within a watch place's radius, a watched airport, country,
         keyword, vehicle, or a service you use. Only local items can push the tile past BLUE,
         except the very worst events anywhere (RED) which show YELLOW.

Sources (no keys): the existing emergency board (NWS, NTAS, NHC, SWPC, FEMA), NWS for each
extra watch place, USGS + EMSC + GDACS earthquakes (merged when they are the same quake),
GDACS floods / cyclones / volcanoes / droughts / fires, tsunami.gov, USGS volcano notices,
ERCOT grid, FAA airport status, CISA KEV + advisories, WHO outbreak news, State Dept travel
advisories, CPSC / FDA / NHTSA recalls, IODA internet outages, Statuspage status of services.

Settings live in settings.watch (see defaults/settings.json).
"""
import json
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import alerts
import keyed
from alerts import _json, _km
from feeds import _get, cached

POOL = ThreadPoolExecutor(max_workers=12)
LEVELS = alerts.LEVELS
DAY = 86400


def _url(u):
    u = str(u or "").strip()
    return u if u.startswith(("https://", "http://")) else None


def _iso(s):
    """ISO time (with or without zone, assumed UTC) -> epoch seconds."""
    if not s:
        return None
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00").replace(" ", "T"))
        return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()
    except ValueError:
        return None


def _rfc(s):
    try:
        return parsedate_to_datetime(s).timestamp()
    except (TypeError, ValueError, IndexError):
        return None


def _text(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html or "")).strip()


def item(src, cat, tier, lvl, title, **kw):
    it = {"id": f"{src}:{kw.pop('key', title)}", "src": src, "cat": cat, "tier": tier, "lvl": int(lvl),
          "title": str(title or "")[:300], "detail": str(kw.pop("detail", "") or "")[:600],
          "url": _url(kw.pop("url", None)), "local": bool(kw.pop("local", False)), "also": []}
    it.update({k: v for k, v in kw.items() if v is not None})
    return it


# ---------- places ----------

def places(s):
    """Watch places with coordinates: settings.watch.places, else home from alerts.zip."""
    w = s.get("watch", {})
    rows = w.get("places") or []
    home_km = s.get("alerts", {}).get("quake_km", 400)
    if not rows and s.get("alerts", {}).get("zip"):
        rows = [{"name": "Home", "zip": s["alerts"]["zip"], "km": home_km}]
    out = []
    for p in rows:
        loc = None
        if p.get("lat") is not None and p.get("lon") is not None:
            loc = {"lat": float(p["lat"]), "lon": float(p["lon"]), "state": p.get("state", "")}
        elif p.get("zip"):
            loc = alerts.where({"zip": p["zip"]})
        if loc:
            out.append({"name": p.get("name") or loc.get("place") or "Place", "lat": loc["lat"], "lon": loc["lon"],
                        "km": float(p.get("km") or home_km), "state": loc.get("state", ""), "zip": p.get("zip"),
                        "place": loc.get("place")})
    return out


def locate(it, pl):
    """Nearest watch place for an item with a point; sets near/km and local when inside the radius."""
    if it.get("lat") is None or it.get("lon") is None or not pl:
        return it
    best = min(pl, key=lambda p: _km(p["lat"], p["lon"], it["lat"], it["lon"]))
    km = round(_km(best["lat"], best["lon"], it["lat"], it["lon"]))
    it["km"], it["near"] = km, best["name"]
    if km <= best["km"]:
        it["local"] = True
    return it


# ---------- existing emergency board ----------

def from_board(s):
    b = alerts.board(s.get("alerts", {}))
    ch, out = b.get("channels", {}), []
    home = (b.get("where") or {}).get("place") or "Home"
    for k in ("weather", "civil"):
        for a in ch.get(k, {}).get("items", []):
            out.append(item("nws", k, 1, a["level"], f'{a["event"]} · {a.get("area") or ""}', detail=a.get("headline"),
                            url=a.get("url"), ends=_iso(a.get("ends")), local=True, near=home, key=a.get("url") or a["event"]))
    for a in ch.get("terror", {}).get("items", []):
        out.append(item("ntas", "security", 1, ch["terror"]["level"], f'NTAS {a["type"]}', detail=a.get("summary"),
                        url=a.get("url"), t=_iso(a.get("start")), local=True))
    tr = ch.get("tropical", {})
    for st in tr.get("items", []):
        near = st.get("km") is not None and st["km"] < 800
        out.append(item("nhc", "storm", 1, 3 if near else 1, f'{st.get("kind") or "Storm"} {st.get("name")}',
                        detail=f'{st.get("wind_mph") or "?"} mph', url=st.get("url"), km=st.get("km"), local=near,
                        near=home if near else None))
    sp = ch.get("space", {})
    if sp.get("level", 0) >= 1:
        n = sp.get("now", {})
        out.append(item("swpc", "space", 1, sp["level"], f'Space weather R{n.get("R", 0)} S{n.get("S", 0)} G{n.get("G", 0)}',
                        detail=" · ".join(f'{k}: {v}' for k, v in (sp.get("text") or {}).items() if v),
                        url="https://www.swpc.noaa.gov/", local=sp["level"] >= 3, key="now"))
    for d in ch.get("fema", {}).get("items", []):
        out.append(item("fema", "disaster", 1, 1, f'{d["id"]} · {d.get("kind")} · {d.get("title")}',
                        url=d.get("url"), t=_iso(d.get("date")), local=True, key=d["id"]))
    return out


def nws_extra(pl):
    """NWS alerts for watch places beyond the home ZIP the board already covers."""
    out = []
    for p in pl[1:]:
        r = alerts._nws({"lat": p["lat"], "lon": p["lon"]}, p.get("state"))
        for a in r.get("items", []):
            out.append(item("nws", "civil" if a["civil"] else "weather", 1, a["level"],
                            f'{a["event"]} · {a.get("area") or ""}', detail=a.get("headline"), url=a.get("url"),
                            ends=_iso(a.get("ends")), local=True, near=p["name"], key=a.get("url") or a["event"]))
        if r.get("error"):
            raise RuntimeError(r["error"])
    return out


# ---------- earthquakes (merged across USGS, GDACS, EMSC) ----------

def _usgs():
    def fetch():
        rows = []
        for feed in ("2.5_day", "significant_week"):
            d = _json(f"https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/{feed}.geojson")
            for f in d.get("features", []):
                p, (lon, lat, _z) = f["properties"], f["geometry"]["coordinates"]
                rows.append({"src": "usgs", "key": f.get("id"), "mag": p.get("mag") or 0, "t": (p.get("time") or 0) / 1000,
                             "lat": lat, "lon": lon, "place": p.get("place"), "url": p.get("url"),
                             "pager": p.get("alert"), "tsunami": bool(p.get("tsunami"))})
        return {"rows": rows}
    return cached("w:usgs", 600, fetch)


def _emsc():
    def fetch():
        start = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - 2 * DAY))
        d = _json(f"https://www.seismicportal.eu/fdsnws/event/1/query?format=json&minmag=4.5&limit=200&start={start}")
        return {"rows": [{"src": "emsc", "key": f["id"], "mag": f["properties"].get("mag") or 0,
                          "t": _iso(f["properties"].get("time")), "lat": f["properties"]["lat"], "lon": f["properties"]["lon"],
                          "place": (f["properties"].get("flynn_region") or "").title(),
                          "url": f"https://www.seismicportal.eu/eventdetails.html?unid={f['id']}"} for f in d.get("features", [])]}
    return cached("w:emsc", 600, fetch)


def _gdacs():
    def fetch():
        return _json("https://www.gdacs.org/gdacsapi/api/events/geteventlist/EVENTS4APP")
    return cached("w:gdacs", 900, fetch)


GDACS_CAT = {"EQ": "quake", "TC": "storm", "FL": "flood", "VO": "volcano", "DR": "drought", "WF": "fire", "TS": "tsunami"}
GDACS_LVL = {"Green": 1, "Orange": 3, "Red": 4}


def quakes(pl, w):
    pool, errors = [], []
    for fn in (_usgs, _emsc):
        r = fn()
        pool += r.get("rows", [])
        if r.get("error"):
            errors.append(r["error"])
    g = _gdacs()
    for f in g.get("features", []):
        p = f["properties"]
        if p.get("eventtype") != "EQ":
            continue
        lon, lat = f["geometry"]["coordinates"][:2]
        pool.append({"src": "gdacs", "key": p.get("eventid"), "mag": (p.get("severitydata") or {}).get("severity") or 0,
                     "t": _iso(p.get("fromdate")), "lat": lat, "lon": lon, "place": p.get("name"),
                     "url": (p.get("url") or {}).get("report"), "gdacs": p.get("alertlevel")})
    gmin = float(w.get("quake_global_min", 5.5))
    merged = []
    rank = {"usgs": 0, "gdacs": 1, "emsc": 2}
    for q in sorted(pool, key=lambda q: rank[q["src"]]):
        if not q.get("t") or time.time() - q["t"] > 7 * DAY:
            continue
        same = next((m for m in merged if abs(m["t"] - q["t"]) <= 90 and abs(m["mag"] - q["mag"]) <= 0.6
                     and _km(m["lat"], m["lon"], q["lat"], q["lon"]) <= 150), None)
        if same:
            if q["src"] != same["src"] and q["src"] not in same["also"]:
                same["also"].append(q["src"])
            same["pager"] = same.get("pager") or q.get("pager")
            same["gdacs"] = same.get("gdacs") or q.get("gdacs")
            continue
        merged.append({**q, "also": []})
    out = []
    for q in merged:
        it = locate(item(q["src"], "quake", 1 if q["src"] == "usgs" else 2, 0, f'M{q["mag"]:.1f} · {q.get("place") or "?"}',
                         lat=q["lat"], lon=q["lon"], t=q["t"], url=q.get("url"), key=q["key"]), pl)
        it["also"] = q["also"]
        m = q["mag"]
        if it["local"]:
            lvl = 4 if m >= 6 else 3 if m >= 5 else 2 if m >= 4 else 1
        elif m >= gmin or q.get("pager") or q.get("gdacs") in ("Orange", "Red"):
            lvl = 4 if m >= 8 else 2 if m >= 7 else 1
        else:
            continue   # small and far away
        lvl = max(lvl, {"orange": 3, "red": 4}.get(q.get("pager"), 0), GDACS_LVL.get(q.get("gdacs"), 0) if q.get("gdacs") != "Green" else 0)
        it["lvl"] = lvl
        bits = []
        if q.get("pager"):
            bits.append(f'USGS PAGER {q["pager"]}')
        if q.get("gdacs"):
            bits.append(f'GDACS {q["gdacs"]}')
        if q.get("tsunami"):
            bits.append("tsunami flag")
        it["detail"] = " · ".join(b for b in bits if b)
        out.append(it)
    if errors and not out:
        raise RuntimeError("; ".join(errors))
    return out


def gdacs_events(pl):
    g = _gdacs()
    if g.get("error"):
        raise RuntimeError(g["error"])
    out = []
    for f in g.get("features", []):
        p = f["properties"]
        kind = p.get("eventtype")
        if kind == "EQ" or p.get("iscurrent") != "true":
            continue
        lon, lat = f["geometry"]["coordinates"][:2]
        lvl = GDACS_LVL.get(p.get("alertlevel"), 1)
        it = locate(item("gdacs", GDACS_CAT.get(kind, "disaster"), 2, lvl, p.get("name") or kind,
                         detail=(p.get("severitydata") or {}).get("severitytext") or p.get("htmldescription"),
                         lat=lat, lon=lon, t=_iso(p.get("fromdate")), ends=_iso(p.get("todate")),
                         url=(p.get("url") or {}).get("report"), key=p.get("eventid"), country=p.get("country")), pl)
        if lvl <= 1 and not it["local"]:
            continue   # dozens of small green fires and floods worldwide
        out.append(it)
    return out


# ---------- tsunami, volcano ----------

TSU_LVL = {"warning": 4, "watch": 3, "advisory": 3, "threat": 3, "information": 1}


def tsunami(pl):
    def fetch():
        out, ns = [], {"a": "http://www.w3.org/2005/Atom", "geo": "http://www.w3.org/2003/01/geo/wgs84_pos#"}
        for code, name in (("PAAQ", "National Tsunami Warning Center"), ("PHEB", "Pacific Tsunami Warning Center")):
            root = ET.fromstring(_get(f"https://www.tsunami.gov/events/xml/{code}Atom.xml"))
            for e in root.findall("a:entry", ns):
                summary = ET.tostring(e.find("a:summary", ns), encoding="unicode", method="text") if e.find("a:summary", ns) is not None else ""
                m = re.search(r"Category:\s*(\w+)", summary)
                mag = re.search(r"Preliminary Magnitude:\s*([\d.]+)", summary)
                link = e.find("a:link", ns)
                out.append({"code": code, "center": name, "title": (e.findtext("a:title", "", ns)).strip(),
                            "cat": (m.group(1) if m else "Information"), "mag": mag.group(1) if mag else None,
                            "t": _iso(e.findtext("a:updated", None, ns)), "lat": e.findtext("geo:lat", None, ns),
                            "lon": e.findtext("geo:long", None, ns), "url": link.get("href") if link is not None else None})
        return {"rows": out}
    r = cached("w:tsunami", 300, fetch)
    if r.get("error"):
        raise RuntimeError(r["error"])
    out = []
    for x in r["rows"]:
        if not x["t"] or time.time() - x["t"] > 2 * DAY:
            continue
        lvl = TSU_LVL.get(x["cat"].lower(), 2)
        it = item("tsunami", "tsunami", 1, lvl, f'Tsunami {x["cat"].lower()} · {x["title"].title()}',
                  detail=f'{x["center"]}' + (f' · M{x["mag"]}' if x["mag"] else ""), t=x["t"],
                  lat=float(x["lat"]) if x["lat"] else None, lon=float(x["lon"]) if x["lon"] else None,
                  url=x["url"] or "https://www.tsunami.gov/", key=f'{x["code"]}{x["t"]}')
        out.append(locate(it, pl))
    return out


def volcanoes(pl):
    def fetch():
        return {"rows": _json("https://volcanoes.usgs.gov/vsc/api/volcanoApi/elevated")}
    r = cached("w:volcano", 1800, fetch)
    if r.get("error"):
        raise RuntimeError(r["error"])
    out = []
    for v in r["rows"]:
        lvl = {"YELLOW": 2, "ORANGE": 3, "RED": 4}.get((v.get("colorCode") or "").upper(), 1)   # same words as USGS
        it = locate(item("usgs-volcano", "volcano", 1, lvl, f'{v.get("vName")} · {v.get("colorCode")}/{v.get("alertLevel")}',
                         detail=v.get("noticeSynopsis"), lat=v.get("lat"), lon=v.get("long"), t=_iso(v.get("sentUtc")),
                         url=v.get("noticeUrl"), key=v.get("vnum")), pl)
        out.append(it)
    return out


# ---------- grid, air travel ----------

def ercot():
    def fetch():
        return _json("https://www.ercot.com/api/1/services/read/dashboards/daily-prc.json")
    r = cached("w:ercot", 300, fetch)
    if r.get("error"):
        raise RuntimeError(r["error"])
    c = r.get("current_condition", {})
    eea, state = int(c.get("eea_level") or 0), (c.get("state") or "").lower()
    lvl = 4 if eea >= 2 else 3 if eea == 1 else 0 if state == "normal" else 2
    status = {"name": "ERCOT grid", "lvl": lvl, "text": f'{c.get("title") or state} · reserves {c.get("prc_value")} MW',
              "url": "https://www.ercot.com/gridmktinfo/dashboards/gridconditions"}
    items = [] if lvl == 0 else [item("ercot", "grid", 1, lvl, f'ERCOT: {c.get("title")}' + (f" (EEA {eea})" if eea else ""),
                                     detail=c.get("condition_note"), url=status["url"], local=True,
                                     t=(c.get("datetime") or None), key="now")]
    return items, [status]


def faa(w):
    def fetch():
        return {"xml": _get("https://nasstatus.faa.gov/api/airport-status-information").decode("utf-8", "replace")}
    r = cached("w:faa", 300, fetch)
    if r.get("error"):
        raise RuntimeError(r["error"])
    mine = {a.upper() for a in w.get("airports", [])}
    root, out = ET.fromstring(r["xml"]), []

    def add(kind, lvl, arpt, text):
        local = arpt.upper() in mine
        out.append(item("faa", "air", 1, min(4, lvl + (1 if local else 0)), f"{arpt} {kind}", detail=text,
                        url="https://nasstatus.faa.gov/", local=local, key=f"{kind}:{arpt}"))
    for p in root.iter("Program"):
        add("ground stop", 2, p.findtext("ARPT", "?"), f'{p.findtext("Reason", "")} · until {p.findtext("End_Time", "?")}')
    for g in root.iter("Ground_Delay"):
        add("ground delay", 1, g.findtext("ARPT", "?"), f'{g.findtext("Reason", "")} · avg {g.findtext("Avg", "?")}, max {g.findtext("Max", "?")}')
    for d in root.iter("Delay"):
        ad = d.find("Arrival_Departure")
        rng = f' · {ad.get("Type", "").lower()} {ad.findtext("Min", "")}–{ad.findtext("Max", "")} ({ad.findtext("Trend", "")})' if ad is not None else ""
        add("delays", 1, d.findtext("ARPT", "?"), d.findtext("Reason", "") + rng)
    for a in root.iter("Airport"):
        if a.find("ARPT") is not None and a.find("Reopen") is not None:
            add("closed", 1, a.findtext("ARPT"), f'reopens {a.findtext("Reopen", "?")}')
    return out


# ---------- cyber ----------

def _kw(text, words):
    t = text.lower()
    return next((k for k in words if re.search(r"\b" + re.escape(k.lower()) + r"\b", t)), None)


def kev(w):
    def fetch():
        d = json.loads(_get("https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json", timeout=30))
        cut = time.strftime("%Y-%m-%d", time.gmtime(time.time() - 14 * DAY))
        return {"rows": [v for v in d.get("vulnerabilities", []) if v.get("dateAdded", "") >= cut]}
    r = cached("w:kev", 3600, fetch)
    if r.get("error"):
        raise RuntimeError(r["error"])
    out, cut = [], time.time() - 7 * DAY
    for v in r["rows"]:
        t = _iso(v["dateAdded"])
        if t and t < cut:
            continue
        hit = _kw(f'{v.get("vendorProject")} {v.get("product")} {v.get("vulnerabilityName")}', w.get("keywords", []))
        ransom = v.get("knownRansomwareCampaignUse") == "Known"
        out.append(item("cisa-kev", "cyber", 1, 3 if hit else 2 if ransom else 1, f'{v["cveID"]} · {v.get("vulnerabilityName")}',
                        detail=f'Exploited in the wild; fix due {v.get("dueDate")}' + (" · used by ransomware" if ransom else "")
                        + (f' · matches "{hit}"' if hit else ""), t=t, local=bool(hit),
                        url=f'https://nvd.nist.gov/vuln/detail/{v["cveID"]}', key=v["cveID"]))
    return out


def cisa_adv(w):
    def fetch():
        root = ET.fromstring(_get("https://www.cisa.gov/cybersecurity-advisories/all.xml", timeout=30))
        return {"rows": [{"title": i.findtext("title", ""), "url": i.findtext("link"), "t": _rfc(i.findtext("pubDate"))}
                         for i in root.iter("item")]}
    r = cached("w:cisa", 1800, fetch)
    if r.get("error"):
        raise RuntimeError(r["error"])
    out = []
    for a in r["rows"]:
        if not a["t"] or time.time() - a["t"] > 3 * DAY:
            continue
        hit = _kw(a["title"], w.get("keywords", []))
        kind = "ICS advisory" if "/ics-" in (a["url"] or "") else "advisory"
        out.append(item("cisa", "cyber", 1, 3 if hit else 1, a["title"], detail=f"CISA {kind}" + (f' · matches "{hit}"' if hit else ""),
                        t=a["t"], url=a["url"], local=bool(hit), key=a["url"]))
    return out


# ---------- health, travel ----------

def who(w):
    def fetch():
        q = "sf_culture=en&$orderby=PublicationDateAndTime%20desc&$top=15"
        d = _json("https://www.who.int/api/news/diseaseoutbreaknews?" + q)
        return {"rows": [{"title": v.get("Title"), "t": _iso(v.get("PublicationDateAndTime")), "slug": v.get("UrlName")}
                         for v in d.get("value", [])]}
    r = cached("w:who", 3600, fetch)
    if r.get("error"):
        raise RuntimeError(r["error"])
    watch = ["United States", "United States of America"] + w.get("countries", [])
    out = []
    for v in r["rows"]:
        if not v["t"] or time.time() - v["t"] > 30 * DAY:
            continue
        hit = _kw(v["title"] or "", watch)
        out.append(item("who", "health", 1, 3 if hit else 1, v["title"], detail="WHO Disease Outbreak News", t=v["t"],
                        url=f'https://www.who.int/emergencies/disease-outbreak-news/item/{urllib.parse.quote(v["slug"] or "")}',
                        local=bool(hit), key=v["slug"]))
    return out


def travel(w):
    def fetch():
        root = ET.fromstring(_get("https://travel.state.gov/_res/rss/TAsTWs.xml", timeout=30))
        return {"rows": [{"title": i.findtext("title", ""), "url": i.findtext("link"), "t": _rfc(i.findtext("pubDate"))}
                         for i in root.iter("item")]}
    r = cached("w:travel", 3600, fetch)
    if r.get("error"):
        raise RuntimeError(r["error"])
    mine = [c.lower() for c in w.get("countries", [])]
    out = []
    for a in r["rows"]:
        m = re.match(r"(.+?)\s*-\s*Level (\d)", a["title"])
        if not m:
            continue
        country, n = m.group(1).strip(), int(m.group(2))
        local = country.lower() in mine
        recent = a["t"] and time.time() - a["t"] < 30 * DAY
        if not local and not (recent and n >= 3):
            continue   # only fresh level 3-4 changes, plus every country you watch
        out.append(item("state-dept", "travel", 1, {4: 2, 3: 1}.get(n, 0) + (1 if local else 0), a["title"],
                        detail="State Dept travel advisory, updated", t=a["t"], url=a["url"], local=local, country=country, key=country))
    return out


# ---------- recalls ----------

def recalls(pl, w):
    states = {p.get("state") for p in pl if p.get("state")}

    def fetch():
        out = []
        start = time.strftime("%Y-%m-%d", time.gmtime(time.time() - 14 * DAY))
        for c in _json(f"https://www.saferproducts.gov/RestWebServices/Recall?format=json&RecallDateStart={start}"):
            out.append({"src": "cpsc", "title": c.get("Title"), "t": _iso(c.get("RecallDate")), "url": c.get("URL"),
                        "key": c.get("RecallNumber"), "detail": "; ".join(h.get("Name", "") for h in c.get("Hazards") or [])[:300]})
        s, e = time.strftime("%Y%m%d", time.gmtime(time.time() - 30 * DAY)), time.strftime("%Y%m%d")
        for kind in ("food", "drug"):
            q = f'classification:"Class I" AND report_date:[{s} TO {e}]'
            try:
                d = _json(f"https://api.fda.gov/{kind}/enforcement.json?search={urllib.parse.quote(q)}&sort=report_date:desc&limit=50")
            except Exception as ex:   # openFDA answers 404 when nothing matches
                if "404" in str(ex):
                    continue
                raise
            for x in d.get("results", []):
                out.append({"src": "fda", "title": f'{x.get("recalling_firm")}: {(x.get("product_description") or "")[:140]}',
                            "t": _iso(f'{x["report_date"][:4]}-{x["report_date"][4:6]}-{x["report_date"][6:]}') if x.get("report_date") else None,
                            "url": f'https://www.accessdata.fda.gov/scripts/ires/index.cfm?Event={x.get("event_id")}',
                            "key": x.get("recall_number"), "detail": f'{kind} Class I · {x.get("reason_for_recall", "")[:200]}',
                            "dist": x.get("distribution_pattern") or ""})
        return {"rows": out}
    r = cached("w:recalls", 3600, fetch)
    if r.get("error"):
        raise RuntimeError(r["error"])
    out = []
    for x in r["rows"]:
        dist = x.get("dist", "")
        local = bool(re.search(r"nationwide|\b(" + "|".join(map(re.escape, states)) + r")\b", dist, re.I)) if (dist and states) else False
        out.append(item(x["src"], "recall", 1, 1, x["title"], detail=x["detail"] + (" · distributed in your area" if local else ""),
                        t=x["t"], url=x["url"], local=local, key=x["key"]))
    for v in w.get("vehicles", []):
        def vfetch(v=v):
            q = urllib.parse.urlencode({"make": v["make"], "model": v["model"], "modelYear": v["year"]})
            return _json("https://api.nhtsa.gov/recalls/recallsByVehicle?" + q)
        d = cached(f'w:nhtsa:{v["make"]}:{v["model"]}:{v["year"]}', 6 * 3600, vfetch)
        for x in d.get("results", []):
            try:
                t = datetime.strptime(x.get("ReportReceivedDate", ""), "%d/%m/%Y").replace(tzinfo=timezone.utc).timestamp()
            except ValueError:
                t = None
            if t and time.time() - t > 365 * DAY:
                continue
            out.append(item("nhtsa", "recall", 1, 2, f'{v["year"]} {v["make"]} {v["model"]}: {x.get("Component")}',
                            detail=(x.get("Summary") or "")[:400], t=t, local=True, key=x.get("NHTSACampaignNumber"),
                            url=f'https://www.nhtsa.gov/recalls?nhtsaId={x.get("NHTSACampaignNumber")}'))
    return out


# ---------- internet ----------

def ioda(pl):
    def fetch():
        now = int(time.time())
        d = _json(f"https://api.ioda.inetintel.cc.gatech.edu/v2/outages/alerts?from={now - DAY}&until={now}&limit=2000")
        return {"rows": d.get("data") or []}
    r = cached("w:ioda", 900, fetch)
    if r.get("error"):
        raise RuntimeError(r["error"])
    latest = {}
    for a in r["rows"]:
        e = a.get("entity") or {}
        if e.get("type") not in ("country", "region"):
            continue
        k = e.get("code")
        if k not in latest or a["time"] > latest[k]["time"]:
            latest[k] = a
    out = []
    for a in latest.values():
        if a.get("level") != "critical":
            continue   # the newest alert says it recovered
        if not a.get("historyValue") or (a.get("value") or 0) > 0.75 * a["historyValue"]:
            continue   # IODA flags 2-3 % dips as critical; only keep real drops
        e = a["entity"]
        cc = e.get("code") if e["type"] == "country" else (e.get("attrs") or {}).get("country_code")
        local = cc == "US"
        name = e.get("name") + ("" if e["type"] == "country" else f', {(e.get("attrs") or {}).get("country_name", "")}')
        out.append(item("ioda", "internet", 2, 2 if local else 1, f"Internet outage · {name}",
                        detail=f'{a.get("datasource")} signal dropped ({a.get("value")} vs usual {a.get("historyValue")})',
                        t=a.get("time"), local=local, key=e.get("code"),
                        url=f'https://ioda.inetintel.cc.gatech.edu/{e["type"]}/{e.get("code")}'))
    return out


def status_pages(w):
    items, status = [], []
    for sp in w.get("status_pages", []):
        base = (sp.get("url") or "").rstrip("/")
        if not _url(base):
            continue
        r = cached("w:sp:" + base, 300, lambda base=base: _json(base + "/api/v2/status.json"))
        st = r.get("status") or {}
        ind = st.get("indicator") if not r.get("error") else "unknown"
        lvl = {"none": 0, "maintenance": 0, "minor": 1, "major": 2, "critical": 3}.get(ind, 1)
        status.append({"name": sp.get("name") or base, "lvl": lvl, "text": st.get("description") or r.get("error") or "?", "url": base})
        if lvl:
            items.append(item("status", "service", 1, lvl, f'{sp.get("name")}: {st.get("description")}', url=base, local=True, key=base))
    return items, status


# ---------- all together ----------

SOURCES = [   # id, name, category shown, tier, home page
    ("board", "Emergency board (NWS, NTAS, NHC, SWPC, FEMA)", "mixed", 1, "https://www.weather.gov/"),
    ("nws", "NWS alerts for extra places", "weather", 1, "https://alerts.weather.gov/"),
    ("quakes", "Earthquakes: USGS + EMSC + GDACS", "quake", 1, "https://earthquake.usgs.gov/"),
    ("gdacs", "GDACS disasters", "disaster", 2, "https://www.gdacs.org/"),
    ("tsunami", "tsunami.gov", "tsunami", 1, "https://www.tsunami.gov/"),
    ("volcano", "USGS volcano notices", "volcano", 1, "https://volcanoes.usgs.gov/"),
    ("ercot", "ERCOT grid", "grid", 1, "https://www.ercot.com/"),
    ("faa", "FAA airport status", "air", 1, "https://nasstatus.faa.gov/"),
    ("kev", "CISA known exploited vulns", "cyber", 1, "https://www.cisa.gov/known-exploited-vulnerabilities-catalog"),
    ("cisa", "CISA advisories", "cyber", 1, "https://www.cisa.gov/news-events/cybersecurity-advisories"),
    ("who", "WHO outbreak news", "health", 1, "https://www.who.int/emergencies/disease-outbreak-news"),
    ("travel", "State Dept travel advisories", "travel", 1, "https://travel.state.gov/"),
    ("recalls", "Recalls: CPSC, FDA, NHTSA", "recall", 1, "https://www.recalls.gov/"),
    ("ioda", "IODA internet outages", "internet", 2, "https://ioda.inetintel.cc.gatech.edu/"),
    ("status", "Service status pages", "service", 1, ""),
    ("firms", "NASA FIRMS fire hotspots", "fire", 2, "https://firms.modaps.eosdis.nasa.gov/"),
    ("cfradar", "Cloudflare Radar outages", "internet", 2, "https://radar.cloudflare.com/outage-center"),
    ("otx", "AlienVault OTX pulses", "cyber", 2, "https://otx.alienvault.com/"),
    ("acled", "ACLED conflict and protests", "unrest", 2, "https://acleddata.com/"),
    ("spacetrack", "Space-Track reentries", "space", 1, "https://www.space-track.org/"),
]
_fails = {}   # keyed source -> (time, error): wait before retrying a login that failed
RETRY = {"spacetrack": 3600, "acled": 1800}


def effective(it):
    """How much an item may colour the tile: local items fully, the rest at most BLUE (worst-anywhere: YELLOW)."""
    if it["tier"] >= 3:
        return 0
    if it["local"]:
        return it["lvl"]
    return 2 if it["lvl"] >= 4 else min(it["lvl"], 1)


def _keyed_jobs(keys, pl, w):
    return {
        "firms": lambda: keyed.firms(keys, pl, item),
        "cfradar": lambda: keyed.cfradar(keys, w, item),
        "otx": lambda: keyed.otx(keys, w, item, _kw),
        "acled": lambda: keyed.acled(keys, pl, w, item, locate),
        "spacetrack": lambda: keyed.spacetrack(keys, pl, item, locate),
    }


def _guard(sid, fn):
    """Run a keyed source, but after a failure wait (15 min, longer for logins that can lock accounts)."""
    hit = _fails.get(sid)
    if hit and time.time() - hit[0] < RETRY.get(sid, 900):
        raise RuntimeError(f"{hit[1]} (retrying {time.strftime('%H:%M', time.localtime(hit[0] + RETRY.get(sid, 900)))})")
    try:
        r = fn()
    except Exception as e:
        _fails[sid] = (time.time(), str(e)[:200])
        raise
    _fails.pop(sid, None)
    return r


def collect(s, keys=None):
    keys = keys or {}
    w = s.get("watch", {})
    pl = places(s)
    jobs = {
        "board": lambda: from_board(s), "nws": lambda: nws_extra(pl), "quakes": lambda: quakes(pl, w),
        "gdacs": lambda: gdacs_events(pl), "tsunami": lambda: tsunami(pl), "volcano": lambda: volcanoes(pl),
        "ercot": ercot, "faa": lambda: faa(w), "kev": lambda: kev(w), "cisa": lambda: cisa_adv(w), "who": lambda: who(w),
        "travel": lambda: travel(w), "recalls": lambda: recalls(pl, w), "ioda": lambda: ioda(pl), "status": lambda: status_pages(w),
    }
    for sid, fn in _keyed_jobs(keys, pl, w).items():
        if keyed.has(keys, sid):
            jobs[sid] = (lambda sid=sid, fn=fn: _guard(sid, fn))
    futs = {k: POOL.submit(fn) for k, fn in jobs.items()}
    secrets = [v for v in keys.values() if isinstance(v, str) and len(v) >= 4]
    items, status, sources, fires = [], [], [], []
    for sid, name, cat, tier, home in SOURCES:
        row = {"id": sid, "name": name, "cat": cat, "tier": tier, "url": home, "ok": True, "n": 0}
        if sid in keyed.KEYS:
            row.update(keyed=True, signup=keyed.KEYS[sid][1], how=keyed.KEYS[sid][2], needs=keyed.KEYS[sid][0])
        if sid not in futs:
            row.update(off=True)
            sources.append(row)
            continue
        try:
            r = futs[sid].result(timeout=60)
            if sid == "firms":
                r, fires = r
            elif isinstance(r, tuple):
                r, st = r
                status += st
            items += r
            row["n"] = len(r)
        except Exception as e:
            msg = str(e)[:200]
            for sec in secrets:   # never echo a key back to the page
                msg = msg.replace(sec, "***")
            row.update(ok=False, error=msg)
        sources.append(row)
    seen, uniq = set(), []
    for it in items:
        if it["id"] not in seen:
            seen.add(it["id"])
            it["eff"] = effective(it)
            uniq.append(it)
    uniq.sort(key=lambda i: (-i["eff"], -i["lvl"], -(i.get("t") or 0)))
    cats = {}
    for it in uniq:
        c = cats.setdefault(it["cat"], {"n": 0, "local": 0, "lvl": 0})
        c["n"] += 1
        c["local"] += it["local"]
        c["lvl"] = max(c["lvl"], it["eff"])
    level = max([i["eff"] for i in uniq] + [st["lvl"] for st in status], default=0)
    return {"t": time.time(), "level": LEVELS[level], "level_n": level, "items": uniq, "cats": cats, "status": status,
            "sources": sources, "fires": fires,
            "places": [{k: p[k] for k in ("name", "km", "place", "lat", "lon") if k in p} for p in pl],
            "local": sum(i["local"] for i in uniq)}


def watch(s, keys=None):
    """Whole collection, cached briefly so the tile and the page can both poll."""
    return cached("w:all", 60, lambda: collect(s, keys))
