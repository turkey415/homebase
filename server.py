#!/usr/bin/env python3
"""homebase: a browser start page for this PC.

Shows your apps (up or down), the git repos on the machine, systemd
services, any other local web pages, and your own links. Standard
library only. Listens on 127.0.0.1 so only this PC can reach it.

Config and your links live in ~/.config/homebase/ (copied from
defaults/ on first run).
"""
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import alerts
import extras
import feeds
import history
import keyed
import power
import sensors
import locks
import system
import tls
import ups
import watch

__version__ = "0.16.0"

HERE = Path(__file__).resolve().parent
WINDOWS = os.name == "nt"
if WINDOWS:
    _appdata = Path(os.environ.get("APPDATA", "~/AppData/Roaming")).expanduser()
    _local = Path(os.environ.get("LOCALAPPDATA", "~/AppData/Local")).expanduser()
    CONF = Path(os.environ.get("HOMEBASE_CONFIG", _appdata / "homebase"))
    STATE = _local / "homebase" / "logs"
    CACHE = _local / "homebase" / "cache"
    NO_WINDOW = subprocess.CREATE_NO_WINDOW   # no console flashing up under pythonw
else:
    CONF = Path(os.environ.get("HOMEBASE_CONFIG", "~/.config/homebase")).expanduser()
    STATE = Path("~/.local/state/homebase").expanduser()
    CACHE = Path("~/.cache/homebase").expanduser()
    NO_WINDOW = 0
HOME = Path.home()
POOL = ThreadPoolExecutor(max_workers=24)
MINE = "turkey415"


def power_keys():
    try:
        k = json.loads((CONF / "keys.json").read_text())
        return {n: k.get(n) for n in ("shelly_cloud_key", "shelly_cloud_server")}
    except (OSError, ValueError):
        return {}


def load_keys():
    """API keys for World Watch sources (keys.json, owner-only). Never sent to the page."""
    path = CONF / "keys.json"
    try:
        return {k: v for k, v in json.loads(path.read_text()).items() if k in keyed.NAMES and v}
    except (OSError, ValueError):
        return {}


def save_keys(changes):
    try:     # start from the whole file: it also holds keys that aren't World Watch's (ha_token, shelly_cloud_*)
        keys = {k: v for k, v in json.loads((CONF / "keys.json").read_text()).items() if v}
    except (OSError, ValueError):
        keys = {}
    for k, v in changes.items():
        if k not in keyed.NAMES:
            raise ValueError(f"unknown key {k}")
        v = str(v or "").strip()
        if v:
            keys[k] = v[:500]
        else:
            keys.pop(k, None)
    path = CONF / "keys.json"
    CONF.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(keys, f, indent=2)
    os.replace(tmp, path)
    feeds.forget("w:")   # refetch everything with the new keys
    return {k: bool(keys.get(k)) for k in keyed.NAMES}


def load(name):
    path = CONF / name
    if not path.exists():
        CONF.mkdir(parents=True, exist_ok=True)
        shutil.copy(HERE / "defaults" / name, path)
    data = json.loads(path.read_text())
    if name == "settings.json":   # new settings get their defaults
        data = {**json.loads((HERE / "defaults" / name).read_text()), **data}
    return data


def clean_layout(data):
    """The board's box order and widths, as the page sends them from Arrange."""
    if not isinstance(data, dict):
        raise ValueError("expected an object")
    ok = lambda k: isinstance(k, str) and re.fullmatch(r"[a-z][a-z0-9-]{0,29}", k)
    order = [k for k in data.get("order", []) if ok(k)][:60]
    spans = {k: int(v) for k, v in (data.get("spans") or {}).items() if ok(k) and isinstance(v, int) and 1 <= v <= 12}
    return {"order": order, "spans": spans}


PIN_MAX = 12   # pinned ships; the page says the same


def ship_now(t):
    """The ship the trade runs are sized for, and whether it's still the out-of-the-box one."""
    return {"id": t.get("ship_id"), "name": t.get("ship", ""), "scu": t.get("ship_scu"),
            "default": not t.get("ship_id") and (t.get("ship"), t.get("ship_scu")) == ("C2 Hercules", 696)}


