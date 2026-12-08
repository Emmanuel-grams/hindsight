"""Checks which encoder and format a capture takes (encoders.choose): a chosen encoder, Automatic with a graphics card
and the processor, a format only the processor makes, and a format the card didn't start just now (the card's H.264,
not the processor's HEVC, which took more than a third of a 24-thread processor). And which of FFmpeg's last words
count as the encoder's (Engine._encoder_error). Nothing is run. Run: python tests\\test_encoders.py"""
import os
import sys
from types import SimpleNamespace

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
from egrec import encoders  # noqa: E402
from egrec.engine import Engine  # noqa: E402

ok = True
E = {e.key: e for e in encoders.ENCODERS}


def check(cond, what):
    global ok
    print(("  ok   " if cond else "  FAIL ") + what)
    ok &= bool(cond)


def pc(nvenc=("h264", "hevc", "av1"), amf=(), qsv=(), cpu=("h264", "hevc", "av1"), failed=()):
    for e, works in ((E["nvenc"], nvenc), (E["amf"], amf), (E["qsv"], qsv), (E["x264"], cpu)):
        e.works, e.failed = set(works), set()
    for key, codec in failed:
        E[key].failed.add(codec)


def picks(want, codec, expect, what):
    enc, c = encoders.choose(want, codec)
    check((enc.key, c) == expect, f"{what}: {enc.key} {c} (wanted {expect[0]} {expect[1]})")


print("An NVIDIA card that makes all three:")
pc()
picks("auto", "h264", ("nvenc", "h264"), "Automatic, H.264")
picks("auto", "hevc", ("nvenc", "hevc"), "Automatic, HEVC")
picks("x264", "hevc", ("x264", "hevc"), "the processor chosen, HEVC")
picks("nvenc", "av1", ("nvenc", "av1"), "NVENC chosen, AV1")

print("The card's HEVC didn't start just now:")
pc(failed=[("nvenc", "hevc")])
picks("auto", "hevc", ("nvenc", "h264"), "Automatic, HEVC: the card's H.264, not the processor")
picks("auto", "h264", ("nvenc", "h264"), "Automatic, H.264: as it was")
pc(failed=[("nvenc", "hevc"), ("nvenc", "h264"), ("nvenc", "av1")])
picks("auto", "hevc", ("x264", "h264"), "none of the card's formats started: the processor, in H.264 (far lighter)")

print("A card without AV1 (an RTX 30), and none at all:")
pc(nvenc=("h264", "hevc"))
picks("auto", "av1", ("x264", "av1"), "Automatic, AV1: only the processor makes it (as Settings says)")
picks("nvenc", "av1", ("nvenc", "h264"), "NVENC chosen, AV1: the card's own H.264")
pc(nvenc=())
picks("auto", "hevc", ("x264", "hevc"), "no card: the processor")
picks("amf", "h264", ("x264", "h264"), "an encoder chosen that isn't on this PC: the next that works")
pc(nvenc=(), cpu=())
picks("auto", "hevc", ("x264", "h264"), "nothing works: the processor's H.264")

print("FFmpeg's last words:")
nv = SimpleNamespace(encoder=E["nvenc"], codec="hevc")
for text, mine in (
        ("[hevc_nvenc @ 0000021fa0] OpenEncodeSessionEx failed: out of memory (10): (no details)", True),
        ("[vost#0:0/hevc_nvenc @ 000001] Error while opening encoder - maybe incorrect parameters such as bit_rate, "
         "rate, width or height.", True),
        ("[hevc_nvenc @ 0000021] No capable devices found", True),
        ("Cannot load nvEncodeAPI64.dll", True),
        ("[Parsed_ddagrab_0 @ 000002] DuplicateOutput failed: 0x887a0004", False),
        ("Error opening input file video=OBS Virtual Camera.", False),
        ("[out#0/segment @ 0000] Error muxing a packet\nav_interleaved_write_frame(): No space left on device", False),
        ("\\\\.\\pipe\\egrec-1-2-mic: End of file", False)):
    check(Engine._encoder_error(nv, text) == mine, f"{'the encoder' if mine else 'not the encoder'}: {text[:70]}")

print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
