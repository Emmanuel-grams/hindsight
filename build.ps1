# Builds a standalone "dist\Hindsight\Hindsight.exe" (no Python needed on the target PC).
# Usage:  powershell -ExecutionPolicy Bypass -File build.ps1
$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$py = "$root\.venv\Scripts\python.exe"
if (-not (Test-Path $py)) { throw "Run setup.ps1 first." }
foreach ($f in "libmpv-2.dll", "ffmpeg.exe", "ffprobe.exe", "egcore.dll", "egtimer.dll") {
    if (-not (Test-Path "$root\bin\$f")) { throw "bin\$f missing - run setup.ps1 first." }
}
$work = "$root\build\pyinstaller"           # only this; build\preview (the design pictures) stays
$out = "$root\dist\Hindsight"
Push-Location $root
$oldPath = $env:Path
try {
    & $py "$root\tools\make_icon.py"
    if ($LASTEXITCODE -ne 0) { throw "making the icon failed" }
    # PyInstaller copies in matching DLLs it finds on PATH, so keep other programs' folders out of the build
    $env:Path = "$env:SystemRoot\System32;$env:SystemRoot"
    & $py -m PyInstaller --noconfirm --clean --windowed --name "Hindsight" `
        --icon "$root\assets\hindsight.ico" `
        --distpath "$root\dist" --workpath $work --specpath $work `
        --exclude-module tkinter --exclude-module unittest --exclude-module pydoc `
        "$root\run.pyw"
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }
    New-Item -ItemType Directory -Force "$out\bin" | Out-Null
    # FFmpeg, mpv, the native layer (egcore.dll) and the timer; the noise model and the person model; whisper.cpp in its
    # own folder
    Get-ChildItem "$root\bin" -File |
        Where-Object { $_.Extension -in ".dll", ".exe", ".rnnn", ".onnx" -and $_.Name -notlike "*.old.*" } |
        Copy-Item -Destination "$out\bin" -Force
    if (Test-Path "$root\bin\whisper") { Copy-Item "$root\bin\whisper" "$out\bin" -Recurse -Force }
    # EG Tessel from the EG font family folder, with its licence (the SIL OFL 1.1 wants OFL.txt wherever the fonts go)
    & "$root\tools\copy_fonts.ps1" -Quiet
    if ((Test-Path "$root\assets\fonts\*.ttf") -and -not (Test-Path "$root\assets\fonts\OFL.txt")) {
        throw "assets\fonts has EG Tessel without its OFL.txt: delete assets\fonts and run tools\copy_fonts.ps1"
    }
    New-Item -ItemType Directory -Force "$out\assets" | Out-Null
    Copy-Item "$root\assets\*" "$out\assets" -Recurse -Force
    Copy-Item "$root\README.md" "$out" -Force
    Copy-Item "$root\LICENSE" "$out\LICENSE.txt" -Force
    # the licences of what's inside
    $site = "$root\.venv\Lib\site-packages"
    New-Item -ItemType Directory -Force "$out\licenses" | Out-Null
    if (Test-Path "$root\assets\fonts\OFL.txt") { Copy-Item "$root\assets\fonts\OFL.txt" "$out\licenses\EG-Tessel-OFL.txt" -Force }
    $pyhome = & $py -c "import sys; print(sys.base_prefix)"
    $texts = @{ "python.txt" = "$pyhome\LICENSE.txt"; "mingw-w64.txt" = "$site\ziglang\lib\libc\mingw\COPYING"
                "python-mpv-GPL.txt" = "$site\python_mpv-*.dist-info\licenses\LICENSE.GPL"
                "python-mpv-LGPL.txt" = "$site\python_mpv-*.dist-info\licenses\LICENSE.LGPL"
                "pyinstaller.txt" = "$site\pyinstaller-*.dist-info\licenses\COPYING.txt"
                "numpy.txt" = "$site\numpy-*.dist-info\licenses\LICENSE.txt"
                "onnxruntime.txt" = "$site\onnxruntime\LICENSE"
                "onnxruntime-ThirdPartyNotices.txt" = "$site\onnxruntime\ThirdPartyNotices.txt" }
    # egcore.dll's parts: Rust's standard library, the windows crates, libm, and the GNU toolchain's unwinder (libgcc)
    $rustc = (Get-Command rustc -ErrorAction SilentlyContinue).Source
    if (-not $rustc) { $rustc = "$env:USERPROFILE\.cargo\bin\rustc.exe" }
    $rust = if (Test-Path $rustc) { (& $rustc --print sysroot) + "\share\doc\rust" } else { "$env:USERPROFILE\missing-rust" }
    $crates = "$env:USERPROFILE\.cargo\registry\src\*"
    $texts += @{ "rust-COPYRIGHT-library.html" = "$rust\COPYRIGHT-library.html"; "rust-MIT.txt" = "$rust\licenses\MIT.txt"
                 "rust-Apache-2.0.txt" = "$rust\licenses\Apache-2.0.txt"
                 "libgcc-GCC-exception-3.1.txt" = "$rust\licenses\GCC-exception-3.1.txt"
                 "windows-rs-MIT.txt" = "$crates\windows-0.58.0\license-mit"
                 "libm.txt" = "$crates\libm-0.2.16\LICENSE.txt" }
    foreach ($t in $texts.GetEnumerator()) {
        $src = Get-Item $t.Value -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($src) { Copy-Item $src.FullName "$out\licenses\$($t.Key)" -Force } else { Write-Warning "licence text missing: $($t.Value)" }
    }
    # and every crate built into egcore.dll, as Cargo.lock pins them: licenses\egcore-crates\<name>-<version>
    $cargo = "$env:USERPROFILE\.cargo\bin\cargo.exe"
    $eap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"         # (cargo's notes on stderr aren't errors)
    $tree = if (Test-Path $cargo) { & $cargo tree --offline --manifest-path "$root\native\egcore\Cargo.toml" -e normal --prefix none 2>$null }
    $ErrorActionPreference = $eap
    if (-not $tree) { Write-Warning "cargo tree failed: the crates' licence texts are missing" }
    $seen = @{}
    foreach ($line in $tree) {
        if ($line -notmatch '^([A-Za-z0-9_-]+) v([0-9][^ ]*)') { continue }
        $id = "$($Matches[1])-$($Matches[2])"
        if ($Matches[1] -eq "egcore" -or $seen[$id]) { continue }
        $seen[$id] = $true
        $dir = Get-Item "$crates\$id" -ErrorAction SilentlyContinue | Select-Object -First 1
        $files = if ($dir) { Get-ChildItem $dir.FullName -File | Where-Object { $_.Name -match '^(licen[cs]e|copying|copyright|notice|unlicense)' } }
        if (-not $files) { Write-Warning "licence text missing: crate $id"; continue }
        New-Item -ItemType Directory -Force "$out\licenses\egcore-crates\$id" | Out-Null
        $files | Copy-Item -Destination "$out\licenses\egcore-crates\$id" -Force
    }
    @"