def set_ship(sid, own=None):
    """Pick the ship to size trade runs for, or (with own) add/remove it from your hangar."""
    ship = next((x for x in feeds.ships().get("ships", []) if x["id"] == sid), None)
    if not ship:
        raise ValueError("unknown ship")
    path = CONF / "settings.json"   # edit the file itself, so defaults aren't written into it
    raw = json.loads(path.read_text()) if path.exists() else {}
    t = {**load("settings.json")["trade"], **raw.get("trade", {})}
    if own is None:
        t.update(ship=ship["name"], ship_scu=ship["scu"], ship_id=ship["id"])
    else:
        hangar = [x for x in t.get("hangar", []) if x != ship["id"]]
        if own and len(hangar) >= PIN_MAX:
            raise ValueError(f"you can pin up to {PIN_MAX} ships")
        t["hangar"] = hangar + [ship["id"]] if own else hangar
    raw["trade"] = t
    save("settings.json", raw)
    return {"current": ship_now(t), "hangar": t.get("hangar", [])}


def set_owned(ids):
    """The ships in your RSI hangar, as matched from a HangarXPLOR export on the page. Replaces the last import."""
    if not isinstance(ids, list):
        raise ValueError("owned must be a list of ship ids")
    known = {x["id"] for x in feeds.ships().get("ships", [])}
    owned = sorted({int(i) for i in ids if isinstance(i, int) and i in known})
    path = CONF / "settings.json"
    raw = json.loads(path.read_text()) if path.exists() else {}
    t = {**load("settings.json")["trade"], **raw.get("trade", {})}
    t["owned"], t["owned_at"] = owned, time.strftime("%Y-%m-%d")
    raw["trade"] = t
    save("settings.json", raw)
    return {"owned": owned, "owned_at": t["owned_at"]}


def browsed():
    """Frequent and recent sites from this PC's browsers, minus your own links and apps."""
    mine = [l["url"] for l in load("links.json")] + [a["url"] for a in load("apps.json") if a.get("url")]
    return history.sites(load("settings.json").get("history", {}), mine)


def hide_site(url, whole=False):
    host = history.site(url, whole)
    if not host:
        raise ValueError("bad url")
    path = CONF / "settings.json"   # edit the file itself, so defaults aren't written into it
    raw = json.loads(path.read_text()) if path.exists() else {}
    cfg = {**load("settings.json").get("history", {}), **raw.get("history", {})}
    cfg["exclude"] = sorted(set(cfg.get("exclude", [])) | {host})
    raw["history"] = cfg
    save("settings.json", raw)


def save(name, data):
    tmp = CONF / (name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    tmp.replace(CONF / name)


def expand(p):
    return str(Path(os.path.expandvars(p)).expanduser())


def run(cmd, cwd=None, timeout=5):
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout,
                           creationflags=NO_WINDOW, errors="replace")
        return r.stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


# ---------- apps ----------

def url_target(url):
    u = urllib.parse.urlsplit(url)
    port = u.port or (443 if u.scheme == "https" else 80)
    return u.hostname, port


def tcp_up(host, port, timeout=0.8):
    t = time.monotonic()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return round((time.monotonic() - t) * 1000)
    except OSError:
        return None


def app_status(app):
    host, port = url_target(app["url"])
    ms = tcp_up(host, port)
    return {**app, "up": ms is not None, "ms": ms, "port": port, "local": host in ("127.0.0.1", "localhost")}


# ---------- services ----------

def unit_info(units, user):
    if not units:
        return []
    cmd = ["systemctl"] + (["--user"] if user else []) + [
        "show", "-p", "Id,Description,ActiveState,SubState,UnitFileState,ActiveEnterTimestamp,LoadState", "--"] + units
    out, rows, cur = run(cmd), [], {}
    for line in out.splitlines() + [""]:
        if not line.strip():
            if cur:
                rows.append(cur)
            cur = {}
            continue
        k, _, v = line.partition("=")
        cur[k] = v
    res = []
    for r in rows:
        if r.get("LoadState") == "not-found":
            continue
        res.append({"unit": r.get("Id"), "desc": r.get("Description", ""), "active": r.get("ActiveState"),
                    "sub": r.get("SubState"), "enabled": r.get("UnitFileState", ""),
                    "since": r.get("ActiveEnterTimestamp", ""), "user": user})
    return res


def user_units():
    d = HOME / ".config/systemd/user"
    names = {p.name for p in d.glob("*.service")} | {p.name for p in d.glob("*.timer")} if d.exists() else set()
    for a in load("apps.json"):
        if a.get("service"):
            names.add(a["service"])
    return sorted(names)


