"""Start menu / desktop launcher: start homebase if it isn't running, then open it in the browser."""
import json
import os
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent
port = 8600
try:
    conf = Path(os.environ.get("HOMEBASE_CONFIG", Path(os.environ.get("APPDATA", "")) / "homebase"))
    port = int(json.loads((conf / "settings.json").read_text()).get("port", 8600))
except (OSError, ValueError, TypeError):
    pass
URL = f"http://127.0.0.1:{port}/"
_direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # never send localhost through a proxy


def up():
    try:
        _direct.open(URL, timeout=1).close()
        return True
    except Exception:
        return False


if not up():
    subprocess.Popen([sys.executable, str(HERE / "server.py")], cwd=str(HERE),
                     creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    for _ in range(60):
        time.sleep(0.25)
        if up():
            break
webbrowser.open(URL)
