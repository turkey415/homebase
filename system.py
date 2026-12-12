"""This PC: health (CPU/GPU/RAM/disks), updates waiting, held-back packages,
public IP, internet ping, and which LAN devices are up.

Linux only for the package parts (dnf + flatpak); on Windows they report
"supported": false and the page hides them.
"""
import fnmatch
import json
import os
import re
import socket
import subprocess
import time
from pathlib import Path

from feeds import _get, cached

WINDOWS = os.name == "nt"
DNF_CACHE = "/var/cache/libdnf5"   # the system cache: readable without root, refreshed by every update


def run(cmd, timeout=20):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, errors="replace",
                           creationflags=subprocess.CREATE_NO_WINDOW if WINDOWS else 0)
        return r.stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


# ---------- health ----------

_cpu_last = None


def _cpu_pct():
    global _cpu_last
    try:
        f = [int(x) for x in Path("/proc/stat").read_text().split("\n", 1)[0].split()[1:]]
    except OSError:
        return None
    idle, total = f[3] + f[4], sum(f)
    prev, _cpu_last = _cpu_last, (idle, total)
    if not prev or total == prev[1]:
        return None
    return round(100 * (1 - (idle - prev[0]) / (total - prev[1])))


def _hwmon_temp(names):
    for d in Path("/sys/class/hwmon").glob("hwmon*"):
        try:
            if (d / "name").read_text().strip() in names:
                return round(int((d / "temp1_input").read_text()) / 1000)
        except (OSError, ValueError):
            continue
    return None


def _gpu():
    out = run(["nvidia-smi", "--query-gpu=name,temperature.gpu,utilization.gpu,memory.used,memory.total,power.draw,fan.speed",
               "--format=csv,noheader,nounits"], timeout=5)
    gpus = []
    for line in out.strip().splitlines():
        p = [x.strip() for x in line.split(",")]
        num = lambda s: float(s) if re.match(r"^[\d.]+$", s) else None
        if len(p) >= 7:
            gpus.append({"name": p[0].replace("NVIDIA GeForce ", ""), "temp": num(p[1]), "util": num(p[2]),
                         "mem_used": num(p[3]), "mem_total": num(p[4]), "watts": num(p[5]), "fan": num(p[6])})
    return gpus


REAL_FS = {"ext4", "ext3", "btrfs", "xfs", "f2fs", "ntfs", "ntfs3", "exfat", "vfat", "zfs", "bcachefs", "fuseblk"}


def _disks():
    seen, out = set(), []
    try:
        mounts = Path("/proc/mounts").read_text().splitlines()
    except OSError:
        return out
    for line in mounts:
        dev, mnt, fs = line.split()[:3]
        mnt = mnt.replace("\\040", " ")
        if fs not in REAL_FS or mnt.startswith(("/boot", "/efi", "/snap", "/var/lib/snapd")) or dev in seen:
            continue
        seen.add(dev)
        try:
            st = os.statvfs(mnt)
        except OSError:
            continue
        total, free = st.f_blocks * st.f_frsize, st.f_bavail * st.f_frsize
        if total < 4 << 30:   # skip tiny partitions
            continue
        out.append({"mount": mnt, "dev": dev.rsplit("/", 1)[-1], "total": total, "free": free})
    return out


_FAN_HIST = {}       # key -> [(t, rpm)], last 10 min, sampled whenever the page polls
_FAN_SEEN = set()    # fans that have spun since homebase started (a stopped one still shows)


