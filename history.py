"""Frequently and recently visited sites, read from the browsers on this PC.

Firefox (places.sqlite) and Chromium browsers (Chrome, Edge, Brave, Chromium:
their History file). The live files are locked or mid-write while the browser
runs, so each is copied (with its -wal journal) to a temp folder and read
from there. One tile per site: pages are folded into their host, with a
leading "www." dropped. Local addresses and sites you already have as links
or apps are left out. Nothing leaves this PC: the result goes only to the
start page on 127.0.0.1.
"""
import ipaddress
import os
import shutil
import sqlite3
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path

WINDOWS = os.name == "nt"
HOME = Path.home()
TTL = 300   # seconds between re-reads of the browser history
_lock = threading.Lock()
_cache = {"at": 0, "key": None, "sites": []}

# second-level labels that belong to the suffix (bbc.co.uk -> bbc)
_FILES = {"cdn", "media", "static", "img", "images", "assets", "files", "download", "dl"}
_SLD = {"co", "com", "org", "net", "gov", "ac", "edu"}


def _firefox_dbs():
    if WINDOWS:
        roots = [Path(os.environ.get("APPDATA", HOME / "AppData/Roaming")) / "Mozilla/Firefox"]
    else:
        roots = [HOME / ".mozilla/firefox", HOME / ".var/app/org.mozilla.firefox/.mozilla/firefox",
                 HOME / "snap/firefox/common/.mozilla/firefox"]
    for root in roots:
        yield from root.glob("**/places.sqlite") if root.is_dir() else ()


def _chromium_dbs():
    if WINDOWS:
        base = Path(os.environ.get("LOCALAPPDATA", HOME / "AppData/Local"))
        roots = [base / "Google/Chrome/User Data", base / "Microsoft/Edge/User Data",
                 base / "BraveSoftware/Brave-Browser/User Data", base / "Chromium/User Data"]
    else:
        c = HOME / ".config"
        roots = [c / "google-chrome", c / "chromium", c / "microsoft-edge", c / "BraveSoftware/Brave-Browser",
                 HOME / ".var/app/com.google.Chrome/config/google-chrome"]
    for root in roots:
        if root.is_dir():
            for prof in root.iterdir():
                if (prof / "History").is_file():
                    yield prof / "History"


def _query(db, sql):
    """Run sql on a private copy of db (the browser keeps the real one locked)."""
    with tempfile.TemporaryDirectory(prefix="homebase-hist-") as tmp:
        dst = Path(tmp) / "h.sqlite"
        try:
            shutil.copyfile(db, dst)
            for ext in ("-wal", "-journal"):
                if Path(str(db) + ext).exists():
                    shutil.copyfile(str(db) + ext, str(dst) + ext)
        except OSError:
            return []
        con = sqlite3.connect(dst)
        try:
            return con.execute(sql).fetchall()
        except sqlite3.Error:
            return []
        finally:
            con.close()


