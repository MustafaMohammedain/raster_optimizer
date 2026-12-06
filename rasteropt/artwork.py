"""Pure-Python renderer for the Raster Optimizer logo: SVG + Windows icon (.ico).

The mark is BA1-B (Stream Pyramid) in the GeoTools palette (#b6c0cb silver
and #fa1228 crimson): a rounded framing corner, inward clamp arrows, a 2x2
isometric tiled crown over overview chevrons, and bottom-right streaming arcs.
Shapes are drawn with signed-distance anti-aliasing and layer-union blending.
No third-party packages are needed.
"""
import math
import struct
import zlib
from pathlib import Path

RED = (0xFA, 0x12, 0x28)        # GeoTools crimson: tiles, clamp arrows, streaming arcs
GREY = (0xB6, 0xC0, 0xCB)       # GeoTools cool silver: framing corner & overview pyramid


def svg_text(size=64):
    """The BA1-B Stream Pyramid logo as SVG."""
    dims = "" if size == 64 else ' width="{s}" height="{s}"'.format(s=size)
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"{dims}'
        ' role="img" aria-label="Raster Optimizer">\n'
        '  <title>Raster Optimizer</title>\n'
        '  <path d="M8 21 V11 Q8 8 11 8 H21" fill="none" stroke="#b6c0cb"'
        ' stroke-width="4.6" stroke-linecap="round" stroke-linejoin="round"/>\n'
        '  <path d="M56 8 L47.5 16.5 M47.5 9.5 V16.5 H54.5'
        ' M8 56 L16.5 47.5 M16.5 54.5 V47.5 H9.5" fill="none" stroke="#fa1228"'
        ' stroke-width="4.4" stroke-linecap="round" stroke-linejoin="round"/>\n'
        '  <g fill="none" stroke="#b6c0cb" stroke-width="4.3"'
        ' stroke-linecap="round" stroke-linejoin="round">\n'
        '    <path d="M15.5 30 L30.5 37.5 L45.5 30"/>\n'
        '    <path d="M18.5 39 L30.5 45 L42.5 39"/>\n'
        '  </g>\n'
        '  <g fill="#fa1228" stroke="#fa1228" stroke-width="0.7" stroke-linejoin="round">\n'
        '    <polygon points="30.5,14.35 36.7,17.45 30.5,20.55 24.3,17.45"/>\n'
        '    <polygon points="39.6,18.9 45.8,22 39.6,25.1 33.4,22"/>\n'
        '    <polygon points="21.4,18.9 27.6,22 21.4,25.1 15.2,22"/>\n'
        '    <polygon points="30.5,23.45 36.7,26.55 30.5,29.65 24.3,26.55"/>\n'
        '  </g>\n'
        '  <g fill="none" stroke="#fa1228" stroke-width="3.9" stroke-linecap="round">\n'
        '    <path d="M41.5 56 A15.5 15.5 0 0 1 56 41.5"/>\n'
        '    <path d="M48.9 56 A8.2 8.2 0 0 1 56 48.9"/>\n'
        '  </g>\n'
        '</svg>\n'
    ).format(dims=dims)


def _png_bytes(width, height, rgba):
    raw = b"".join(b"\0" + rgba[y * width * 4: (y + 1) * width * 4] for y in range(height))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9))
            + chunk(b"IEND", b""))


def _sd_segment(px, py, ax, ay, bx, by, hw):
    """Signed distance from (px, py) to capsule (ax, ay)-(bx, by) of half-width hw."""
    vx, vy = bx - ax, by - ay
    denom = vx * vx + vy * vy
    t = 0.0 if denom == 0.0 else max(0.0, min(1.0, ((px - ax) * vx + (py - ay) * vy) / denom))
    return math.hypot(px - (ax + t * vx), py - (ay + t * vy)) - hw


