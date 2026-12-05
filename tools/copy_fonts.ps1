# EG Tessel, the EG apps' typeface, into assets\fonts: the styles Hindsight draws with and the font's licence (the SIL
# Open Font License 1.1, OFL.txt), from the EG font family folder beside this one (or $env:EG_FONTS). The font's home is
# that project, not Hindsight's source: build.ps1 puts it in the program folder, setup.ps1 here for running from source.
# The OFL lets Hindsight ship it unchanged as long as OFL.txt goes with it, so only files that say they're under the OFL
# are copied, and never without OFL.txt. Without them Hindsight uses Segoe UI.
param([switch]$Quiet)
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
$from = if ($env:EG_FONTS) { $env:EG_FONTS } else { Join-Path (Split-Path $root -Parent) "EG font family\fonts\EG-Tessel\TTF" }
$to = Join-Path $root "assets\fonts"
$styles = "Regular", "Italic", "SemiBold", "Bold"     # eg_theme.FONT_STYLES
$ofl = @((Join-Path $from "OFL.txt"), (Join-Path (Split-Path $from -Parent) "OFL.txt")) | Where-Object { Test-Path $_ } |
    Select-Object -First 1

function Test-Ofl([string]$path) {
    # the licence in the font's own name table (ID 13, stored as UTF-16 big-endian, at an even or odd offset)
    $b = [IO.File]::ReadAllBytes($path)
    $want = "SIL Open Font License, Version 1.1"
    foreach ($skip in 0, 1) {
        if ([Text.Encoding]::BigEndianUnicode.GetString($b, $skip, $b.Length - $skip - (($b.Length - $skip) % 2)).Contains($want)) { return $true }
    }
    return $false
}

if ((Test-Path (Join-Path $to "EGTessel-Regular.ttf")) -and (Test-Path (Join-Path $to "OFL.txt")) -and -not (Test-Path $from)) {
    if (-not $Quiet) { Write-Host "EG Tessel is already in assets\fonts" }
    return
}
$missing = @($styles | Where-Object { -not (Test-Path (Join-Path $from "EGTessel-$_.ttf")) })
if ($missing.Count) {
    Write-Warning "EG Tessel isn't in $from ($($missing -join ', ') missing): Hindsight will use Segoe UI. Set EG_FONTS to its TTF folder."
    return
}
if (-not $ofl -or -not (Select-String -Path $ofl -SimpleMatch "SIL Open Font License, Version 1.1" -Quiet) -or
    -not (Select-String -Path $ofl -SimpleMatch "EG Tessel" -Quiet)) {
    Write-Warning "EG Tessel's OFL.txt isn't beside $from (or isn't EG Tessel's OFL 1.1): its fonts aren't copied, and Hindsight will use Segoe UI."
    return
}
$notOfl = @($styles | Where-Object { -not (Test-Ofl (Join-Path $from "EGTessel-$_.ttf")) })
if ($notOfl.Count) {
    Write-Warning "EG Tessel $($notOfl -join ', ') in $from aren't under the OFL 1.1 (an older private build?): not copied."
    return
}
New-Item -ItemType Directory -Force $to | Out-Null
$copied = 0
foreach ($src in @($styles | ForEach-Object { Join-Path $from "EGTessel-$_.ttf" }) + $ofl) {
    $dst = Join-Path $to (Split-Path $src -Leaf)
    if (-not (Test-Path $dst) -or (Get-FileHash $src).Hash -ne (Get-FileHash $dst).Hash) {
        Copy-Item $src $dst -Force
        $copied++
    }
}
if (-not $Quiet) { Write-Host "EG Tessel: $($styles.Count) styles and OFL.txt in assets\fonts ($copied copied)" }
