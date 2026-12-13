"""Pure-Python ISO/IEC 18004 QR Code SVG generator & GS1 Digital Link builder.

Zero external dependencies (keeps Railway Free Tier container < 0.5 GB RAM).
Implements Byte-mode QR encoding with Error Correction Level M (Versions 1–10),
Reed-Solomon GF(256) ECC, alignment patterns, optimal masking, and crisp vector SVG output.
"""

from __future__ import annotations

import re

# GF(256) tables for QR primitive polynomial x^8 + x^4 + x^3 + x^2 + 1 (0x11D)
_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator_poly(degree: int) -> list[int]:
    poly = [1]
    for i in range(degree):
        next_poly = [0] * (len(poly) + 1)
        factor = _GF_EXP[i]
        for j, coef in enumerate(poly):
            next_poly[j] ^= coef
            next_poly[j + 1] ^= _gf_mul(coef, factor)
        poly = next_poly
    return poly


def _rs_remainder(data: list[int], ec_len: int) -> list[int]:
    gen = _rs_generator_poly(ec_len)
    rem = list(data) + [0] * ec_len
    for i in range(len(data)):
        coef = rem[i]
        if coef != 0:
            for j in range(1, len(gen)):
                rem[i + j] ^= _gf_mul(gen[j], coef)
    return rem[len(data) :]


# Version metadata for ECC Level M:
# version -> (total_data_codewords, ec_per_block, group1_blocks, group1_data, group2_blocks, group2_data, align_coords)
_VERSION_M: dict[int, tuple[int, int, int, int, int, int, tuple[int, ...]]] = {
    1: (16, 10, 1, 16, 0, 0, ()),
    2: (28, 16, 1, 28, 0, 0, (6, 18)),
    3: (44, 26, 1, 44, 0, 0, (6, 22)),
    4: (64, 18, 2, 32, 0, 0, (6, 26)),
    5: (86, 24, 2, 43, 0, 0, (6, 30)),
    6: (108, 16, 4, 27, 0, 0, (6, 34)),
    7: (124, 18, 4, 31, 0, 0, (6, 22, 38)),
    8: (154, 22, 2, 38, 2, 39, (6, 24, 42)),
    9: (182, 22, 3, 36, 2, 37, (6, 26, 46)),
    10: (216, 26, 4, 43, 1, 44, (6, 28, 50)),
}

# Precomputed 18-bit BCH(18,6) version info strings for versions 7–10
_VERSION_INFO_BITS: dict[int, int] = {
    7: 0x07C94,
    8: 0x085BC,
    9: 0x09A99,
    10: 0x0A4D3,
}

# Precomputed 15-bit format strings for ECC Level M (00) with mask patterns 0..7
_FORMAT_BITS_M: tuple[int, ...] = (
    0x5412,
    0x5125,
    0x5E7C,
    0x5B4B,
    0x45F9,
    0x40CE,
    0x4F97,
    0x4AA0,
)


def _select_version(payload_len: int) -> int:
    for version in range(1, 11):
        data_cw = _VERSION_M[version][0]
        count_bits = 8 if version <= 9 else 16
        # 4 mode bits + count_bits + 8*payload_len must fit inside data_cw * 8
        if 4 + count_bits + payload_len * 8 <= data_cw * 8:
            return version
    raise ValueError("QR payload exceeds Version 10-M capacity (213 bytes).")


