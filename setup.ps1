# Sets up Hindsight for running from source:
#   - creates .venv (Python 3.10+) and installs PySide6-Essentials, python-mpv, PyInstaller and ziglang
#   - builds egcore.dll (Hindsight's native layer, in Rust: the sound - devices, captures, meters, filters, playback and
#     the tracks fed to FFmpeg - the controller's inputs and the window covers) from native\egcore with cargo (Rust from
#     https://rustup.rs; the stable-x86_64-pc-windows-gnu toolchain needs no Visual Studio), and compiles egtimer.dll
#     (Windows' 1 ms timer inside the recording FFmpeg, so the screen is grabbed on time) from native\egtimer.c with Zig
#   - downloads libmpv (shinchiro/mpv-winbuild-cmake) and FFmpeg (BtbN/FFmpeg-Builds, GPL shared) into .\bin, each checked
#     against the SHA-256 GitHub publishes for it
#   - and, the same way, whisper.cpp (captions, into .\bin\whisper); the noise model for voices (bd.rnnn, from
#     GregorR/rnnoise-models) and the camera's person model (Robust Video Matting, GPL-3.0), checked against the SHA-256
#     written here, as GitHub publishes none for them
#   - EG Tessel, the EG apps' typeface (SIL OFL 1.1), into .\assets\fonts from the EG font family folder (tools\copy_fonts.ps1)
# Usage:  powershell -ExecutionPolicy Bypass -File setup.ps1
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$root = $PSScriptRoot
$bin = Join-Path $root "bin"
New-Item -ItemType Directory -Force $bin | Out-Null

if (-not (Test-Path "$root\.venv\Scripts\python.exe")) {
    Write-Host "Creating virtual environment..."
    $py = (Get-Command py -ErrorAction SilentlyContinue)
    if ($py) { py -3 -m venv "$root\.venv" } else { python -m venv "$root\.venv" }
}
$python = "$root\.venv\Scripts\python.exe"
& $python -m pip install --upgrade pip --quiet
& $python -m pip install -r "$root\requirements.txt"
if ($LASTEXITCODE -ne 0) { throw "installing the Python packages failed" }

Write-Host "Building egcore.dll (Rust)..."
$cargo = (Get-Command cargo -ErrorAction SilentlyContinue).Source
if (-not $cargo) { $cargo = "$env:USERPROFILE\.cargo\bin\cargo.exe" }
if (-not (Test-Path $cargo)) { throw "Rust isn't installed: get it from https://rustup.rs, then run setup.ps1 again." }
& $cargo build --release --manifest-path "$root\native\egcore\Cargo.toml"
if ($LASTEXITCODE -ne 0) { throw "building egcore.dll failed" }
Copy-Item "$root\native\egcore\target\release\egcore.dll" "$bin\egcore.dll" -Force
Write-Host "Compiling egtimer.dll..."
& $python -m ziglang cc -target x86_64-windows-gnu -O2 -s -shared -o "$bin\egtimer.dll" "$root\native\egtimer.c" -lwinmm
if ($LASTEXITCODE -ne 0) { throw "compiling egtimer.dll failed" }
Remove-Item "$bin\egtimer.lib", "$bin\egtimer.pdb" -ErrorAction SilentlyContinue