def win_services(names):
    """Windows services from settings (view-only: starting them needs admin)."""
    res = []
    for name in names:
        out = run(["sc", "query", name])
        state = re.search(r"STATE\s*:\s*\d+\s+(\w+)", out)
        if not state:
            continue
        conf = run(["sc", "qc", name])
        start = re.search(r"START_TYPE\s*:\s*\d+\s+(\w+)", conf)
        disp = re.search(r"DISPLAY_NAME\s*:\s*(.+)", conf)
        st = state.group(1).upper()
        res.append({"unit": name, "desc": disp.group(1).strip() if disp else "",
                    "active": "active" if st == "RUNNING" else "inactive", "sub": st.lower(),
                    "enabled": (start.group(1).lower().replace("_start", "") if start else ""),
                    "since": "", "user": False})
    return res


# Windows has no user services: things that start at login are Startup-folder shortcuts.
# homebase itself, plus any app with "proc" (its .exe name) and "start", is listed as one,
# and homebase stops and restarts them itself.

def startup_link(name):
    d = Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs/Startup"
    return (d / f"{name}.lnk").exists()


def win_running():
    names = set()
    for line in run(["tasklist", "/FO", "CSV", "/NH"]).splitlines():
        names.add(line.split('","')[0].strip('"').lower())
    return names


def login_apps():
    return [a for a in load("apps.json") if a.get("proc") and a.get("start")]


def win_login_items():
    running = win_running()
    rows = [{"unit": "homebase", "desc": "This start page", "active": "active", "sub": "running",
             "enabled": "at login" if startup_link("homebase") else "manual", "since": "", "user": True, "self": True}]
    for a in login_apps():
        up = a["proc"].lower() in running
        rows.append({"unit": a["id"], "desc": a.get("desc") or a["name"], "active": "active" if up else "inactive",
                     "sub": "running" if up else "stopped",
                     "enabled": "at login" if startup_link(a["name"]) else "manual", "since": "", "user": True})
    return rows


