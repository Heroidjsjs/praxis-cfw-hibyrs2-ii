"""PRAXIS boot logo (owner's Stitch mockup `boot_praxis`, 390 x 884 CSS px, scaled 480/390 to the panel).
Rendered at 3x, downsampled, grain + Bayer dither to RGB565 (the panel's format). Static: the boot logo is a BMP the
kernel-time splash shows as is, so the mockup's progress bar is drawn full and its ring does not pulse.
usage: python3 bootlogo.py OUT.png [OUT565.png] [VERSION]   (second: what the RGB565 panel shows, for review)"""
import math, os, sys
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
FONTS = os.path.join(os.path.dirname(HERE), 'player', 'fonts')
W, H, S = 480, 800, 3
K = W / 390                                        # mockup CSS px -> panel px

# Nord, as rs2player.c's C_* (secondary text C0C8D6: the UI's, not the mockup's D8DEE9)
N0, N1, N3 = (0x2E, 0x34, 0x40), (0x3B, 0x42, 0x52), (0x4C, 0x56, 0x6A)
TEXT, MUTED = (0xEC, 0xEF, 0xF4), (0xC0, 0xC8, 0xD6)
N7, N8, N9 = (0x8F, 0xBC, 0xBB), (0x88, 0xC0, 0xD0), (0x81, 0xA1, 0xC1)
N10, N14 = (0x5E, 0x81, 0xAC), (0xA3, 0xBE, 0x8C)


def font(css, bold=False):
    return ImageFont.truetype(os.path.join(FONTS, 'SourceCodePro-%s.ttf' % ('Semibold' if bold else 'Regular')),
                              round(css * K * S))


def P(*v):                                         # panel px -> canvas
    return tuple(round(a * S) for a in v)


def a(c, alpha):
    return c + (round(255 * alpha),)


def backdrop():
    """page + the mockup's three blurred Nord glows (blur-3xl), drawn at 1x as gaussians"""
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float64)
    g = np.ones((H, W, 3)) * N0
    for (cx, cy, r, c, al) in ((240, -96 * K + 160 * K, 160 * K, N10, .25),
                               (-96 * K + 128 * K, 400 + 128 * K, 128 * K, N8, .15),
                               (W + 80 * K - 144 * K, H + 80 * K - 144 * K, 144 * K, N7, .20)):
        f = al * np.exp(-((xx - cx) ** 2 + (yy - cy) ** 2) / (2 * (r * .9) ** 2))[..., None]
        g = g * (1 - f) + np.array(c) * f
    im = Image.fromarray(np.clip(g, 0, 255).astype(np.uint8), 'RGB')
    return im.resize((W * S, H * S), Image.BICUBIC).convert('RGBA')


def text(d, x, y, s, f, fill, anchor='m', track=0.0):
    """one line, centred on y; anchor l / m / r on x; track = extra px between letters (CSS letter-spacing)"""
    t = track * K * S
    w = sum(f.getlength(ch) for ch in s) + t * (len(s) - 1)
    x = x * S - {'l': 0, 'm': w / 2, 'r': w}[anchor]
    for ch in s:
        d.text((x, y * S), ch, font=f, fill=fill, anchor='lm')
        x += f.getlength(ch) + t
    return w / S


def glass(im, box, radius, shadow=False):
    """the mockup's frosted surface: Nord 1 at 75 % with a Nord 3 hairline at 40 % (no live blur, as the UI)"""
    if shadow:                                     # shadow-lg, deepened: 10 % black is invisible on Nord 0
        sh = Image.new('L', im.size, 0)
        ImageDraw.Draw(sh).rounded_rectangle(P(box[0], box[1] + 8, box[2], box[3] + 8), radius * S, fill=90)
        dark = Image.new('RGBA', im.size, (0x1A, 0x1E, 0x26, 255))
        im.paste(dark, (0, 0), sh.filter(ImageFilter.GaussianBlur(10 * S)))
    lay = Image.new('RGBA', im.size)
    ImageDraw.Draw(lay).rounded_rectangle(P(*box), radius * S, fill=a(N1, .75), outline=a(N3, .4), width=S)
    im.alpha_composite(lay)


def bezier(p0, p1, p2, p3, n=24):
    return [tuple((1 - t) ** 3 * p0[i] + 3 * (1 - t) ** 2 * t * p1[i] + 3 * (1 - t) * t * t * p2[i] + t ** 3 * p3[i]
                  for i in (0, 1)) for t in (j / n for j in range(1, n + 1))]


