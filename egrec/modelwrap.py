"""The person model, made to take the camera's picture as it comes and give back the finished one: its first and last
steps put into the model itself, so they run on the graphics card with it rather than in numpy on the processor.

    in:  rgb   uint8 [1, height, width, 3]   the camera's picture, as FFmpeg gives it (rgb24)
    out: rgba  uint8 [1, height, width, 4]   that picture with the model's transparency, as the recording reads it

Steps added in front: the picture turned to channels first, to numbers 0..1 (by 255, in 32-bit floats, then half
floats: what the model takes). Behind: the transparency to 0..255 (times 255, rounded, held to 0..255), put next to the
picture. The foreground the model also makes isn't used: it and the steps only it needs are left out.

The model file is changed in memory, by its protobuf wire format (ONNX's model is a protobuf message): only the graph's
own list of steps, inputs, outputs and constants are read and written again; everything inside a step is copied as it
is. No ONNX package is needed."""
from __future__ import annotations

import struct

# ONNX's field numbers (onnx.proto3)
_MODEL_GRAPH = 7
_GRAPH_NODE, _GRAPH_INIT, _GRAPH_INPUT, _GRAPH_OUTPUT, _GRAPH_VALUE_INFO = 1, 5, 11, 12, 13
_NODE_IN, _NODE_OUT, _NODE_NAME, _NODE_OP, _NODE_ATTR = 1, 2, 3, 4, 5
_ATTR_NAME, _ATTR_I, _ATTR_INTS, _ATTR_TYPE = 1, 3, 8, 20
_ATTR_INT, _ATTR_INTS_TYPE = 2, 7
_T_DIMS, _T_TYPE, _T_NAME, _T_RAW = 1, 2, 8, 9
FLOAT, UINT8, FLOAT16 = 1, 2, 10


# ---------------------------------------------------------------- the wire format

def _varint(b: bytes, i: int) -> tuple[int, int]:
    r = s = 0
    while True:
        if i >= len(b):
            raise ValueError("the model file ends inside a number")
        c = b[i]
        i += 1
        r |= (c & 0x7F) << s
        s += 7
        if c < 0x80:
            return r, i
        if s > 63:
            raise ValueError("a number in the model file is too long")


def fields(b: bytes) -> list[tuple[int, int, bytes | int]]:
    """A message's fields in order: (number, wire type, value: an int, or the bytes of a length-delimited field)."""
    out = []
    i = 0
    n = len(b)
    while i < n:
        key, i = _varint(b, i)
        f, wt = key >> 3, key & 7
        if wt == 0:
            v, i = _varint(b, i)
        elif wt == 1:
            v, i = b[i:i + 8], i + 8
        elif wt == 5:
            v, i = b[i:i + 4], i + 4
        elif wt == 2:
            ln, i = _varint(b, i)
            if i + ln > n:
                raise ValueError("a field in the model file runs past its end")
            v, i = b[i:i + ln], i + ln
        else:
            raise ValueError(f"wire type {wt} isn't one a model file uses")
        if f == 0:
            raise ValueError("field number 0 in the model file")
        out.append((f, wt, v))
    if i != n:
        raise ValueError("the model file's message ends inside a field")
    return out


def _put_varint(v: int) -> bytes:
    if v < 0:
        v += 1 << 64
    out = bytearray()
    while True:
        c = v & 0x7F
        v >>= 7
        if v:
            out.append(c | 0x80)
        else:
            out.append(c)
            return bytes(out)


def _key(f: int, wt: int) -> bytes:
    return _put_varint(f << 3 | wt)


def _bytes(f: int, v: bytes | str) -> bytes:
    if isinstance(v, str):
        v = v.encode("utf-8")
    return _key(f, 2) + _put_varint(len(v)) + v


def _int(f: int, v: int) -> bytes:
    return _key(f, 0) + _put_varint(v)


def _write(fs: list[tuple[int, int, bytes | int]]) -> bytes:
    out = bytearray()
    for f, wt, v in fs:
        out += _key(f, wt)
        if wt == 0:
            out += _put_varint(v)
        elif wt == 2:
            out += _put_varint(len(v)) + v
        else:
            out += v
    return bytes(out)


def _strings(msg: bytes, f: int) -> list[str]:
    return [v.decode("utf-8") for n, wt, v in fields(msg) if n == f and wt == 2]


def _name(msg: bytes, f: int = 1) -> str:
    got = _strings(msg, f)
    return got[0] if got else ""


# ---------------------------------------------------------------- the pieces added

def _node(op: str, ins: list[str], outs: list[str], name: str, **attrs) -> bytes:
    b = b"".join(_bytes(_NODE_IN, s) for s in ins) + b"".join(_bytes(_NODE_OUT, s) for s in outs)
    b += _bytes(_NODE_NAME, name) + _bytes(_NODE_OP, op)
    for k, v in attrs.items():
        if isinstance(v, (list, tuple)):
            a = _bytes(_ATTR_NAME, k) + b"".join(_int(_ATTR_INTS, x) for x in v) + _int(_ATTR_TYPE, _ATTR_INTS_TYPE)
        else:
            a = _bytes(_ATTR_NAME, k) + _int(_ATTR_I, int(v)) + _int(_ATTR_TYPE, _ATTR_INT)
        b += _bytes(_NODE_ATTR, a)
    return b


