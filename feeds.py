"""Outside data for the start page: XRP price, Star Citizen trade loops, news.

Each fetch is cached so the page can poll freely without hammering anyone.
"""
import html
import json
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

UA = "Mozilla/5.0 (X11; Linux x86_64) homebase"
_cache, _lock = {}, threading.Lock()


def _get(url, timeout=15):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read(8_000_000)


def cached(key, ttl, fn):
    """fn() result, cached for ttl seconds. On failure the last good value is kept."""
    now = time.time()
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
    try:
        val = fn()
    except Exception as e:  # network down, API changed: keep showing the old value
        if hit:
            return {**hit[1], "stale": True}
        return {"error": str(e)[:200]}
    with _lock:
        _cache[key] = (now, val)
    return val


def forget(prefix):
    """Drop cached values whose key starts with prefix (after settings or keys change)."""
    with _lock:
        for k in [k for k in _cache if k.startswith(prefix)]:
            del _cache[k]


# ---------- crypto ----------

def prices(coins):
    """{'ripple': {'usd': 1.31, 'usd_24h_change': 2.9}} from CoinGecko (no key)."""
    def fetch():
        ids = ",".join(c["id"] for c in coins)
        data = json.loads(_get(f"https://api.coingecko.com/api/v3/simple/price?ids={ids}"
                               "&vs_currencies=usd&include_24hr_change=true"))
        return {"coins": [{"id": c["id"], "symbol": c["symbol"], "usd": data.get(c["id"], {}).get("usd"),
                           "change": data.get(c["id"], {}).get("usd_24h_change")} for c in coins],
                "t": time.time()}
    return cached("prices", 60, fetch)


# ---------- Star Citizen trade loops (UEX Corp) ----------

UEX = "https://api.uexcorp.space/2.0/"


def _uex(endpoint):
    d = json.loads(_get(UEX + endpoint, timeout=30))
    if d.get("status") != "ok":
        raise ValueError(f"UEX {endpoint}: {d.get('status')}")
    return d["data"]


def _sane(price, avg):
    # UEX prices are player reports; skip ones far off that terminal's own average
    return not avg or 0.4 * avg <= price <= 2.5 * avg


def _loops(rows, terms, comms, scu, now):
    """Best round trips from one set of price rows (see trade_loops)."""
    system = lambda r: terms.get(r["id_terminal"], {}).get("star_system_name")
    buys = [r for r in rows if r["price_buy"] > 0 and r.get("status_buy") != 0
            and _sane(r["price_buy"], r.get("price_buy_avg"))]
    sells = [r for r in rows if r["price_sell"] > 0 and _sane(r["price_sell"], r.get("price_sell_avg"))]
    by_comm = {}
    for s in sells:
        by_comm.setdefault(s["id_commodity"], []).append(s)
    best = {}   # (from terminal, to terminal) -> best leg
    for b in buys:
        for s in by_comm.get(b["id_commodity"], []):
            if s["id_terminal"] == b["id_terminal"] or system(s) != system(b):
                continue
            margin = s["price_sell"] - b["price_buy"]
            if margin <= 0:
                continue
            cap = scu
            if b.get("scu_buy"):
                cap = min(cap, b["scu_buy"])
            if s.get("scu_sell"):
                cap = min(cap, s["scu_sell"])
            if cap < max(16, scu * 0.1):   # not worth the trip
                continue
            c = comms.get(b["id_commodity"], {})
            leg = {"commodity": b["commodity_name"], "from": _term_name(terms, b["id_terminal"]),
                   "to": _term_name(terms, s["id_terminal"]), "scu": cap, "buy": b["price_buy"],
                   "sell": s["price_sell"], "invest": b["price_buy"] * cap, "profit": margin * cap,
                   "illegal": bool(c.get("is_illegal")), "system": system(b),
                   "age_h": round((now - min(b["date_modified"], s["date_modified"])) / 3600, 1),
                   "from_at": _where(terms, b["id_terminal"]), "to_at": _where(terms, s["id_terminal"]),
                   "buy_age_h": round((now - b["date_modified"]) / 3600, 1), "sell_age_h": round((now - s["date_modified"]) / 3600, 1)}
            k = (b["id_terminal"], s["id_terminal"])
            if k not in best or leg["profit"] > best[k]["profit"]:
                best[k] = leg
    loops, seen = [], set()
    for (a, b), out in best.items():
        if frozenset((a, b)) in seen:
            continue
        back = best.get((b, a))
        if back and back["profit"] > out["profit"]:   # start from the side that pays more
            out, back = back, out
        seen.add(frozenset((a, b)))
        loops.append({"profit": out["profit"] + (back["profit"] if back else 0), "out": out, "back": back,
                      # cash to start: the first load, plus whatever selling it doesn't cover of the second
                      "invest": max(out["invest"], back["invest"] - out["profit"] if back else 0), "system": out["system"],
                      "age_h": max(out["age_h"], back["age_h"] if back else 0)})
    loops.sort(key=lambda l: -l["profit"])
    return loops


