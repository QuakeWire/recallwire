"""Generate the RecallWire PWA app icons into static/icons/.

Design: dark-navy (#0a2f5a) rounded square with a bold white warning
triangle and exclamation mark — the universal "pay attention" glyph,
which is what a recall is. Drawn with PIL primitives only (no font
dependence) at 4x supersampling, then downscaled for crisp edges.

Run once (or whenever the design changes) and commit the PNGs:
    python3 make_icons.py
build.py copies static/ into dist/ on every build.
"""
import os

from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "static", "icons")
NAVY = (10, 47, 90, 255)        # #0a2f5a
WHITE = (255, 255, 255, 255)
SS = 4                          # supersampling factor


def draw_icon(size, full_bleed, glyph_frac):
    """Render one icon. glyph_frac = triangle width as a fraction of the
    canvas (maskable icons keep the glyph inside the centre safe zone)."""
    s = size * SS
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    if full_bleed:
        d.rectangle([0, 0, s, s], fill=NAVY)
    else:
        d.rounded_rectangle([0, 0, s, s], radius=int(s * 0.20), fill=NAVY)

    # Warning triangle, centred slightly above middle (the exclamation dot
    # pulls the visual weight down).
    tw = s * glyph_frac
    th = tw * 0.92
    cx = s / 2
    cy = s * 0.52
    apex = (cx, cy - th / 2)
    left = (cx - tw / 2, cy + th / 2)
    right = (cx + tw / 2, cy + th / 2)
    # Sharp corners, as on a standard warning sign; the 4x supersampling
    # keeps the edges smooth.
    d.polygon([apex, left, right], fill=WHITE)

    # Exclamation mark in navy: a rounded bar plus a dot, centred in the
    # triangle's lower two-thirds.
    bar_w = tw * 0.11
    bar_top = cy - th * 0.16
    bar_bot = cy + th * 0.18
    d.rounded_rectangle([cx - bar_w / 2, bar_top, cx + bar_w / 2, bar_bot],
                        radius=bar_w / 2, fill=NAVY)
    dot_r = bar_w * 0.62
    dot_cy = cy + th * 0.33
    d.ellipse([cx - dot_r, dot_cy - dot_r, cx + dot_r, dot_cy + dot_r],
              fill=NAVY)

    return img.resize((size, size), Image.LANCZOS)


def main():
    os.makedirs(OUT, exist_ok=True)
    jobs = [
        ("icon-192.png", 192, False, 0.60),
        ("icon-512.png", 512, False, 0.60),
        # Maskable: full-bleed background (the platform applies its own
        # mask), glyph shrunk into the centre safe zone.
        ("icon-maskable-512.png", 512, True, 0.46),
        # iOS applies its own rounding and shows transparency as black,
        # so the apple touch icon is full-bleed too.
        ("apple-touch-icon.png", 180, True, 0.60),
    ]
    for name, size, bleed, frac in jobs:
        path = os.path.join(OUT, name)
        draw_icon(size, bleed, frac).save(path)
        print("wrote", path)


if __name__ == "__main__":
    main()
