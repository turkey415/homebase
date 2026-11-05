# Make Firefox on Windows open homebase on new tabs and as the home page.
# Run in an administrator PowerShell:
#   powershell -ExecutionPolicy Bypass -File tools\firefox-newtab.ps1
#   powershell -ExecutionPolicy Bypass -File tools\firefox-newtab.ps1 -Remove
param([switch]$Remove, [string]$Firefox = "C:\Program Files\Mozilla Firefox")
$ErrorActionPreference = "Stop"
$url = "http://127.0.0.1:8600/"
$pref = Join-Path $Firefox "defaults\pref\homebase-autoconfig.js"
$cfg = Join-Path $Firefox "homebase.cfg"
if (-not (Test-Path (Join-Path $Firefox "firefox.exe"))) { Write-Host "Firefox not found in $Firefox (use -Firefox <folder>)"; exit 1 }
if ($Remove) { Remove-Item $pref, $cfg -ErrorAction SilentlyContinue; Write-Host "Removed. Restart Firefox."; exit 0 }
@'
pref("general.config.filename", "homebase.cfg");
pref("general.config.obscure_value", 0);
pref("general.config.sandbox_enabled", false);
'@ | Set-Content -Encoding ASCII $pref
@"
// homebase: new tabs and the home page open the start page (first line must be a comment)
defaultPref("browser.startup.homepage", "$url");
try {
  const { AboutNewTab } = ChromeUtils.importESModule("resource:///modules/AboutNewTab.sys.mjs");
  AboutNewTab.newTabURL = "$url";
} catch (e) {
  Components.utils.reportError("homebase.cfg: " + e);
}
"@ | Set-Content -Encoding ASCII $cfg
Write-Host "Done. Restart Firefox: new tabs now open $url"
