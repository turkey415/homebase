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
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

__version__ = "0.1.0"

HERE = Path(__file__).resolve().parent
CONF = Path(os.environ.get("HOMEBASE_CONFIG", "~/.config/homebase")).expanduser()
STATE = Path("~/.local/state/homebase").expanduser()
HOME = Path.home()
POOL = ThreadPoolExecutor(max_workers=24)
MINE = "turkey415"


def load(name):
    path = CONF / name
    if not path.exists():
        CONF.mkdir(parents=True, exist_ok=True)
        shutil.copy(HERE / "defaults" / name, path)
    return json.loads(path.read_text())


def save(name, data):
    tmp = CONF / (name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    tmp.replace(CONF / name)


def expand(p):
    return str(Path(os.path.expandvars(p)).expanduser())


def run(cmd, cwd=None, timeout=5):
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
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


def services():
    s = load("settings.json")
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


def listening():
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


def web_pages(skip):
    ports = {p: n for p, n in listening().items() if p not in skip and p != PORT}
    results = list(POOL.map(lambda p: (p, http_probe(p)), sorted(ports)))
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


# ---------- actions ----------

def start_app(app):
    STATE.mkdir(parents=True, exist_ok=True)
    log = open(STATE / f"{app['id']}.log", "ab")
    subprocess.Popen(os.path.expandvars(app["start"]), shell=True, cwd=expand(app.get("cwd", "~")),
                     stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)


def service_action(unit, action, user):
    if action not in ("start", "stop", "restart"):
        raise ValueError("bad action")
    if user and unit not in user_units():
        raise ValueError("unknown unit")
    if not user:
        raise ValueError("system services are view-only")
    r = subprocess.run(["systemctl", "--user", action, unit], capture_output=True, text=True, timeout=20)
    if r.returncode:
        raise ValueError(r.stderr.strip() or "failed")


# ---------- web ----------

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
            return self.send(200, (HERE / "index.html").read_bytes(), "text/html; charset=utf-8")
        if path == "/api/status":
            return self.send(200, status())
        if path == "/api/repos":
            return self.send(200, repos("refresh" in self.path))
        if path == "/api/links":
            return self.send(200, load("links.json"))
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
                links = [{"name": str(l["name"])[:60], "url": str(l["url"])[:500], "group": str(l.get("group") or "Links")[:40]}
                         for l in data if str(l.get("url", "")).startswith(("http://", "https://"))]
                save("links.json", links)
                return self.send(200, links)
            if path == "/api/start":
                app = next(a for a in load("apps.json") if a["id"] == data.get("id") and a.get("start"))
                start_app(app)
                return self.send(200, {"ok": True})
            if path == "/api/service":
                service_action(data.get("unit"), data.get("action"), bool(data.get("user", True)))
                return self.send(200, {"ok": True})
        except StopIteration:
            return self.send(404, {"error": "unknown app"})
        except (ValueError, KeyError, TypeError) as e:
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
    threading.Thread(target=repos, daemon=True).start()
    print(f"homebase {__version__} on http://{a.bind}:{a.port}/", flush=True)
    ThreadingHTTPServer((a.bind, a.port), Handler).serve_forever()