def _scalar(name: str, value: float) -> bytes:
    """A 32-bit float constant of no dimensions."""
    return _int(_T_TYPE, FLOAT) + _bytes(_T_NAME, name) + _bytes(_T_RAW, struct.pack("<f", value))


def _value_info(name: str, elem: int, dims: list[int | str]) -> bytes:
    shape = b""
    for d in dims:
        shape += _bytes(1, _int(1, d) if isinstance(d, int) else _bytes(2, d))
    tensor = _int(1, elem) + _bytes(2, shape)
    return _bytes(1, name) + _bytes(2, _bytes(1, tensor))


# ---------------------------------------------------------------- the model, changed

def wrap(model: bytes) -> bytes:
    """The person model (inputs src, r1i..r4i, downsample_ratio; outputs fgr, pha, r1o..r4o), taking rgb and giving
    rgba in place of src, fgr and pha. ValueError if it isn't made that way."""
    top = fields(model)
    gi = [i for i, (f, wt, _) in enumerate(top) if f == _MODEL_GRAPH and wt == 2]
    if len(gi) != 1:
        raise ValueError("the model file has no graph")
    graph = fields(top[gi[0]][2])
    inputs = [_name(v) for f, _, v in graph if f == _GRAPH_INPUT]
    outputs = [_name(v) for f, _, v in graph if f == _GRAPH_OUTPUT]
    if "src" not in inputs or "pha" not in outputs:
        raise ValueError("the model isn't the person model (no src in, no pha out)")
    taken = set(inputs)
    for f, _, v in graph:
        if f == _GRAPH_NODE:
            taken.update(_strings(v, _NODE_OUT))
    for name in ("rgb", "rgba"):
        if name in taken:
            raise ValueError(f"the model already has something called {name}")

    front = [
        _node("Transpose", ["rgb"], ["hs_rgb_nchw"], "hs_in_transpose", perm=[0, 3, 1, 2]),
        _node("Cast", ["hs_rgb_nchw"], ["hs_rgb_f32"], "hs_in_float", to=FLOAT),
        _node("Div", ["hs_rgb_f32", "hs_255"], ["hs_rgb_01"], "hs_in_scale"),
        _node("Cast", ["hs_rgb_01"], ["src"], "hs_in_half", to=FLOAT16),
    ]
    back = [
        _node("Cast", ["pha"], ["hs_pha_f32"], "hs_out_float", to=FLOAT),
        _node("Mul", ["hs_pha_f32", "hs_255"], ["hs_pha_255"], "hs_out_scale"),
        _node("Add", ["hs_pha_255", "hs_half"], ["hs_pha_round"], "hs_out_round"),
        _node("Clip", ["hs_pha_round", "hs_0", "hs_255"], ["hs_pha_held"], "hs_out_hold"),
        _node("Cast", ["hs_pha_held"], ["hs_pha_u8"], "hs_out_byte", to=UINT8),
        _node("Transpose", ["hs_pha_u8"], ["hs_pha_last"], "hs_out_transpose", perm=[0, 2, 3, 1]),
        _node("Concat", ["rgb", "hs_pha_last"], ["rgba"], "hs_out_join", axis=3),
    ]
    consts = [_scalar("hs_255", 255.0), _scalar("hs_half", 0.5), _scalar("hs_0", 0.0)]

    old_nodes = [v for f, _, v in graph if f == _GRAPH_NODE]
    keep_out = [o for o in outputs if o not in ("fgr", "pha")]
    # only the steps something kept needs, from the outputs back (the steps are in order: each after what it reads)
    needed = set(keep_out) | {"pha"}
    kept = []
    for v in reversed(old_nodes):
        if needed.intersection(_strings(v, _NODE_OUT)):
            kept.append(v)
            needed.update(s for s in _strings(v, _NODE_IN) if s)
    kept.reverse()
    nodes = front + kept + back
    needed.update({"hs_255", "hs_half", "hs_0", "rgb"})

    out_graph = []
    placed = False
    for f, wt, v in graph:
        if f == _GRAPH_NODE:
            if not placed:
                out_graph += [(_GRAPH_NODE, 2, n) for n in nodes]
                placed = True
            continue
        if f == _GRAPH_INIT and _name(v, _T_NAME) not in needed:
            continue                                    # a constant only the left-out steps used
        if f == _GRAPH_INPUT and _name(v) == "src":
            out_graph.append((_GRAPH_INPUT, 2, _value_info("rgb", UINT8, ["batch_size", "rgb_height", "rgb_width", 3])))
            continue
        if f == _GRAPH_OUTPUT and _name(v) in ("fgr", "pha"):
            if _name(v) == "pha":
                out_graph.append((_GRAPH_OUTPUT, 2, _value_info("rgba", UINT8,
                                                                ["batch_size", "rgb_height", "rgb_width", 4])))
            continue
        if f == _GRAPH_VALUE_INFO and _name(v) in ("src", "fgr"):
            continue
        out_graph.append((f, wt, v))
    if not placed:
        raise ValueError("the model has no steps")
    out_graph += [(_GRAPH_INIT, 2, c) for c in consts]
    top[gi[0]] = (_MODEL_GRAPH, 2, _write(out_graph))
    return _write(top)