def login_action(unit, action):
    if unit == "homebase":
        if action != "restart":
            raise ValueError("homebase can only be restarted from here")
        # a new copy waits for this one to let go of the port (see the bind retry below)
        subprocess.Popen([sys.executable, str(HERE / "server.py")] + sys.argv[1:], cwd=str(HERE),
                         creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS | NO_WINDOW,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        threading.Timer(0.5, os._exit, (0,)).start()
        return
    app = next((a for a in login_apps() if a["id"] == unit), None)
    if not app:
        raise ValueError("unknown unit")
    if action in ("stop", "restart"):
        run(["taskkill", "/IM", app["proc"], "/T", "/F"], timeout=10)
        for _ in range(20):
            if app["proc"].lower() not in win_running():
                break
            time.sleep(0.25)
    if action in ("start", "restart"):
        start_app(app)


def services():
    s = load("settings.json")
    if WINDOWS:
        return win_login_items() + win_services(s.get("windows_services", []))
    return unit_info(user_units(), True) + unit_info(s.get("system_services", []), False)


# ---------- other local web pages ----------

TITLE = re.compile(rb"<title[^>]*>(.*?)</title>", re.I | re.S)
_ssl = ssl.create_default_context()
_ssl.check_hostname = False
_ssl.verify_mode = ssl.CERT_NONE


def http_probe(port):
    for tls in (False, True):
        try:
            s = socket.create_connection(("127.0.0.1", port), timeout=0.7)
            if tls:
                s = _ssl.wrap_socket(s)
            s.settimeout(1.0)
            s.sendall(b"GET / HTTP/1.0\r\nHost: localhost\r\nUser-Agent: homebase\r\n\r\n")
            data = b""
            while len(data) < 65536:
                chunk = s.recv(8192)
                if not chunk:
                    break
                data += chunk
            s.close()
        except (OSError, ssl.SSLError):
            continue
        code = re.match(rb"HTTP/[\d.]+ (\d{3})", data)
        if code:
            if int(code.group(1)) >= 400:   # Discord RPC, Dropbox and the like: not a page
                return None
            m = TITLE.search(data)
            title = m.group(1).decode("utf-8", "replace").strip() if m else ""
            return ("https" if tls else "http"), re.sub(r"\s+", " ", title)[:80]
    return None


def listening_windows():
    names = {}
    for line in run(["tasklist", "/FO", "CSV", "/NH"]).splitlines():
        parts = [p.strip('"') for p in line.split('","')]
        if len(parts) > 1:
            names[parts[1]] = parts[0].removesuffix(".exe")
    found = {}
    for line in run(["netstat", "-ano", "-p", "TCP"]).splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[3] != "LISTENING":
            continue
        host, _, port = parts[1].rpartition(":")
        if port.isdigit() and (host in ("0.0.0.0", "[::]") or host.startswith("127.")):
            found.setdefault(int(port), names.get(parts[4], ""))
    return found


def listening():
    if WINDOWS:
        return listening_windows()
    out = run(["ss", "-ltnpH"])
    found = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        addr = parts[3]
        host, _, port = addr.rpartition(":")
        if not port.isdigit():
            continue
        # only things this PC can reach on loopback
        if not (host in ("0.0.0.0", "*", "[::]", "[::1]") or host.startswith("127.")):
            continue
        proc = re.search(r'\(\("([^"]+)"', line)
        found.setdefault(int(port), proc.group(1) if proc else "")
    return found


_probe_cache = {}   # (port, process) -> (time, result)
PROBE_TTL = 120     # web pages: check again after 2 min
NOT_WEB_TTL = 6 * 3600   # anything else: leave it alone for hours (HyperHDR logs every poke)


def cached_probe(port, proc):
    key, now = (port, proc), time.time()
    hit = _probe_cache.get(key)
    if hit and now - hit[0] < (PROBE_TTL if hit[1] else NOT_WEB_TTL):
        return hit[1]
    res = http_probe(port)
    _probe_cache[key] = (now, res)
    return res


def web_pages(skip):
    ports = {p: n for p, n in listening().items() if p not in skip and p != PORT}
    results = list(POOL.map(lambda p: (p, cached_probe(p, ports[p])), sorted(ports)))
    pages = []
    for port, hit in results:
        if hit:
            scheme, title = hit
            pages.append({"port": port, "proc": ports[port], "title": title,
                          "url": f"{scheme}://localhost:{port}/"})
    return pages


# ---------- repos ----------

_repo_cache = {"t": 0, "data": []}


def find_repos():
    s = load("settings.json")
    skip, depth, found = set(s.get("repo_skip", [])), s.get("repo_depth", 3), []
    for root in s.get("repo_roots", ["~"]):
        root = Path(expand(root))
        stack = [(root, 0)]
        while stack:
            d, lvl = stack.pop()
            if (d / ".git").exists():
                found.append(d)
                continue
            if lvl >= depth:
                continue
            try:
                for c in d.iterdir():
                    if c.is_dir() and not c.is_symlink() and c.name not in skip and not (lvl == 0 and c.name.startswith(".")):
                        stack.append((c, lvl + 1))
            except OSError:
                pass
    return sorted(set(found), key=lambda p: p.name.lower())


def github_url(remote):
    m = re.match(r"(?:git@github\.com:|https://github\.com/)([^/]+/[^/]+?)(?:\.git)?/?$", remote.strip())
    return f"https://github.com/{m.group(1)}" if m else ""


def repo_info(path):
    p = str(path)
    st = run(["git", "-C", p, "status", "--porcelain=v1", "-b"]).splitlines()
    head = st[0] if st else ""
    branch = re.match(r"## (?:No commits yet on )?([^.\s]+)", head)
    ahead = re.search(r"ahead (\d+)", head)
    behind = re.search(r"behind (\d+)", head)
    log = run(["git", "-C", p, "log", "-1", "--format=%ct%x00%cr%x00%s"]).strip().split("\x00")
    remote = run(["git", "-C", p, "remote", "get-url", "origin"]).strip()
    return {
        "name": path.name, "path": p.replace(str(HOME), "~", 1),
        "branch": branch.group(1) if branch else "?",
        "dirty": max(len(st) - 1, 0),
        "ahead": int(ahead.group(1)) if ahead else 0, "behind": int(behind.group(1)) if behind else 0,
        "when": int(log[0]) if log and log[0].isdigit() else 0,
        "ago": log[1] if len(log) > 1 else "", "msg": log[2] if len(log) > 2 else "",
        "github": github_url(remote),
        "mine": not remote or github_url(remote).lower().startswith(f"https://github.com/{MINE.lower()}/"),
    }


def repos(force=False):
    if force or time.time() - _repo_cache["t"] > 30:
        _repo_cache["data"] = list(POOL.map(repo_info, find_repos()))
        _repo_cache["t"] = time.time()
    return _repo_cache["data"]


# ---------- link icons ----------
# Each site's own best icon (apple-touch-icon or the largest <link rel=icon>),
# fetched once and cached in ~/.cache/homebase/icons. Misses are retried after a day.

import hashlib
import ipaddress
import urllib.request
from html.parser import HTMLParser

ICONS = CACHE / "icons"
POWER = power.Power(CACHE)
UPS = ups.Ups(CACHE)
UA = "Mozilla/5.0 (X11; Linux x86_64) homebase/" + __version__


class _IconLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.found = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        rel = (a.get("rel") or "").lower()
        if tag == "link" and "icon" in rel and a.get("href"):
            size = max([int(x) for x in re.findall(r"(\d+)x\d+", a.get("sizes") or "")] or [0])
            if "apple-touch" in rel:
                size = max(size, 180)
            if (a.get("type") or "").endswith("svg") or a["href"].split("?")[0].endswith(".svg"):
                size = max(size, 256)
            self.found.append((size, a["href"]))


def _private(host):
    try:
        return ipaddress.ip_address(host).is_private or host == "localhost"
    except ValueError:
        return host == "localhost" or host.endswith(".local")


def _get(url, limit=600_000):
    host = urllib.parse.urlsplit(url).hostname or ""
    ctx = _ssl if _private(host) else None   # LAN gear uses self-signed certs
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=5, context=ctx) as r:
        return r.read(limit), r.headers.get("Content-Type", ""), r.geturl()