$tmp = Join-Path $env:TEMP ("hindsight_setup_" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Force $tmp | Out-Null
$hdr = @{ "User-Agent" = "hindsight-setup" }
# every download must match the SHA-256 GitHub publishes for it
function Get-Asset($asset, $file) {
    if (-not $asset) { throw "download not found" }
    Invoke-WebRequest $asset.browser_download_url -OutFile $file -UseBasicParsing
    $want = ("" + $asset.digest) -replace '^sha256:', ''
    if (-not $want -or (Get-FileHash $file -Algorithm SHA256).Hash -ne $want.ToUpper()) { throw "$($asset.name) failed its SHA-256 check" }
}
# a file GitHub publishes no SHA-256 for: checked against the one written here, then put in its place
function Get-Pinned($url, $file, $sha) {
    $part = Join-Path $tmp (Split-Path $file -Leaf)
    Invoke-WebRequest $url -OutFile $part -UseBasicParsing -Headers $hdr
    if ((Get-FileHash $part -Algorithm SHA256).Hash -ne $sha.ToUpper()) { throw "$(Split-Path $file -Leaf) failed its SHA-256 check" }
    Move-Item $part $file -Force
}
try {
    if (-not (Test-Path "$bin\libmpv-2.dll")) {
        Write-Host "Downloading libmpv (for the clip editor's player)..."
        $rel = Invoke-RestMethod "https://api.github.com/repos/shinchiro/mpv-winbuild-cmake/releases/latest" -Headers $hdr
        $asset = $rel.assets | Where-Object { $_.name -match '^mpv-dev-x86_64-\d{8}-git-.*\.7z$' } | Select-Object -First 1
        Get-Asset $asset "$tmp\mpv-dev.7z"
        New-Item -ItemType Directory -Force "$tmp\mpv" | Out-Null
        tar -xf "$tmp\mpv-dev.7z" -C "$tmp\mpv"
        Copy-Item "$tmp\mpv\libmpv-2.dll" $bin
    }
    if (-not (Test-Path "$bin\ffmpeg.exe")) {
        Write-Host "Downloading FFmpeg (capture, encoding, joining, exports)..."
        $rel = Invoke-RestMethod "https://api.github.com/repos/BtbN/FFmpeg-Builds/releases/latest" -Headers $hdr
        $asset = $rel.assets | Where-Object { $_.name -match '^ffmpeg-n[\d.]+-latest-win64-gpl-shared-[\d.]+\.zip$' } |
            Sort-Object name -Descending | Select-Object -First 1
        Get-Asset $asset "$tmp\ffmpeg.zip"
        New-Item -ItemType Directory -Force "$tmp\ff" | Out-Null
        tar -xf "$tmp\ffmpeg.zip" -C "$tmp\ff"
        $ffbin = Get-ChildItem -Recurse "$tmp\ff" -Directory | Where-Object Name -eq "bin" | Select-Object -First 1
        Get-ChildItem $ffbin.FullName | Where-Object { $_.Name -ne "ffplay.exe" } | Copy-Item -Destination $bin
    }
    if (-not (Test-Path "$bin\whisper\whisper-cli.exe")) {
        Write-Host "Downloading whisper.cpp (captions, written on this PC)..."
        $rel = Invoke-RestMethod "https://api.github.com/repos/ggml-org/whisper.cpp/releases/tags/b5907" -Headers $hdr
        $asset = $rel.assets | Where-Object name -eq "whisper-bin-x64.zip" | Select-Object -First 1
        Get-Asset $asset "$tmp\whisper.zip"
        New-Item -ItemType Directory -Force "$tmp\wh", "$bin\whisper" | Out-Null
        tar -xf "$tmp\whisper.zip" -C "$tmp\wh"
        Get-ChildItem -Recurse "$tmp\wh" -File |
            Where-Object { $_.Name -in "whisper-cli.exe", "whisper.dll" -or $_.Name -like "ggml*.dll" } |
            Copy-Item -Destination "$bin\whisper"
    }
    if (-not (Test-Path "$bin\bd.rnnn")) {
        Write-Host "Downloading the noise model for voices..."
        Get-Pinned "https://raw.githubusercontent.com/GregorR/rnnoise-models/master/beguiling-drafter-2018-08-30/bd.rnnn" `
            "$bin\bd.rnnn" "ae3f7411e1e6a884f839a4a145c394408398f09854dbc1216ee02faafc98a17b"
    }
    if (-not (Test-Path "$bin\rvm_mobilenetv3_fp16.onnx")) {
        Write-Host "Downloading the person model (the camera's background)..."
        Get-Pinned "https://github.com/PeterL1n/RobustVideoMatting/releases/download/v1.0.0/rvm_mobilenetv3_fp16.onnx" `
            "$bin\rvm_mobilenetv3_fp16.onnx" "6a0d5ce6cc17702613be548559879b4521ed424cfe14ddc48d1acaa44d616f64"
    }
} finally {
    Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
}
& "$root\tools\copy_fonts.ps1"
Write-Host "Done. Start with:  .venv\Scripts\pythonw.exe run.pyw   (or run build.ps1 for Hindsight.exe)"