def _uex_raw(systems):
    """Everything the trade runs are worked out from, fetched once every 30 min for all ship sizes."""
    def fetch():
        terms = {t["id"]: t for t in _uex("terminals")}
        comms = {c["id"]: c for c in _uex("commodities")}
        rows = _uex("commodities_prices_all")
        # planets in orbital order (from their Stanton I / Pyro II names), for the run map
        roman = {"I": 1, "II": 2, "III": 3, "IV": 4, "V": 5, "VI": 6, "VII": 7, "VIII": 8}
        planets = {}
        try:
            for p in _uex("planets"):
                if p.get("is_available_live") and p.get("star_system_name") in systems:
                    n = roman.get((p.get("name_origin") or "").rsplit(" ", 1)[-1], 9)
                    planets.setdefault(p["star_system_name"], []).append((n, p["name"], p.get("name_origin") or p["name"]))
        except (OSError, ValueError):
            pass
        forget("loops:"); forget("shipbest:")   # worked out from the last download
        return {"terms": terms, "comms": comms, "rows": rows, "t": time.time(),
                "planets": {k: [{"name": n, "origin": o} for _, n, o in sorted(v)] for k, v in planets.items()}}
    return cached("uexraw", 1800, fetch)


def trade_loops(cfg, scu=None):
    """Best round trips right now for one ship, from player-reported UEX prices.

    A leg is buy at A, sell at B, same star system, sized to the ship and to the
    stock/demand UEX reports. A loop is the best leg A->B plus the best leg back
    B->A (or flying back empty). Prices from the last `fresh_hours` are used; a
    system with nothing that recent (Nyx gets few reports) falls back to older
    prices so every system still gets its best loop, with the age shown.
    scu overrides the ship's hold (the ship picker works out every ship this way).
    """
    scu = int(scu or cfg.get("ship_scu", 696))
    windows = [cfg.get("fresh_hours", 24), 72, 168, 720]
    systems = cfg.get("systems", ["Stanton", "Pyro", "Nyx"])
    raw = _uex_raw(tuple(systems))
    if "error" in raw:
        return {"error": raw["error"], "by_system": {}, "ship_scu": scu}

    def work():
        terms, comms, rows, now = raw["terms"], raw["comms"], raw["rows"], raw["t"]
        fresh = [r for r in rows if now - (r.get("date_modified") or 0) < windows[0] * 3600]
        loops = _loops(fresh, terms, comms, scu, now)
        by_system = {}
        route = lambda l: (l["out"]["commodity"], frozenset((l["out"]["from"], l["out"]["to"])))
        for sysname in systems:
            # freshest prices first; reach further back only until there are 3 different runs
            # (Nyx gets few reports, so its 24 h window can hold just one)
            got, keys, used = [], set(), windows[0]
            for hours in windows:
                pick = [l for l in (loops if hours == windows[0] else
                                    _loops([r for r in rows if now - (r.get("date_modified") or 0) < hours * 3600
                                            and terms.get(r["id_terminal"], {}).get("star_system_name") == sysname],
                                           terms, comms, scu, now))
                        if l["system"] == sysname]
                for l in pick:
                    if len(got) < 3 and route(l) not in keys:
                        got.append(l); keys.add(route(l)); used = hours
                if len(got) >= 3:
                    break
            if got:
                by_system[sysname] = {"loops": got, "window_h": used, "planets": raw["planets"].get(sysname, [])}
        return {"loops": loops[:10], "by_system": by_system, "ship_scu": scu, "t": now, "prices": len(fresh)}

    # keyed by the price download too, so a new download is never mixed with old results
    return cached(f"loops:{scu}:{windows[0]}:{raw['t']}", 1800, work)


_MAKERS = {"Musashi Industrial and Starflight Concern": "MISC", "Roberts Space Industries": "RSI",
           "Consolidated Outland": "C.O.", "Crusader Industries": "Crusader", "Origin Jumpworks": "Origin"}


