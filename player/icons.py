"""icons.py OUTDIR : the PRAXIS CFW icon set (the owner's mockup, praxis_cfw_icon_set) as LVGL bitmap fonts, drawn
at build time -> OUTDIR/icons.c, OUTDIR/icons.h. Needs Pillow.

The mockup's icons: 24x24 SVG, 1.75 strokes with round caps and joins; class "accent" (a stroke) and "accent-fill"
(a fill) are the coloured part. Fonts, 4 bpp, glyph U+E000 + the icon's index (PX_I_*):
  px_icons_20 / 24 / 30   each icon whole, in one colour (the label's): the Mono variant. The text fonts fall back
                          to them (rs2player.c font_chain), so PX_* strings work in any label
  px_genre_34             the genre tiles (28 CSS px), two-tone: U+E000 + i the base, U+E040 + i the accent part
"""
import math, os, re, sys

ICONS = (                       # (name, the mockup SVG's inner markup), in the mockup sheet's order
    ('PLAYING',
     '<path d="M4 12v0M8 8v8M12 4v16" class="accent"/>'
     '<path d="M16 7v10M20 11v2"/>'),
    ('LIBRARY',
     '<circle cx="12" cy="12" r="8"/>'
     '<circle cx="12" cy="12" r="2.5" class="accent"/>'
     '<path d="M12 4v2" class="accent"/>'),
    ('SETTINGS',
     '<path d="M4 7h10M18 7h2M4 12h4M12 12h8M4 17h12M20 17h0"/>'
     '<circle cx="16" cy="7" r="2" class="accent"/>'
     '<circle cx="10" cy="12" r="2" class="accent"/>'
     '<circle cx="18" cy="17" r="2" class="accent"/>'),
    ('QUEUE',
     '<path d="M4 6h12M4 12h12M4 18h8"/>'
     '<path d="M16 14l4 3-4 3v-6z" class="accent"/>'),
    ('PLAY', '<polygon points="7,5 19,12 7,19" class="accent"/>'),
    ('PAUSE',
     '<rect x="6" y="5" width="4" height="14" rx="1"/>'
     '<rect x="14" y="5" width="4" height="14" rx="1" class="accent"/>'),
    ('PREV',
     '<path d="M5 6v12" class="accent"/>'
     '<polygon points="18,6 9,12 18,18"/>'),
    ('NEXT',
     '<polygon points="6,6 15,12 6,18"/>'
     '<path d="M19 6v12" class="accent"/>'),
    ('SHUFFLE',
     '<path d="M4 7h4l3 5-3 5H4"/>'
     '<path d="M20 7h-4l-3 5 3 5h4" class="accent"/>'
     '<path d="M18 5l2 2-2 2M18 15l2 2-2 2" class="accent"/>'),
    ('REPEAT',
     '<path d="M4 11V9a4 4 0 0 1 4-4h11"/>'
     '<path d="M17 3l2 2-2 2" class="accent"/>'
     '<path d="M20 13v2a4 4 0 0 1-4 4H5"/>'
     '<path d="M7 17l-2 2 2 2" class="accent"/>'),
    ('REPEAT1',
     '<path d="M4 11V9a4 4 0 0 1 4-4h11M20 13v2a4 4 0 0 1-4 4H5"/>'
     '<path d="M12 9v6" class="accent"/>'
     '<circle cx="12" cy="9" r="0.5" class="accent-fill"/>'),
    ('GAPLESS',
     '<path d="M3 12h6l2-4 2 8 2-4h6" class="accent"/>'
     '<circle cx="6" cy="12" r="1.5"/>'
     '<circle cx="18" cy="12" r="1.5"/>'),
    ('ALBUMS',
     '<rect x="4" y="4" width="16" height="16" rx="3"/>'
     '<circle cx="12" cy="12" r="3.5" class="accent"/>'),
    ('ARTISTS',
     '<circle cx="12" cy="8" r="3.5" class="accent"/>'
     '<path d="M5 19a7 7 0 0 1 14 0"/>'),
    ('SONGS',
     '<path d="M9 18V6l10-2v12"/>'
     '<circle cx="6.5" cy="18" r="2.5" class="accent"/>'
     '<circle cx="16.5" cy="16" r="2.5" class="accent"/>'),
    ('FOLDERS',
     '<path d="M4 7a2 2 0 0 1 2-2h4l2 2h6a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V7z"/>'
     '<path d="M9 13h6" class="accent"/>'),
    ('TF1',
     '<path d="M7 4h8l4 4v12a1 1 0 0 1-1 1H7a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1z"/>'
     '<path d="M9 4v4M12 4v4M15 4v3" class="accent"/>'),
    ('TF2',
     '<path d="M7 4h8l4 4v12a1 1 0 0 1-1 1H7a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1z"/>'
     '<path d="M10 14h4M12 12v4" class="accent"/>'),
    ('FAVORITES', '<path d="M12 20s-7-4.5-7-9.5A4 4 0 0 1 12 7a4 4 0 0 1 7 3.5c0 5-7 9.5-7 9.5z" class="accent"/>'),
    ('SEARCH',
     '<circle cx="11" cy="11" r="6"/>'
     '<path d="M20 20l-4.2-4.2" class="accent"/>'),
    ('NOS',
     '<path d="M4 17h4v-4h4V9h4V5h4" class="accent"/>'
     '<path d="M4 7v10M20 7v10"/>'),
    ('BAL44',
     '<path d="M7 18V9a5 5 0 0 1 10 0v9"/>'
     '<path d="M5 14h2v4H5zM17 14h2v4h-2z" class="accent"/>'),
    ('EQ',
     '<path d="M4 16l4-8 4 6 4-10 4 12" class="accent"/>'
     '<path d="M4 20h16"/>'),
    ('MSEB',
     '<path d="M6 20V10M12 20V4M18 20v-7"/>'
     '<circle cx="6" cy="8" r="2" class="accent"/>'
     '<circle cx="12" cy="14" r="2" class="accent"/>'
     '<circle cx="18" cy="11" r="2" class="accent"/>'),
    ('GAIN',
     '<path d="M12 19V5M7 10l5-5 5 5" class="accent"/>'
     '<path d="M6 19h12"/>'),
    ('BALANCE',
     '<path d="M4 12h16M12 7v10"/>'
     '<circle cx="12" cy="12" r="2.5" class="accent"/>'),
    ('FILTER', '<path d="M4 12c2-5 4-5 6 0s4 5 6 0 4-5 4 0" class="accent"/>'),
    ('DSD',
     '<rect x="4" y="6" width="16" height="12" rx="2"/>'
     '<path d="M8 10h2v4H8zM13 10h3" class="accent"/>'),
    ('BRIGHT',
     '<circle cx="12" cy="12" r="4" class="accent"/>'
     '<path d="M12 3v2M12 19v2M3 12h2M19 12h2M5.6 5.6l1.4 1.4M17 17l1.4 1.4M18.4 5.6L17 7M7 17l-1.4 1.4"/>'),
    ('SLEEP', '<path d="M19 14.5A7 7 0 0 1 9.5 5a7 7 0 1 0 9.5 9.5z" class="accent"/>'),
    ('USBDAC',
     '<path d="M12 4v13M9 7l3-3 3 3" class="accent"/>'
     '<circle cx="12" cy="19" r="2"/>'
     '<path d="M12 13l-4-2V9M12 11l4-2V7"/>'),
    ('BATTERY',
     '<rect x="3" y="7" width="16" height="10" rx="2"/>'
     '<path d="M21 10v4"/>'
     '<rect x="6" y="10" width="9" height="4" rx="0.5" class="accent-fill"/>'),
    ('AMBIENT',
     '<path d="M3 10c3-3 6-3 9 0s6 3 9 0" class="accent"/>'
     '<path d="M3 15c3-3 6-3 9 0s6 3 9 0"/>'
     '<circle cx="7" cy="6" r="1.2" class="accent-fill"/>'),
    ('CLASSICAL',
     '<path d="M6 19h12M8 19V9a4 4 0 0 1 8 0v10"/>'
     '<path d="M10 19V8M12 19V7M14 19V8" class="accent"/>'
     '<path d="M6 9c0-2 2-3 2-3M18 9c0-2-2-3-2-3"/>'),
    ('ELECTRONIC',
     '<rect x="3" y="5" width="18" height="14" rx="2.5"/>'
     '<path d="M6 14h2.5V9h3v6h3v-4H18" class="accent"/>'
     '<circle cx="8" cy="17" r="0.8" class="accent-fill"/>'),
    ('JAZZ',
     '<path d="M15 4v10a3.5 3.5 0 0 1-7 0v-2"/>'
     '<path d="M15 4h3M11 12l-3-1v3" class="accent"/>'
     '<circle cx="15" cy="8" r="0.8" class="accent-fill"/>'
     '<circle cx="15" cy="11" r="0.8" class="accent-fill"/>'),
    ('MINIMAL',
     '<circle cx="12" cy="12" r="8"/>'
     '<circle cx="12" cy="12" r="4" class="accent"/>'
     '<circle cx="12" cy="12" r="1" class="accent-fill"/>'),
    ('SCORE',
     '<rect x="3" y="5" width="18" height="14" rx="2"/>'
     '<path d="M7 5v14M17 5v14"/>'
     '<path d="M10 12h1l1-2.5 1 5 1-2.5h1" class="accent"/>'),
    ('ROCK',
     '<path d="M12 3l6 4.5c1.5 1.1 2 3.2 1.2 5L14 20a2.2 2.2 0 0 1-4 0L4.8 12.5c-.8-1.8-.3-3.9 1.2-5L12 3z"/>'
     '<path d="M12 8l-2 4h4l-2 4" class="accent"/>'),
    ('VOCAL',
     '<rect x="9" y="4" width="6" height="10" rx="3" class="accent"/>'
     '<path d="M6 11a6 6 0 0 0 12 0M12 17v3M9 20h6"/>'),
    ('ACOUSTIC',
     '<circle cx="9.5" cy="14.5" r="4.5"/>'
     '<circle cx="9.5" cy="14.5" r="1.5" class="accent"/>'
     '<path d="M12.7 11.3L19 5M17 4l3 3" class="accent"/>'),
    ('BLUES',
     '<rect x="3" y="8" width="18" height="8" rx="2"/>'
     '<path d="M6 12h12M8 10v4M12 10v4M16 10v4" class="accent"/>'),
    ('METAL',
     '<path d="M3 12l3-6 3 12 3-12 3 12 3-12 3 6" class="accent"/>'
     '<path d="M3 19h18"/>'),
    ('HIPHOP',
     '<rect x="3" y="7" width="18" height="11" rx="2"/>'
     '<circle cx="8" cy="13" r="2.5" class="accent"/>'
     '<circle cx="16" cy="13" r="2.5" class="accent"/>'
     '<path d="M8 7V5h8v2"/>'),
    ('POP',
     '<path d="M12 3l2.2 6.3L20.5 12l-6.3 2.2L12 20.5l-2.2-6.3L3.5 12l6.3-2.2z" class="accent"/>'
     '<circle cx="12" cy="12" r="2"/>'),
    ('FOLK',
     '<path d="M19 5c-6 0-11 4-12 11 4 0 8-2 10-6 1-2 2-3.5 2-5z"/>'
     '<path d="M7 16l-3 3M9 14l5-5" class="accent"/>'),
    ('SOUL',
     '<path d="M12 20s-7-4.5-7-9.5A4 4 0 0 1 12 7a4 4 0 0 1 7 3.5c0 5-7 9.5-7 9.5z"/>'
     '<path d="M8.5 11.5h2l1.5-2 1.5 4 1-2h1.5" class="accent"/>'),
    ('LOFI',
     '<rect x="3" y="6" width="18" height="12" rx="2"/>'
     '<circle cx="8.5" cy="12" r="2" class="accent"/>'
     '<circle cx="15.5" cy="12" r="2" class="accent"/>'
     '<path d="M8.5 14h7M7 18l1-2h8l1 2"/>'),
    ('INDIE',
     '<rect x="4" y="4" width="16" height="16" rx="2"/>'
     '<circle cx="12" cy="10.5" r="3.5" class="accent"/>'
     '<path d="M7 17h10"/>'),
    ('TECHNO',
     '<rect x="4" y="4" width="16" height="16" rx="2"/>'
     '<path d="M4 10h16M10 4v16" class="accent"/>'
     '<circle cx="7" cy="7" r="1" class="accent-fill"/>'
     '<circle cx="15" cy="15" r="1.5" class="accent-fill"/>'
     '<circle cx="15" cy="7" r="1" class="accent-fill"/>'),
    ('HOUSE',
     '<path d="M4 11l8-6 8 6v8a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1v-8z"/>'
     '<path d="M9 15v-3M12 15v-5M15 15v-2" class="accent"/>'),
    ('PODCAST',
     '<circle cx="12" cy="13" r="2" class="accent-fill"/>'
     '<path d="M12 15v5M8.5 16.5a5 5 0 0 1 0-7M15.5 16.5a5 5 0 0 0 0-7"/>'
     '<path d="M6 19a8.5 8.5 0 0 1 0-12M18 19a8.5 8.5 0 0 0 0-12" class="accent"/>'),
    ('POSTROCK',
     '<path d="M3 16c4 0 6-2 8-7 2-5 4-5 6 0s4 7 4 7" class="accent"/>'
     '<path d="M3 19h18"/>'
     '<circle cx="11" cy="6" r="1.2" class="accent-fill"/>'),
    ('POSTMETAL',
     '<path d="M4 20l4-14h8l4 14H4z"/>'
     '<path d="M9 11l3 3 3-3M12 14v4" class="accent"/>'),
    ('SHOEGAZE',
     '<circle cx="10" cy="11" r="5"/>'
     '<circle cx="14" cy="11" r="5" class="accent"/>'
     '<path d="M3 19h18" class="accent"/>'),
    ('SYNTHWAVE',
     '<path d="M5 14a7 7 0 0 1 14 0" class="accent"/>'
     '<path d="M3 14h18M5 17h14M7 20h10"/>'
     '<path d="M8 10h8" class="accent"/>'),
    ('PROGROCK',
     '<polygon points="12,3 20,9 17,19 7,19 4,9"/>'
     '<polygon points="12,7 16,12 12,17 8,12" class="accent"/>'),
    ('DNB',
     '<circle cx="12" cy="13" r="6"/>'
     '<circle cx="12" cy="13" r="2" class="accent"/>'
     '<path d="M6 5l4 4M18 5l-4 4" class="accent"/>'),
    ('IDM',
     '<path d="M4 15h3v-5h3v7h3V6h3v9h4" class="accent"/>'
     '<rect x="4" y="4" width="3" height="3"/>'
     '<rect x="17" y="17" width="3" height="3"/>'),
    ('TRIPHOP',
     '<circle cx="10" cy="13" r="6"/>'
     '<circle cx="10" cy="13" r="1.5" class="accent-fill"/>'
     '<path d="M18 5v7l-3 2" class="accent"/>'),
    ('DOOM',
     '<path d="M12 4v10"/>'
     '<circle cx="12" cy="16" r="4" class="accent"/>'
     '<path d="M5 4h14"/>'),
    ('PUNK',
     '<path d="M7 17l10-10a3 3 0 0 1 4 4L11 21a3 3 0 0 1-4-4z"/>'
     '<path d="M15 5l4 4" class="accent"/>'),
    ('FUNK',
     '<path d="M4 10c2-3 4-3 6 0s4 3 6 0 4-3 4 0" class="accent"/>'
     '<path d="M4 15c2-3 4-3 6 0s4 3 6 0 4-3 4 0"/>'
     '<circle cx="7" cy="10" r="1.2" class="accent-fill"/>'
     '<circle cx="17" cy="15" r="1.2" class="accent-fill"/>'),
    ('OTHER',
     '<path d="M10 4L8 20M16 4l-2 16" class="accent"/>'
     '<path d="M5 9h14M4 15h14"/>'),
)
SS = 8                                          # supersampling
FIRST_GENRE = [k for k, _ in ICONS].index('AMBIENT')
FONTS = (('px_icons_20', 20, 0), ('px_icons_24', 24, 0), ('px_icons_30', 30, 0), ('px_genre_34', 34, 1))
NUM = re.compile(r'-?(?:\d+\.?\d*|\.\d+)(?:[eE]-?\d+)?')