def _fans(names):
    """Motherboard fans from hwmon (MSI boards need `nct6683 force=1`).
    names: {"nct6687/fan1": "CPU", ...} from settings.json fans."""
    out, now = [], time.time()
    for d in sorted(Path("/sys/class/hwmon").glob("hwmon*")):
        try:
            chip = (d / "name").read_text().strip()
        except OSError:
            continue
        for f in sorted(d.glob("fan*_input"), key=lambda x: int(re.sub(r"\D", "", x.name.split("_")[0]))):
            fan = f.name.split("_")[0]
            key = f"{chip}/{fan}"
            try:
                rpm = int(f.read_text())
            except (OSError, ValueError):
                continue
            if rpm > 0:
                _FAN_SEEN.add(key)
            if key not in _FAN_SEEN or key in names and names[key] is None:
                continue
            h = _FAN_HIST.setdefault(key, [])
            h.append((now, rpm))
            while h and h[0][0] < now - 600:
                h.pop(0)
            label = ""
            try:
                label = (d / f"{fan}_label").read_text().strip()
            except OSError:
                pass
            rs = [r for _, r in h]
            out.append({"key": key, "name": names.get(key) or label or fan.replace("fan", "Fan "),
                        "rpm": rpm, "min": min(rs), "max": max(rs), "hist": rs[-120:]})
    return out


# ---------- health on Windows (ctypes, no extra packages) ----------

_win_cpu_last = None


def _win_cpu_pct():
    import ctypes
    from ctypes import wintypes
    global _win_cpu_last
    idle, kern, user = wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME()
    if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kern), ctypes.byref(user)):
        return None
    v = lambda f: (f.dwHighDateTime << 32) | f.dwLowDateTime
    i, total = v(idle), v(kern) + v(user)     # kernel time includes idle time
    prev, _win_cpu_last = _win_cpu_last, (i, total)
    if not prev or total == prev[1]:
        return None
    return round(100 * (1 - (i - prev[0]) / (total - prev[1])))


def _win_mem():
    import ctypes

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
    m = MEMORYSTATUSEX()
    m.dwLength = ctypes.sizeof(m)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
        return None, None
    return m.ullTotalPhys, m.ullTotalPhys - m.ullAvailPhys


def _win_disks():
    import ctypes
    import shutil
    out, mask = [], ctypes.windll.kernel32.GetLogicalDrives()
    for n in range(26):
        if not mask & (1 << n):
            continue
        root = f"{chr(65 + n)}:\\"
        if ctypes.windll.kernel32.GetDriveTypeW(root) != 3:   # 3 = fixed disk (skips USB sticks, DVD, network)
            continue
        try:
            u = shutil.disk_usage(root)
        except OSError:
            continue
        if u.total < 4 << 30:
            continue
        out.append({"mount": root[:2], "dev": root[:2], "total": u.total, "free": u.free})
    return out


def _win_health():
    import ctypes
    ctypes.windll.kernel32.GetTickCount64.restype = ctypes.c_ulonglong
    total, used = _win_mem()
    # CPU/NVMe temperatures and fan speeds need a kernel driver on Windows, so they show as –
    return {"supported": True, "cpu": _win_cpu_pct(), "cpu_temp": None, "load": None, "cores": os.cpu_count(),
            "ram_total": total, "ram_used": used, "nvme_temp": None, "gpus": _gpu(), "disks": _win_disks(),
            "uptime": ctypes.windll.kernel32.GetTickCount64() / 1000, "fans": []}


def health(fan_names=None):
    if WINDOWS:
        try:
            return _win_health()
        except Exception:
            return {"supported": False}
    mem = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        k, v = line.split(":")
        mem[k] = int(v.split()[0]) * 1024
    try:
        up = float(Path("/proc/uptime").read_text().split()[0])
        load = os.getloadavg()[0]
    except OSError:
        up, load = 0, 0
    return {"supported": True, "cpu": _cpu_pct(), "cpu_temp": _hwmon_temp({"k10temp", "coretemp", "zenpower"}),
            "load": round(load, 2), "cores": os.cpu_count(), "ram_total": mem.get("MemTotal"),
            "ram_used": mem.get("MemTotal", 0) - mem.get("MemAvailable", 0),
            "nvme_temp": _hwmon_temp({"nvme"}), "gpus": _gpu(), "disks": _disks(), "uptime": up,
            "fans": _fans(fan_names or {})}


