# Installs the invoice collector on Windows.
# - a private Python environment in .venv
# - the browser used to download invoices from links
# - a Desktop icon "איסוף חשבוניות"
# - a scheduled task that collects every 2 hours in the background

param([switch]$AutoCollect, [switch]$NoAutoCollect)

$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $here

Write-Host "== Invoice collector setup ==" -ForegroundColor Cyan

# 1. Python
$py = $null
foreach ($c in @("py -3", "python")) {
    try {
        $v = & cmd /c "$c --version" 2>$null
        if ($LASTEXITCODE -eq 0 -and $v -match "Python 3\.(1[0-9])") { $py = $c; break }
    } catch {}
}
if (-not $py) {
    Write-Host "Python 3.10+ not found. Installing with winget..." -ForegroundColor Yellow
    winget install -e --id Python.Python.3.12 --accept-source-agreements --accept-package-agreements
    $py = "py -3"
}

# 2. Virtual environment and packages
if (-not (Test-Path ".venv")) { & cmd /c "$py -m venv .venv" }
$pyw = Join-Path $here ".venv\Scripts\pythonw.exe"
$pyc = Join-Path $here ".venv\Scripts\python.exe"
& $pyc -m pip install --upgrade pip | Out-Null
& $pyc -m pip install -r requirements.txt
& $pyc -m playwright install chromium

# 3. Desktop shortcut
$desktop = [Environment]::GetFolderPath("Desktop")
$lnk = Join-Path $desktop "איסוף חשבוניות.lnk"
$sh = New-Object -ComObject WScript.Shell
$s = $sh.CreateShortcut($lnk)
$s.TargetPath = $pyw
$s.Arguments = "`"$here\launcher.py`""
$s.WorkingDirectory = $here
$s.IconLocation = "$env:SystemRoot\System32\shell32.dll,165"
$s.Save()
Write-Host "Desktop icon created." -ForegroundColor Green

# 4. Background collection every 2 hours
if ($AutoCollect) { $ans = "y" } elseif ($NoAutoCollect) { $ans = "n" } else { $ans = Read-Host "Collect new invoices automatically every 2 hours? (Y/n)" }
if ($ans -ne "n") {
    $action = New-ScheduledTaskAction -Execute $pyw -Argument "`"$here\launcher.py`" --collect" -WorkingDirectory $here
    $trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(10) -RepetitionInterval (New-TimeSpan -Hours 2)
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -DontStopIfGoingOnBatteries -AllowStartIfOnBatteries
    Register-ScheduledTask -TaskName "InvoiceCollector" -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
    Write-Host "Scheduled task 'InvoiceCollector' created." -ForegroundColor Green
}

Write-Host ""
Write-Host "Done. Opening the app..." -ForegroundColor Cyan
Start-Process $pyw -ArgumentList "`"$here\launcher.py`"" -WorkingDirectory $here
