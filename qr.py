"""A QR code for a web address, as an SVG, with no dependency.

`layout=link` (docs/format-spec-v1.md, "Flags and layout") puts a QR code on the
slide. The builder carries no imaging library for this and its output must be
the same bytes on every run, so this is a plain encoder: byte mode, error
correction level M (15% of the code can be lost: a projector's glare, a head in
the way), the smallest version (21 to 177 modules a side) that holds the text,
and the mask the standard's penalty rules pick. The algorithm follows ISO/IEC
18004; the tables are its level-M rows.

    qr_matrix("https://example.org/w05")  ->  list of rows of bools (True = dark)
    qr_svg("https://example.org/w05")     ->  "<svg ...>"
"""

from __future__ import annotations

import html

# level M, per version 1..40: error correction codewords per block, and blocks
_ECC_PER_BLOCK = (None, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26, 30, 22, 22, 24, 24,
                  28, 28, 26, 26, 26, 26, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28,
                  28, 28, 28, 28, 28, 28, 28, 28, 28)
_BLOCKS = (None, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5, 5, 8, 9, 9, 10, 10, 11, 13, 14, 16,
           17, 17, 18, 20, 21, 23, 25, 26, 28, 29, 31, 33, 35, 37, 38, 40, 43, 45,
           47, 49)
_FORMAT_M = 0b00   # the two error-correction bits the format word carries for M


def _raw_modules(ver: int) -> int:
    """Modules left for data and error correction once the patterns are drawn."""
    n = (16 * ver + 128) * ver + 64
    if ver >= 2:
        align = ver // 7 + 2
        n -= (25 * align - 10) * align - 55
        if ver >= 7:
            n -= 36
    return n


def _data_codewords(ver: int) -> int:
    return _raw_modules(ver) // 8 - _ECC_PER_BLOCK[ver] * _BLOCKS[ver]


def _alignment_centres(ver: int) -> list[int]:
    if ver == 1:
        return []
    count = ver // 7 + 2
    step = 26 if ver == 32 else (ver * 4 + count * 2 + 1) // (count * 2 - 2) * 2
    size = ver * 4 + 17
    return [6] + sorted(size - 7 - i * step for i in range(count - 1))


# ---- Reed-Solomon over GF(256), polynomial x^8 + x^4 + x^3 + x^2 + 1 ----------
def _gf_mul(x: int, y: int) -> int:
    z = 0
    for i in range(7, -1, -1):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        z ^= ((y >> i) & 1) * x
    return z


def _rs_divisor(degree: int) -> list[int]:
    result = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for j in range(degree):
            result[j] = _gf_mul(result[j], root)
            if j + 1 < degree:
                result[j] ^= result[j + 1]
        root = _gf_mul(root, 0x02)
    return result


def _rs_remainder(data: list[int], divisor: list[int]) -> list[int]:
    result = [0] * len(divisor)
    for b in data:
        factor = b ^ result.pop(0)
        result.append(0)
        for i, coef in enumerate(divisor):
            result[i] ^= _gf_mul(coef, factor)
    return result


def _codewords(data: bytes, ver: int) -> list[int]:
    """The data segment, padded, split into blocks, each with its error
    correction, interleaved in the order the symbol carries them."""
    bits: list[int] = []

    def put(value: int, n: int) -> None:
        bits.extend((value >> i) & 1 for i in range(n - 1, -1, -1))

    put(0b0100, 4)                                  # byte mode
    put(len(data), 8 if ver <= 9 else 16)
    for b in data:
        put(b, 8)
    capacity = _data_codewords(ver) * 8
    put(0, min(4, capacity - len(bits)))            # terminator
    put(0, -len(bits) % 8)
    pad = 0xEC
    while len(bits) < capacity:
        put(pad, 8)
        pad ^= 0xEC ^ 0x11
    words = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]

    nblocks, ecc_len = _BLOCKS[ver], _ECC_PER_BLOCK[ver]
    raw = _raw_modules(ver) // 8
    short = nblocks - raw % nblocks                 # blocks one data word shorter
    short_len = raw // nblocks
    divisor = _rs_divisor(ecc_len)
    blocks, k = [], 0
    for i in range(nblocks):
        n = short_len - ecc_len + (0 if i < short else 1)
        dat = words[k:k + n]
        k += n
        ecc = _rs_remainder(dat, divisor)
        if i < short:
            dat = dat + [None]                      # a gap, so the columns line up
        blocks.append(dat + ecc)
    return [blk[i] for i in range(len(blocks[0])) for blk in blocks if blk[i] is not None]