# ---------- network ----------

def tcp_ms(host, port, timeout=1.5):
    t = time.monotonic()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return round((time.monotonic() - t) * 1000)
    except OSError:
        return None


def public_ip():
    return cached("ipinfo", 600, lambda: {k: v for k, v in json.loads(_get("https://ipinfo.io/json")).items()
                                         if k in ("ip", "city", "region", "org")})


def network():
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(3) as ex:
        cf, gg, ip = ex.submit(tcp_ms, "1.1.1.1", 443), ex.submit(tcp_ms, "8.8.8.8", 443), ex.submit(public_ip)
        return {"public": ip.result(), "ping": {"Cloudflare": cf.result(), "Google": gg.result()}}


def lan(apps, extra):
    """Up/down for LAN apps, extra devices from settings, and Tailscale peers."""
    import urllib.parse
    from concurrent.futures import ThreadPoolExecutor
    targets = []
    for a in apps:
        u = urllib.parse.urlsplit(a["url"])
        if u.hostname not in ("127.0.0.1", "localhost"):
            targets.append({"name": a["name"], "host": u.hostname, "port": u.port or (443 if u.scheme == "https" else 80),
                            "url": a["url"]})
    for d in extra:
        targets.append({"name": d["name"], "host": d["host"], "port": d.get("port", 80), "url": d.get("url", "")})
    with ThreadPoolExecutor(16) as ex:
        for t, ms in zip(targets, ex.map(lambda t: tcp_ms(t["host"], t["port"], 1.0), targets)):
            t["ms"], t["up"] = ms, ms is not None
    ts = {"running": False, "peers": []}
    raw = run(["tailscale", "status", "--json"], timeout=5)
    try:
        d = json.loads(raw)
        ts["running"] = d.get("BackendState") == "Running"
        for p in (d.get("Peer") or {}).values():
            ts["peers"].append({"name": p.get("HostName"), "up": bool(p.get("Online")),
                                "ip": (p.get("TailscaleIPs") or [""])[0], "os": p.get("OS")})
        ts["peers"].sort(key=lambda p: (not p["up"], (p["name"] or "").lower()))
    except (ValueError, AttributeError):
        pass
    return {"devices": targets, "tailscale": ts}


# ---------- packages: updates and holds ----------

def _rpm_cmp(a, b):
    """-1/0/1 comparing two 'version-release' strings the way rpm does."""
    try:
        import rpm
        sp = lambda s: (None, *(s.rsplit("-", 1) if "-" in s else (s, "")))
        return rpm.labelCompare(sp(a), sp(b))
    except ImportError:
        key = lambda s: [int(x) if x.isdigit() else x for x in re.split(r"[.\-~_+]", s)]
        ka, kb = key(a), key(b)
        try:
            return (ka > kb) - (ka < kb)
        except TypeError:
            return (a > b) - (a < b)


def _installed():
    out = run(["rpm", "-qa", "--qf", "%{NAME}\t%{VERSION}-%{RELEASE}\n"])
    return dict(l.split("\t") for l in out.splitlines() if "\t" in l)


def _repo_latest(names):
    """Newest version of each package in the repos, with excludes switched off (sees what's held back)."""
    if not names:
        return {}
    out = run(["dnf", "repoquery", f"--setopt=cachedir={DNF_CACHE}", "--cacheonly", "--setopt=disable_excludes=*",
               "--qf", "%{name}\t%{evr}\t%{repoid}\n"] + sorted(names), timeout=60)
    best = {}
    for line in out.splitlines():
        p = line.split("\t")
        if len(p) != 3:
            continue
        evr = p[1].split(":", 1)[-1]
        if p[0] not in best or _rpm_cmp(evr, best[p[0]][0]) > 0:
            best[p[0]] = (evr, p[2])
    return best


