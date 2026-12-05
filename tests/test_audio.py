"""Checks the native sound layer on the real devices of this PC: listing, shared/raw/exclusive capture, loopback with
silence kept, the meter, analysis of a synthetic take with known answers, WAV round trip. Run: python tests\\test_audio.py"""
import math
import os
import struct
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from egrec import audio  # noqa: E402

ok = True


def check(cond, what):
    global ok
    print(("  ok   " if cond else "  FAIL ") + what)
    ok &= bool(cond)


print("inputs:")
ins = audio.devices(False)
for d in ins:
    print(f"   {'*' if d.default else ' '} {d.name} [{d.adapter}] {d.format_text} raw={d.raw_supported} {d.form_factor}")
print("outputs:")
outs = audio.devices(True)
for d in outs:
    print(f"   {'*' if d.default else ' '} {d.name} [{d.adapter}] {d.format_text}")
check(outs, "there are output devices")

# loopback: silence must keep coming even when nothing plays
if outs:
    c = audio.Capture("", loopback=True)
    print("   loopback format:", c.format_text, c.ffmpeg_format)
    time.sleep(1.0)
    data, first = c.read()
    secs = len(data) / c.align / c.rate
    st = c.status()
    print(f"   loopback: {secs:.3f} s in 1 s, status {st}")
    check(0.85 <= secs <= 1.1, "loopback keeps time while nothing (or something) plays")
    m = c.meter()
    print(f"   meter: peak {m.peak} rms {m.rms} seconds {m.seconds:.2f}")
    c.close()

for mode in (audio.SHARED, audio.RAW, audio.EXCLUSIVE):
    if not ins:
        break
    try:
        c = audio.Capture("", mode=mode)
    except audio.CaptureError as e:
        print(f"   mic {audio.MODE_NAMES[mode]}: can't open: {e}")
        continue
    t0 = time.perf_counter()
    time.sleep(0.6)
    data, first = c.read()
    secs = len(data) / c.align / c.rate
    fr, pt, st_, ft = c.clock()
    print(f"   mic {audio.MODE_NAMES[mode]} (got mode {c.mode}, raw accepted {c.raw_accepted}): {c.format_text} {secs:.3f} s;"
          f" first packet {ft - t0:+.3f} s after open, status {c.status()}")
    check(secs > 0.3, f"mic captures in {audio.MODE_NAMES[mode]} mode")
    sp = c.spectrum(32)
    check(sp is None or len(sp) == 32, "live spectrum")
    c.close()

# analysis of a known take: 2 s of noise at -60 dBFS RMS, then 4 s of a 1 kHz sine at -20 dBFS peak plus that noise
rate, ch = 48000, 1
import random
random.seed(1)
samples = []
for i in range(rate * 6):
    n = random.gauss(0, 10 ** (-60 / 20))
    s = (10 ** (-20 / 20)) * math.sin(2 * math.pi * 1000 * i / rate) if i >= rate * 2 else 0.0
    samples.append(n + s)
raw = struct.pack(f"<{len(samples)}f", *samples)
take = audio.Take(raw, rate, ch, 32, True)
a = take.analyze((0.2, 2.0), (2.0, 6.0))
print(f"   analysis: peak {a.peak:.2f} rms {a.rms:.2f} lufs {a.lufs:.2f} noise {a.noise:.2f} talk {a.talk_level:.2f}"
      f" snr {a.snr:.1f} clips {a.clipped} bw {a.bandwidth} hum {a.hum_hz} res {a.resolution} tp {a.true_peak:.2f}")
check(abs(a.noise - (-60)) < 0.5, "noise floor -60 dBFS")
check(abs(a.talk_level - (-23.01)) < 0.3, "sine RMS -23 dBFS while talking")
check(abs(a.peak - (-20)) < 0.5, "peak -20 dBFS (plus the noise on top)")
check(abs(a.lufs - (-23.0 - 0.0)) < 1.0, f"loudness of a -20 dBFS 1 kHz mono sine is about -23 LUFS (got {a.lufs:.2f})")
check(a.clipped == 0 and a.bandwidth == 0 and a.hum_hz == 0, "no clipping, full band, no hum")

# a band-limited take (only below 8 kHz) must be found
samples = []
for i in range(rate * 3):
    v = sum(math.sin(2 * math.pi * f * i / rate + f) for f in range(200, 7800, 397)) * 0.01
    samples.append(v)
take = audio.Take(struct.pack(f"<{len(samples)}f", *samples), rate, 1, 32, True)
a = take.analyze((0, 0), (0, 3))
print(f"   band-limited take: bandwidth {a.bandwidth:.0f} Hz")
check(7000 < a.bandwidth < 9500, "finds the cliff near 8 kHz")

# 16-bit resolution is seen
samples16 = [round(math.sin(i / 10) * 12000) for i in range(rate)]
take = audio.Take(struct.pack(f"<{len(samples16)}h", *samples16), rate, 1, 16, False)
a = take.analyze((0, 0), (0, 1))
check(a.resolution == 16, f"16-bit samples read as 16-bit (got {a.resolution})")

# hum at 50 Hz in the quiet part
samples = [0.003 * math.sin(2 * math.pi * 50 * i / rate) + random.gauss(0, 1e-4) for i in range(rate * 2)]
take = audio.Take(struct.pack(f"<{len(samples)}f", *samples), rate, 1, 32, True)
a = take.analyze((0, 2), (0, 2))
check(a.hum_hz == 50, f"finds 50 Hz hum (got {a.hum_hz}, {a.hum_db:.1f} dB)")

# WAV round trip, 24-bit
path = os.path.join(tempfile.mkdtemp(), "t.wav")
w = audio.WavWriter(path, 48000, 2, 24, 24, False)
pcm = b"".join(struct.pack("<i", v << 8)[1:] * 2 for v in range(-1000, 1000))
w.write(pcm)
w.close()
data, r, c2, bits, valid, flt = audio.read_wav(path)
check(data == pcm and (r, c2, bits, valid, flt) == (48000, 2, 24, 24, False), "24-bit WAV round trip is exact")

print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