def emblem(im, cx, cy, size):
    """the mockup's SVG (viewBox 112): dashed dial, Frost arc, the P with its R2R ladder bars"""
    k = size / 112
    lay = Image.new('RGBA', im.size)
    d = ImageDraw.Draw(lay)
    X = lambda u: cx + (u - 56) * k
    Y = lambda v: cy + (v - 56) * k

    def ring(r, start, sweep, c, w):
        d.arc(P(X(56 - r), Y(56 - r), X(56 + r), Y(56 + r)), start, start + sweep, fill=c,
              width=max(S, round(w * k * S)))

    dash = 4 / (2 * math.pi * 46) * 360            # stroke-dasharray 4 4 on r 46
    for i in range(int(360 / (2 * dash))):
        ring(46, i * 2 * dash, dash, N3 + (255,), 1.5)
    arc = 168 / (2 * math.pi * 38) * 360           # dasharray 168 72, rotate(-115); the pulse frozen at 0.6
    ring(38, -115, arc, a(N8, .6), 2)
    for ang in (-115, -115 + arc):                 # round caps
        ex, ey, rc = X(56 + 38 * math.cos(math.radians(ang))), Y(56 + 38 * math.sin(math.radians(ang))), k
        d.ellipse(P(ex - rc, ey - rc, ex + rc, ey + rc), fill=a(N8, .6))
    im.alpha_composite(lay)

    d = ImageDraw.Draw(im)
    bar = lambda x, y, w, h, c: d.rounded_rectangle(P(X(x), Y(y), X(x + w), Y(y + h)), h / 2 * k * S, fill=c)
    d.rounded_rectangle(P(X(36), Y(32), X(41), Y(80)), 2.5 * k * S, fill=TEXT)   # the stem, first (SVG order)
    path = [(41, 34.5), (60, 34.5)] + bezier((60, 34.5), (70.5, 34.5), (77, 40.5), (77, 49.5)) \
        + bezier((77, 49.5), (77, 58.5), (70.5, 64.5), (60, 64.5)) + [(47, 64.5)]
    d.line([P(X(u), Y(v)) for u, v in path], fill=N8, width=round(5 * k * S), joint='curve')
    for u, v in (path[0], path[-1]):               # stroke-linecap round
        r = 2.5 * k
        d.ellipse(P(X(u) - r, Y(v) - r, X(u) + r, Y(v) + r), fill=N8)
    bar(48, 45, 14, 3.5, N7)
    bar(48, 51.5, 9, 3.5, N9)
    bar(48, 72, 22, 3.5, N3)
    r = 2.25 * k
    d.ellipse(P(X(75) - r, Y(73.75) - r, X(75) + r, Y(73.75) + r), fill=N14)


def render():
    im = backdrop()
    lab = font(12)
    # top tag: the DAC
    tw = sum(lab.getlength(ch) for ch in 'DARWIN III R2R') / S + .3 * K * 13
    pw, ph = (12 + 8 + 8 + 12) * K + tw, 24 * K
    top = 24 * K
    glass(im, ((W - pw) / 2, top, (W + pw) / 2, top + ph), ph / 2)
    d = ImageDraw.Draw(im)
    dx = (W - pw) / 2 + 12 * K + 4 * K
    d.ellipse(P(dx - 4 * K, top + ph / 2 - 4 * K, dx + 4 * K, top + ph / 2 + 4 * K), fill=N8)
    text(d, dx + 12 * K, top + ph / 2, 'DARWIN III R2R', lab, MUTED, 'l', .3)
    # centre stack: the card down to the bar, centred on the screen (the owner dropped the mockup's stage line and
    # build stamp under the bar)
    box, gap = 144 * K, 16 * K
    stack = box + gap + 34 * K + 4 * K + 14 * K + 24 * K + 6 * K
    y = H / 2 - stack / 2
    glass(im, (W / 2 - box / 2, y, W / 2 + box / 2, y + box), 24 * K, shadow=True)
    emblem(im, W / 2, y + box / 2, 96 * K)
    d = ImageDraw.Draw(im)
    y += box + gap
    text(d, W / 2, y + 17 * K, 'PRAXIS', font(28, True), TEXT, track=2.8)
    y += 34 * K + 4 * K
    text(d, W / 2, y + 7 * K, 'PRECISION AUDIO OS', lab, N8, track=.6)
    # the progress bar, full: a static picture
    y += 14 * K + 24 * K
    bw, bh = 300 * K, 6 * K
    d.rounded_rectangle(P(W / 2 - bw / 2, y, W / 2 + bw / 2, y + bh), bh / 2 * S, fill=N8)
    return im.convert('RGB').resize((W, H), Image.LANCZOS)


BAYER = np.array([[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]]) / 16 - .5


def to565(im, grain=2.0, seed=1):
    a = np.asarray(im, np.float64)
    a += np.random.default_rng(seed).normal(0, grain, a.shape[:2])[..., None]   # luminance grain
    t = np.tile(BAYER, (H // 4, W // 4))[..., None]
    q = np.array([8, 4, 8])                                                       # 5-6-5 step
    a = np.clip(np.floor(a / q + .5 + t), 0, np.array([31, 63, 30]))           # blue < max: never pure white
    return a.astype(np.uint16)


def preview(q):
    return Image.fromarray((q * np.array([255 / 31, 255 / 63, 255 / 31])).round().astype(np.uint8), 'RGB')


if __name__ == '__main__':
    im = render()
    im.save(sys.argv[1])
    if len(sys.argv) > 2:
        preview(to565(im)).save(sys.argv[2])