def _encode_codewords(payload: bytes, version: int) -> list[int]:
    total_data_cw, ec_per_block, g1_blocks, g1_data, g2_blocks, g2_data, _ = _VERSION_M[version]
    bits: list[int] = []

    def _push(val: int, width: int) -> None:
        for shift in range(width - 1, -1, -1):
            bits.append((val >> shift) & 1)

    _push(0b0100, 4)  # Byte mode
    _push(len(payload), 8 if version <= 9 else 16)
    for byte in payload:
        _push(byte, 8)

    cap_bits = total_data_cw * 8
    term_len = min(4, cap_bits - len(bits))
    _push(0, term_len)
    while len(bits) % 8 != 0:
        bits.append(0)

    data_cw = [
        int("".join(str(b) for b in bits[i : i + 8]), 2)
        for i in range(0, len(bits), 8)
    ]
    pad_bytes = (0xEC, 0x11)
    pad_idx = 0
    while len(data_cw) < total_data_cw:
        data_cw.append(pad_bytes[pad_idx % 2])
        pad_idx += 1

    # Split into blocks and compute RS ECC per block
    blocks: list[list[int]] = []
    ec_blocks: list[list[int]] = []
    offset = 0
    for _ in range(g1_blocks):
        blk = data_cw[offset : offset + g1_data]
        offset += g1_data
        blocks.append(blk)
        ec_blocks.append(_rs_remainder(blk, ec_per_block))
    for _ in range(g2_blocks):
        blk = data_cw[offset : offset + g2_data]
        offset += g2_data
        blocks.append(blk)
        ec_blocks.append(_rs_remainder(blk, ec_per_block))

    # Interleave data codewords, then ECC codewords
    interleaved: list[int] = []
    max_data_len = max(len(b) for b in blocks)
    for i in range(max_data_len):
        for blk in blocks:
            if i < len(blk):
                interleaved.append(blk[i])
    for i in range(ec_per_block):
        for ec in ec_blocks:
            interleaved.append(ec[i])
    return interleaved