def _fetch_icon(url):
    parts = urllib.parse.urlsplit(url)
    origin = f"{parts.scheme}://{parts.netloc}"
    cands = []
    for page in (url, origin + "/"):
        try:
            html, ctype, final = _get(page)
            if "html" in ctype:
                p = _IconLinks()
                p.feed(html.decode("utf-8", "replace"))
                cands += [(sz, urllib.parse.urljoin(final, href)) for sz, href in p.found]
                break
        except Exception:
            continue
    cands.sort(key=lambda c: -c[0])
    tries = [c[1] for c in cands] + [origin + "/apple-touch-icon.png", origin + "/favicon.ico"]
    for t in tries:
        try:
            body, ctype, _ = _get(t)
        except Exception:
            continue
        if body and (ctype.startswith("image/") or t.endswith((".ico", ".png", ".svg"))):
            if not ctype.startswith("image/"):
                ctype = "image/svg+xml" if t.endswith(".svg") else "image/png" if t.endswith(".png") else "image/x-icon"
            return body, ctype.split(";")[0]
    return None


def icon_for(url):
    ICONS.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha1(url.encode()).hexdigest()
    data, meta = ICONS / key, ICONS / (key + ".type")
    if meta.exists():
        ctype = meta.read_text()
        if ctype:
            return data.read_bytes(), ctype
        if time.time() - meta.stat().st_mtime < 86400:
            return None
    hit = _fetch_icon(url)
    if hit:
        data.write_bytes(hit[0])
        meta.write_text(hit[1])
    else:
        meta.write_text("")
    return hit


# ---------- actions ----------

def start_app(app):
    STATE.mkdir(parents=True, exist_ok=True)
    log = open(STATE / f"{app['id']}.log", "ab")
    extra = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS | NO_WINDOW}
             if WINDOWS else {"start_new_session": True})
    subprocess.Popen(os.path.expandvars(app["start"]), shell=True, cwd=expand(app.get("cwd", "~")),
                     stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, **extra)


def port_pid(port):
    """PID of the process listening on this local port (Linux), or None."""
    for line in run(["ss", "-ltnpH", f"sport = :{port}"]).splitlines():
        m = re.search(r"pid=(\d+)", line)
        if m:
            return int(m.group(1))
    return None


def app_action(app, action):
    """Stop or restart an app that homebase starts with a command (not a service)."""
    import signal
    if WINDOWS or not app.get("start"):
        raise ValueError("only apps with a start command")
    host, port = url_target(app["url"])
    if host not in ("127.0.0.1", "localhost"):
        raise ValueError("not a local app")
    pid = port_pid(port)
    if pid:
        os.kill(pid, signal.SIGTERM)
        for _ in range(40):   # up to 8 s for the port to free up
            if not tcp_up(host, port, 0.2):
                break
            time.sleep(0.2)
        else:
            os.kill(pid, signal.SIGKILL)
            time.sleep(0.5)
    if action == "restart":
        start_app(app)
    elif action != "stop":
        raise ValueError("bad action")


