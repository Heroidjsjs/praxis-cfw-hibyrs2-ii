"""shot.py FB.raw OUT.png [yoffset] : RS2 II framebuffer dump (RGB565, 480 wide, 2 pages) to PNG.
On the DAP: rs2player.override --fbshot /tmp/shot.raw (the framebuffer even with the backlight off); adb pull it."""
import struct, sys, zlib
raw = open(sys.argv[1], 'rb').read()
W, H = 480, 800
y0 = int(sys.argv[3]) if len(sys.argv) > 3 else 0
rows = []
for y in range(y0, y0 + H):
    line = bytearray(b'\x00')
    for x in range(W):
        p = struct.unpack_from('<H', raw, (y * W + x) * 2)[0]
        line += bytes(((p >> 11 & 31) * 255 // 31, (p >> 5 & 63) * 255 // 63, (p & 31) * 255 // 31))
    rows.append(bytes(line))
ch = lambda t, d: struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d) & 0xffffffff)
open(sys.argv[2], 'wb').write(b'\x89PNG\r\n\x1a\n' + ch(b'IHDR', struct.pack('>IIBBBBB', W, H, 8, 2, 0, 0, 0)) +
                              ch(b'IDAT', zlib.compress(b''.join(rows), 6)) + ch(b'IEND', b''))
