"""Outside data for the start page: XRP price, Star Citizen trade loops, news.

Each fetch is cached so the page can poll freely without hammering anyone.
"""
import json
import threading
import time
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


def trade_loops(cfg):
    """Best round trips right now for one ship, from player-reported UEX prices.

    A leg is buy at A, sell at B, same star system, sized to the ship and to the
    stock/demand UEX reports. A loop is the best leg A->B plus the best leg back
    B->A (or flying back empty). Only prices reported within `fresh_hours` count.
    """
    scu = cfg.get("ship_scu", 696)
    fresh = cfg.get("fresh_hours", 24) * 3600

    def fetch():
        terms = {t["id"]: t for t in _uex("terminals")}
        comms = {c["id"]: c for c in _uex("commodities")}
        rows, now = _uex("commodities_prices_all"), time.time()
        rows = [r for r in rows if now - (r.get("date_modified") or 0) < fresh]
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
                       "age_h": round((now - min(b["date_modified"], s["date_modified"])) / 3600, 1)}
                k = (b["id_terminal"], s["id_terminal"])
                if k not in best or leg["profit"] > best[k]["profit"]:
                    best[k] = leg
        loops, seen = [], set()
        for (a, b), out in best.items():
            if frozenset((a, b)) in seen:
                continue
            back = best.get((b, a))
            # if the return leg pays more, list the loop starting from that side
            if back and back["profit"] > out["profit"]:
                out, back = back, out
            seen.add(frozenset((a, b)))
            loops.append({"profit": out["profit"] + (back["profit"] if back else 0), "out": out, "back": back,
                          "invest": max(out["invest"], back["invest"] if back else 0), "system": out["system"]})
        loops.sort(key=lambda l: -l["profit"])
        return {"loops": loops[:10], "ship_scu": scu, "t": now, "prices": len(rows)}

    return cached("loops", 1800, fetch)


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
