"""readme-shots.py : the README's screenshots (docs/screenshots/*.png) from the headless player, with a made-up
library (sine tones, drawn covers): no one's real music or cover art; and its logo, cut from the boot logo
(upt/bootlogo.py). Run in the container after a build:
    ./dev.sh python3 tools/readme-shots.py"""
import os, shutil, sys, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'player')); os.chdir(os.path.join(ROOT, 'player'))
RES = os.path.join(ROOT, 'out', 'stock', 'root', 'usr', 'resource')
os.environ.setdefault('STOCK_RES', RES); os.environ.setdefault('RS2_FONT', RES + '/fonts/default.otf')
import test_player as tp  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402

OUT = os.path.join(ROOT, 'docs', 'screenshots')
ALBUMS = [('Northern Lights', 'Aurora Field', (46, 52, 64), (136, 192, 208), 'Ambient'),
          ('Glass Harbour', 'The Quiet Tide', (59, 66, 82), (163, 190, 140), 'Jazz'),
          ('Low Sun', 'Mira Sol', (76, 86, 106), (235, 203, 139), 'Folk'),
          ('Copper Rain', 'Ash & Oak', (67, 76, 94), (208, 135, 112), 'Rock'),
          ('Slow Orbit', 'Kepler Nine', (46, 52, 64), (180, 142, 173), 'Electronic'),
          ('Fjord', 'Aurora Field', (59, 66, 82), (129, 161, 193), 'Ambient'),
          ('Paper Moons', 'Lina Berg', (76, 86, 106), (143, 188, 187), 'Pop'),
          ('Night Train', 'The Quiet Tide', (67, 76, 94), (191, 97, 106), 'Jazz')]
TITLES = ('Opening', 'First Light', 'Harbour Walls')
SCRIPT = ('libwait\nwait 500\nlibtab Albums\nwait 1000\nshot albums\n'
          'tapt Glass Harbour\nwait 800\ntapt First Light\nwait 1500\ntapt Playing\nwait 3000\nshot playing\n'
          'tapt Settings\nwait 500\ntapt EQ\nwait 800\ntapt Rock\nwait 400\ntapt Equalizer (PCM only)\nwait 600\n'
          'shot eq\nquit\n')


def cover(path, bg, fg, k):                             # rings, off-centre per album
    im = Image.new('RGB', (500, 500), bg); d = ImageDraw.Draw(im)
    for i in range(6):
        r = 60 + i * 45; cx, cy = 160 + k * 25, 300 - k * 15
        d.ellipse((cx - r, cy - r, cx + r, cy + r), outline=fg, width=6 if i % 2 else 2)
    im.save(path)


class Shots(tp.T):
    def test_shots(self):
        c = os.path.join(self.t, 'card')
        for k, (alb, art, bg, fg, genre) in enumerate(ALBUMS):
            d = f'{c}/{art}/{alb}'; os.makedirs(d)
            cover(d + '/cover.jpg', bg, fg, k)
            for n, title in enumerate(TITLES, 1):
                tp.ff('-f', 'lavfi', '-i', 'sine=frequency=330:duration=200', '-ar', '96000', '-sample_fmt', 's32',
                      *[x for kv in (f'title={title}', f'artist={art}', f'album={alb}', f'track={n}', f'genre={genre}')
                        for x in ('-metadata', kv)], f'{d}/{n:02d}.flac')
        r = self.run_ui(SCRIPT, roots=c, env_extra=tp.RT, state={'text_size': 0}, stock_defaults=True)
        os.makedirs(OUT, exist_ok=True)
        for n in ('albums', 'playing', 'eq'):
            shutil.copy(f'{r}/shots/{n}.png', f'{OUT}/{n}.png')
        logo()


def logo():                                            # the boot logo's mark and name, as the README's header
    sys.path.insert(0, os.path.join(ROOT, 'upt'))
    import bootlogo
    bootlogo.render().crop((110, 240, 370, 520)).save(f'{OUT}/logo.png', optimize=True)


if __name__ == '__main__':
    unittest.main(argv=['readme-shots', 'Shots.test_shots'])