def arc(x1, y1, rx, ry, phi, large, sweep, x2, y2):
    """an SVG arc's points after (x1, y1) (the SVG spec's endpoint to centre conversion)"""
    if not rx or not ry:
        return [(x2, y2)]
    rx, ry, p = abs(rx), abs(ry), math.radians(phi)
    c, s = math.cos(p), math.sin(p)
    dx, dy = (x1 - x2) / 2, (y1 - y2) / 2
    xp, yp = c * dx + s * dy, -s * dx + c * dy
    lam = xp * xp / rx / rx + yp * yp / ry / ry
    if lam > 1:
        rx, ry = rx * math.sqrt(lam), ry * math.sqrt(lam)
    k = math.sqrt(max(0, (rx * rx * ry * ry - rx * rx * yp * yp - ry * ry * xp * xp) /
                      (rx * rx * yp * yp + ry * ry * xp * xp)))
    k = -k if large == sweep else k
    cxp, cyp = k * rx * yp / ry, -k * ry * xp / rx
    cx, cy = c * cxp - s * cyp + (x1 + x2) / 2, s * cxp + c * cyp + (y1 + y2) / 2
    ang = lambda ux, uy, vx, vy: math.atan2(ux * vy - uy * vx, ux * vx + uy * vy)
    t1 = ang(1, 0, (xp - cxp) / rx, (yp - cyp) / ry)
    dt = ang((xp - cxp) / rx, (yp - cyp) / ry, (-xp - cxp) / rx, (-yp - cyp) / ry)
    if not sweep and dt > 0:
        dt -= 2 * math.pi
    elif sweep and dt < 0:
        dt += 2 * math.pi
    n = max(4, int(abs(dt) * 12))
    return [(c * rx * math.cos(t1 + dt * i / n) - s * ry * math.sin(t1 + dt * i / n) + cx,
             s * rx * math.cos(t1 + dt * i / n) + c * ry * math.sin(t1 + dt * i / n) + cy) for i in range(1, n + 1)]


