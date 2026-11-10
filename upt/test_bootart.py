"""Tests for bootart: the Eval boot logo in stock's exact boot-logo format.
run: python3 -m unittest test_bootart -v      needs: Pillow, numpy
"""
import os, shutil, struct, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import bootart  # noqa: E402

STOCK_LOGO = os.environ.get('STOCK_LOGO', os.path.join(HERE, '../../stock-etc/logo.jpeg'))
W, H = 480, 800


class T(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.t = tempfile.mkdtemp()
        cls.art = os.path.join(cls.t, 'art')
        bootart.write(cls.art)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.t)

    def test_logo_has_stocks_exact_format(self):
        b = open(self.art + '/logo.bmp', 'rb').read()
        self.assertEqual(len(b), 768066)
        self.assertEqual(b[:66], bootart.STOCK_HEADER)
        if os.path.exists(STOCK_LOGO):
            self.assertEqual(b[:66], open(STOCK_LOGO, 'rb').read()[:66])
        px = struct.unpack(f'<{W * H}H', b[66:])
        rgb = lambda v: (v >> 11 << 3, (v >> 5 & 63) << 2, (v & 31) << 3)
        lum = lambda v: sum(c * k for c, k in zip(rgb(v), (.2126, .7152, .0722)))
        for i in (0, W - 1, W * (H - 1), W * H - 1):                      # graphite corners (with grain)
            self.assertLess(lum(px[i]), 0x30)
        self.assertGreater(sum(1 for v in px if lum(v) > 170), 5000)     # the chrome wordmark is there
        orange = sum(1 for v in px if rgb(v)[0] > 200 and 70 < rgb(v)[1] < 140 and rgb(v)[2] < 90)
        self.assertGreater(orange, 20000)                                # the band
        self.assertNotIn(0xffff, px)                                     # no pure white (eye comfort, as the UI)



if __name__ == '__main__':
    unittest.main()
