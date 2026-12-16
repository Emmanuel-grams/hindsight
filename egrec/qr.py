"""QR codes (ISO/IEC 18004), written here so nothing more is installed: byte mode, versions 1 to 10 (up to 213 bytes at
level M, plenty for a link), the error correction the standard gives for each, and all eight masks tried with the best
kept, as the standard says. `make(text)` gives the rows of modules (True is dark), without the quiet zone."""
from __future__ import annotations

# for versions 1 to 10: (error correction codewords per block, blocks)
_EC = {
    "L": [(7, 1), (10, 1), (15, 1), (20, 1), (26, 1), (18, 2), (20, 2), (24, 2), (30, 2), (18, 4)],
    "M": [(10, 1), (16, 1), (26, 1), (18, 2), (24, 2), (16, 4), (18, 4), (22, 4), (22, 5), (26, 5)],
    "Q": [(13, 1), (22, 1), (18, 2), (26, 2), (18, 4), (24, 4), (18, 6), (22, 6), (20, 8), (24, 8)],
    "H": [(17, 1), (28, 1), (22, 2), (16, 4), (22, 4), (28, 4), (26, 5), (26, 6), (24, 8), (28, 8)],
}
_LEVEL_BITS = {"L": 1, "M": 0, "Q": 3, "H": 2}
_ALIGN = [[], [6, 18], [6, 22], [6, 26], [6, 30], [6, 34], [6, 22, 38], [6, 24, 42], [6, 26, 46], [6, 28, 50]]
MAX_VERSION = 10

# GF(256) with the polynomial x^8 + x^4 + x^3 + x^2 + 1
_EXP = [0] * 512
_LOG = [0] * 256
_v = 1
for _i in range(255):
    _EXP[_i] = _v
    _LOG[_v] = _i
    _v <<= 1
    if _v & 0x100:
        _v ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _mul(a: int, b: int) -> int:
    return 0 if a == 0 or b == 0 else _EXP[_LOG[a] + _LOG[b]]


def _generator(n: int) -> list[int]:
    """(x - a^0)(x - a^1)…(x - a^(n-1)), its coefficients from the highest power down, the leading 1 left out."""
    g = [1]
    for i in range(n):
        nxt = g + [0]
        for j, c in enumerate(g):
            nxt[j + 1] ^= _mul(c, _EXP[i])
        g = nxt
    return g[1:]


def rs_remainder(data: bytes | list[int], n: int) -> list[int]:
    """The n error correction codewords for data: the remainder of data·x^n divided by the generator."""
    gen = _generator(n)
    rem = [0] * n
    for b in data:
        f = b ^ rem[0]
        rem = rem[1:] + [0]
        if f:
            for i, c in enumerate(gen):
                rem[i] ^= _mul(c, f)
    return rem


def total_codewords(version: int) -> int:
    """Codewords a version holds: its modules less the patterns, format and version areas, in bytes."""
    v = version
    n = (16 * v + 128) * v + 64
    if v >= 2:
        k = v // 7 + 2
        n -= (25 * k - 10) * k - 55
        if v >= 7:
            n -= 36
    return n // 8


def data_codewords(version: int, level: str) -> int:
    ecc, blocks = _EC[level][version - 1]
    return total_codewords(version) - ecc * blocks


def capacity(version: int, level: str = "M") -> int:
    """Bytes of text a version holds in byte mode."""
    bits = data_codewords(version, level) * 8 - 4 - (8 if version < 10 else 16)
    return bits // 8


def format_bits(level: str, mask: int) -> int:
    data = _LEVEL_BITS[level] << 3 | mask
    rem = data
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    return (data << 10 | rem) ^ 0x5412


def version_bits(version: int) -> int:
    rem = version
    for _ in range(12):
        rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
    return version << 12 | rem


def _codewords(payload: bytes, version: int, level: str) -> list[int]:
    """The data in byte mode, padded, split into blocks, each with its error correction, interleaved."""
    bits: list[int] = []

    def put(value: int, n: int):
        bits.extend((value >> i) & 1 for i in range(n - 1, -1, -1))

    put(0b0100, 4)
    put(len(payload), 8 if version < 10 else 16)
    for b in payload:
        put(b, 8)
    cap = data_codewords(version, level) * 8
    put(0, min(4, cap - len(bits)))
    put(0, (8 - len(bits) % 8) % 8)
    data = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    pad = 0xEC
    while len(data) < cap // 8:
        data.append(pad)
        pad ^= 0xEC ^ 0x11
    ecc, nblocks = _EC[level][version - 1]
    total = total_codewords(version)
    short = nblocks - total % nblocks                   # blocks one data codeword shorter, first
    short_len = total // nblocks - ecc
    blocks, eccs, k = [], [], 0
    for i in range(nblocks):
        n = short_len + (0 if i < short else 1)
        block = data[k:k + n]
        k += n
        blocks.append(block)
        eccs.append(rs_remainder(block, ecc))
    out = []
    for i in range(short_len + 1):
        for b in blocks:
            if i < len(b):
                out.append(b[i])
    for i in range(ecc):
        for e in eccs:
            out.append(e[i])
    return out