def _build_matrix(payload: bytes) -> list[list[bool]]:
    version = _select_version(len(payload))
    size = 17 + 4 * version
    codewords = _encode_codewords(payload, version)
    align_coords = _VERSION_M[version][6]

    grid: list[list[bool]] = [[False] * size for _ in range(size)]
    is_func: list[list[bool]] = [[False] * size for _ in range(size)]

    def _set_func(r: int, c: int, dark: bool) -> None:
        if 0 <= r < size and 0 <= c < size:
            grid[r][c] = dark
            is_func[r][c] = True

    def _place_finder(top: int, left: int) -> None:
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = top + dr, left + dc
                if 0 <= r < size and 0 <= c < size:
                    in_outer = 0 <= dr <= 6 and 0 <= dc <= 6
                    on_border = dr in (0, 6) or dc in (0, 6)
                    in_inner = 2 <= dr <= 4 and 2 <= dc <= 4
                    _set_func(r, c, in_outer and (on_border or in_inner))

    _place_finder(0, 0)
    _place_finder(0, size - 7)
    _place_finder(size - 7, 0)

    # Timing patterns
    for i in range(8, size - 8):
        dark = i % 2 == 0
        _set_func(6, i, dark)
        _set_func(i, 6, dark)

    # Alignment patterns
    for r_center in align_coords:
        for c_center in align_coords:
            if is_func[r_center][c_center]:
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    dark = max(abs(dr), abs(dc)) != 1
                    _set_func(r_center + dr, c_center + dc, dark)

    # Dark module
    _set_func(size - 8, 8, True)

    # Reserve format info areas
    for i in range(9):
        if i != 6:
            is_func[8][i] = True
            is_func[i][8] = True
    for i in range(8):
        is_func[8][size - 1 - i] = True
        is_func[size - 1 - i][8] = True

    # Version info for V >= 7
    if version >= 7:
        v_bits = _VERSION_INFO_BITS[version]
        for i in range(18):
            bit = bool((v_bits >> i) & 1)
            r = i // 3
            c = size - 11 + (i % 3)
            _set_func(r, c, bit)
            _set_func(c, r, bit)

    # Zigzag data bit placement
    bit_stream: list[bool] = []
    for cw in codewords:
        for shift in range(7, -1, -1):
            bit_stream.append(bool((cw >> shift) & 1))

    bit_idx = 0
    upward = True
    col = size - 1
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for row in rows:
            for dc in (0, -1):
                c = col + dc
                if not is_func[row][c]:
                    grid[row][c] = bit_stream[bit_idx] if bit_idx < len(bit_stream) else False
                    bit_idx += 1
        upward = not upward
        col -= 2

    # Apply mask pattern 0..7 and select lowest penalty score
    def _mask_cond(mask_id: int, r: int, c: int) -> bool:
        if mask_id == 0:
            return (r + c) % 2 == 0
        if mask_id == 1:
            return r % 2 == 0
        if mask_id == 2:
            return c % 3 == 0
        if mask_id == 3:
            return (r + c) % 3 == 0
        if mask_id == 4:
            return (r // 2 + c // 3) % 2 == 0
        if mask_id == 5:
            return ((r * c) % 2 + (r * c) % 3) == 0
        if mask_id == 6:
            return (((r * c) % 2 + (r * c) % 3) % 2) == 0
        return (((r + c) % 2 + (r * c) % 3) % 2) == 0

    def _apply_format(mat: list[list[bool]], mask_id: int) -> None:
        fmt = _FORMAT_BITS_M[mask_id]
        # Top-left around finder
        coords_a = [
            (8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
            (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8),
        ]
        # Bottom-left + top-right
        coords_b = [
            (size - 1, 8), (size - 2, 8), (size - 3, 8), (size - 4, 8),
            (size - 5, 8), (size - 6, 8), (size - 7, 8),
            (8, size - 8), (8, size - 7), (8, size - 6), (8, size - 5),
            (8, size - 4), (8, size - 3), (8, size - 2), (8, size - 1),
        ]
        for idx in range(15):
            bit = bool((fmt >> (14 - idx)) & 1)
            ra, ca = coords_a[idx]
            rb, cb = coords_b[idx]
            mat[ra][ca] = bit
            mat[rb][cb] = bit

    def _penalty(mat: list[list[bool]]) -> int:
        score = 0
        for r in range(size):
            run = 1
            for c in range(1, size):
                if mat[r][c] == mat[r][c - 1]:
                    run += 1
                    if run == 5:
                        score += 3
                    elif run > 5:
                        score += 1
                else:
                    run = 1
        for c in range(size):
            run = 1
            for r in range(1, size):
                if mat[r][c] == mat[r - 1][c]:
                    run += 1
                    if run == 5:
                        score += 3
                    elif run > 5:
                        score += 1
                else:
                    run = 1
        for r in range(size - 1):
            for c in range(size - 1):
                v = mat[r][c]
                if v == mat[r][c + 1] == mat[r + 1][c] == mat[r + 1][c + 1]:
                    score += 3
        dark_count = sum(1 for r in range(size) for c in range(size) if mat[r][c])
        pct = (dark_count * 100) // (size * size)
        score += (abs(pct - 50) // 5) * 10
        return score

    best_mat: list[list[bool]] | None = None
    best_score = 10**9
    for mask_id in range(8):
        cand = [
            [
                (not grid[r][c] if (not is_func[r][c] and _mask_cond(mask_id, r, c)) else grid[r][c])
                for c in range(size)
            ]
            for r in range(size)
        ]
        _apply_format(cand, mask_id)
        sc = _penalty(cand)
        if sc < best_score:
            best_score = sc
            best_mat = cand

    assert best_mat is not None
    return best_mat


def render_qr_svg(
    url: str,
    *,
    scale: int = 4,
    border: int = 4,
    dark_color: str = "#0F172A",
    light_color: str = "#FFFFFF",
) -> str:
    """Render a scannable ISO/IEC 18004 QR code for `url` as a clean inline SVG."""
    mat = _build_matrix(url.encode("utf-8"))
    size = len(mat)
    dim = (size + border * 2) * scale
    rects: list[str] = []
    for r, row in enumerate(mat):
        for c, dark in enumerate(row):
            if dark:
                x = (c + border) * scale
                y = (r + border) * scale
                rects.append(f'<rect x="{x}" y="{y}" width="{scale}" height="{scale}"/>')
    paths = "".join(rects)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {dim} {dim}" '
        f'width="{dim}" height="{dim}" role="img" aria-label="EU Battery Passport QR Code">'
        f'<rect width="100%" height="100%" fill="{light_color}"/>'
        f'<g fill="{dark_color}">{paths}</g></svg>'
    )


def build_gs1_digital_link(base_url: str, *, passport_slug: str, gtin: str, serial: str) -> str:
    """Build a clean GS1 Digital Link resolver URL pointing to our hosted Battery Passport."""
    clean_base = base_url.rstrip("/")
    clean_gtin = re.sub(r"\D", "", gtin).zfill(14)[:14] or "04260000000000"
    clean_serial = re.sub(r"[^A-Za-z0-9._-]", "", serial) or "SN0001"
    return f"{clean_base}/bp/p/{passport_slug}/01/{clean_gtin}/21/{clean_serial}"
