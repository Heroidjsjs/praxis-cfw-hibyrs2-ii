"""Eval boot logo v2: supergraphic. Rendered at 2x, downsampled, grain, Bayer-dithered to RGB565 (the panel's format).
usage: python3 logo2.py OUT.png [OUT565.png]   (second: what the RGB565 panel shows, for review)"""
import math, os, random, sys
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
FONTS = os.path.join(os.path.dirname(HERE), 'player', 'fonts')
MONO = os.path.join(FONTS, 'JetBrainsMono-%s.woff')
W, H, S = 480, 800, 2
BG0, BG1 = (0x22, 0x23, 0x27), (0x14, 0x15, 0x17)
TEXT, SUB, LINE, KEY = (0xE9, 0xE5, 0xDC), (0xAA, 0xA7, 0x9F), (0x3A, 0x3C, 0x42), (0x2A, 0x2C, 0x30)
ORANGE, ORANGE_D, GREY = (0xFF, 0x6A, 0x2A), (0xB8, 0x45, 0x14), (0x6B, 0x6E, 0x75)


def disp(px):
    return ImageFont.truetype(os.path.join(FONTS, 'InterDisplay-SemiBold.ttf'), px * S)


def mono(px, w=500):
    return ImageFont.truetype(MONO % ('Bold' if w >= 700 else 'Medium'), px * S)


def P(*v):                                          # 1x coordinates -> canvas
    return tuple(int(round(a * S)) for a in v)


def background():
    y = np.linspace(0, 1, H * S)[:, None, None]
    g = np.array(BG0) * (1 - y) + np.array(BG1) * y
    g = np.repeat(g, W * S, axis=1)
    yy, xx = np.mgrid[0:H * S, 0:W * S] / S
    r = np.hypot((xx - 250) / 260, (yy - 340) / 230)  # warm glow behind the wordmark
    g += (np.clip(1 - r, 0, 1) ** 2)[..., None] * np.array([46, 16, 4])
    return Image.fromarray(np.clip(g, 0, 255).astype(np.uint8), 'RGB')


def cross(d, x, y, n=7, c=TEXT, w=1):
    d.line(P(x - n, y, x + n, y), fill=c, width=w * S)
    d.line(P(x, y - n, x, y + n), fill=c, width=w * S)


def sparkle(im, cx, cy, r, glow=True):
    """chrome 4-point star with an iridescent rim"""
    k = 0.16
    pts = []
    for i in range(8):
        a = math.pi / 4 * i - math.pi / 2
        rr = r if i % 2 == 0 else r * k
        pts.append((cx + rr * math.cos(a), cy + rr * math.sin(a)))
    if glow:                                        # flare: thin cross lines fading out, 4.5 r each way
        f = Image.new('L', im.size, 0)
        fd = ImageDraw.Draw(f)
        n = 24
        for i in range(n):
            a = int(200 * (1 - i / n) ** 2)
            for sx in (-1, 1):
                x0, x1 = cx + sx * r * 4.5 * i / n, cx + sx * r * 4.5 * (i + 1) / n
                fd.line(P(min(x0, x1), cy, max(x0, x1), cy), fill=a, width=S)
                y0, y1 = cy + sx * r * 3 * i / n, cy + sx * r * 3 * (i + 1) / n
                fd.line(P(cx, min(y0, y1), cx, max(y0, y1)), fill=a, width=S)
        im.paste(Image.new('RGB', im.size, (236, 228, 216)), (0, 0), f)
        g = Image.new('L', im.size, 0)
        ImageDraw.Draw(g).ellipse(P(cx - r * .9, cy - r * .9, cx + r * .9, cy + r * .9), fill=150)
        g = g.filter(ImageFilter.GaussianBlur(r * S * .6))
        im.paste(Image.new('RGB', im.size, (236, 224, 210)), (0, 0), g)
    d = ImageDraw.Draw(im)
    for dx, col in ((-1.2, (90, 160, 255)), (1.2, (255, 120, 60))):   # rim: blue / orange split
        d.polygon([P(x + dx, y) for x, y in pts], fill=col)
    d.polygon([P(x, y) for x, y in pts], fill=(236, 232, 224))
    d.polygon([P(cx + (x - cx) * .45, cy + (y - cy) * .45) for x, y in pts], fill=(240, 236, 228))


