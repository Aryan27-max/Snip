"""QR codes for short links (PRD v1.1 section 10, FR-Q1, FR-Q2, AC12).

The QR holds the SHORT link (snip.to/diwali-mix), never the destination. A printed poster keeps working
when the destination changes, and every scan is a normal click: the same redirect, the same rate limit and
the same click record (FR-Q3).

    png(text)  a PNG big enough to print (at least PRINT_PIXELS wide), black on white
    svg(text)  an SVG: sharp at any size, for designers

Made with segno (pure Python, no other packages). Error correction is at least M: up to 15% of the code can
be dirty, torn or covered and it still scans. segno picks the smallest QR version that fits, and raises the
correction level further when that costs no extra size. The quiet zone (the white border) is 4 modules,
the size the QR standard asks for; without it many phone cameras can't find the code.
"""

import io
import math

import segno

PRINT_PIXELS = 1200  # about 10 cm at 300 dpi: fine for posters, packaging and store counters
BORDER = 4  # modules of white around the code (the standard's quiet zone)


def _code(text: str) -> segno.QRCode:
    return segno.make_qr(text, error="m")  # make_qr: always a full QR code, never a Micro QR (phones can't read those)


def png(text: str) -> bytes:
    qr = _code(text)
    modules = qr.symbol_size(scale=1, border=BORDER)[0]
    scale = math.ceil(PRINT_PIXELS / modules)  # whole pixels per module, so every edge stays sharp
    out = io.BytesIO()
    qr.save(out, kind="png", scale=scale, border=BORDER, dark="#000", light="#fff")
    return out.getvalue()


def svg(text: str) -> bytes:
    out = io.BytesIO()
    # A white background, not transparent: the code must scan on a dark poster too.
    _code(text).save(out, kind="svg", scale=10, border=BORDER, dark="#000", light="#fff", xmldecl=False, title=text)
    return out.getvalue()
