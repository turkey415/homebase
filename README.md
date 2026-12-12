# homebase

A browser start page for your own machines: your apps (up or down, with
restart/stop/log buttons), links as app icons, git repos, services, other local
web pages, an XRP ticker, the best Star Citizen trade loop per system (from UEX),
news, an emergency alert board, weather (NWS), PC health, public IP and LAN
status, TV backlight controls (WLED + HyperHDR), updates waiting and held-back
packages (dnf excludes, flatpak masks), Star Citizen server status and last
session, package tracking links, house temperatures (Shelly sensors, Home Assistant)
and a Power panel: every Shelly plug and 1PM relay on the LAN by room, with 24 h
voltage and current sparklines (a meter plugged into another meter, set with the
⤷ button on its row, sits under that meter and is counted once), plus a UPS strip read from NUT (status, charge,
runtime, past outages). The header clock is 12-hour; every other clock is 24-hour.

The first time a browser opens homebase it shows a welcome card and an optional guided tour of each
box; **Tour** in the header (or `/#tour`) runs it again. Boxes that are hidden on a machine are skipped.

The emergency board has a **World Watch** tile that opens `/alerts`: one list from
USGS + EMSC + GDACS quakes (merged), GDACS disasters, tsunami.gov, USGS volcanoes,
ERCOT, FAA airport status, CISA KEV and advisories, WHO outbreaks, State Dept travel
advisories, CPSC / FDA / NHTSA recalls, IODA internet outages and service status pages,
filtered against your watch places (`watch` in settings), shown on a map (Leaflet, Esri dark
gray tiles). Optional sources switch on when you add a free key on that page: NASA FIRMS
fire hotspots, Cloudflare Radar outages, AlienVault OTX, ACLED and Space-Track reentries.
Keys go to `keys.json` beside the config (owner-only) and are never sent back to the page.

Python 3 standard library only. Listens on `127.0.0.1:8600`.

## Linux (Nobara/Fedora)

```sh
git clone https://github.com/turkey415/homebase ~/homebase
~/homebase/install.sh                      # user service, starts at login
sudo ~/homebase/tools/firefox-newtab.sh    # optional: Firefox new tabs open homebase
```

## Windows 10/11

**Installer (easiest):** run `homebase-setup-<version>.exe`. It installs for the current user only
(no admin) into `%LOCALAPPDATA%\Programs\homebase` with its own Python, adds Start menu (and optional
desktop / start-at-sign-in) shortcuts, and is removed from Settings > Apps. It starts with clean
settings (no LAN devices). Build it on Linux with `installer/build.sh` (needs `mingw32-nsis`,
ImageMagick); the .exe lands in `installer/dist/`. It isn't code-signed, so SmartScreen asks first:
**More info > Run anyway**.

**By hand:**

1. Install Python 3: `winget install Python.Python.3.13` (and Git: `winget install Git.Git` for the repo list).
2. Clone the repo anywhere, for example `C:\Users\<you>\homebase`.
3. In PowerShell, in that folder:
   ```powershell
   powershell -ExecutionPolicy Bypass -File install-windows.ps1
   ```
   This adds a hidden-window shortcut to your Startup folder and starts it now.
4. Optional, in an **administrator** PowerShell: `powershell -ExecutionPolicy Bypass -File tools\firefox-newtab.ps1`

`-Remove` on either script undoes it. On Windows the Services list shows homebase
itself and any app card with `"proc"` (its .exe name) and `"start"`, with Start, Stop
and Restart buttons; "At login" means a shortcut of the same name is in the Startup
folder. Windows services named in `windows_services` are listed view-only.

On Windows the TV backlight, House temps, Locks and Power panels are hidden (they need this house's
WLED, Shelly/HA sensors, Schlage locks and Shellys), and the Weather card has a ZIP button: the ZIP it
saves (`alerts.zip`) drives both the Weather card and the emergency board. Override with
`"hide_panels": [...]` (any of `health`, `backlight`, `locks`, `power`, `temps`) and `"zip_edit": true/false`
in settings.json.

## Config

Per machine, created from `defaults/` on first run:

| Linux | Windows | |
|---|---|---|
| `~/.config/homebase/` | `%APPDATA%\homebase\` | `apps.json` (app cards), `links.json` (edited from the page), `settings.json` |

Useful settings: `backlight.wled` (WLED address; blank hides the controls),
`star_citizen.game_dir` / `star_citizen.csr_archive`, `lan_devices` (extra
`{name, host, port, url}` to watch besides LAN apps), `hold_notes` (keyed by the
exclude pattern or flatpak app id: `why`, `since`, optional
`lift_when: {pkg, min}` for a "safe to lift" check). Weather uses `alerts.zip`.
Updates and holds read the system dnf cache (`/var/cache/libdnf5`), so they're
as fresh as the last update or `dnf makecache`.

Also: `trade.ship_scu` / `trade.alert_min` (loop size and 🔥 threshold; the ticker's ship button opens
the Hangar to pick your ship, which sets `trade.ship` / `ship_scu` / `ship_id`, and 📌 pins up to 12 into `trade.hangar`; ⇪ Import my hangar reads an SC Bridge Sync or HangarXPLOR
export of your RSI hangar into `trade.owned`),
`history` (`frequent` / `recent`: how many sites the Frequent and Recent link groups show, read from
Firefox and Chrome/Edge/Brave history on this PC, 0 hides a group; `exclude`: hosts to leave out,
which the × on a tile in Edit mode adds to, while its + copies the site into your links),
`coins`, `news` (RSS feeds), `repo_roots`, `system_services` / `windows_services`,
`power.subnet` (where to look for Shellys), `ups` (`{name, host, port}` of a NUT
server; default `goldenmate` on `127.0.0.1:3493`, the strip hides if none answers).
Missing settings fall back to `defaults/settings.json`.