def band(length, h):
    """the supergraphic track, drawn flat (left = start), rotated later"""
    L = Image.new('RGBA', P(length, h + 60), (0, 0, 0, 0))
    d = ImageDraw.Draw(L)
    y0 = 30
    d.rounded_rectangle(P(0, y0, length, y0 + h), radius=h * S // 2, fill=ORANGE)
    # badge: ring + cross
    cx, cy = 240, y0 + h / 2
    d.ellipse(P(cx - 17, cy - 17, cx + 17, cy + 17), outline=BG1, width=4 * S)
    d.line(P(cx - 8, cy, cx + 8, cy), fill=BG1, width=4 * S)
    d.line(P(cx, cy - 8, cx, cy + 8), fill=BG1, width=4 * S)
    d.text(P(270, cy), 'CUSTOM FIRMWARE', font=mono(19, 700), fill=BG1, anchor='lm')
    # chevrons
    x = 470
    for i in range(4):
        c = TEXT if i < 2 else BG1
        d.line([P(x + 14, y0 + 14), P(x, y0 + h / 2), P(x + 14, y0 + h - 14)], fill=c, width=5 * S, joint='curve')
        x += 22
    return L


def label_pill(w, h, text, sub):
    L = Image.new('RGBA', P(w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(L)
    d.rounded_rectangle(P(0, 0, w - 1, h - 1), radius=h * S // 2, fill=(0xC9, 0xC6, 0xC0))
    d.rounded_rectangle(P(14, 12, 40, 38), radius=3 * S, outline=BG1, width=2 * S)
    d.rectangle(P(21, 19, 33, 31), fill=BG1)
    d.text(P(54, h / 2 - 9), text, font=mono(15, 700), fill=BG1, anchor='lm')
    d.text(P(54, h / 2 + 11), sub, font=mono(11), fill=(0x55, 0x55, 0x55), anchor='lm')
    for i in range(5):
        d.line(P(w - 70 + i * 9, h - 12, w - 60 + i * 9, 12), fill=BG1, width=2 * S)
    return L


def paste_rot(im, layer, angle, cx, cy):
    r = layer.rotate(angle, resample=Image.BICUBIC, expand=True)
    im.paste(r, (int(cx * S - r.width / 2), int(cy * S - r.height / 2)), r)


def wordmark(im, cx, cy):
    f = disp(150)
    t = 'EVAL'
    m = Image.new('L', im.size, 0)
    md = ImageDraw.Draw(m)
    md.text(P(cx, cy), t, font=f, anchor='mm', fill=255)
    # dark plate under the letters (stroke) so it reads on the band
    sh = Image.new('L', im.size, 0)
    ImageDraw.Draw(sh).text(P(cx, cy), t, font=f, anchor='mm', stroke_width=7 * S, fill=255)
    im.paste(Image.new('RGB', im.size, BG1), (0, 0), sh)
    # iridescent split edge
    for dx, dy, col in ((-2, 0, (80, 150, 255)), (2, 1, (255, 110, 50))):
        mm = Image.new('L', im.size, 0)
        ImageDraw.Draw(mm).text(P(cx + dx, cy + dy), t, font=f, anchor='mm', fill=255)
        im.paste(Image.new('RGB', im.size, col), (0, 0), mm)
    # chrome fill: bands along y
    x0, y0, x1, y1 = m.getbbox()
    yy = (np.arange(im.size[1]) - y0) / max(1, y1 - y0)
    stops = [(0, 236), (.38, 222), (.47, 140), (.55, 192), (.72, 233), (1, 150)]
    v = np.interp(yy, [s[0] for s in stops], [s[1] for s in stops])
    chrome = np.stack([v, v * .985, v * .96], -1)[:, None, :].repeat(im.size[0], 1)
    im.paste(Image.fromarray(np.clip(chrome, 0, 255).astype(np.uint8), 'RGB'), (0, 0), m)
    return (x0 / S, y0 / S, x1 / S, y1 / S)


def barcode(d, x, y, w, h, seed=7):
    rnd = random.Random(seed)
    while w > 0:
        b = rnd.choice((1, 1, 2, 3))
        d.rectangle(P(x, y, x + b - .5, y + h), fill=TEXT)
        x += b + rnd.choice((1, 2, 2, 3)); w -= b + 2


def render():
    im = background()
    d = ImageDraw.Draw(im)
    for x, y in ((24, 30), (W - 24, 30), (24, H - 30), (W - 24, H - 30)):
        cross(d, x, y, 8, SUB)
    d.text(P(24, 58), 'EVAL / SD-BOOT', font=mono(11, 700), fill=SUB, anchor='lm')
    d.text(P(W - 24, 58), 'HIBY RS2 II', font=mono(11, 700), fill=SUB, anchor='rm')
    paste_rot(im, band(860, 64), 32, 250, 450)
    wordmark(im, 240, 310)
    sparkle(im, 418, 242, 24)
    return im.resize((W, H), Image.LANCZOS)


BAYER = np.array([[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]]) / 16 - .5


def to565(im, grain=5.0, seed=1):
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
