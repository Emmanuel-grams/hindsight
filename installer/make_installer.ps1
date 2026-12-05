# Makes releases\Hindsight-Setup-<version>.exe from dist\Hindsight (run build.ps1 first).
# Usage:  powershell -ExecutionPolicy Bypass -File installer\make_installer.ps1 [-Build]
#   -Build   runs build.ps1 first
param([switch]$Build)
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent

if ($Build) {
    & powershell -NoProfile -ExecutionPolicy Bypass -File "$root\build.ps1"
    if ($LASTEXITCODE -ne 0) { throw "build.ps1 failed" }
}
if (-not (Test-Path "$root\dist\Hindsight\Hindsight.exe")) { throw "dist\Hindsight is missing: run build.ps1 first." }

# Inno Setup 6 or 7, installed for this user or for everyone
$iscc = @("$env:LOCALAPPDATA\Programs\Inno Setup 7\ISCC.exe", "$env:ProgramFiles\Inno Setup 7\ISCC.exe",
          "${env:ProgramFiles(x86)}\Inno Setup 7\ISCC.exe", "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
          "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe") |
    Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { throw "Inno Setup isn't installed (https://jrsoftware.org/isdl.php)." }

# the version the app shows in Settings > About and checks updates against (egrec\updates.py), as three numbers
$line = Select-String -Path "$root\egrec\updates.py" -Pattern '^VERSION = "([0-9.]+)"' | Select-Object -First 1
if (-not $line) { throw "VERSION not found in egrec\updates.py" }
$parts = @($line.Matches[0].Groups[1].Value.Split(".")) + @("0", "0", "0")
$version = ($parts[0..2]) -join "."

& $iscc /Q "/DAppVersion=$version" "$PSScriptRoot\Hindsight.iss"
if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed" }
$out = Get-Item "$root\releases\Hindsight-Setup-$version.exe"
Write-Host ("Made: {0}  ({1:N0} MB)" -f $out.FullName, ($out.Length / 1MB))