def _dnf_excludes():
    """[(repo or 'all', pattern)] from dnf.conf and config-manager overrides."""
    found = []
    files = [Path("/etc/dnf/dnf.conf")] + sorted(Path("/etc/dnf/repos.override.d").glob("*.repo"))
    for f in files:
        try:
            section = None
            for line in f.read_text().splitlines():
                m = re.match(r"\s*\[(.+)\]", line)
                if m:
                    section = m.group(1)
                    continue
                m = re.match(r"\s*(excludepkgs|exclude)\s*=\s*(.+)", line)
                if m:
                    for pat in re.split(r"[,\s]+", m.group(2).strip()):
                        if pat:
                            found.append(("all" if section in (None, "main") else section, pat))
        except OSError:
            continue
    return found


def _flatpak_masks():
    out = []
    for scope in ("--system", "--user"):
        for line in run(["flatpak", "mask", scope], timeout=10).splitlines():
            if line.strip() and not line.startswith(("No ", "Masked")):
                out.append((scope.strip("-"), line.strip()))
    return out


def _flatpak_versions(app, scope):
    info = run(["flatpak", "info", f"--{scope}", app], timeout=10)
    ver = re.search(r"Version:\s*(.+)", info)
    commit = re.search(r"Commit:\s*(\w+)", info)
    origin = re.search(r"Origin:\s*(\S+)", info)
    remote = run(["flatpak", "remote-info", f"--{scope}", origin.group(1) if origin else "flathub", app], timeout=15)
    rver = re.search(r"Version:\s*(.+)", remote)
    rcommit = re.search(r"Commit:\s*(\w+)", remote)
    return {"installed": ver.group(1).strip() if ver else None, "remote": rver.group(1).strip() if rver else None,
            "newer": bool(commit and rcommit and commit.group(1) != rcommit.group(1))}


def holds(notes):
    """Packages deliberately frozen: dnf excludes and flatpak masks, with a verdict on each."""
    if WINDOWS:
        return {"supported": False}

    def fetch():
        inst, rows = _installed(), []
        ex = _dnf_excludes()
        names = {}
        for repo, pat in ex:
            # a pattern names the package (hyperhdr*) or one version of it (foo-1.6.9*)
            m = re.match(r"(.+?)-\d", pat)
            base = m.group(1) if m else None
            hit = sorted(n for n in inst if fnmatch.fnmatch(n, pat) or n == base)
            names[(repo, pat)] = hit
        lift = {n.get("lift_when", {}).get("pkg") for n in notes.values() if n.get("lift_when")}
        latest = _repo_latest({h for v in names.values() for h in v} | (lift - {None}))
        for (repo, pat), hit in names.items():
            note = notes.get(pat, {})
            pkg = hit[0] if hit else None
            have = inst.get(pkg) if pkg else None
            repo_v = latest.get(pkg, (None, None))[0] if pkg else None
            verdict, ok = "", None
            lw = note.get("lift_when")
            if lw:
                rv = latest.get(lw["pkg"], (None,))[0]
                ok = bool(rv and _rpm_cmp(rv, lw["min"]) >= 0)
                verdict = (f"{lw['pkg']} {rv} is in the repos now (needs {lw['min']}): safe to lift" if ok
                           else f"waiting for {lw['pkg']} {lw['min']} (repos have {rv or '?'})")
            elif have and repo_v:
                c = _rpm_cmp(repo_v, have)
                ok = False if c <= 0 else None
                verdict = ("keep it: the repo version is older than yours" if c < 0 else
                           "repo has the same version as you" if c == 0 else
                           f"repo has newer {repo_v}: check it fixes the problem before lifting")
            rows.append({"kind": "dnf", "what": pat, "pkg": pkg, "scope": repo, "installed": have, "available": repo_v,
                         "why": note.get("why", ""), "since": note.get("since", ""), "safe": ok, "verdict": verdict,
                         "undo": (f"sudo dnf config-manager unsetopt {repo}.excludepkgs" if repo != "all"
                                  else "edit /etc/dnf/dnf.conf and remove the exclude line")})
        for scope, app in _flatpak_masks():
            note = notes.get(app, {})
            v = _flatpak_versions(app, scope)
            rows.append({"kind": "flatpak", "what": app, "pkg": app, "scope": scope, "installed": v["installed"],
                         "available": v["remote"], "why": note.get("why", ""), "since": note.get("since", ""),
                         "safe": None,
                         "verdict": (f"a newer build is out{' (' + v['remote'] + ')' if v['remote'] and v['remote'] != v['installed'] else ''}: check it fixes the problem before unmasking"
                                     if v["newer"] else "nothing newer yet"),
                         "undo": f"sudo flatpak mask --{scope} --remove {app}"})
        return {"supported": True, "items": rows, "t": time.time()}

    return cached("holds", 1800, fetch)