def logs(app_id=None, unit=None, lines=120):
    if unit:
        if unit not in user_units():
            raise ValueError("unknown unit")
        return run(["journalctl", "--user", "-u", unit, "-n", str(lines), "--no-pager", "-o", "short-iso"], timeout=10) or "(no log lines)"
    app = next(a for a in load("apps.json") if a["id"] == app_id)
    if app.get("service"):
        return logs(unit=app["service"], lines=lines)
    f = STATE / f"{app['id']}.log"
    if not f.exists():
        return "(no log yet: homebase only logs apps it started)"
    with open(f, "rb") as fh:
        fh.seek(0, 2)
        fh.seek(max(0, fh.tell() - 100_000))
        return "\n".join(fh.read().decode("utf-8", "replace").splitlines()[-lines:]) or "(log is empty)"


def service_action(unit, action, user):
    if action not in ("start", "stop", "restart"):
        raise ValueError("bad action")
    if WINDOWS and user:
        return login_action(unit, action)
    if user and unit not in user_units():
        raise ValueError("unknown unit")
    if not user or WINDOWS:
        raise ValueError("system services are view-only")
    r = subprocess.run(["systemctl", "--user", action, unit], capture_output=True, text=True, timeout=20)
    if r.returncode:
        raise ValueError(r.stderr.strip() or "failed")


# ---------- web ----------

# panels that need this house's hardware (Shellys, WLED, Schlage locks, Linux sensors);
# a Windows install hides them unless settings.hide_panels says otherwise
WIN_HIDE = ["backlight", "locks", "power", "temps"]


def page():
    s = load("settings.json")
    opts = {"hide": s.get("hide_panels", WIN_HIDE if WINDOWS else []),
            "zipEdit": bool(s.get("zip_edit", WINDOWS)), "layout": load("layout.json")}
    html = (HERE / "index.html").read_text(encoding="utf-8")
    return html.replace("<script>", f"<script>window.HB = {json.dumps(opts)};</script>\n<script>", 1).encode()


def set_zip(z):
    """Save settings.alerts.zip (Weather card and the emergency board both read it)."""
    z = str(z or "").strip()
    if z and not (len(z) == 5 and z.isdigit()):
        raise ValueError("ZIP must be 5 digits")
    loc = alerts.where({"zip": z}) if z else None
    if z and not loc:
        raise ValueError(f"ZIP {z} not found")
    path = CONF / "settings.json"
    raw = json.loads(path.read_text()) if path.exists() else {}
    a = raw.get("alerts") or dict(load("settings.json")["alerts"])
    a["zip"] = z
    a["state"] = ""        # the state comes from the ZIP
    raw["alerts"] = a
    save("settings.json", raw)
    return {"zip": z, "place": (loc or {}).get("place", "")}

def news_topic(action, name):
    """Add a Wire tab that follows a Google News search, or remove a tab. Returns the fresh news."""
    from urllib.parse import quote_plus
    name = " ".join(str(name or "").split())[:40]
    if not name:
        raise ValueError("type a subject")
    path = CONF / "settings.json"
    raw = json.loads(path.read_text()) if path.exists() else {}
    tabs = list(raw.get("news") or load("settings.json")["news"])
    have = [t for t in tabs if t["name"].lower() == name.lower()]
    if action == "add" and not have:
        tabs.append({"name": name, "url": f"https://news.google.com/rss/search?q={quote_plus(name)}&hl=en-US&gl=US&ceid=US:en"})
    elif action == "remove":
        if not have:
            raise ValueError(f"no tab named {name}")
        if len(tabs) == 1:
            raise ValueError("keep at least one tab")
        tabs = [t for t in tabs if t not in have]
    elif action != "add":
        raise ValueError("action must be add or remove")
    raw["news"] = tabs
    save("settings.json", raw)
    feeds.forget("news")
    return feeds.news(tabs)


def status():
    apps = load("apps.json")
    fut_apps = POOL.submit(lambda: list(POOL.map(app_status, apps)))
    fut_svc = POOL.submit(services)
    skip = {url_target(a["url"])[1] for a in apps if url_target(a["url"])[0] in ("127.0.0.1", "localhost")}
    fut_pages = POOL.submit(web_pages, skip)
    return {"apps": fut_apps.result(), "services": fut_svc.result(), "pages": fut_pages.result(),
            "host": socket.gethostname(), "version": __version__, "search": load("settings.json").get("search")}


