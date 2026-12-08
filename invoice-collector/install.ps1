# Installs the invoice collector on Windows.
# - a private Python environment in .venv
# - the browser used to download invoices from links
# - a Desktop icon "איסוף חשבוניות"
# - a scheduled task that collects every 2 hours in the background
# Everything printed here is also saved to install.log next to this file.

param([switch]$AutoCollect, [switch]$NoAutoCollect)

$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $here
Start-Transcript -Path (Join-Path $here "install.log") -Force | Out-Null

function Find-Python {
    # Real installs first; skip the Microsoft Store "python" alias (WindowsApps).
    $cands = @()
    $cands += Get-ChildItem "$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe" -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | ForEach-Object { $_.FullName }
    $cands += Get-ChildItem "$env:ProgramFiles\Python3*\python.exe" -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | ForEach-Object { $_.FullName }
    $launcher = Get-Command py -ErrorAction SilentlyContinue
    if ($launcher) {
        try { $p = & $launcher.Source -3 -c "import sys; print(sys.executable)" 2>$null; if ($p) { $cands += $p.Trim() } } catch {}
    }
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source -notmatch "WindowsApps") { $cands += $cmd.Source }
    foreach ($c in $cands) {
        try {
            $v = & $c -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
            if ($v -match "^3\.(1[0-9])$") { return $c }
        } catch {}
    }
    return $null
}

try {
    Write-Host "== Invoice collector setup ==" -ForegroundColor Cyan
    Write-Host "Folder: $here"

    # 1. Python
    $py = Find-Python
    if (-not $py) {
        Write-Host "Python 3.10+ not found. Installing Python 3.12 with winget..." -ForegroundColor Yellow
        if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
            throw "winget is not available. Install Python 3.12 from https://www.python.org/downloads/ (tick 'Add python.exe to PATH'), then run install.bat again."
        }
        winget install -e --id Python.Python.3.12 --scope user --accept-source-agreements --accept-package-agreements
        $env:Path = [Environment]::GetEnvironmentVariable("Path", "User") + ";" + [Environment]::GetEnvironmentVariable("Path", "Machine")
        $py = Find-Python
        if (-not $py) { throw "Python was installed but could not be found. Close this window and run install.bat again." }
    }
    Write-Host "Using Python: $py" -ForegroundColor Green

    # 2. Virtual environment and packages
    $pyc = Join-Path $here ".venv\Scripts\python.exe"
    $pyw = Join-Path $here ".venv\Scripts\pythonw.exe"
    if (-not (Test-Path $pyc)) {
        Write-Host "Creating .venv ..."
        & $py -m venv .venv
        if ($LASTEXITCODE -ne 0) { throw "Could not create the Python environment (.venv)." }
    }
    Write-Host "Installing packages (a few minutes)..."
    & $pyc -m pip install --upgrade pip --disable-pip-version-check | Out-Null
    & $pyc -m pip install -r requirements.txt --disable-pip-version-check
    if ($LASTEXITCODE -ne 0) { throw "Installing the Python packages failed (see the messages above)." }
    Write-Host "Installing the browser used for invoice links..."
    & $pyc -m playwright install chromium
    if ($LASTEXITCODE -ne 0) { Write-Host "Browser install failed: links that need a browser will be skipped. Attachments still work." -ForegroundColor Yellow }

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
    Write-Host "Desktop icon created: $lnk" -ForegroundColor Green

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
}
catch {
    Write-Host ""
    Write-Host "INSTALL FAILED: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host "Send a screenshot of this window, or the file install.log from this folder." -ForegroundColor Red
}
finally {
    Stop-Transcript | Out-Null
}