def path(d):
    """an SVG path's subpaths as point lists (M L H V C S A Z, absolute and relative)"""
    subs, i, cmd, x, y, sx, sy, ctl = [], 0, None, 0., 0., 0., 0., None

    def skip():
        nonlocal i
        while i < len(d) and d[i] in ' ,\t\n':
            i += 1

    def num():
        nonlocal i
        skip()
        m = NUM.match(d, i)
        i = m.end()
        return float(m.group())

    def flag():                                  # "a2 2 0 012 2": flags may touch the next number
        nonlocal i
        skip()
        i += 1
        return d[i - 1] == '1'

    while True:
        skip()
        if i >= len(d):
            return subs
        if d[i].isalpha():
            cmd = d[i]
            i += 1
        elif cmd in 'Mm':
            cmd = 'L' if cmd == 'M' else 'l'      # numbers after a move: lines
        rel = cmd.islower()
        ox, oy = (x, y) if rel else (0, 0)
        c = cmd.upper()
        last = ctl
        ctl = None
        if c == 'M':
            x, y = ox + num(), oy + num()
            sx, sy = x, y
            subs.append([(x, y)])
        elif c == 'L':
            x, y = ox + num(), oy + num()
            subs[-1].append((x, y))
        elif c == 'H':
            x = ox + num()
            subs[-1].append((x, y))
        elif c == 'V':
            y = oy + num()
            subs[-1].append((x, y))
        elif c in 'CS':
            if c == 'C':
                x1, y1 = ox + num(), oy + num()
            else:                                 # the reflection of the last curve's second control
                x1, y1 = (2 * x - last[0], 2 * y - last[1]) if last else (x, y)
            x2, y2, ex, ey = ox + num(), oy + num(), ox + num(), oy + num()
            for k in range(1, 25):
                t = k / 24
                u = 1 - t
                subs[-1].append((u ** 3 * x + 3 * u * u * t * x1 + 3 * u * t * t * x2 + t ** 3 * ex,
                                 u ** 3 * y + 3 * u * u * t * y1 + 3 * u * t * t * y2 + t ** 3 * ey))
            x, y, ctl = ex, ey, (x2, y2)
        elif c == 'A':
            rx, ry, phi, large, sweep = num(), num(), num(), flag(), flag()
            ex, ey = ox + num(), oy + num()
            subs[-1] += arc(x, y, rx, ry, phi, large, sweep, ex, ey)
            x, y = ex, ey
        elif c == 'Z':
            subs[-1].append((sx, sy))
            x, y = sx, sy
        else:
            raise ValueError('path command ' + cmd)