def _host(url):
    p = urllib.parse.urlsplit(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        return None, None
    h = p.hostname.lower()
    try:
        if ipaddress.ip_address(h):
            return None, None   # bare IPs are LAN gear, not web sites
    except ValueError:
        pass
    if h == "localhost" or h.endswith((".local", ".lan", ".home", ".internal")) or "." not in h:
        return None, None
    h = h[4:] if h.startswith("www.") else h
    if h.split(".")[0] in _FILES or "usercontent" in h:
        return None, None   # file hosts (images pasted in chats) aren't sites you'd go back to
    return h, f"{p.scheme}://{p.netloc}/"


def _domain(host):
    """The registrable part: pages.ebay.com -> ebay.com, news.bbc.co.uk -> bbc.co.uk."""
    parts = host.split(".")
    n = 3 if len(parts) >= 3 and parts[-2] in _SLD and len(parts[-1]) == 2 else 2
    return ".".join(parts[-n:])


def site(url, whole=False):
    """The host to exclude for url: its own host, or with whole its registrable domain."""
    h = (urllib.parse.urlsplit(url).hostname or "").lower().removeprefix("www.")
    return _domain(h) if whole and h else h


def _name(host):
    parts = host.split(".")
    if len(parts) >= 3 and parts[-2] in _SLD and len(parts[-1]) == 2:
        parts = parts[:-2]
    elif len(parts) >= 2:
        parts = parts[:-1]
    return ".".join(parts)[:40]


def _collect():
    """{host: {"url", "visits", "last"}} merged over every browser profile. last is unix seconds."""
    sites = {}

    def add(url, visits, last):
        host, origin = _host(url)
        if not host:
            return
        s = sites.setdefault(host, {"url": origin, "visits": 0, "last": 0})
        s["visits"] += visits or 0
        s["last"] = max(s["last"], last or 0)
        if origin.startswith("https://"):
            s["url"] = origin

    since = int((time.time() - 90 * 86400) * 1e6)
    for db in _firefox_dbs():   # microseconds since 1970
        for url, n, last in _query(db, f"""SELECT url, visit_count, last_visit_date FROM moz_places
                                           WHERE hidden = 0 AND last_visit_date > {since}"""):
            add(url, n, (last or 0) / 1e6)
    epoch = 11644473600   # Chromium counts microseconds from 1601
    for db in _chromium_dbs():
        for url, n, last in _query(db, f"""SELECT url, visit_count, last_visit_time FROM urls
                                           WHERE hidden = 0 AND last_visit_time > {since + epoch * 1_000_000}"""):
            add(url, n, (last or 0) / 1e6 - epoch)
    return sites


def sites(cfg, skip_urls=()):
    """{"frequent": [...], "recent": [...]}, each a list of {name, url}.

    cfg is settings["history"]: frequent / recent (how many of each, 0 hides
    the group) and exclude (host names to leave out).
    """
    nf, nr = int(cfg.get("frequent", 8)), int(cfg.get("recent", 8))
    if nf <= 0 and nr <= 0:
        return {"frequent": [], "recent": []}
    with _lock:
        if time.time() - _cache["at"] > TTL:
            _cache.update(at=time.time(), sites=_collect())
        all_sites = _cache["sites"]
    skip = {_host(u)[0] for u in skip_urls}
    hidden = tuple(h.lower().removeprefix("www.") for h in cfg.get("exclude", []))
    rows = [(h, s) for h, s in all_sites.items()   # an excluded host takes its subdomains with it
            if h not in skip and not any(h == x or h.endswith("." + x) for x in hidden)]
    # frequent: visits in the last 90 days, a visit this week counting for more
    now = time.time()
    score = lambda s: s["visits"] * (2 if now - s["last"] < 7 * 86400 else 1)
    frequent = sorted(rows, key=lambda r: -score(r[1]))[:max(nf, 0)]
    taken = {h for h, _ in frequent}
    near = {_domain(h) for h in taken | skip if h}   # a site already on the page: skip its other hosts too
    # recent: one tile per site (login, checkout and cdn subdomains fold into it), opening
    # the site's most-visited host and named after the site
    by_domain = {}
    for h, s in rows:
        if h in taken or _domain(h) in near:
            continue
        d = by_domain.setdefault(_domain(h), {"last": 0, "best": (h, s)})
        d["last"] = max(d["last"], s["last"])
        if s["visits"] > d["best"][1]["visits"]:
            d["best"] = (h, s)
    recent = sorted(by_domain.items(), key=lambda kv: -kv[1]["last"])
    seen, picked = {_name(d) for d in near}, []
    for dom, v in recent:   # discordapp.com and discordapp.net are one tile
        if _name(dom) not in seen:
            seen.add(_name(dom))
            picked.append((dom, v))
    recent = [(dom if len(dom) < len(v["best"][0]) else v["best"][0], {"url": v["best"][1]["url"]}) for dom, v in picked[:max(nr, 0)]]
    tile = lambda r: {"name": _name(r[0]), "url": r[1]["url"]}
    return {"frequent": [tile(r) for r in frequent], "recent": [tile(r) for r in recent]}