FFmpeg (bin\ffmpeg.exe and its DLLs) is the GPL build from https://github.com/BtbN/FFmpeg-Builds, under the GNU GPL 3;
its source is at https://github.com/FFmpeg/FFmpeg. libmpv (bin\libmpv-2.dll) is from
https://github.com/shinchiro/mpv-winbuild-cmake, under the GNU GPL 2 or later; its source is at https://github.com/mpv-player/mpv.
Qt and PySide6 are under the GNU LGPL 3 (https://www.qt.io/licensing). Hindsight itself is under the GNU GPL 3 (LICENSE.txt).
bin\egcore.dll is Hindsight's own, written in Rust (native\egcore). Built into it: Rust's standard library (MIT or
Apache 2.0, rust-*.txt), Microsoft's windows, windows-core and windows-sys crates (MIT or Apache 2.0, windows-rs-MIT.txt),
libm (MIT, libm.txt), nnnoiseless (Xiph's RNNoise in Rust, BSD 3-clause) with rustfft and the crates it uses (MIT or
Apache 2.0), and the GNU toolchain's libgcc (GNU GPL 3 with the GCC Runtime Library Exception,
libgcc-GCC-exception-3.1.txt). Each crate's own licence texts are in egcore-crates.
whisper.cpp (bin\whisper) is from https://github.com/ggml-org/whisper.cpp, under the MIT licence.
The noise model for voices (bin\bd.rnnn) is from https://github.com/GregorR/rnnoise-models, whose author says it isn't
subject to copyright. The camera's person model (bin\rvm_mobilenetv3_fp16.onnx) is Robust Video Matting,
https://github.com/PeterL1n/RobustVideoMatting, under the GNU GPL 3. It runs on ONNX Runtime (MIT, onnxruntime.txt) with
DirectML (DirectML.dll, Microsoft, redistributed with onnxruntime-directml under its licence); numpy is under the BSD
licence (numpy.txt).
"@ | Set-Content "$out\licenses\README.txt" -Encoding UTF8
    $size = (Get-ChildItem -Recurse $out | Measure-Object Length -Sum).Sum / 1MB
    Write-Host ("Built: {0}\Hindsight.exe  ({1:N0} MB folder)" -f $out, $size)
} finally {
    $env:Path = $oldPath
    Pop-Location
    Remove-Item -Recurse -Force $work -ErrorAction SilentlyContinue
}