def draw(im, svg, f, which):
    """the elements of one part (which: 'base' / 'accent' / 'all') onto im, f pixels per SVG unit"""
    from PIL import ImageDraw
    d = ImageDraw.Draw(im)
    w = 1.75 * f
    P = lambda pts: [(px * f, py * f) for px, py in pts]

    def stroke(pts):
        pts = P(pts)
        if len(pts) > 1:
            d.line(pts, fill=255, width=round(w))
        for px, py in pts:                       # round caps and joins
            d.ellipse((px - w / 2, py - w / 2, px + w / 2, py + w / 2), fill=255)

    for tag, attrs in re.findall(r'<(\w+)([^>]*)/>', svg):
        a = dict(re.findall(r'([\w-]+)="([^"]*)"', attrs))
        cls = a.get('class', '')
        if which != 'all' and (which == 'accent') != cls.startswith('accent'):
            continue
        fill = cls == 'accent-fill'
        if tag == 'circle':
            cx, cy, r = (float(a[k]) * f for k in ('cx', 'cy', 'r'))
            if fill:
                d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=255)
            else:
                d.ellipse((cx - r - w / 2, cy - r - w / 2, cx + r + w / 2, cy + r + w / 2), outline=255,
                          width=round(w))
        elif tag == 'rect':
            x, y, rw, rh, rx = (float(a.get(k, 0)) * f for k in ('x', 'y', 'width', 'height', 'rx'))
            if fill:
                d.rounded_rectangle((x, y, x + rw, y + rh), radius=rx, fill=255)
            else:
                d.rounded_rectangle((x - w / 2, y - w / 2, x + rw + w / 2, y + rh + w / 2), radius=rx + w / 2,
                                    outline=255, width=round(w))
        else:
            if tag == 'polygon':
                v = [float(n) for n in NUM.findall(a['points'])]
                subs = [list(zip(v[::2], v[1::2])) + [(v[0], v[1])]]
            else:
                subs = path(a['d'])
            for pts in subs:
                if fill:
                    d.polygon(P(pts), fill=255)
                else:
                    stroke(pts)