class Handler(BaseHTTPRequestHandler):
    server_version = f"homebase/{__version__}"

    def log_message(self, *a):
        pass

    def send(self, code, body, ctype="application/json"):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def host_ok(self):
        # stops other web sites reaching this through DNS rebinding
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        return host in ("127.0.0.1", "localhost", "[::1]")

    def do_GET(self):
        if not self.host_ok():
            return self.send(403, {"error": "bad host"})
        path = urllib.parse.urlsplit(self.path).path
        if path == "/":
            return self.send(200, page(), "text/html; charset=utf-8")
        if path == "/api/status":
            return self.send(200, status())
        if path == "/api/repos":
            return self.send(200, repos("refresh" in self.path))
        if path == "/api/links":
            return self.send(200, load("links.json"))
        if path == "/api/history":
            return self.send(200, browsed())
        if path == "/api/ships":
            t = load("settings.json")["trade"]
            return self.send(200, {**feeds.ships(), **feeds.ship_best(t), "current": ship_now(t),
                                   "hangar": [int(x) for x in t.get("hangar", []) if str(x).isdigit()],
                                   "owned": [int(x) for x in t.get("owned", []) if str(x).isdigit()], "owned_at": t.get("owned_at", "")})
        if path == "/api/ticker":
            s = load("settings.json")
            return self.send(200, {"prices": feeds.prices(s["coins"]), "loops": feeds.trade_loops(s["trade"]),
                                   "trade": {**s["trade"], "current": ship_now(s["trade"])}})
        if path == "/api/alerts":
            return self.send(200, alerts.board(load("settings.json")["alerts"]))
        if path == "/alerts":
            return self.send(200, (HERE / "alerts.html").read_bytes(), "text/html; charset=utf-8")
        if path == "/api/watch":
            return self.send(200, watch.watch(load("settings.json"), load_keys()))
        if path == "/api/watch/keys":
            keys = load_keys()
            return self.send(200, {k: bool(keys.get(k)) for k in keyed.NAMES})
        if path == "/api/news":
            return self.send(200, feeds.news(load("settings.json")["news"]))
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        s = load("settings.json")
        if path == "/api/health":
            return self.send(200, system.health(s.get("fans", {})))
        if path == "/api/network":
            return self.send(200, {**system.network(), **system.lan(load("apps.json"), s.get("lan_devices", []))})
        if path == "/api/updates":
            return self.send(200, {"updates": system.updates(), "holds": system.holds(s.get("hold_notes", {}))})
        if path == "/api/weather":
            return self.send(200, {**extras.weather(alerts.where(s["alerts"])), "zip": s["alerts"].get("zip", "")})
        if path == "/api/sc":
            return self.send(200, extras.star_citizen(s.get("star_citizen", {})))
        if path == "/api/sclog":
            return self.send(200, {"text": extras.game_log(s.get("star_citizen", {}))})
        if path == "/api/packages":
            return self.send(200, load("packages.json"))
        if path == "/api/backlight":
            return self.send(200, extras.backlight(s.get("backlight", {})))
        if path == "/api/sensors":
            try:   # ha_token sits in keys.json with the World Watch keys but isn't one of them
                ha = {"ha_token": json.loads((CONF / "keys.json").read_text()).get("ha_token")}
            except (OSError, ValueError):
                ha = {}
            return self.send(200, sensors.read(s.get("sensors", {}), ha))
        if path == "/api/locks":
            try:
                tok = json.loads((CONF / "keys.json").read_text()).get("ha_token")
            except (OSError, ValueError):
                tok = None
            url = s.get("sensors", {}).get("homeassistant", {}).get("url", "http://homeassistant.local:8123")
            return self.send(200, locks.read(s.get("locks", {}), tok, url))
        if path == "/api/power":
            return self.send(200, {**POWER.read(s.get("power", {}), power_keys()), "hist": POWER.history(24)})
        if path == "/api/ups":
            return self.send(200, UPS.read(s.get("ups", {})))
        if path == "/api/log":
            try:
                return self.send(200, {"text": logs(q.get("app", [None])[0], q.get("unit", [None])[0])})
            except (StopIteration, ValueError):
                return self.send(404, {"error": "unknown"})
        if path == "/api/icon":
            u = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("u", [""])[0]
            known = {l["url"] for l in load("links.json")} | {a["url"] for a in load("apps.json")}
            known |= {x["url"] for g in browsed().values() for x in g}
            if u not in known:   # only icons for your own links, apps and the sites you visit most
                return self.send(404, {"error": "unknown"})
            hit = icon_for(u)
            if not hit:
                return self.send(404, {"error": "no icon"})
            body, ctype = hit
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "max-age=86400")
            self.end_headers()
            self.wfile.write(body)
            return
        self.send(404, {"error": "not found"})

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def do_POST(self):
        # the custom header forces a CORS preflight, so other sites can't post here
        if not self.host_ok() or self.headers.get("X-Homebase") != "1":
            return self.send(403, {"error": "forbidden"})
        path = urllib.parse.urlsplit(self.path).path
        try:
            data = self.body()
            if path == "/api/links":
                links = []
                for l in data:
                    if not str(l.get("url", "")).startswith(("http://", "https://")):
                        continue
                    row = {"name": str(l["name"])[:60], "url": str(l["url"])[:500], "group": str(l.get("group") or "Links")[:40]}
                    if str(l.get("icon", "")).startswith(("http://", "https://", "/")):
                        row["icon"] = str(l["icon"])[:500]
                    links.append(row)
                save("links.json", links)
                return self.send(200, links)
            if path == "/api/history/hide":
                hide_site(str(data.get("url", "")), bool(data.get("whole")))
                return self.send(200, browsed())
            if path == "/api/layout":
                # the arranged layout; the default kept beside it (Save as default) rides along untouched
                old = load("layout.json")
                lay = clean_layout(data)
                if old.get("default"):
                    lay["default"] = old["default"]
                save("layout.json", lay)
                return self.send(200, {"ok": True})
            if path == "/api/layout/default":
                # Save as default: this layout is what Reset goes back to; null goes back to the built-in one
                lay = load("layout.json")
                if data.get("layout"):
                    lay["default"] = clean_layout(data["layout"])
                else:
                    lay.pop("default", None)
                save("layout.json", lay)
                return self.send(200, {"ok": True, "default": lay.get("default")})
            if path == "/api/ship":
                if "owned" in data:
                    return self.send(200, set_owned(data["owned"]))
                return self.send(200, set_ship(data.get("id"), data.get("own")))
            if path == "/api/start":
                app = next(a for a in load("apps.json") if a["id"] == data.get("id") and a.get("start"))
                start_app(app)
                return self.send(200, {"ok": True})
            if path == "/api/power/parent":
                POWER.set_parent(str(data.get("mac", "")), data.get("parent"), CONF / "settings.json")
                return self.send(200, {"ok": True})
            if path == "/api/power/name":
                POWER.rename(str(data.get("mac", "")).lower(), data.get("name"))
                return self.send(200, {"ok": True})
            if path == "/api/app":
                app = next(a for a in load("apps.json") if a["id"] == data.get("id"))
                app_action(app, data.get("action"))
                return self.send(200, {"ok": True})
            if path == "/api/packages":
                rows = extras.clean_packages(data)
                save("packages.json", rows)
                return self.send(200, rows)
            if path == "/api/backlight":
                cfg = load("settings.json").get("backlight", {})
                if not cfg.get("wled"):
                    raise ValueError("set backlight.wled in settings")
                return self.send(200, extras.backlight_action(cfg, data.get("action"), data.get("value")))
            if path == "/api/watch/keys":
                if not isinstance(data, dict):
                    raise ValueError("expected an object")
                return self.send(200, save_keys(data))
            if path == "/api/zip":
                return self.send(200, set_zip(data.get("zip")))
            if path == "/api/news/topic":
                return self.send(200, news_topic(data.get("action"), data.get("name")))
            if path == "/api/service":
                service_action(data.get("unit"), data.get("action"), bool(data.get("user", True)))
                return self.send(200, {"ok": True})
        except StopIteration:
            return self.send(404, {"error": "unknown app"})
        except (ValueError, KeyError, TypeError, OSError) as e:
            return self.send(400, {"error": str(e)})
        self.send(404, {"error": "not found"})


PORT = 8600

if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="homebase start page")
    ap.add_argument("--port", type=int, default=load("settings.json").get("port", 8600))
    ap.add_argument("--bind", default="127.0.0.1")
    a = ap.parse_args()
    PORT = a.port
    MINE = load("settings.json").get("github_user", MINE)
    tls.install()   # skip expired certificates Windows keeps cached (see tls.py)
    for d in (CONF, STATE, CACHE):
        d.mkdir(parents=True, exist_ok=True)
    threading.Thread(target=repos, daemon=True).start()
    POWER.start(lambda: load("settings.json").get("power", {}), power_keys)
    print(f"homebase {__version__} on http://{a.bind}:{a.port}/", flush=True)
    for attempt in range(40):   # on a restart the old copy may still hold the port for a moment
        try:
            ThreadingHTTPServer.allow_reuse_address = not WINDOWS   # on Windows it lets two copies share the port
            httpd = ThreadingHTTPServer((a.bind, a.port), Handler)
            break
        except OSError:
            if attempt == 39:
                raise
            time.sleep(0.25)
    httpd.serve_forever()