_MASKS = [
    lambda x, y: (x + y) % 2 == 0,
    lambda x, y: y % 2 == 0,
    lambda x, y: x % 3 == 0,
    lambda x, y: (x + y) % 3 == 0,
    lambda x, y: (x // 3 + y // 2) % 2 == 0,
    lambda x, y: x * y % 2 + x * y % 3 == 0,
    lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
    lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0,
]


class _Grid:
    def __init__(self, version: int):
        self.v = version
        self.n = n = version * 4 + 17
        self.dark = [[False] * n for _ in range(n)]
        self.fixed = [[False] * n for _ in range(n)]
        self._patterns()

    def set(self, x: int, y: int, dark: bool):
        self.dark[y][x] = dark
        self.fixed[y][x] = True

    def _patterns(self):
        n = self.n
        for i in range(n):                              # timing
            self.set(6, i, i % 2 == 0)
            self.set(i, 6, i % 2 == 0)
        for cx, cy in ((3, 3), (n - 4, 3), (3, n - 4)):   # finders, with their light border
            for dy in range(-4, 5):
                for dx in range(-4, 5):
                    x, y = cx + dx, cy + dy
                    if 0 <= x < n and 0 <= y < n:
                        d = max(abs(dx), abs(dy))
                        self.set(x, y, d not in (2, 4))
        pos = _ALIGN[self.v - 1]
        last = len(pos) - 1
        for i, ax in enumerate(pos):
            for j, ay in enumerate(pos):
                if (i, j) in ((0, 0), (0, last), (last, 0)):
                    continue
                for dy in range(-2, 3):
                    for dx in range(-2, 3):
                        self.set(ax + dx, ay + dy, max(abs(dx), abs(dy)) != 1)
        self.put_format(format_bits("M", 0))           # reserved now, written for real with the mask
        if self.v >= 7:
            bits = version_bits(self.v)
            for i in range(18):
                d = (bits >> i) & 1 == 1
                a, b = n - 11 + i % 3, i // 3
                self.set(a, b, d)
                self.set(b, a, d)

    def put_format(self, bits: int):
        n = self.n
        bit = lambda i: (bits >> i) & 1 == 1        # noqa: E731
        for i in range(6):
            self.set(8, i, bit(i))
        self.set(8, 7, bit(6))
        self.set(8, 8, bit(7))
        self.set(7, 8, bit(8))
        for i in range(9, 15):
            self.set(14 - i, 8, bit(i))
        for i in range(8):
            self.set(n - 1 - i, 8, bit(i))
        for i in range(8, 15):
            self.set(8, n - 15 + i, bit(i))
        self.set(8, n - 8, True)                        # the dark module

    def put_data(self, words: list[int]):
        n, i, total = self.n, 0, len(words) * 8
        right = n - 1
        while right >= 1:
            if right == 6:
                right = 5
            up = ((right + 1) & 2) == 0
            for vert in range(n):
                y = n - 1 - vert if up else vert
                for j in range(2):
                    x = right - j
                    if not self.fixed[y][x]:
                        if i < total:
                            self.dark[y][x] = (words[i >> 3] >> (7 - (i & 7))) & 1 == 1
                        i += 1
            right -= 2

    def masked(self, mask: int) -> list[list[bool]]:
        f = _MASKS[mask]
        return [[d != (not fx and f(x, y)) for x, (d, fx) in enumerate(zip(row, frow))]
                for y, (row, frow) in enumerate(zip(self.dark, self.fixed))]


def penalty(m: list[list[bool]]) -> int:
    """The standard's four penalties: long runs, 2×2 blocks, finder-like patterns, an uneven share of dark."""
    n = len(m)
    score = 0
    cols = [[m[y][x] for y in range(n)] for x in range(n)]
    finder_a = [True, False, True, True, True, False, True, False, False, False, False]
    finder_b = finder_a[::-1]
    for line in list(m) + cols:
        run, prev = 0, None
        for d in line:
            if d == prev:
                run += 1
            else:
                if run >= 5:
                    score += 3 + run - 5
                run, prev = 1, d
        if run >= 5:
            score += 3 + run - 5
        for i in range(n - 10):
            seg = line[i:i + 11]
            if seg == finder_a or seg == finder_b:
                score += 40
    for y in range(n - 1):
        for x in range(n - 1):
            if m[y][x] == m[y][x + 1] == m[y + 1][x] == m[y + 1][x + 1]:
                score += 3
    dark = sum(sum(r) for r in m)
    k = abs(dark * 20 - n * n * 10) // (n * n)
    return score + 10 * k


def make(text: str | bytes, level: str = "M", mask: int | None = None) -> list[list[bool]]:
    """The QR code for text (UTF-8), the smallest version it fits in; ValueError if it's too long for version 10."""
    payload = text.encode("utf-8") if isinstance(text, str) else bytes(text)
    version = next((v for v in range(1, MAX_VERSION + 1) if len(payload) <= capacity(v, level)), None)
    if version is None:
        raise ValueError(f"too long for a QR code here: {len(payload)} bytes, at most {capacity(MAX_VERSION, level)}")
    g = _Grid(version)
    g.put_data(_codewords(payload, version, level))
    best = None
    for k in ([mask] if mask is not None else range(8)):
        g.put_format(format_bits(level, k))
        m = g.masked(k)
        s = penalty(m) if mask is None else 0
        if best is None or s < best[0]:
            best = (s, m)
    return best[1]
