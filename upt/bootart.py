"""Boot art for the NAND rootfs: the "Eval" boot logo (replaces HiBy's /etc/logo*.jpeg). Graphite palette of
rs2player (logo2.py).

logo:    stock's exact format — BMP, 66-byte header, BI_BITFIELDS RGB565, 480x800 bottom-up (cmd_jpeg_display reads it)
usage: python3 bootart.py OUTDIR   -> OUTDIR/logo.bmp
"""
import os, struct, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

W, H = 480, 800
STOCK_HEADER = bytes.fromhex('424d42b80b00000000004200000028000000e0010000200300000100100003000000'
                             '00b80b000000000000000000000000000000000000f80000e00700001f000000')


def logo565():
    """the boot logo as RGB565 values, top-down: logo2's supergraphic, grain + Bayer dither (no 565 banding)"""
    import logo2
    q = logo2.to565(logo2.render())
    return [int(r) << 11 | int(g) << 5 | int(b) for r, g, b in q.reshape(-1, 3)]


def bmp(p):
    """p: RGB565 values, top-down"""
    rows = [struct.pack(f'<{W}H', *p[y * W:(y + 1) * W]) for y in range(H)]
    return STOCK_HEADER + b''.join(reversed(rows))          # bottom-up, like stock


def write(out):
    os.makedirs(out, exist_ok=True)
    open(os.path.join(out, 'logo.bmp'), 'wb').write(bmp(logo565()))


if __name__ == '__main__':
    write(sys.argv[1])
