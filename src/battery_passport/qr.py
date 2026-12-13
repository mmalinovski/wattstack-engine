"""ISO/IEC 18004 QR Code SVG generator (via `segno`) & GS1 Digital Link builder.

Uses `segno` (100% pure-Python, zero C deps) to produce standards-compliant
scannable QR codes across Versions 1–40 with a mandatory 4-module quiet zone.
"""

from __future__ import annotations

import io
import re

import segno


def render_qr_svg(
    url: str,
    *,
    scale: int = 4,
    border: int = 4,
    dark_color: str = "#0F172A",
    light_color: str = "#FFFFFF",
) -> str:
    """Render a standards-compliant, phone-scannable ISO/IEC 18004 QR SVG for `url`."""
    quiet_zone = max(4, int(border))
    qr = segno.make_qr(url, error="m")
    buf = io.BytesIO()
    qr.save(
        buf,
        kind="svg",
        scale=scale,
        border=quiet_zone,
        dark=dark_color,
        light=light_color,
        xmldecl=False,
        svgns=True,
        title="EU Battery Passport QR Code",
    )
    return buf.getvalue().decode("utf-8")


def build_gs1_digital_link(base_url: str, *, passport_slug: str, gtin: str, serial: str) -> str:
    """Build a clean GS1 Digital Link resolver URL pointing to our hosted Battery Passport."""
    clean_base = base_url.rstrip("/")
    clean_gtin = re.sub(r"\D", "", gtin).zfill(14)[:14] or "04260000000000"
    clean_serial = re.sub(r"[^A-Za-z0-9._-]", "", serial) or "SN0001"
    return f"{clean_base}/bp/p/{passport_slug}/01/{clean_gtin}/21/{clean_serial}"