def updates(check_firmware=True):
    """Updates waiting (from the system dnf cache, flatpak, firmware) and hand-installed
    packages that a repo also ships, which an update could swap out (how HyperHDR 22 got lost)."""
    if WINDOWS:
        return {"supported": False}

    def fetch():
        out = run(["dnf", "check-upgrade", f"--setopt=cachedir={DNF_CACHE}", "--cacheonly", "-q"], timeout=60)
        rpms = []
        for line in out.splitlines():
            p = line.split()
            if len(p) == 3 and "." in p[0] and p[0] not in ("Upgrades",):
                rpms.append({"name": p[0].rsplit(".", 1)[0], "version": p[1].split(":", 1)[-1], "repo": p[2]})
        try:
            cache_t = max(f.stat().st_mtime for f in Path(DNF_CACHE).glob("*/repodata") if f.exists()) if Path(DNF_CACHE).exists() else None
        except ValueError:
            cache_t = None
        masked = {a for _, a in _flatpak_masks()}
        fp = []
        for scope in ("--system", "--user"):
            for line in run(["flatpak", "remote-ls", "--updates", scope, "--columns=application,version,name"], timeout=30).splitlines():
                p = line.split("\t")
                if p and p[0] and "." in p[0]:
                    fp.append({"app": p[0], "version": p[1] if len(p) > 1 else "", "name": p[2] if len(p) > 2 else p[0],
                               "held": any(fnmatch.fnmatch(p[0], m) for m in masked)})
        # hand-installed rpms (not from any repo)
        q = run(["dnf", "repoquery", "--installed", "--qf", "%{name}\t%{evr}\t%{from_repo}\n"], timeout=30)
        hand = {}
        for line in q.splitlines():
            p = line.split("\t")
            if len(p) == 3 and p[2] in ("@commandline", "<unknown>", ""):
                hand[p[0]] = p[1].split(":", 1)[-1]
        latest = _repo_latest(set(hand))
        ex = _dnf_excludes()
        risky = []
        for name, have in hand.items():
            if name not in latest:
                continue
            repo_v, repo = latest[name]
            if _rpm_cmp(repo_v, have) >= 0:   # repo has the same or newer: an update won't take yours away
                continue
            held = any(fnmatch.fnmatch(name, pat) and r in ("all", repo) for r, pat in ex)
            risky.append({"name": name, "installed": have, "repo_version": repo_v, "repo": repo, "held": held})
        return {"supported": True, "rpms": rpms, "flatpaks": fp, "risky": risky, "cache_t": cache_t, "t": time.time()}

    res = dict(cached("updates", 900, fetch))
    if check_firmware:
        res["firmware"] = cached("fwupd", 6 * 3600, _firmware)
    return res


def _firmware():
    out = run(["fwupdmgr", "get-updates", "--json"], timeout=40)
    try:
        devs = json.loads(out).get("Devices", [])
    except ValueError:
        return {"items": [], "error": "fwupdmgr gave no answer"}
    return {"items": [{"name": d.get("Name"), "version": (d.get("Releases") or [{}])[0].get("Version")} for d in devs]}