def _sd_rhombus(px, py, cx, cy, hx, hy, rr=0.35):
    """Signed distance from (px, py) to rounded diamond centered at (cx, cy)."""
    qx, qy = abs(px - cx), abs(py - cy)
    ex, ey = -hx, hy
    wx, wy = qx - hx, qy
    t = max(0.0, min(1.0, (wx * ex + wy * ey) / (ex * ex + ey * ey)))
    dist = math.hypot(wx - ex * t, wy - ey * t)
    if qx * hy + qy * hx <= hx * hy:
        dist = -dist
    return dist - rr


def _sd_arc(px, py, cx, cy, r, a1, a2, x1, y1, x2, y2, hw):
    """Signed distance from (px, py) to circular arc between angles a1 < a2 in (-pi, 0)."""
    ang = math.atan2(py - cy, px - cx)
    if a1 <= ang <= a2:
        dist = abs(math.hypot(px - cx, py - cy) - r)
    else:
        dist = min(math.hypot(px - x1, py - y1), math.hypot(px - x2, py - y2))
    return dist - hw


def _svg_arc_params(x1, y1, x2, y2, r):
    """Center, start/end angles for SVG circular arc rx=ry=r, large-arc=0, sweep=1."""
    mx, my = (x1 + x2) / 2.0, (y1 + y2) / 2.0
    dx, dy = x2 - x1, y2 - y1
    chord = math.hypot(dx, dy)
    h = math.sqrt(max(0.0, r * r - (chord * 0.5) ** 2))
    cx = mx + (-dy / chord) * h
    cy = my + (dx / chord) * h
    return cx, cy, math.atan2(y1 - cy, x1 - cx), math.atan2(y2 - cy, x2 - cx)


def _make_seg(ax, ay, bx, by, hw):
    return ("seg", min(ax, bx) - hw, min(ay, by) - hw, max(ax, bx) + hw, max(ay, by) + hw,
            (ax, ay, bx, by, hw))


def _make_rhombus(cx, cy, hx, hy, rr=0.35):
    return ("rhombus", cx - hx - rr, cy - hy - rr, cx + hx + rr, cy + hy + rr,
            (cx, cy, hx, hy, rr))


def _make_arc(x1, y1, x2, y2, r, hw):
    cx, cy, a1, a2 = _svg_arc_params(x1, y1, x2, y2, r)
    # In (-pi, 0), the arc bows up-left from (x1, y1) toward (x2, y2); bounding box is [cx-r, x2] x [cy-r, y1]
    min_x = min(x1, x2, cx - r) - hw
    min_y = min(y1, y2, cy - r) - hw
    max_x = max(x1, x2) + hw
    max_y = max(y1, y2) + hw
    return ("arc", min_x, min_y, max_x, max_y, (cx, cy, r, a1, a2, x1, y1, x2, y2, hw))


def _quad_segments(p0, p1, p2, hw, steps=4):
    """Subdivide quadratic Bezier corner p0->p1->p2 into rounded segments."""
    pts = []
    for s in range(steps + 1):
        t = s / steps
        mt = 1.0 - t
        pts.append((mt * mt * p0[0] + 2.0 * mt * t * p1[0] + t * t * p2[0],
                    mt * mt * p0[1] + 2.0 * mt * t * p1[1] + t * t * p2[1]))
    return [_make_seg(pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1], hw) for i in range(steps)]


_SILVER_PRIMS = [
    # Top-left L-bracket: M8 21 V11 Q8 8 11 8 H21 (stroke-width 4.6 -> hw 2.3)
    _make_seg(8.0, 21.0, 8.0, 11.0, 2.3),
    *_quad_segments((8.0, 11.0), (8.0, 8.0), (11.0, 8.0), 2.3, steps=4),
    _make_seg(11.0, 8.0, 21.0, 8.0, 2.3),
    # Overview chevrons (stroke-width 4.3 -> hw 2.15)
    _make_seg(15.5, 30.0, 30.5, 37.5, 2.15),
    _make_seg(30.5, 37.5, 45.5, 30.0, 2.15),
    _make_seg(18.5, 39.0, 30.5, 45.0, 2.15),
    _make_seg(30.5, 45.0, 42.5, 39.0, 2.15),
]