_MASKS = (
    lambda x, y: (x + y) % 2 == 0,
    lambda x, y: y % 2 == 0,
    lambda x, y: x % 3 == 0,
    lambda x, y: (x + y) % 3 == 0,
    lambda x, y: (x // 3 + y // 2) % 2 == 0,
    lambda x, y: x * y % 2 + x * y % 3 == 0,
    lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
    lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0,
)


def _penalty(m: list[list[bool]]) -> int:
    """The standard's four penalty rules: runs, 2x2 blocks, finder look-alikes,
    and how far the dark share is from half."""
    size = len(m)
    score = 0
    lines = m + [list(col) for col in zip(*m)]
    finder_a = [True, False, True, True, True, False, True, False, False, False, False]
    finder_b = finder_a[::-1]
    for line in lines:
        run, prev = 0, None
        for v in line:
            if v == prev:
                run += 1
            else:
                if run >= 5:
                    score += run - 2
                run, prev = 1, v
        if run >= 5:
            score += run - 2
        for i in range(size - 10):
            seg = line[i:i + 11]
            if seg == finder_a or seg == finder_b:
                score += 40
    for y in range(size - 1):
        for x in range(size - 1):
            v = m[y][x]
            if v == m[y][x + 1] == m[y + 1][x] == m[y + 1][x + 1]:
                score += 3
    dark = sum(map(sum, m))
    total = size * size
    score += 10 * (abs(dark * 20 - total * 10) // total)
    return score


def qr_matrix(text: str, mask: int | None = None) -> list[list[bool]]:
    """The QR code for `text` (UTF-8, byte mode, level M), as rows of modules,
    True for dark. `mask` forces one of the eight masks (for tests); by default
    the lowest penalty wins. Raises ValueError for text longer than version 40
    holds."""
    data = text.encode("utf-8")
    ver = next((v for v in range(1, 41)
                if 4 + (8 if v <= 9 else 16) + 8 * len(data) <= _data_codewords(v) * 8), None)
    if ver is None:
        raise ValueError("text too long for a QR code")
    size = ver * 4 + 17
    mod = [[False] * size for _ in range(size)]
    fixed = [[False] * size for _ in range(size)]

    def put(x: int, y: int, dark: bool) -> None:
        mod[y][x] = dark
        fixed[y][x] = True

    for i in range(size):                           # timing patterns
        put(6, i, i % 2 == 0)
        put(i, 6, i % 2 == 0)
    for cx, cy in ((3, 3), (size - 4, 3), (3, size - 4)):   # finders + separators
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                x, y = cx + dx, cy + dy
                if 0 <= x < size and 0 <= y < size:
                    put(x, y, max(abs(dx), abs(dy)) not in (2, 4))
    centres = _alignment_centres(ver)
    last = len(centres) - 1
    for i, cx in enumerate(centres):
        for j, cy in enumerate(centres):
            if (i, j) in ((0, 0), (0, last), (last, 0)):
                continue                            # under a finder
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    put(cx + dx, cy + dy, max(abs(dx), abs(dy)) != 1)

    def format_bits(mask: int) -> None:
        word = _FORMAT_M << 3 | mask
        rem = word
        for _ in range(10):
            rem = (rem << 1) ^ ((rem >> 9) * 0x537)
        bits = (word << 10 | rem) ^ 0x5412
        bit = lambda i: (bits >> i) & 1 == 1
        for i in range(6):
            put(8, i, bit(i))
        put(8, 7, bit(6))
        put(8, 8, bit(7))
        put(7, 8, bit(8))
        for i in range(9, 15):
            put(14 - i, 8, bit(i))
        for i in range(8):
            put(size - 1 - i, 8, bit(i))
        for i in range(8, 15):
            put(8, size - 15 + i, bit(i))
        put(8, size - 8, True)                      # the dark module

    format_bits(0)                                  # reserve the format areas
    if ver >= 7:
        rem = ver
        for _ in range(12):
            rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
        bits = ver << 12 | rem
        for i in range(18):
            a, b = size - 11 + i % 3, i // 3
            put(a, b, (bits >> i) & 1 == 1)
            put(b, a, (bits >> i) & 1 == 1)

    words = _codewords(data, ver)
    i, total = 0, len(words) * 8
    right = size - 1
    while right >= 1:                               # the zigzag, two columns at a time
        if right == 6:
            right = 5
        upward = ((right + 1) & 2) == 0
        for vert in range(size):
            y = size - 1 - vert if upward else vert
            for x in (right, right - 1):
                if not fixed[y][x] and i < total:
                    mod[y][x] = (words[i >> 3] >> (7 - (i & 7))) & 1 == 1
                    i += 1
        right -= 2

    best = None
    for mask_n, rule in enumerate(_MASKS):
        if mask is not None and mask_n != mask:
            continue
        trial = [row[:] for row in mod]
        for y in range(size):
            for x in range(size):
                if not fixed[y][x] and rule(x, y):
                    trial[y][x] = not trial[y][x]
        mod, keep = trial, mod
        format_bits(mask_n)
        score = _penalty(mod)
        if best is None or score < best[0]:
            best = (score, [row[:] for row in mod])
        mod = keep
    return best[1]


def qr_svg(text: str, label: str = "") -> str:
    """`text` as an SVG QR code: dark modules on a light ground with the
    standard four-module quiet zone, one path, scaled by its container. The
    colours are fixed, not the theme's: a phone reads dark on light."""
    m = qr_matrix(text)
    size = len(m) + 8
    runs = []
    for y, row in enumerate(m):
        x = 0
        while x < len(row):
            if row[x]:
                start = x
                while x < len(row) and row[x]:
                    x += 1
                runs.append(f"M{start + 4} {y + 4}h{x - start}v1h-{x - start}z")
            else:
                x += 1
    title = f"<title>{html.escape(label)}</title>" if label else ""
    return (f'<svg class="qr" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}"'
            f' role="img" shape-rendering="crispEdges">{title}'
            f'<rect width="{size}" height="{size}" fill="#fff"/>'
            f'<path fill="#000" d="{"".join(runs)}"/></svg>')
