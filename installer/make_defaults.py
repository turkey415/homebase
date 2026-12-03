"""Write starter config for a fresh Windows install into <out>: the repo's defaults with this
house's LAN devices, sensors and accounts taken out (the repo defaults are for our own machines)."""
import json
import shutil
import sys
from pathlib import Path

src = Path(__file__).resolve().parent.parent / "defaults"
out = Path(sys.argv[1])
out.mkdir(parents=True, exist_ok=True)


def dump(name, data):
    (out / name).write_text(json.dumps(data, indent=2) + "\n")


s = json.loads((src / "settings.json").read_text())
s.update({
    "github_user": "",
    "system_services": [],
    "windows_services": [],
    "lan_devices": [],
    "hold_notes": {},
    "alerts": {"zip": "", "state": "", "quake_km": 400},
    "backlight": {"wled": "", "service": ""},
    "sensors": {"shelly": [], "homeassistant": {"url": "", "entities": [], "exclude": [], "names": {}}},
    "locks": {"devices": []},
    "power": {"subnet": ""},           # no Shelly scan until a subnet is set
})
s["watch"] = {**s.get("watch", {}), "places": [], "airports": [], "countries": [], "vehicles": []}
dump("settings.json", s)

dump("apps.json", [])
links = [l for l in json.loads((src / "links.json").read_text()) if l.get("group") in ("Everyday", "Star Citizen")]
links.append({"name": "GitHub", "url": "https://github.com", "group": "Everyday"})
dump("links.json", links)
dump("packages.json", [])
for f in src.iterdir():   # anything new in defaults/ that isn't handled above
    if not (out / f.name).exists():
        shutil.copy(f, out / f.name)
