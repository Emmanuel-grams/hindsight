"""Checks the microphone test's measurements against takes with known values.

Each case makes 11 s of 48 kHz audio: 3 s of background, then 8 s of a voice-like sound (harmonics of 120-220 Hz in
syllables) over the same background. The known values are printed beside what egc_analyze measured, then the verdict.
Run: .venv/Scripts/python.exe tools/mic_check.py [--wav folder]
"""
from __future__ import annotations

import math
import os
import random
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from egrec import audio, paths  # noqa: E402
from egrec.mic_page import edge, judge  # noqa: E402

RATE = 48000


def voice(n: int, rng: random.Random, cutoff: float, rate: int) -> list[float]:
    """Harmonics up to the cutoff, pitch gliding, in 180-ms syllables with short pauses; peak about 1."""
    out = [0.0] * n
    t = 0
    phase = 0.0
    while t < n:
        syl = int(rate * rng.uniform(.14, .26))
        gap = int(rate * rng.uniform(.03, .12))
        f0 = rng.uniform(120, 220)
        harm = [h for h in range(1, 80) if h * f0 < cutoff]
        amps = [1 / h ** 0.9 for h in harm]
        norm = sum(amps)
        for i in range(min(syl, n - t)):
            env = math.sin(math.pi * i / syl) ** 0.6
            phase += 2 * math.pi * f0 * (1 + 0.05 * math.sin(i / rate * 9)) / rate
            out[t + i] = env * sum(a * math.sin(h * phase) for h, a in zip(harm, amps)) / norm
        t += syl + gap
    return out


def make(noise_db: float, voice_db: float, hum_db: float | None, cutoff: float, bits: int, seed: int = 1,
         rate: int = RATE) -> list[float]:
    """At a lower rate (a Bluetooth headset's 8 or 16 kHz) the whole sound, noise included, is made there and then
    resampled to 48 kHz by FFmpeg, as Windows does with such a headset."""
    if rate != RATE:
        return resample(synth(noise_db, voice_db, hum_db, min(cutoff, rate * .45), 16, seed, rate), rate, bits)
    return synth(noise_db, voice_db, hum_db, cutoff, bits, seed, RATE)


def synth(noise_db, voice_db, hum_db, cutoff, bits, seed, rate) -> list[float]:
    rng = random.Random(seed)
    n = rate * 11
    nl = 10 ** (noise_db / 20) * math.sqrt(3)           # uniform noise of this RMS
    x = [rng.uniform(-nl, nl) for _ in range(n)]
    if hum_db is not None:
        a = 10 ** (hum_db / 20) * math.sqrt(2)
        for i in range(n):
            x[i] += a * math.sin(2 * math.pi * 50 * i / rate)
    v = voice(rate * 8, rng, cutoff, rate)
    # scale the voice so its loud windows (talking) sit at voice_db RMS
    w = rate // 20
    win = [sum(s * s for s in v[k:k + w]) / w for k in range(0, len(v) - w, w)]
    loud = [e for e in win if e > 1e-4]
    g = 10 ** (voice_db / 20) / math.sqrt(sum(loud) / len(loud))
    for i, s in enumerate(v):
        x[rate * 3 + i] += g * s
    q = 2 ** (bits - 1)
    return [max(-q, min(q - 1, round(s * q))) / q for s in x]


def resample(x: list[float], rate: int, bits: int) -> list[float]:
    d = tempfile.mkdtemp()
    a, b = os.path.join(d, "a.wav"), os.path.join(d, "b.wav")
    w = audio.WavWriter(a, rate, 1, 16, 16, False)
    w.write(struct.pack(f"<{len(x)}h", *(int(s * 32768) for s in x)))
    w.close()
    subprocess.run([paths.ffmpeg(), "-v", "error", "-y", "-i", a, "-af", f"aresample={RATE}:resampler=soxr",
                    "-c:a", "pcm_s16le" if bits == 16 else "pcm_s24le", b], check=True)
    data, _, _, bb, _, _ = audio.read_wav(b)
    if bb == 16:
        return [v / 32768 for v in struct.unpack(f"<{len(data) // 2}h", data)]
    return [int.from_bytes(data[i:i + 3], "little", signed=True) / 8388608 for i in range(0, len(data) - 2, 3)]


def take_of(x: list[float], bits: int) -> audio.Take:
    q = 2 ** (bits - 1)
    if bits == 16:
        raw = struct.pack(f"<{len(x)}h", *(int(s * q) for s in x))
    else:
        raw = b"".join(struct.pack("<i", int(s * q))[:3] for s in x)
    return audio.Take(raw, RATE, 1, bits, False, bits), raw


CASES = [
    # name, noise, voice, hum, cutoff, bits, rate it was made at
    ("good USB microphone", -72, -20, None, 20000, 24, RATE),
    ("quiet and noisy", -50, -38, None, 20000, 16, RATE),
    ("Bluetooth headset, call mode", -60, -18, None, 20000, 16, 8000),
    ("Bluetooth headset, wideband", -60, -18, None, 20000, 16, 16000),
    ("mains hum", -70, -22, -60, 20000, 16, RATE),
]


def main():
    out = None
    if "--wav" in sys.argv:
        out = Path(sys.argv[sys.argv.index("--wav") + 1])
        out.mkdir(parents=True, exist_ok=True)
    ok = True
    for name, noise, vdb, hum, cut, bits, rate in CASES:
        x = make(noise, vdb, hum, cut, bits, rate=rate)
        cut = min(cut, rate / 2)
        take, raw = take_of(x, bits)
        a = take.analyze((0.5, 2.8), (3.3, take.seconds))
        exp_noise = 10 * math.log10(10 ** (noise / 10) + (10 ** (hum / 10) if hum is not None else 0))
        print(f"\n{name}  ({bits}-bit)")
        # with little room between voice and background only clearly voiced windows count, so the level reads higher
        snr = vdb - exp_noise
        rows = [("background dBFS", exp_noise, a.noise, 1.0), ("talking dBFS", vdb, a.talk_level, 1.5 if snr > 20 else 2.5),
                ("resolution bits", bits, a.resolution, 0)]
        if cut < 15000:
            rows.append(("bandwidth Hz", cut * .95, edge(a), cut * .06))     # soxr keeps 95 % of the band
        if hum is not None:
            rows.append(("hum Hz", 50, a.hum_hz, 0.5))
        for label, want, got, tol in rows:
            good = abs(want - got) <= tol
            ok &= good
            print(f"  {label:16} known {want:8.1f}   measured {got:8.1f}   {'ok' if good else 'OFF'}")
        head, role, tiles, advice = judge(a, 1, False, bits)
        print(f"  verdict: {head} [{role}]")
        for t in tiles:
            print(f"    {t[0]}: {t[1]} ({t[2]})")
        if out:
            w = audio.WavWriter(str(out / f"{name}.wav"), RATE, 1, bits, bits, False)
            w.write(raw)
            w.close()
    print("\nall within tolerance" if ok else "\nSOME MEASUREMENTS ARE OFF")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
