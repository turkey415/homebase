# homebase on Windows 10/11: starts the start page at login (no console window).
#   powershell -ExecutionPolicy Bypass -File install-windows.ps1
#   powershell -ExecutionPolicy Bypass -File install-windows.ps1 -Remove
param([switch]$Remove)
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$startup = [Environment]::GetFolderPath("Startup")
$lnk = Join-Path $startup "homebase.lnk"

if ($Remove) {
    Remove-Item $lnk -ErrorAction SilentlyContinue
    Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" |
        Where-Object { $_.CommandLine -like "*homebase*server.py*" } |
        ForEach-Object { Stop-Process -Id $_.ProcessId }
    Write-Host "homebase removed from startup and stopped."
    exit 0
}

# find Python 3 (the python.org installer or 'winget install Python.Python.3.13')
$py = $null
foreach ($c in @("py -3", "python")) {
    try { $py = (& cmd /c "$c -c ""import sys;print(sys.executable)""" 2>$null) } catch {}
    if ($py -and (Test-Path $py)) { break } else { $py = $null }
}
if (-not $py) {
    Write-Host "Python 3 not found. Install it with:  winget install Python.Python.3.13" -ForegroundColor Yellow
    exit 1
}
$pyw = Join-Path (Split-Path $py) "pythonw.exe"
if (-not (Test-Path $pyw)) { $pyw = $py }

$sh = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk)
$sh.TargetPath = $pyw
$sh.Arguments = "`"$here\server.py`""
$sh.WorkingDirectory = $here
$sh.Description = "homebase start page"
$sh.Save()

Start-Process -FilePath $pyw -ArgumentList "`"$here\server.py`"" -WorkingDirectory $here -WindowStyle Hidden
Start-Sleep -Seconds 2
Write-Host "homebase is running on http://127.0.0.1:8600/ and starts at login." -ForegroundColor Green
Write-Host "Firefox new tabs: run tools\firefox-newtab.ps1 as administrator."