def glyph(svg, size, which):
    """one icon part as 4-bit values: (rows of 0..15, its box in the size x size cell)"""
    from PIL import Image
    im = Image.new('L', (size * SS, size * SS))
    draw(im, svg, size * SS / 24, which)
    im = im.resize((size, size), Image.BOX)
    v = [[(im.getpixel((x, y)) * 15 + 127) // 255 for x in range(size)] for y in range(size)]
    ys = [y for y in range(size) if any(v[y])]
    xs = [x for x in range(size) if any(r[x] for r in v)]
    if not ys:
        return [], (0, 0, 0, 0)
    return [r[xs[0]:xs[-1] + 1] for r in v[ys[0]:ys[-1] + 1]], (xs[0], ys[0], xs[-1] + 1 - xs[0], ys[-1] + 1 - ys[0])


def font(name, size, two):
    """one LVGL font (lv_font_fmt_txt, plain 4 bpp: a glyph's pixels packed on, high nibble first) as C"""
    parts = [(svg, 'all') for _, svg in ICONS]
    if two:                                      # the genres only, base then accent
        parts = [(svg, 'base') if i >= FIRST_GENRE else None for i, (_, svg) in enumerate(ICONS)] + \
                [(svg, 'accent') if i >= FIRST_GENRE else None for i, (_, svg) in enumerate(ICONS)]
    bm, dsc = [], ['{0}']
    for p in parts:
        rows, (x, y, w, h) = glyph(p[0], size, p[1]) if p else ([], (0, 0, 0, 0))
        nib = [n for r in rows for n in r] + [0]
        dsc.append('{.bitmap_index = %d, .adv_w = %d, .box_w = %d, .box_h = %d, .ofs_x = %d, .ofs_y = %d}'
                   % (len(bm), size * 16, w, h, x, size - y - h if h else 0))
        bm += [nib[k] << 4 | nib[k + 1] for k in range(0, len(nib) - 1, 2)]
    hexes = ['0x%02x' % b for b in bm] or ['0']
    out = ['static const uint8_t %s_bm[] = {' % name]
    out += ['    ' + ', '.join(hexes[k:k + 16]) + ',' for k in range(0, len(hexes), 16)]
    out += ['};', 'static const lv_font_fmt_txt_glyph_dsc_t %s_gd[] = {' % name]
    out += ['    ' + s + ',' for s in dsc]
    out += ['};',
            'static const lv_font_fmt_txt_cmap_t %s_cm = {.range_start = 0xE000, .range_length = %d,' % (name, len(parts)),
            '    .glyph_id_start = 1, .type = LV_FONT_FMT_TXT_CMAP_FORMAT0_TINY};',
            'static const lv_font_fmt_txt_dsc_t %s_fd = {.glyph_bitmap = %s_bm, .glyph_dsc = %s_gd,' % (name, name, name),
            '    .cmaps = &%s_cm, .cmap_num = 1, .bpp = 4};' % name,
            'lv_font_t %s = {.get_glyph_dsc = px_glyph_dsc, .get_glyph_bitmap = lv_font_get_bitmap_fmt_txt,' % name,
            '    .line_height = %d, .base_line = 0, .dsc = &%s_fd};' % (size, name), '']
    return '\n'.join(out)


def utf8(cp):
    return ''.join('\\x%02x' % b for b in chr(cp).encode())


def main(outdir):
    os.makedirs(outdir, exist_ok=True)
    h = ['/* generated by icons.py: the PRAXIS icon set as LVGL fonts */', '#pragma once', '#include "lvgl.h"', '']
    h += ['#define PX_%s "%s"' % (k, utf8(0xE000 + i)) for i, (k, _) in enumerate(ICONS)]
    h += ['', 'enum {', '    ' + ', '.join('PX_I_' + k for k, _ in ICONS) + ', PX_N,',
          '    PX_ACCENT = 0x40   /* px_genre_34: U+E000 + i the base, U+E040 + i the accent */', '};',
          'extern lv_font_t %s;' % ', '.join(n for n, _, _ in FONTS),
          'bool px_glyph_dsc(const lv_font_t *f, lv_font_glyph_dsc_t *g, uint32_t c, uint32_t next);', '']
    open(os.path.join(outdir, 'icons.h'), 'w').write('\n'.join(h))
    c = ['/* generated by icons.py: the PRAXIS icon set as LVGL fonts */', '#include "icons.h"', '']
    c += [font(*f) for f in FONTS]
    open(os.path.join(outdir, 'icons.c'), 'w').write('\n'.join(c))


if __name__ == '__main__':
    main(sys.argv[1])