def _maker(name):
    """The name players use: MISC, RSI, Drake, Anvil..."""
    name = html.unescape(name)   # UEX sends some names HTML-escaped ("Grey&apos;s")
    return _MAKERS.get(name) or (name.split(" ")[0] if name else "")


def _rsi_photo(photos):
    """The first of a ship's official store pictures on RSI's own media servers (UEX lists them), or "".
    Only the address: the page's <img> loads it in the browser, and shows the hold drawing if RSI won't serve it."""
    try:
        urls = json.loads(photos) if isinstance(photos, str) else (photos or [])
    except ValueError:
        return ""
    for u in urls:
        host = urllib.parse.urlsplit(str(u)).hostname or ""
        if u.startswith("https://") and (host == "robertsspaceindustries.com" or host.endswith(".robertsspaceindustries.com")):
            return u
    return ""


def ships():
    """Ships with a cargo hold, from UEX: what the ship picker shows."""
    def fetch():
        out = []
        for v in _uex("vehicles"):
            if not (v.get("is_spaceship") and (v.get("scu") or 0) > 0):
                continue
            boxes = [int(x) for x in str(v.get("container_sizes") or "").split(",") if x.strip().isdigit()]
            out.append({"id": v["id"], "name": v.get("name") or v.get("name_full") or "?", "full": v.get("name_full") or "",
                        "maker": _maker(v.get("company_name") or ""),
                        "scu": int(v["scu"]), "pad": v.get("pad_type") or "", "crew": str(v.get("crew") or ""),
                        "box": max(boxes) if boxes else 0, "cargo": bool(v.get("is_cargo")),
                        "photo": _rsi_photo(v.get("url_photos")), "store": v.get("url_store") or ""})
        out.sort(key=lambda x: (x["scu"], x["name"]))
        return {"ships": out}
    return cached("ships", 86400, fetch)


def ship_best(cfg):
    """{scu: {profit, invest, system}}: the best run each hold size can do right now, for the picker's cards."""
    raw = _uex_raw(tuple(cfg.get("systems", ["Stanton", "Pyro", "Nyx"])))
    holds = sorted({s["scu"] for s in ships().get("ships", [])})
    if "error" in raw or not holds:   # UEX is down: try again next time instead of keeping an empty answer
        return {"best": {}}

    def work():
        best = {}
        for scu in holds:
            top = None
            for sysname, v in trade_loops(cfg, scu).get("by_system", {}).items():
                l = v["loops"][0]
                if not top or l["profit"] > top["profit"]:
                    top = {"profit": l["profit"], "invest": l["invest"], "system": sysname}
            if top:
                best[scu] = top
        return {"best": best}
    return cached(f"shipbest:{raw.get('t')}", 1800, work)


def _where(terms, tid):
    """Where a terminal is, for the run's map and directions: planet, moon, orbit and the place itself."""
    t = terms.get(tid, {})
    kind = ("station" if t.get("space_station_name") else "city" if t.get("city_name")
            else "outpost" if t.get("outpost_name") else "other")
    return {"planet": t.get("planet_name") or "", "moon": t.get("moon_name") or "", "orbit": t.get("orbit_name") or "",
            "place": t.get("space_station_name") or t.get("city_name") or t.get("outpost_name") or "", "kind": kind,
            "terminal": t.get("name") or ""}


def _term_name(terms, tid):
    t = terms.get(tid, {})
    return t.get("displayname") or t.get("nickname") or t.get("name") or f"Terminal {tid}"


# ---------- news (RSS) ----------

def news(feeds):
    def fetch():
        out = []
        for f in feeds:
            try:
                root = ET.fromstring(_get(f["url"]))
            except Exception as e:
                out.append({"name": f["name"], "items": [], "error": str(e)[:120]})
                continue
            items = []
            for it in root.iter("item"):
                title = (it.findtext("title") or "").strip()
                link = (it.findtext("link") or "").strip()
                src = it.find("source")
                source = (src.text or "").strip() if src is not None else ""
                if source and title.endswith(" - " + source):   # Google News appends the source
                    title = title[: -len(source) - 3]
                try:
                    when = parsedate_to_datetime(it.findtext("pubDate")).timestamp()
                except Exception:
                    when = None
                if title and link.startswith(("http://", "https://")):
                    items.append({"title": title, "url": link, "source": source, "t": when})
            items.sort(key=lambda i: -(i["t"] or 0))
            out.append({"name": f["name"], "items": items[: f.get("count", 8)]})
        return {"feeds": out, "t": time.time()}

    return cached("news", 900, fetch)
