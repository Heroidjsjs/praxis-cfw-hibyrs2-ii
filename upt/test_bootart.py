"""Tests for bootart: the PRAXIS boot logo in stock's exact boot-logo format.
run: python3 -m unittest test_bootart -v      needs: Pillow, numpy
"""
import os, shutil, struct, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import bootart  # noqa: E402

STOCK_LOGO = os.environ.get('STOCK_LOGO', os.path.join(HERE, '../../stock-etc/logo.jpeg'))
W, H = 480, 800
rgb = lambda v: (v >> 11 << 3, (v >> 5 & 63) << 2, (v & 31) << 3)
lum = lambda v: sum(c * k for c, k in zip(rgb(v), (.2126, .7152, .0722)))
frost = lambda v: abs(rgb(v)[0] - 0x88) < 20 and abs(rgb(v)[1] - 0xC0) < 20 and abs(rgb(v)[2] - 0xD0) < 20


class T(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.t = tempfile.mkdtemp()
        bootart.write(cls.t + '/a')
        cls.b = open(cls.t + '/a/logo.bmp', 'rb').read()
        cls.px = struct.unpack(f'<{W * H}H', cls.b[66:])   # bottom-up rows

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.t)

    def at(self, x, y):                                    # top-down coordinates
        return self.px[(H - 1 - y) * W + x]

    def test_logo_has_stocks_exact_format(self):
        self.assertEqual(len(self.b), 768066)
        self.assertEqual(self.b[:66], bootart.STOCK_HEADER)
        if os.path.exists(STOCK_LOGO):
            self.assertEqual(self.b[:66], open(STOCK_LOGO, 'rb').read()[:66])
        self.assertNotIn(0xffff, self.px)                  # no pure white (eye comfort, as the UI)

    def test_logo_is_the_praxis_mockup(self):
        for x, y in ((0, 400), (W - 17, 200), (60, 300)):  # Nord page around the content: 2E3440, b - r = 18
            r, g, b = (sum(rgb(self.at(x + i, y))[c] for i in range(16)) / 16 for c in range(3))
            self.assertLess(lum(self.at(x, y)), 0x50)
            self.assertGreater(b - r, 10)                  # blue-grey, not graphite (b - r 5) or orange
        # the full Frost progress bar: one row of Frost across 300 CSS px (369 px), centred
        rows = [sum(frost(self.at(x, y)) for x in range(W)) for y in range(H)]
        bar = max(range(H), key=lambda y: rows[y])
        self.assertGreater(rows[bar], 360)
        xs = [x for x in range(W) if frost(self.at(x, bar))]
        self.assertLess(abs((xs[0] + xs[-1]) / 2 - W / 2), 3)
        # above it, two runs of bright rows: the emblem's white P stem (48 SVG units, ~50 px), then the wordmark
        bright = [y for y in range(bar) if any(lum(self.at(x, y)) > 200 for x in range(W))]
        runs = [[bright[0]]]
        for y in bright[1:]:
            runs[-1].append(y) if y == runs[-1][-1] + 1 else runs.append([y])
        runs = [r for r in runs if len(r) > 15]
        self.assertEqual(len(runs), 2)
        self.assertGreater(len(runs[0]), 45)                                     # the stem
        self.assertTrue(20 < len(runs[1]) < 40)                                  # PRAXIS, 28 CSS px caps
        self.assertFalse(any(rgb(v)[0] > 200 and rgb(v)[2] < 90 for v in self.px))   # no Eval orange left

    def test_nothing_under_the_bar(self):
        # the owner dropped the mockup's stage line ("Darwin III DAC ready", "100%") and the build stamp: below the
        # bar only the page, no text
        rows = [sum(frost(self.at(x, y)) for x in range(W)) for y in range(H)]
        bar = max(range(H), key=lambda y: rows[y])
        self.assertTrue(350 < bar < 560)                                           # the stack, centred
        low = [self.at(x, y) for y in range(bar + 8, H) for x in range(W)]
        self.assertLess(max(lum(v) for v in low), 0x60)


if __name__ == '__main__':
    unittest.main()
