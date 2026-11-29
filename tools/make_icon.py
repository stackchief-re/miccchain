"""Generate assets/micchain.ico (microphone glyph on a dark rounded tile).

Every size is drawn separately at 8x and downsampled, and stroke widths have a
minimum in final pixels, so 16/20/24 px frames stay readable instead of turning
into mush (a single 1024 px master scaled down blurs every thin line).

Frames: 16, 20, 24, 32, 40, 48, 64, 128 (32-bit DIB) + 256 (PNG).
The extra 20/40/48 frames match Windows taskbar metrics at 125/150/200% DPI.

Run with the project venv:
    .venv\\Scripts\\python.exe tools\\make_icon.py

Kept in the repo so the icon is reproducible instead of being an opaque binary.
"""

from __future__ import annotations

import io
import struct
from pathlib import Path

from PIL import Image, ImageDraw

ASSETS = Path(__file__).resolve().parent.parent / "assets"
OUT = ASSETS / "micchain.ico"
PREVIEW = ASSETS / "micchain.png"

SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)
SUPERSAMPLE = 8

BG = (26, 28, 34, 255)
BORDER = (74, 78, 92, 255)
FG = (245, 247, 250, 255)
ACCENT = (46, 200, 110, 255)


def build(size: int) -> Image.Image:
    """Draw the icon for one target size (in supersampled units)."""
    s = size * SUPERSAMPLE
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    cx = s / 2.0
    tiny = size <= 20

    # Strokes never get thinner than ~1.15 final pixels, otherwise the downscale
    # turns them into grey haze.
    stroke = max(1.15, size * 0.055) * SUPERSAMPLE

    # --- tile (full bleed, like a taskbar app button)
    d.rounded_rectangle(
        [0, 0, s - 1, s - 1], radius=int(size * 0.22 * SUPERSAMPLE), fill=BG
    )
    if size >= 48:
        inset = int(5 * SUPERSAMPLE * size / 1024)
        d.rounded_rectangle(
            [inset, inset, s - 1 - inset, s - 1 - inset],
            radius=int(size * 0.205 * SUPERSAMPLE),
            outline=BORDER,
            width=int(max(1.0, size * 0.012) * SUPERSAMPLE),
        )

    # --- microphone capsule
    cap_w = max(0.20 * s, 3.4 * SUPERSAMPLE)
    cap_top = 0.155 * s
    cap_h = 0.39 * s
    d.rounded_rectangle(
        [cx - cap_w / 2, cap_top, cx + cap_w / 2, cap_top + cap_h],
        radius=cap_w / 2,
        fill=FG,
    )

    # --- cradle (lower half of an ellipse, opening upwards)
    d.arc(
        [cx - 0.235 * s, 0.30 * s, cx + 0.235 * s, 0.745 * s],
        start=0,
        end=180,
        fill=FG,
        width=int(stroke),
    )

    # --- stand and base
    d.line([(cx, 0.745 * s), (cx, 0.815 * s)], fill=FG, width=int(stroke))
    d.line(
        [(cx - 0.115 * s, 0.815 * s), (cx + 0.115 * s, 0.815 * s)],
        fill=FG,
        width=int(stroke),
    )

    # --- "live" dot; below 24 px it would only add noise
    if not tiny:
        r = max(0.075 * s, 1.4 * SUPERSAMPLE)
        d.ellipse(
            [0.775 * s - r, 0.775 * s - r, 0.775 * s + r, 0.775 * s + r], fill=ACCENT
        )

    return img.resize((size, size), Image.Resampling.LANCZOS)


def _dib(img: Image.Image) -> bytes:
    """32-bit bottom-up DIB with an AND mask (the classic icon bitmap)."""
    w, h = img.size
    px = img.load()

    xor = bytearray()
    for y in range(h - 1, -1, -1):
        for x in range(w):
            r, g, b, a = px[x, y]
            xor += bytes((b, g, r, a))

    stride = ((w + 31) // 32) * 4
    mask = bytearray()
    for y in range(h - 1, -1, -1):
        bits = bytearray(stride)
        for x in range(w):
            if px[x, y][3] < 128:
                bits[x >> 3] |= 0x80 >> (x & 7)
        mask += bits

    header = struct.pack(
        "<IiiHHIIiiII", 40, w, h * 2, 1, 32, 0, len(xor) + len(mask), 0, 0, 0, 0
    )
    return header + bytes(xor) + bytes(mask)


def _png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def write_ico(path: Path, frames: list[Image.Image]) -> None:
    blobs = [_png(f) if f.width >= 256 else _dib(f) for f in frames]
    offset = 6 + 16 * len(frames)
    entries = bytearray()
    for img, blob in zip(frames, blobs):
        w, h = img.size
        entries += struct.pack(
            "<BBBBHHII",
            w if w < 256 else 0,
            h if h < 256 else 0,
            0, 0, 1, 32, len(blob), offset,
        )
        offset += len(blob)
    path.write_bytes(struct.pack("<HHH", 0, 1, len(frames)) + bytes(entries) + b"".join(blobs))


def main() -> None:
    ASSETS.mkdir(parents=True, exist_ok=True)
    frames = [build(size) for size in SIZES]
    write_ico(OUT, frames)
    frames[SIZES.index(256)].save(PREVIEW, format="PNG")
    print(f"wrote {OUT} ({OUT.stat().st_size} bytes, sizes {', '.join(map(str, SIZES))})")
    print(f"wrote {PREVIEW} ({PREVIEW.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
