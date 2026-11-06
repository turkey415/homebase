# homebase

A browser start page for your own machines: your apps (up or down), links as
app icons, git repos, services, other local web pages, an XRP ticker, the best
Star Citizen trade loop per system (from UEX), and news.

Python 3 standard library only. Listens on `127.0.0.1:8600`.

## Linux (Nobara/Fedora)

```sh
git clone https://github.com/turkey415/homebase ~/homebase
~/homebase/install.sh                      # user service, starts at login
sudo ~/homebase/tools/firefox-newtab.sh    # optional: Firefox new tabs open homebase
```

## Windows 10/11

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

## Config

Per machine, created from `defaults/` on first run:

| Linux | Windows | |
|---|---|---|
| `~/.config/homebase/` | `%APPDATA%\homebase\` | `apps.json` (app cards), `links.json` (edited from the page), `settings.json` |

Useful settings: `trade.ship_scu` / `trade.alert_min` (loop size and 🔥 threshold),
`coins`, `news` (RSS feeds), `repo_roots`, `system_services` / `windows_services`.
Missing settings fall back to `defaults/settings.json`.