_RED_PRIMS = [
    # Upper-right & lower-left inward clamp arrows (stroke-width 4.4 -> hw 2.2)
    _make_seg(56.0, 8.0, 47.5, 16.5, 2.2),
    _make_seg(47.5, 9.5, 47.5, 16.5, 2.2),
    _make_seg(47.5, 16.5, 54.5, 16.5, 2.2),
    _make_seg(8.0, 56.0, 16.5, 47.5, 2.2),
    _make_seg(16.5, 54.5, 16.5, 47.5, 2.2),
    _make_seg(16.5, 47.5, 9.5, 47.5, 2.2),
    # 2x2 isometric diamond crown (stroke-width 0.7 -> rr 0.35)
    _make_rhombus(30.5, 17.45, 6.2, 3.1, 0.35),
    _make_rhombus(39.6, 22.0, 6.2, 3.1, 0.35),
    _make_rhombus(21.4, 22.0, 6.2, 3.1, 0.35),
    _make_rhombus(30.5, 26.55, 6.2, 3.1, 0.35),
    # Bottom-right streaming waves (stroke-width 3.9 -> hw 1.95)
    _make_arc(41.5, 56.0, 56.0, 41.5, 15.5, 1.95),
    _make_arc(48.9, 56.0, 56.0, 48.9, 8.2, 1.95),
]


def _layer_sdf(px, py, prims, pad):
    best = 1e9
    for kind, x0, y0, x1, y1, args in prims:
        if px < x0 - pad or px > x1 + pad or py < y0 - pad or py > y1 + pad:
            continue
        if kind == "seg":
            d = _sd_segment(px, py, *args)
        elif kind == "rhombus":
            d = _sd_rhombus(px, py, *args)
        else:
            d = _sd_arc(px, py, *args)
        if d < best:
            best = d
    return best


def logo_rgba(size):
    """Raw RGBA bytes of the logo at ``size`` x ``size`` pixels (transparent background)."""
    k = size / 64.0
    pad = 1.0 / k
    data = bytearray()
    for j in range(size):
        py = (j + 0.5) / k
        for i in range(size):
            px = (i + 0.5) / k
            r = g = b = a = 0.0                     # premultiplied colour

            d_sil = _layer_sdf(px, py, _SILVER_PRIMS, pad)
            if d_sil < pad:
                cov = max(0.0, min(1.0, 0.5 - d_sil * k))
                if cov > 0.0:
                    r, g, b, a = GREY[0] * cov, GREY[1] * cov, GREY[2] * cov, cov

            d_red = _layer_sdf(px, py, _RED_PRIMS, pad)
            if d_red < pad:
                cov = max(0.0, min(1.0, 0.5 - d_red * k))
                if cov > 0.0:
                    inv = 1.0 - cov
                    r = RED[0] * cov + r * inv
                    g = RED[1] * cov + g * inv
                    b = RED[2] * cov + b * inv
                    a = cov + a * inv

            if a <= 0.0:
                data += b"\0\0\0\0"
            else:
                data += bytes((round(r / a), round(g / a), round(b / a), round(255.0 * a)))
    return bytes(data)


def logo_png(size):
    return _png_bytes(size, size, logo_rgba(size))


def ico_bytes(sizes=(16, 20, 24, 32, 40, 48, 64, 128, 256)):
    images = [logo_png(n) for n in sizes]
    head = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries = b""
    for n, png in zip(sizes, images):
        entries += struct.pack("<BBBBHHII", n % 256, n % 256, 0, 0, 1, 32, len(png), offset)
        offset += len(png)
    return head + entries + b"".join(images)


def write_ico(path=None):
    target = Path(path) if path else Path(__file__).resolve().parent.parent / "Raster Optimizer.ico"
    target.write_bytes(ico_bytes())
    return target


def write_svg(path=None):
    target = Path(path) if path else Path(__file__).resolve().parent / "web" / "icon.svg"
    target.write_text(svg_text(), encoding="utf-8")
    return target


if __name__ == "__main__":
    print("Wrote", write_svg())
    print("Wrote", write_ico())
