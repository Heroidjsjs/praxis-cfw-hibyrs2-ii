"""Tests for rs2player on a PC (and the MIPS build under qemu with RS2_BIN="qemu-mipsel out/rs2player-mipsel").

decode   bit-perfect FLAC / WAV / AIFF / 32-bit 384 kHz WAV / APE / ALAC / WavPack / TTA; AAC, Opus, Vorbis, WMA, MP3
         decode; DSF (LSB-first) and DFF -> exact DoP words; CUE tracks concatenate to the whole file (dr_flac + ffmpeg)
ui       headless 480x800: browse -> play, gapless same-rate tracks, new PCM on rate change, cue sheet browsing hides the
         referenced file and plays gapless, NOS / volume / filter / brightness persist, S/PDIF refuses >192 kHz,
         EQ cuts a band and is bypassed for DoP, MSEB applied <= 96 kHz only, "Stock firmware" exits 42, Power off asks first, knob: short = screen, held = power menu
mseb     bit-exact against HiBy's own MSEB code (stock hiby_player run under qemu via mseb_ref/msebref)
run:  python3 -m unittest test_player -v
needs: flac, ffmpeg (alac/wavpack/tta/aac/libopus/libvorbis/wmav2 encoders), lame; optional MAC=<monkey's audio mac>,
       RS2_FONT=<stock default.otf>, RS2_FILTER_JSON=<stock filter.json>, HIBY_PLAYER + MSEBREF for the MSEB check
"""
import array
import json
import glob, hashlib, math, os, random, re, shlex, shutil, struct, subprocess, sys, tempfile, threading, time, unittest
import wave, zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import icons  # noqa: E402
PX = {k: chr(0xE000 + i) for i, (k, _) in enumerate(icons.ICONS)}   # the PRAXIS icons' glyphs, as icons.h
RT = {'RS2_SINK_RT': '1'}       # the file sink paced as a DAC: tracks play in real time, not at once
BIN = shlex.split(os.environ.get('RS2_BIN', os.path.join(HERE, 'out', 'rs2player-host')))
FILTER_JSON = os.environ.get('RS2_FILTER_JSON')   # stock usr/resource/filter/filter.json
FONT = os.environ.get('RS2_FONT')                 # stock usr/resource/fonts/default.otf
MAC = os.environ.get('MAC') or shutil.which('mac')
HIBY = os.environ.get('HIBY_PLAYER')              # stock usr/bin/hiby_player (MSEB reference)
MSEBREF = os.environ.get('MSEBREF')               # mseb_ref/msebref (mipsel; runs under qemu-mipsel)
FFMPEG = shutil.which('ffmpeg')


def pcm_bytes(samples, bits, big=False):
    n = bits // 8
    return b''.join(struct.pack('>i', s)[4 - n:] if big else struct.pack('<i', s)[:n] for s in samples)


def write_wav(path, rate, bits, ch, frames, seed):
    r = random.Random(seed)
    lim = 1 << (bits - 1)
    samples = [r.randrange(-lim, lim) for _ in range(frames * ch)]
    with wave.open(path, 'wb') as w:
        w.setnchannels(ch); w.setsampwidth(bits // 8); w.setframerate(rate)
        w.writeframes(pcm_bytes(samples, bits))
    return samples


def write_aiff(path, rate, bits, ch, samples):
    e = rate.bit_length() - 1                     # 80-bit extended sample rate
    comm = struct.pack('>hIh', ch, len(samples) // ch, bits) + struct.pack('>HQ', 16383 + e, rate << (63 - e))
    data = struct.pack('>II', 0, 0) + pcm_bytes(samples, bits, big=True)
    body = b'AIFF' + b'COMM' + struct.pack('>I', len(comm)) + comm + b'SSND' + struct.pack('>I', len(data)) + data
    open(path, 'wb').write(b'FORM' + struct.pack('>I', len(body)) + body)


def expected_s32(samples, bits, ch):
    out = []
    for i in range(0, len(samples), ch):
        l = samples[i] << (32 - bits)
        rr = samples[i + 1] << (32 - bits) if ch > 1 else l
        out += [l, rr]
    return array.array('i', out).tobytes()


def sine_wav(path, rate, freq, secs, amp=0.25):
    s = [int(amp * 32767 * math.sin(2 * math.pi * freq * i / rate)) for i in range(int(rate * secs))]
    with wave.open(path, 'wb') as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(rate)
        w.writeframes(array.array('h', [v for v in s for _ in (0, 1)]).tobytes())


def rev8(b):
    return int(f'{b:08b}'[::-1], 2)


def id3v23(**frames):  # {'TIT2': 'title', ...} -> an ID3v2.3 tag (latin-1 text frames)
    body = b''.join(k.encode() + struct.pack('>IH', len(v.encode('latin-1')) + 1, 0) + b'\0' + v.encode('latin-1')
                    for k, v in frames.items())
    n = len(body)
    return b'ID3\3\0\0' + bytes([(n >> 21) & 127, (n >> 14) & 127, (n >> 7) & 127, n & 127]) + body


def write_dsf(path, L, R, rate=2822400, blk=4096, id3=b''):
    data = b''
    for k in range(-(-len(L) // blk)):
        for c in (L, R):
            part = bytes(rev8(b) for b in c[k * blk:(k + 1) * blk])   # bits per sample 1 = LSB first
            data += part + b'\0' * (blk - len(part))
    fmt = b'fmt ' + struct.pack('<QIIIIIIQII', 52, 1, 0, 2, 2, rate, 1, len(L) * 8, blk, 0)
    dchunk = b'data' + struct.pack('<Q', 12 + len(data)) + data
    size = 28 + len(fmt) + len(dchunk)
    open(path, 'wb').write(b'DSD ' + struct.pack('<QQQ', 28, size + len(id3), size if id3 else 0) + fmt + dchunk + id3)


def id3v2(ver, frames):  # ver 2/3/4; frames: [(id, encoding, text)] -> an ID3v2 tag
    codec = {0: 'latin-1', 1: 'utf-16', 2: 'utf-16-be', 3: 'utf-8'}
    ss = lambda n: bytes([(n >> 21) & 127, (n >> 14) & 127, (n >> 7) & 127, n & 127])
    body = b''
    for fid, enc, text in frames:
        d = bytes([enc]) + text.encode(codec[enc])
        size = d and (ss(len(d)) if ver == 4 else struct.pack('>I', len(d))[4 - (3 if ver == 2 else 4):])
        body += fid.encode() + size + (b'' if ver == 2 else b'\0\0') + d
    body += b'\0' * 64                                       # padding
    return b'ID3' + bytes([ver, 0, 0]) + ss(len(body)) + body


def dff_diin(title=None, artist=None):
    ck = lambda i, b: i + struct.pack('>Q', len(b)) + b + (b'\0' if len(b) & 1 else b'')
    t = lambda s: struct.pack('>I', len(s.encode())) + s.encode()
    return ck(b'DIIN', (ck(b'DITI', t(title)) if title else b'') + (ck(b'DIAR', t(artist)) if artist else b''))


def write_dff(path, L, R, rate=2822400, cmpr=b'DSD ', id3=b'', extra=b''):
    def ck(i, b):
        return i + struct.pack('>Q', len(b)) + b + (b'\0' if len(b) & 1 else b'')
    snd = b'SND ' + ck(b'FS  ', struct.pack('>I', rate)) + ck(b'CHNL', struct.pack('>H', 2) + b'SLFTSRGT') + \
        ck(b'CMPR', cmpr + b'\x0eNot compressed\x00')
    data = bytes(b for pair in zip(L, R) for b in pair)
    body = b'DSD ' + ck(b'FVER', struct.pack('>I', 0x01050000)) + ck(b'PROP', snd) + extra + ck(b'DSD ', data) + \
        (ck(b'ID3 ', id3) if id3 else b'')
    open(path, 'wb').write(b'FRM8' + struct.pack('>Q', len(body)) + body)


def expected_dop(L, R):
    out, m = [], 0x05
    for i in range(len(L) // 2):
        out += [m << 24 | L[2 * i] << 16 | L[2 * i + 1] << 8, m << 24 | R[2 * i] << 16 | R[2 * i + 1] << 8]
        m ^= 0x05 ^ 0xFA
    return array.array('i', [v - (1 << 32) if v >= 1 << 31 else v for v in out]).tobytes()


def write_sacd_iso(path, tracks, fmt=2, album='Test Album', artist='Test Artist', supp=True):
    """a SACD ISO as sacd-ripper's libsacd reads it (scarletbook.h): tracks = [(title, performer, L, R)], whole frames
    of 4704 bytes a channel. Frames are packed back to back over sectors (a sector can end one track and start the
    next), with a supplementary packet now and then and padding at the end."""
    SEC, FR = 2048, 4704
    frames = []                                            # (timecode, interleaved bytes)
    tstart, tdur = [], []
    for _, _, L, R in tracks:
        assert len(L) == len(R) and len(L) % FR == 0
        tstart.append(len(frames)); tdur.append(len(L) // FR)
        for k in range(len(L) // FR):
            frames.append((len(frames), bytes(b for pair in zip(L[k * FR:(k + 1) * FR], R[k * FR:(k + 1) * FR]) for b in pair)))
    audio0 = 600
    sectors, fstart_sector = [], []
    fi, off = 0, 0                                         # frame, offset in it
    while fi < len(frames):
        pk, finfo, body = [], [], b''
        room = SEC - 1
        if supp and len(sectors) % 5 == 3:                 # a supplementary packet: skipped by the reader
            pk.append((0, 3, 40)); body += b'\x5a' * 40; room -= 42
        while fi < len(frames) and len(pk) < 7:
            start = off == 0
            need = 2 + (3 if start else 0)
            if room <= need or (start and len(finfo) >= 7):
                break
            room -= need
            n = min(len(frames[fi][1]) - off, room)
            if n <= 0:
                room += need; break
            if start:
                tc = frames[fi][0]
                finfo.append(bytes((tc // 4500, tc // 75 % 60, tc % 75)))
                fstart_sector.append(len(sectors))
            pk.append((1 if start else 0, 2, n)); body += frames[fi][1][off:off + n]; room -= n
            off += n
            if off == len(frames[fi][1]):
                fi, off = fi + 1, 0
        if room > 2 and len(pk) < 7:                       # padding
            pk.append((0, 7, room - 2)); body += b'\0' * (room - 2)
        hdr = bytes([len(pk) << 5 | len(finfo) << 2 | (0 if fmt else 1)])
        pi = b''.join(bytes([fs << 7 | t << 3 | n >> 8, n & 255]) for fs, t, n in pk)
        sec = hdr + pi + b''.join(finfo) + body
        sectors.append(sec + b'\0' * (SEC - len(sec)))
    nt = len(tracks)
    start_lsn = [audio0 + fstart_sector[tstart[i]] for i in range(nt)]
    end_sec = [audio0 + (fstart_sector[tstart[i + 1]] if i + 1 < nt else len(sectors) - 1) for i in range(nt)]
    length = [end_sec[i] - start_lsn[i] + 1 for i in range(nt)]
    img = bytearray(SEC * (audio0 + len(sectors)))
    def put(lsn, at, b): img[lsn * SEC + at:lsn * SEC + at + len(b)] = b
    put(510, 0, b'SACDMTOC\x01\x14'); put(510, 64, struct.pack('>IIII', 540, 550, 0, 0)); put(510, 84, struct.pack('>HH', 5, 0))
    put(510, 128, b'\x01'); put(510, 136, b'en\x02\x00')
    put(511, 0, b'SACDText'); put(511, 16, struct.pack('>HH', 64, 128)); put(511, 64, album.encode('latin-1') + b'\0')
    put(511, 128, artist.encode('latin-1') + b'\0')
    toc = bytearray(SEC)
    toc[0:10] = b'TWOCHTOC\x01\x14'; toc[10:12] = struct.pack('>H', 5); toc[20] = 4; toc[21] = fmt; toc[32] = 2
    tot = len(frames); toc[64:67] = bytes((tot // 4500, tot // 75 % 60, tot % 75)); toc[69] = nt
    toc[72:80] = struct.pack('>II', audio0, audio0 + len(sectors) - 1); toc[88:92] = b'en\x02\x00'
    put(540, 0, bytes(toc))
    put(541, 0, b'SACDTRL1' + struct.pack('>255I', *(start_lsn + [0] * (255 - nt))) + struct.pack('>255I', *(length + [0] * (255 - nt))))
    tc = lambda f: bytes((f // 4500, f // 75 % 60, f % 75, 0))
    put(542, 0, b'SACDTRL2' + b''.join(tc(f) for f in tstart + [0] * (255 - nt)) + b''.join(tc(f) for f in tdur + [0] * (255 - nt)))
    txt = bytearray(SEC); txt[0:8] = b'SACDTTxt'
    at = 600
    for i, (title, perf, _, _) in enumerate(tracks):
        txt[8 + 2 * i:10 + 2 * i] = struct.pack('>H', at)
        rec = b'\x02\0\0\0' + b'\x01\x20' + title.encode('latin-1') + b'\0\0' + b'\x02\x20' + perf.encode('latin-1') + b'\0'
        txt[at:at + len(rec)] = rec; at += len(rec) + 4
    put(543, 0, bytes(txt))
    for k, sec in enumerate(sectors):
        put(audio0 + k, 0, sec)
    open(path, 'wb').write(img)


def ppm_to_png(ppm, png):  # so screenshots can be looked at
    data = open(ppm, 'rb').read()
    head, _, rest = data.partition(b'\n255\n')
    w, h = map(int, head.split()[1:3])
    raw = b''.join(b'\x00' + rest[y * w * 3:(y + 1) * w * 3] for y in range(h))
    chunk = lambda t, d: struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d) & 0xffffffff)
    open(png, 'wb').write(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0))
                          + chunk(b'IDAT', zlib.compress(raw, 6)) + chunk(b'IEND', b''))


def rms(raw, skip=0):
    a = array.array('i', raw)[skip * 2::2]
    return math.sqrt(sum((v / 2147483648.0) ** 2 for v in a) / max(1, len(a)))


def ff(*args):
    subprocess.run([FFMPEG, '-hide_banner', '-loglevel', 'error', '-y', *args], check=True)


def lang_table():
    """lang.tsv: its text, its rows (header first), the rows by English string"""
    tsv = open(os.path.join(HERE, 'lang.tsv'), encoding='utf-8').read()
    rows = [l.split('\t') for l in tsv.rstrip('\n').split('\n')]
    return tsv, rows, {r[0]: r for r in rows[1:]}



FAILBIN = os.path.join(HERE, 'out', 'rs2player-failalloc')


def failalloc_bin():
    """the build whose allocations fail on demand (failalloc.c), rebuilt when a source is newer; one build at a time"""
    import fcntl
    with open(os.path.join(HERE, 'out', 'failalloc.lock'), 'w') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        srcs = glob.glob(os.path.join(HERE, '*.[ch]')) + [os.path.join(HERE, 'build.sh')]
        if not os.path.exists(FAILBIN) or os.path.getmtime(FAILBIN) < max(map(os.path.getmtime, srcs)):
            subprocess.run(['sh', 'build.sh'], cwd=HERE, check=True, capture_output=True, env=dict(os.environ, FAILALLOC='1'))
    return FAILBIN


def fail_sites(err, want):
    """{call site: calls} of the traced run's allocations whose inline chain has a frame want(function, file:line)"""
    calls = {}
    for a in re.findall(r'^failalloc (0x[0-9a-f]+)$', err, re.M):
        calls[a] = calls.get(a, 0) + 1
    if not calls: return {}
    out = subprocess.run(['addr2line', '-a', '-f', '-i', '-e', FAILBIN] + [hex(int(a, 16) - 1) for a in calls],
                         capture_output=True, text=True, check=True).stdout.split('\n')
    picked, cur, frames, fn = {}, None, [], None
    sites = {hex(int(a, 16) - 1): a for a in calls}
    for line in out + ['0x']:
        if re.fullmatch(r'0x[0-9a-f]*', line):           # '0x': the end, flushes the last site
            if cur and any(want(f, l) for f, l in frames): picked[sites[cur]] = calls[sites[cur]]
            cur, frames = hex(int(line, 16)) if line != '0x' else None, []
        elif fn is None: fn = line
        else: frames.append((fn, line)); fn = None
    return picked


def elf_at(b, va, n=40):
    """the n bytes at virtual address va of a 32-bit little-endian ELF (its loaded segments)"""
    phoff, = struct.unpack_from('<I', b, 28); phsz, cnt = struct.unpack_from('<HH', b, 42)
    for i in range(cnt):
        t, off, v, _, fs = struct.unpack_from('<5I', b, phoff + i * phsz)
        if t == 1 and v <= va and va + n <= v + fs: return b[off + va - v:off + va - v + n]
    raise ValueError(hex(va))


def fake_hiby_player(seeds, row0=0, va=0x7f2a10):
    """a minimal ELF with stock's MSEB preset table (3 rows of 10 int32) at va: row 0 zeros, row 1 = seeds"""
    base, off, size = va & ~0xfff, 0x1000, 0x2000
    hdr = b'\x7fELF\x01\x01\x01' + bytes(9) + struct.pack('<HHIIIIIHHHHHH', 2, 8, 1, base, 52, 0, 0, 52, 32, 1, 0, 0, 0)
    ph = struct.pack('<8I', 1, off, base, base, size, size, 5, 0x1000)
    body = bytearray(size)
    struct.pack_into('<30i', body, va - base, *([row0] * 10 + list(seeds) + [3] * 10))
    return (hdr + ph).ljust(off, b'\0') + bytes(body)

class T(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.t = tempfile.mkdtemp()
        d = cls.d = os.path.join(cls.t, 'card', 'Artist', 'Album')
        os.makedirs(d)
        cls.s1 = write_wav(d + '/01 first.wav', 96000, 24, 2, 30000, 1)
        cls.s2 = write_wav(d + '/02 second.wav', 96000, 24, 2, 20000, 2)
        cls.s3 = write_wav(d + '/03 third.wav', 44100, 16, 1, 15000, 3)
        open(d + '/cover.jpg', 'wb').write(b'\xff\xd8')
        cls.has_flac = bool(shutil.which('flac'))
        if cls.has_flac:
            for n in ('01 first', '02 second', '03 third'):
                subprocess.run(['flac', '-s', '-f', '--tag=TITLE=' + n.title(), '--tag=ARTIST=Test Artist',
                                '--tag=ALBUM=Test Album', d + f'/{n}.wav', '-o', d + f'/{n}.flac'], check=True)
                os.remove(d + f'/{n}.wav')
        cls.f = os.path.join(cls.t, 'formats')
        os.makedirs(cls.f)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.t)

    def ext(self):
        return '.flac' if self.has_flac else '.wav'

    def decode(self, path):
        out = os.path.join(self.t, 'dec.raw')
        p = subprocess.run([*BIN, '--decode', path, out], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        return open(out, 'rb').read(), p.stdout

    # --- PCM decoding
    def test_24bit_stereo_bit_perfect(self):
        raw, info = self.decode(self.d + '/01 first' + self.ext())
        self.assertEqual(raw, expected_s32(self.s1, 24, 2))
        self.assertIn('rate 96000 ch 2 bits 24 dsd 0 frames 30000', info)
        if self.has_flac:
            self.assertIn('title "01 First" artist "Test Artist" album "Test Album"', info)

    def test_16bit_mono_to_both_channels_bit_perfect(self):
        raw, _ = self.decode(self.d + '/03 third' + self.ext())
        self.assertEqual(raw, expected_s32(self.s3, 16, 1))

    def test_32bit_384k_wav_bit_perfect(self):
        s = write_wav(self.f + '/hi.wav', 384000, 32, 2, 40000, 4)
        raw, info = self.decode(self.f + '/hi.wav')
        self.assertEqual(raw, expected_s32(s, 32, 2))
        self.assertIn('WAV rate 384000 ch 2 bits 32', info)

    def test_aiff_24bit_bit_perfect(self):
        r = random.Random(5)
        s = [r.randrange(-1 << 23, 1 << 23) for _ in range(2 * 5000)]
        write_aiff(self.f + '/a.aiff', 48000, 24, 2, s)
        raw, info = self.decode(self.f + '/a.aiff')
        self.assertEqual(raw, expected_s32(s, 24, 2))
        self.assertIn('AIFF rate 48000 ch 2 bits 24', info)

    @unittest.skipUnless(MAC, 'needs MAC=<mac> (Monkey\'s Audio)')
    def test_ape_24bit_bit_perfect(self):
        s = write_wav(self.f + '/ape.wav', 96000, 24, 2, 20000, 6)
        subprocess.run([MAC, self.f + '/ape.wav', self.f + '/x.ape', '-c2000'], check=True, capture_output=True)
        raw, info = self.decode(self.f + '/x.ape')
        self.assertEqual(raw, expected_s32(s, 24, 2))
        self.assertIn('APE rate 96000 ch 2 bits 24', info)

    @unittest.skipUnless(FFMPEG, 'needs ffmpeg')
    def test_ffmpeg_lossless_bit_perfect(self):
        s24 = write_wav(self.f + '/l24.wav', 88200, 24, 2, 25000, 7)
        s16 = write_wav(self.f + '/l16.wav', 44100, 16, 2, 25000, 8)
        for out, src, s, bits, codec in (('alac.m4a', 'l24.wav', s24, 24, 'alac'), ('wv.wv', 'l24.wav', s24, 24, 'wavpack'),
                                         ('tta.tta', 'l16.wav', s16, 16, 'tta')):
            ff('-i', self.f + '/' + src, '-c:a', codec, '-metadata', 'title=T ' + out, self.f + '/' + out)
            raw, info = self.decode(self.f + '/' + out)
            self.assertEqual(raw, expected_s32(s, bits, 2), out)
            if codec != 'wavpack':                # ffmpeg's encoder stores >16-bit input as 32-bit WavPack
                self.assertIn(f'bits {bits}', info, out)
            if codec != 'tta':                    # ffmpeg writes no tags into .tta
                self.assertIn(f'title "T {out}"', info, out)

    @unittest.skipUnless(FFMPEG, 'needs ffmpeg')
    def test_ffmpeg_lossy_decode(self):
        sine_wav(self.f + '/sine.wav', 48000, 1000, 2.0)
        for out, codec in (('a.m4a', ['-c:a', 'aac', '-b:a', '192k']), ('o.opus', ['-c:a', 'libopus', '-b:a', '128k']),
                           ('v.ogg', ['-c:a', 'libvorbis', '-q:a', '5']), ('w.wma', ['-c:a', 'wmav2', '-b:a', '192k'])):
            ff('-i', self.f + '/sine.wav', *codec, self.f + '/' + out)
            raw, info = self.decode(self.f + '/' + out)
            frames = len(raw) // 8
            self.assertIn('rate 48000 ch 2', info, out)
            self.assertLess(abs(frames - 96000), 3000, (out, frames))
            self.assertAlmostEqual(rms(raw, 4800), 0.25 / math.sqrt(2), delta=0.02, msg=out)

    @unittest.skipUnless(shutil.which('lame'), 'needs lame')
    def test_mp3_decodes(self):
        src = os.path.join(self.t, 'm.wav')
        write_wav(src, 44100, 16, 2, 44100, 9)
        subprocess.run(['lame', '--silent', src, self.t + '/m.mp3'], check=True)
        raw, info = self.decode(self.t + '/m.mp3')
        self.assertIn('MP3 rate 44100 ch 2', info)
        self.assertGreater(len(raw) // 8, 40000)

    # --- DSD
    def dsd_data(self, n=9000):
        r = random.Random(10)
        return bytes(r.randrange(256) for _ in range(n)), bytes(r.randrange(256) for _ in range(n))

    def test_dsf_and_dff_to_exact_dop(self):
        L, R = self.dsd_data()
        write_dsf(self.f + '/x.dsf', L, R)                   # 9000 bytes = 2 full blocks + a padded one
        write_dff(self.f + '/x.dff', L, R)
        want = expected_dop(L, R)
        for f in ('x.dsf', 'x.dff'):
            raw, info = self.decode(self.f + '/' + f)
            self.assertEqual(raw, want, f)
            self.assertIn('rate 176400 ch 2 bits 1 dsd 64 frames 4500', info, f)
        write_dsf(self.f + '/x256.dsf', L, R, rate=2822400 * 4)
        _, info = self.decode(self.f + '/x256.dsf')
        self.assertIn('rate 705600 ch 2 bits 1 dsd 256', info)

    def test_dff_tags(self):
        L, R = self.dsd_data(64)
        d = self.t + '/dfft'
        for sub in ('a', 'b', 'c', 'd', 'e'): os.makedirs(f'{d}/{sub}', exist_ok=True)
        # ID3v2.3, UTF-16 with BOM (foobar2000 / dBpoweramp): CJK title, a surrogate pair, and a DIIN that loses to it
        write_dff(f'{d}/a/1.dff', L, R, extra=dff_diin('Diin Title', 'Diin Artist'), id3=id3v2(3, [
            ('TIT2', 1, '夜曲 \U0001F3B5'), ('TPE1', 1, '周杰倫'), ('TALB', 1, '十一月的蕭邦'), ('TPE2', 0, 'Jay Chou'),
            ('TCON', 0, 'Mandopop'), ('TRCK', 0, '1/12'), ('TPOS', 0, '2/2')]))
        write_dff(f'{d}/b/1.dff', L, R, id3=id3v2(4, [('TIT2', 3, 'Ünïcode 4'), ('TPE1', 2, 'BE Artist'),
                                                      ('TALB', 3, 'V4 Album'), ('TRCK', 3, '7')]))
        write_dff(f'{d}/c/1.dff', L, R, id3=id3v2(2, [('TT2', 0, 'Caf\xe9 22'), ('TP1', 0, 'Old Tagger'),
                                                      ('TAL', 0, 'V22 Album')]))
        write_dff(f'{d}/d/1.dff', L, R, extra=dff_diin('Only Diin', 'Diin Artist'))   # DSDIFF's own tags
        write_dff(f'{d}/e/plain.dff', L, R)                                          # none: folder and file name
        want = {'a': ('夜曲 \U0001F3B5', '周杰倫', '十一月的蕭邦'), 'b': ('Ünïcode 4', 'BE Artist', 'V4 Album'),
                'c': ('Café 22', 'Old Tagger', 'V22 Album'), 'd': ('Only Diin', 'Diin Artist', ''), 'e': ('plain', '', '')}
        for sub, (ti, ar, al) in want.items():
            f = f'{d}/{sub}/' + os.listdir(f'{d}/{sub}')[0]
            raw, info = self.decode(f)
            self.assertEqual(raw, expected_dop(L, R), sub)                 # tags never get in the way of the audio
            self.assertIn(f'title "{ti}" artist "{ar}" album "{al}"', info, sub)
        cache = self.t + '/dfft.tsv'
        if os.path.exists(cache): os.remove(cache)
        albums, _, genres, reads = self.libscan(d, cache)
        self.assertEqual(reads, 5)
        self.assertEqual(self.libscan(d, cache)[3], 1)                  # rescan: only the untagged DFF read again
        with open(cache) as f: rows = f.read().split('\n')   # a cache from before DFF tags: title = file name, no more
        rows = ['\t'.join(r.split('\t')[:5] + ['1'] + [''] * 4) if r.startswith(d + '/b/') else r for r in rows]
        with open(cache, 'w') as f: f.write('\n'.join(rows))
        albums, _, _, reads = self.libscan(d, cache)
        self.assertEqual(reads, 2)
        self.assertIn('Ünïcode 4', [t[0] for _, _, ts in albums for t in ts])
        trk = {t[0]: (a, ar) + t[1:5] for a, ar, ts in albums for t in ts}   # title: album, artist, disc track artist genre
        self.assertEqual(trk['夜曲 \U0001F3B5'], ('十一月的蕭邦', 'Jay Chou', '2', '1', '周杰倫', 'Mandopop'))
        self.assertEqual(trk['Ünïcode 4'][:2], ('V4 Album', 'BE Artist'))
        self.assertEqual(trk['Ünïcode 4'][3], '7')
        self.assertEqual(trk['Café 22'][:2], ('V22 Album', 'Old Tagger'))
        self.assertEqual(trk['Only Diin'][1], 'Diin Artist')
        self.assertIn('Mandopop', genres)

    def test_cjk_pinyin_sort(self):
        # hanzi file under their pinyin among the Latin names (stock: Chinese titles by pinyin), letter index likewise
        L, R = self.dsd_data(64)
        c = self.t + '/cjk'
        names = ['周杰倫', 'zebra', '王菲', 'Apple', '李白', 'Lily', '安静', '曾经', '123', '张学友', 'Dido', 'さくら',
                 'Ünïcode', '陈奕迅', 'Bob', '黄小琥']
        for i, n in enumerate(names):
            os.makedirs(f'{c}/{i}', exist_ok=True)
            write_dff(f'{c}/{i}/t.dff', L, R, id3=id3v2(3, [('TIT2', 1, n), ('TPE1', 1, n), ('TALB', 1, n)]))
        want = ['123', '安静', 'Apple', 'Bob', '曾经', '陈奕迅', 'Dido', '黄小琥', '李白', 'Lily', '王菲', 'zebra',
                '张学友', '周杰倫', 'Ünïcode', 'さくら']
        albums, artists, _, _ = self.libscan(c, self.t + '/cjk.tsv')
        self.assertEqual(artists, want)
        self.assertEqual([a for a, _, _ in albums], want)
        self.run_ui('libwait\ntap 240 760\nlibtab Artists\nwait 300\nidx\nhold A\nlisttop\nrelease\nhold C\nlisttop\n'
                    'release\nquit\n', roots=c)
        self.assertEqual(self.lines_of('idx')[0], '#ABCDHLWZ')               # 'Ü' / kana: their bytes, under '#'
        self.assertEqual([t.split()[0] for t in self.lines_of('listtop')], ['安静', '曾经'])   # rows near the end can't scroll to the top

    def test_dff_tags_hostile(self):
        L, R = self.dsd_data(64)
        good = id3v2(3, [('TIT2', 0, 'Survivor'), ('TPE1', 0, 'X')])
        cases = {'trunc': good[:25],                                       # frame runs past the tag
                 'huge': good[:6] + b'\x7f\x7f\x7f\x7f' + good[10:],       # header claims 256 MB
                 'bigframe': b'ID3\3\0\0\0\0\0\x20TIT2\xff\xff\xff\xf0\0\0' + b'\0' * 22,
                 'oddutf16': b'ID3\3\0\0\0\0\0\x0eTIT2\0\0\0\x04\0\0\x01\xff\xfea',     # UTF-16, odd byte count
                 'v5': b'ID3\5' + good[4:]}
        for name, tag in cases.items():
            write_dff(f'{self.f}/{name}.dff', L, R, id3=tag, extra=dff_diin('D' * 300, None))   # DITI over 255
            raw, info = self.decode(f'{self.f}/{name}.dff')
            self.assertEqual(raw, expected_dop(L, R), name)
        _, info = self.decode(f'{self.f}/v5.dff')
        self.assertIn('title "' + 'D' * 255 + '"', info)                    # unknown version: DIIN, capped

    def test_dsf_seek_across_blocks(self):
        # DSF reads in 4096-byte channel blocks (2048 DoP frames each); a seek can land anywhere in one, and the
        # stepped offset has to cross into the next block and the padded last one exactly
        L, R = self.dsd_data()
        write_dsf(self.f + '/s.dsf', L, R)
        mask = lambda b: bytes(c for i, c in enumerate(b) if i % 4 != 3)   # drop the DoP marker byte
        want = expected_dop(L, R)
        for k in (0, 1, 2047, 2048, 2049, 3000, 4095, 4499):
            p = subprocess.run([*BIN, '--decode', self.f + '/s.dsf', self.t + '/k.raw'], capture_output=True, text=True,
                               env=dict(os.environ, RS2_SEEK=str(k)))
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(mask(open(self.t + '/k.raw', 'rb').read()), mask(want[8 * k:]), k)

    def test_dst_dff_refused(self):
        # stock has no DST decoder: its DFF demuxer tags CMPR "DST " as codec 0xd570 (@0x65989c) and its only DSD
        # decoder ("DSD Converter", @0x63a198) takes plain DSD (0xd5d0) only
        L, R = self.dsd_data(100)
        write_dff(self.f + '/dst.dff', L, R, cmpr=b'DST ')
        p = subprocess.run([*BIN, '--decode', self.f + '/dst.dff', self.t + '/x.raw'], capture_output=True, text=True)
        self.assertEqual(p.returncode, 1)

    def sacd_tracks(self):
        r = random.Random(77)
        mk = lambda n: (bytes(r.randrange(256) for _ in range(4704 * n)), bytes(r.randrange(256) for _ in range(4704 * n)))
        (a, b), (c, d), (e, f) = mk(3), mk(60), mk(2)          # 60 frames = 0.8 s: still playing when looked at
        return [('First Light', 'Ens\xe9mble', a, b), ('Second', 'Solo', c, d), ('Third', 'Ensemble', e, f)]

    def test_sacd_iso_tracks_to_exact_dop(self):
        """SACD ISO (2-channel plain DSD area): each track's frames by time code -> DoP, gapless across tracks"""
        tr = self.sacd_tracks()
        write_sacd_iso(self.f + '/disc.iso', tr)
        whole = b''
        for i, (_, _, L, R) in enumerate(tr):
            raw, info = self.decode(self.f + f'/disc.iso#{i + 1}')
            want = expected_dop(L, R)
            self.assertEqual(len(raw), len(want), i)
            mask = lambda b: bytes(x for k, x in enumerate(b) if k % 4 != 3)       # DoP marker phase runs on
            self.assertEqual(mask(raw), mask(want), i)
            self.assertIn(f'rate 176400 ch 2 bits 1 dsd 64 frames {len(L) // 2}', info)
            whole += raw
        L = b''.join(t[2] for t in tr); R = b''.join(t[3] for t in tr)
        self.assertEqual(len(whole), len(expected_dop(L, R)))
        # seek (resume): inside SACD frames all over track 2 -> from there exactly (the sector guess lands on either
        # side of the frame's start: before it frames are skipped by time code, after it the reader backs off)
        out = self.t + '/seek.raw'
        full = expected_dop(tr[1][2], tr[1][3])
        for at in [2352 * k + 7 for k in range(0, 60, 3)] + [5000, 2352 * 60 - 1]:
            env = dict(os.environ, RS2_SEEK=str(at))
            p = subprocess.run([*BIN, '--decode', self.f + '/disc.iso#2', out], capture_output=True, text=True, env=env)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(mask(open(out, 'rb').read()), mask(full[at * 8:]), at)
        self.assertEqual(subprocess.run([*BIN, '--decode', self.f + '/disc.iso#4', out]).returncode, 1)   # no track 4

    def test_sacd_iso_dst_refused_and_toc(self):
        tr = self.sacd_tracks()
        write_sacd_iso(self.f + '/dst.iso', tr, fmt=0)    # a DST area: refused, as stock (SACD demux @0x68b96c)
        p = subprocess.run([*BIN, '--decode', self.f + '/dst.iso#1', self.t + '/x.raw'], capture_output=True, text=True)
        self.assertEqual(p.returncode, 1)
        tr = self.sacd_tracks()
        c = self.t + '/isocard'
        os.makedirs(c, exist_ok=True)
        write_sacd_iso(c + '/disc.iso', tr)
        albums, artists, _, _ = self.libscan(c, self.t + '/iso.tsv')
        self.assertEqual([(a[0], a[1]) for a in albums], [('Test Album', 'Test Artist')])
        self.assertEqual([t[0] for t in albums[0][2]], ['First Light', 'Second', 'Third'])
        self.assertIn('Ens\xe9mble', [t[3] for t in albums[0][2]])                  # ISO 8859-1 text -> UTF-8
        self.run_ui(f'wait 300\ntapt {c}\nwait 300\ntapt disc.iso\nwait 300\nexpect 01  First Light\nexpect 03  Third\n'
                    'tapt 02  Second\nwait 300\nexpect Second\nexpect Solo\nexpect SACD DSD64\nwait 1000\nexpect Third\nquit\n',
                    roots=c, env_extra=RT)
        self.assertEqual(self.ui_log, 'open 176400 0,0 dop\n')                     # DoP at DSD64 / 16, gapless 2 -> 3

    # --- CUE
    def make_cue(self, folder, audio, name='album.cue'):
        open(os.path.join(folder, name), 'w').write(
            '﻿PERFORMER "Cue Artist"\nTITLE "Cue Album"\n'
            f'FILE "{os.path.splitext(audio)[0]}.wav" WAVE\n'   # names .wav; the folder has another extension
            '  TRACK 01 AUDIO\n    TITLE "One"\n    INDEX 01 00:00:00\n'
            '  TRACK 02 AUDIO\n    TITLE "Two"\n    PERFORMER "Guest"\n    INDEX 00 00:00:20\n    INDEX 01 00:00:30\n'
            '  TRACK 03 AUDIO\n    TITLE "Three"\n    INDEX 01 00:01:10\n')

    def test_cue_tracks_concatenate_to_whole_file(self):
        kinds = (['flac'] if self.has_flac else []) + (['wv'] if FFMPEG else [])
        for kind in kinds:                       # dr_flac seek, and ffmpeg seek + sample-accurate drop
            folder = os.path.join(self.f, 'cue-' + kind)
            os.makedirs(folder)
            s = write_wav(folder + '/src.wav', 44100, 16, 2, 88200, 11)
            if kind == 'flac':
                subprocess.run(['flac', '-s', '-f', folder + '/src.wav', '-o', folder + '/whole.flac'], check=True)
            else:
                ff('-i', folder + '/src.wav', '-c:a', 'wavpack', folder + '/whole.wv')
            os.remove(folder + '/src.wav')
            self.make_cue(folder, 'whole.' + kind)
            parts, infos = b'', []
            for n in (1, 2, 3):
                raw, info = self.decode(folder + f'/album.cue#{n}')
                parts += raw; infos.append(info)
            self.assertEqual(parts, expected_s32(s, 16, 2), kind)
            self.assertIn('frames 17640 ', infos[0]); self.assertIn('frames 32340 ', infos[1])
            self.assertIn('frames 38220 ', infos[2])
            self.assertIn('title "Two" artist "Guest" album "Cue Album"', infos[1])
            self.assertIn('title "Three" artist "Cue Artist"', infos[2])

    # --- UI
    # the settings most tests were written against (stock's defaults are off: test_play_defaults_as_stock); a fresh
    # root starts with them unless stock_defaults=True, and a state given is laid over them
    TEST_DEFAULTS = {'auto_np': 1, 'gapless': 1, 'resume': 2, 'sleep_action': 0}

    def run_ui(self, script, state=None, expect=0, roots=None, conf=None, env_extra=None, root=None, files=None,
               stock_defaults=False):
        """root: reuse an earlier run's root (its /data survives); files: {relative path: text} under the root"""
        if root:
            return self._run(root, script, state, expect, roots, conf, env_extra, files, stock_defaults, False)
        root = tempfile.mkdtemp(dir=self.t)
        darwin = root + '/sys/devices/platform/jz-spi0.0/spi_master/spi0/spi0.0'
        os.makedirs(darwin); os.makedirs(root + '/data'); os.makedirs(root + '/usr/resource/filter')
        os.makedirs(root + '/usr/resource/fonts'); os.makedirs(root + '/sys/class/backlight/backlight_pwm0')
        open(darwin + '/filter_path', 'w').write('/data/mnt/sd_0/filter/default.bin\n')
        open(darwin + '/osr_bypass', 'w').write('0\n')
        open(root + '/sys/class/backlight/backlight_pwm0/max_brightness', 'w').write('255\n')
        open(root + '/sys/class/backlight/backlight_pwm0/brightness', 'w').write('128\n')
        if FILTER_JSON:
            shutil.copy(FILTER_JSON, root + '/usr/resource/filter/filter.json')
        if FONT:
            shutil.copy(FONT, root + '/usr/resource/fonts/default.otf')
        for src, dst in (('SourceCodePro-Regular.ttf', 'rs2player.font'), ('SourceCodePro-Semibold.ttf', 'rs2player-bold.font')):
            if os.path.exists(os.path.join(HERE, 'fonts', src)):
                shutil.copy(os.path.join(HERE, 'fonts', src), root + '/data/' + dst)
        return self._run(root, script, state, expect, roots, conf, env_extra, files, stock_defaults, True)

    def _run(self, root, script, state, expect, roots, conf, env_extra, files, stock_defaults=False, fresh=False):
        for k, v in (files or {}).items():
            os.makedirs(os.path.dirname(os.path.join(root, k)), exist_ok=True)
            open(os.path.join(root, k), 'wb' if isinstance(v, bytes) else 'w').write(v)
        if state or (fresh and not stock_defaults):
            st = {**({} if stock_defaults else self.TEST_DEFAULTS), **(state or {})}
            open(root + '/data/rs2player.state', 'w').write(''.join(f'{k}={v}\n' for k, v in st.items()))
        if conf:
            open(root + '/data/rs2player.conf', 'w').write(''.join(f'{k}={v}\n' for k, v in conf.items()))
        shots = root + '/shots'; os.makedirs(shots, exist_ok=True)
        sc = root + '/script'
        open(sc, 'w').write(script)
        sink = root + '/out.raw'
        for f in (sink, sink + '.log'):                # a reused root: this run's output only
            if os.path.exists(f): os.remove(f)
        env = dict(os.environ, RS2_SYSROOT=root, RS2_MIXER_CARD='-1', RS2_MUSIC_ROOTS=roots or self.t + '/card')
        env.update({k: v.replace('{root}', root) for k, v in (env_extra or {}).items()})
        p = subprocess.run([*BIN, '--headless', '480x800', '--script', sc, '--shots', shots, '--sink', 'file:' + sink],
                           env=env, capture_output=True, text=True, timeout=900)
        self.ui_err = p.stderr
        if os.environ.get('RS2_KEEP_SHOTS') and p.returncode not in (expect if isinstance(expect, tuple) else (expect,)):          # keep a failing run's shots too
            for f in [f for f in os.listdir(shots) if f.endswith('.ppm')]:
                ppm_to_png(os.path.join(shots, f), os.path.join(os.environ['RS2_KEEP_SHOTS'], 'fail-' + f[:-4] + '.png'))
        self.assertIn(p.returncode, expect if isinstance(expect, tuple) else (expect,), p.stderr[-3000:])
        keep = os.environ.get('RS2_KEEP_SHOTS')
        for f in [f for f in os.listdir(shots) if f.endswith('.ppm')]:
            ppm_to_png(os.path.join(shots, f), os.path.join(shots, f[:-4] + '.png'))
            if keep:
                os.makedirs(keep, exist_ok=True)
                shutil.copy(os.path.join(shots, f[:-4] + '.png'), keep)
        self.ui_log = open(sink + '.log').read() if os.path.exists(sink + '.log') else ''
        self.ui_out = open(sink, 'rb').read() if os.path.exists(sink) else b''
        return root

    def test_browse_play_gapless_and_rate_change(self):
        self.run_ui('wait 400\nshot 1-cards\ntapt ' + self.t + '/card\nwait 300\ntapt Artist\nwait 300\n'
                    'tapt Album\nwait 300\nshot 2-album\ntapt 01 first\nwait 2500\nshot 3-playing\n'
                    'tapt Settings\nwait 300\nshot 4-settings\nquit\n')
        want = b''.join(self.decode(self.d + n + self.ext())[0] for n in ('/01 first', '/02 second', '/03 third'))
        self.assertEqual(self.ui_out, want)                                    # every sample, in order
        self.assertEqual(self.ui_log, 'open 96000 0,0\nopen 44100 0,0\n')     # 01->02 gapless, reopen at 03

    def test_gapless_off_stops_between_tracks(self):
        """stock gapless_play off (setting 27 -> player cmd 524): at a track's end the output plays out and stops, the
        next track starts it again: a buffer's worth (320 ms) of silence between tracks, none after the last; on (the
        default) every sample back to back. Settings > Play has the switch"""
        go = ('wait 400\ntapt ' + self.t + '/card\nwait 300\ntapt Artist\nwait 300\ntapt Album\nwait 300\n'
              'tapt 01 first\nwait 2500\nquit\n')
        t = [self.decode(self.d + n + self.ext())[0] for n in ('/01 first', '/02 second', '/03 third')]
        gap = bytes(96000 * 320 // 1000 * 8)                                     # 30720 frames at 96 kHz, both after
        self.run_ui(go, state={'gapless': 0})                                     # 96 kHz tracks (01, 02)
        self.assertEqual(self.ui_out, t[0] + gap + t[1] + gap + t[2])
        self.assertEqual(self.ui_log, 'open 96000 0,0\nopen 44100 0,0\n')     # stopped, not closed: same rate stays open
        self.run_ui(go, state={'gapless': 1})
        self.assertEqual(self.ui_out, b''.join(t))
        self.run_ui('wait 300\ntapt Settings\nwait 300\ntapt Play\nwait 300\nexpect Gapless playback\n'
                    'tapt Gapless playback\nwait 300\nstate gapless\nquit\n')
        self.assertIn('state gapless=0', self.ui_err)                             # (test default on) the row turns it off

    def test_gapless_off_dop_gap_is_dsd_silence(self):
        """DoP between two DSD tracks with gapless off: the gap is DSD idle (0x69) in DoP words and the 0x05 / 0xFA
        markers keep alternating through it, so the DAC stays in DSD mode"""
        card = self.t + '/dsdgap'
        os.makedirs(card, exist_ok=True)
        rnd = random.Random(5)
        n = 2822400 // 8 // 20                                                    # 50 ms of DSD64 per channel
        for name in ('a1', 'a2'):
            L = [rnd.randrange(256) for _ in range(n)]; R = [rnd.randrange(256) for _ in range(n)]
            write_dsf(f'{card}/{name}.dsf', L, R)
        self.run_ui(f'wait 300\ntapt {card}\nwait 300\ntapt a1.dsf\nwait 2000\nquit\n', roots=card,
                    state={'gapless': 0})
        w = array.array('I', self.ui_out)
        frames = len(w) // 2
        self.assertEqual(frames, n // 2 * 2 + 176400 * 320 // 1000)               # two tracks + one 320 ms gap
        for i in range(frames):                                                    # markers alternate, L = R marker
            self.assertEqual(w[2 * i] >> 24, (0x05, 0xFA)[i % 2], i)
            self.assertEqual(w[2 * i + 1] >> 24, (0x05, 0xFA)[i % 2], i)
        g0 = n // 2
        gapw = w[2 * g0:2 * (g0 + 176400 * 320 // 1000)]
        self.assertTrue(all((x >> 8) & 0xFFFF == 0x6969 and x & 0xFF == 0 for x in gapw))

    @unittest.skipUnless(shutil.which('flac'), 'needs flac')
    def test_cue_sheet_browse_hides_file_and_plays_gapless(self):
        card = os.path.join(self.t, 'cuecard'); folder = card + '/Live'
        os.makedirs(folder)
        s = write_wav(folder + '/src.wav', 44100, 16, 2, 88200, 12)
        subprocess.run(['flac', '-s', '-f', folder + '/src.wav', '-o', folder + '/whole.flac'], check=True)
        os.remove(folder + '/src.wav')
        self.make_cue(folder, 'whole.flac')
        self.run_ui(f'wait 300\ntapt {card}\nwait 300\ntapt Live\nwait 300\ntapt whole.flac\n', roots=card, expect=3)
        self.run_ui(f'wait 300\ntapt {card}\nwait 300\ntapt Live\nwait 300\nshot c1-folder\ntapt album.cue\nwait 300\n'
                    'shot c2-tracks\ntapt 01  One\nwait 3500\nshot c3-playing\nquit\n', roots=card)
        self.assertEqual(self.ui_out, expected_s32(s, 16, 2))                  # 3 tracks, gapless, every sample
        self.assertEqual(self.ui_log, 'open 44100 0,0\n')

    def test_nos_switch_and_volume_key_persist(self):
        root = self.run_ui('wait 300\ntapt Settings\nwait 300\ntapt Music mode\nwait 300\ntapr NOS\nwait 300\nkey 115\nkey 115\nwait 200\nquit\n',
                           state={'volume': 20})
        darwin = root + '/sys/devices/platform/jz-spi0.0/spi_master/spi0/spi0.0'
        self.assertEqual(open(darwin + '/osr_bypass').read(), '1')
        st = dict(l.split('=') for l in open(root + '/data/rs2player.state').read().split())
        self.assertEqual((st['nos'], st['volume']), ('1', '22'))

    @unittest.skipUnless(FILTER_JSON, 'needs RS2_FILTER_JSON (stock filter.json)')
    def test_saved_filter_restored_to_darwin(self):
        root = self.run_ui('wait 300\nquit\n', state={'filter': 5, 'brightness': 50})
        darwin = root + '/sys/devices/platform/jz-spi0.0/spi_master/spi0/spi0.0'
        self.assertEqual(open(darwin + '/filter_path').read(), '/usr/resource/filter/minimum_phase_sharp_rolloff.bin')
        self.assertEqual(open(root + '/sys/class/backlight/backlight_pwm0/brightness').read(), '127')

    def test_filter_choice_shown_after_restart(self):
        """the Darwin filter_path is write-only on the DAP (a read gives nothing): Music mode and the shortcut tile show
        the filter last chosen, after a restart too (it showed the first one), and the start writes it to the driver"""
        js = '{\n"list":[\n' + ',\n'.join(f'{{\n"title":"Filt {c}",\n"desc":"x",\n"path":"/data/mnt/sd_0/filter/f{c}.bin"\n}}'
                                             for c in 'ABC') + '\n]\n}\n'                  # stock's layout: a key a line
        files = {'usr/resource/filter/filter.json': js}
        darwin = 'sys/devices/platform/jz-spi0.0/spi_master/spi0/spi0.0/filter_path'
        r = self.run_ui('wait 300\ntapt Settings\nwait 300\ntapt Music mode\nwait 300\ntapt Filt A\nwait 300\n'
                        'tapt Filt C\nwait 300\nstate filter\nquit\n', files=files, state={'tile6': 1})
        self.assertIn('state filter=2', self.ui_err)
        self.assertEqual(open(r + '/' + darwin).read(), '/usr/resource/filter/fC.bin')
        open(r + '/' + darwin, 'w').close()
        self.run_ui('wait 300\nquit\n', root=r, state={'filter': 2})
        self.assertEqual(open(r + '/' + darwin).read(), '/usr/resource/filter/fC.bin')   # the start writes it again
        os.remove(r + '/' + darwin); os.symlink('/dev/null', r + '/' + darwin)  # write-only, as on the DAP: reads nothing
        self.run_ui('wait 300\ndrag 240 10 240 400\nwait 500\nexpect Filt C\ndrag 240 700 240 100\nwait 500\n'
                    'tapt Settings\nwait 300\ntapt Music mode\nwait 300\nchosen Filt C\nchosen Filt A\nquit\n',
                    root=r, state={'tile6': 1, 'filter': 2})
        self.assertIn('chosen Filt C=1', self.ui_err)
        self.assertIn('chosen Filt A=0', self.ui_err)

    def test_spdif_device_and_its_192k_limit(self):
        card = os.path.join(self.t, 'spdif'); os.makedirs(card)
        write_wav(card + '/hi.wav', 384000, 24, 2, 20000, 13)
        write_wav(card + '/lo.wav', 96000, 24, 2, 9600, 14)
        play = f'wait 300\ntapt {card}\nwait 300\ntapt hi.wav\nwait 1500\nquit\n'
        self.run_ui(play, state={'device': 1}, roots=card)
        self.assertEqual(self.ui_log, 'open 96000 0,1\n')      # 384 kHz refused on S/PDIF, skipped to the next track
        self.assertEqual(self.ui_out, self.decode(card + '/lo.wav')[0])
        self.run_ui(play, state={'device': 0}, roots=card)
        self.assertEqual(self.ui_log, 'open 384000 0,0\nopen 96000 0,0\n')

    def test_eq_as_stock_headroom_48k_and_dop_bypassed(self):
        """stock graphic_equalizer: pre-gain -(largest boost) - 3 dB (@0x4808b4), so on and flat is -3 dB; only PCM up to
        48 kHz (@0x4810c4: 96 kHz passes untouched); DoP untouched"""
        card = os.path.join(self.t, 'eq'); os.makedirs(card)
        sine_wav(card + '/sine.wav', 48000, 1000, 1.0)
        L, R = self.dsd_data(4000)
        write_dsf(card + '/z.dsf', L, R)
        play = f'wait 300\ntapt {card}\nwait 300\ntapt sine.wav\nwait 2500\nquit\n'
        dry = self.decode(card + '/sine.wav')[0]
        self.run_ui(play, state={'eq': 1, 'eq5': -12}, roots=card)              # 1 kHz band -12 dB
        self.assertAlmostEqual(rms(self.ui_out[:len(dry)], 4800) / rms(dry, 4800), 10 ** (-15 / 20), delta=0.03)
        self.assertEqual(self.ui_out[len(dry):], expected_dop(L, R))            # next track DSD: DoP untouched
        self.assertEqual(self.ui_log, 'open 48000 0,0\nopen 176400 0,0 dop\n')
        self.run_ui(play, state={'eq': 1}, roots=card)                          # EQ on, all bands 0 dB: -3 dB
        self.assertAlmostEqual(rms(self.ui_out[:len(dry)], 4800) / rms(dry, 4800), 10 ** (-3 / 20), delta=0.01)
        hi = os.path.join(self.t, 'eq96'); os.makedirs(hi)
        sine_wav(hi + '/sine96.wav', 96000, 1000, 1.0)
        self.run_ui(f'wait 300\ntapt {hi}\nwait 300\ntapt sine96.wav\nwait 2000\nquit\n', state={'eq': 1, 'eq5': -12}, roots=hi)
        self.assertEqual(self.ui_out, self.decode(hi + '/sine96.wav')[0])           # above 48 kHz: untouched

    # --- MSEB
    def music(self, path, rate, secs=0.5):
        r = random.Random(rate)
        out = []
        for i in range(int(rate * secs)):
            v = (0.3 * math.sin(2 * math.pi * 55 * i / rate) + 0.2 * math.sin(2 * math.pi * 700 * i / rate) +
                 0.1 * math.sin(2 * math.pi * 6000 * i / rate) + 0.05 * (r.random() - 0.5))
            out += [int(v * (1 << 23)) << 8, int(0.9 * v * (1 << 23)) << 8]
        open(path, 'wb').write(array.array('i', out).tobytes())

    def mseb(self, cmd, v, rate, src):
        out = src + '.out'
        p = subprocess.run([*cmd, ','.join(map(str, v)), str(rate), src, out], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        return open(out, 'rb').read(), p.stderr.strip()

    @unittest.skipUnless(HIBY and MSEBREF and shutil.which('qemu-mipsel'), 'needs HIBY_PLAYER, MSEBREF, qemu-mipsel')
    def test_mseb_bit_exact_vs_stock(self):
        r = random.Random(20)
        combos = [[20] * 10, [-100, 100] * 5, [0, 0, 0, 0, 0, 0, 0, 0, 0, 40]] + \
                 [[r.randint(-100, 100) for _ in range(10)] for _ in range(3)]
        for rate in (44100, 96000):
            src = f'{self.f}/mseb{rate}.raw'
            self.music(src, rate)
            for v in combos:
                ref, rinfo = self.mseb(['qemu-mipsel', MSEBREF, HIBY], v, rate, src)
                ours, oinfo = self.mseb([*BIN, '--mseb'], v, rate, src)
                self.assertEqual(oinfo, rinfo, (v, rate))              # same auto preamp, same bands
                self.assertEqual(ours, ref, (v, rate))                 # every sample

    def test_mseb_in_playback_and_96k_limit(self):
        card = os.path.join(self.t, 'mseb'); os.makedirs(card)
        write_wav(card + '/a.wav', 44100, 24, 2, 20000, 21)
        write_wav(card + '/b.wav', 192000, 24, 2, 20000, 22)
        v = [10, -20, 0, 15, 0, 5, 0, 0, -10, 20]
        state = {'mseb': 1, **{f'ms{i}': x for i, x in enumerate(v)}}
        self.run_ui(f'wait 300\ntapt {card}\nwait 300\ntapt a.wav\nwait 2500\nquit\n', state=state, roots=card)
        raw = self.t + '/mseb-a.raw'
        open(raw, 'wb').write(self.decode(card + '/a.wav')[0])
        want_a, _ = self.mseb([*BIN, '--mseb'], v, 44100, raw)
        want_b = self.decode(card + '/b.wav')[0]                       # 192 kHz: untouched, like stock
        self.assertNotEqual(want_a, open(raw, 'rb').read())
        self.assertEqual(self.ui_out, want_a + want_b)

    @unittest.skipUnless(shutil.which('flac') and shutil.which('metaflac'), 'needs flac, metaflac')
    def test_cover_big_png_and_cmyk_jpeg(self):
        """covers stb can't hold in RAM: a PNG over 2.6 MP is read row by row (gray / RGB / palette / RGBA, 8 and
        4 / 8 / 16 bit) and comes out like PIL's box filter of the centred square; an Adobe CMYK JPEG goes through ffmpeg
        (planar RGB out) at reduced size. Both were 'no art' before. Peak memory stays near the file's own size."""
        import resource
        from PIL import Image
        def scene(mode, w, h):                                 # four colour blocks + a stripe: orientation and crop
            im = Image.new('RGB', (w, h), (230, 40, 30))
            im.paste((20, 160, 60), (w // 2, 0, w, h // 2)); im.paste((30, 60, 220), (0, h // 2, w // 2, h))
            im.paste((250, 250, 240), (w // 2, h // 2, w, h)); im.paste((10, 10, 10), (0, h // 2 - 40, w, h // 2 + 40))
            return im if mode == 'RGB' else im.convert(mode)
        def ours(d, n):                                        # pixels, peak RSS above an idle run (kB)
            out = self.t + '/c.raw'
            ru = []
            for src in ('/nonexist', d):
                pid = os.fork()
                if not pid:
                    os.execv(BIN[0], [*BIN, '--cover', src, str(n), out])
                ru.append(os.wait4(pid, 0))
            self.assertEqual(os.waitstatus_to_exitcode(ru[1][1]), 0, d)
            px = array.array('H', open(out, 'rb').read())
            return [((p >> 11) << 3, ((p >> 5) & 63) << 2, (p & 31) << 3) for p in px], ru[1][2].ru_maxrss - ru[0][2].ru_maxrss
        cases = [('rgb', 'RGB', (3000, 2600), {}), ('rgba', 'RGBA', (2600, 3000), {}), ('pal', 'P', (2000, 1800), {}),
                 ('gray16', 'I;16', (1900, 1900), {}), ('gray', 'L', (2100, 1800), {})]
        for name, mode, (w, h), kw in cases:
            d = self.t + '/big-' + name
            os.makedirs(d)
            src = scene('RGB', w, h)
            if mode == 'P':
                im = src.convert('P', palette=Image.ADAPTIVE, colors=16)
            elif mode == 'I;16':                                  # 16-bit gray, full range
                im = src.convert('L').point(lambda v: v * 257, 'I')
            else:
                im = src.convert(mode)
            im.save(d + '/cover.png', **kw)
            b = open(d + '/cover.png', 'rb').read(29)
            self.assertEqual(b[24], {'I;16': 16, 'P': 4}.get(mode, 8), name)   # the bit depth under test
            ref_src = src.convert('L').convert('RGB') if mode in ('L', 'I;16') else Image.open(d + '/cover.png').convert('RGB')
            side = min(w, h)
            for n in (64, 196):
                got, rss = ours(d, n)
                ref = ref_src.crop(((w - side) // 2, (h - side) // 2, (w - side) // 2 + side, (h - side) // 2 + side)).resize((n, n), Image.BOX)
                err = [sum(abs(a - b) for a, b in zip(ref.getpixel((i % n, i // n)), got[i])) / 3 for i in range(n * n)]
                self.assertLess(sum(err) / len(err), 4, (name, n))   # RGB565 rounding + edge rows
            self.assertLess(rss, 4 * 1024, name)                # never the whole image (3000x2600 RGBA = 31 MB)
        good = open(self.t + '/big-rgb/cover.png', 'rb').read()  # damaged big PNGs: no art, no crash
        for name, data in (('cut', good[:len(good) // 2]), ('flip', good[:60] + bytes(b ^ 0x5A for b in good[60:4000]) + good[4000:]),
                           ('hdr', good[:16] + b'\xff\xff\xff\xff' + good[20:]), ('len', good[:33] + b'\x7f\xff\xff\xff' + good[37:])):
            d = self.t + '/bad-' + name
            os.makedirs(d)
            open(d + '/cover.png', 'wb').write(data)
            r = subprocess.run([*BIN, '--cover', d, '64', self.t + '/c.raw'], capture_output=True)
            self.assertIn(r.returncode, (0, 2), (name, r.stderr[-400:]))
        d = self.t + '/big-cmyk'                                 # Adobe CMYK (transform 0), 16 MP
        os.makedirs(d)
        scene('RGB', 4000, 4000).convert('CMYK').save(d + '/folder.jpg', quality=90)
        got, _ = ours(d, 64)
        for (x, y), want in (((16, 16), (230, 40, 30)), ((48, 16), (20, 160, 60)), ((16, 48), (30, 60, 220)), ((48, 48), (250, 250, 240))):
            self.assertTrue(all(abs(a - b) <= 24 for a, b in zip(got[y * 64 + x], want)), (x, y, got[y * 64 + x]))
        # a CMYK folder image is a print file (no ICC profile here, colours only roughly right): a track's embedded
        # art wins over it; any other folder image still wins over embedded art
        for img, want in (('cmyk', (0, 0, 248)), ('rgb', (232, 40, 24))):
            d = self.t + '/emb-' + img
            os.makedirs(d)
            write_wav(d + '/t.wav', 44100, 16, 2, 2000, 1)
            subprocess.run(['flac', '-s', '-f', d + '/t.wav', '-o', d + '/t.flac'], check=True)
            os.remove(d + '/t.wav')
            Image.new('RGB', (300, 300), (0, 0, 255)).save(self.t + '/blue.png')
            subprocess.run(['metaflac', '--import-picture-from=' + self.t + '/blue.png', d + '/t.flac'], check=True)
            pic = Image.new('RGB', (600, 600), (230, 40, 30))
            (pic.convert('CMYK') if img == 'cmyk' else pic).save(d + '/folder.jpg', quality=90)
            got, _ = ours(d, 64)
            self.assertTrue(all(abs(a - b) <= 16 for a, b in zip(got[32 * 64 + 32], want)), (img, got[32 * 64 + 32]))

    def test_cover_huge_image_file_skipped(self):
        """a 20 MB folder.jpg ran the unit (56 MB RAM) out of memory and the kernel killed the player: an image file
        over 10 MB is not loaded (the folder's first track's embedded art instead), and a JPEG under it costs about
        its own size, not twice (the file went to ffmpeg as a second copy)"""
        import resource
        from PIL import Image
        d = self.t + '/huge'
        os.makedirs(d)
        write_wav(d + '/t.wav', 44100, 16, 2, 2000, 1)
        subprocess.run(['flac', '-s', '-f', d + '/t.wav', '-o', d + '/t.flac'], check=True)
        os.remove(d + '/t.wav')
        Image.new('RGB', (300, 300), (0, 0, 255)).save(self.t + '/blue.png')
        subprocess.run(['metaflac', '--import-picture-from=' + self.t + '/blue.png', d + '/t.flac'], check=True)
        def jpeg(path, mb):                                   # a real JPEG padded to mb MB with COM segments
            Image.new('RGB', (1200, 1200), (255, 0, 0)).save(path, quality=90)
            b = open(path, 'rb').read()
            com = b''.join(b'\xff\xfe\xff\xff' + bytes(65533) for _ in range(mb * 16))
            open(path, 'wb').write(b[:2] + com + b[2:])
        def peak(src):                                        # peak RSS above an idle run, kB; returncode; centre pixel
            out = self.t + '/c.raw'
            code = []
            for s in ('/nonexist', src):
                pid = os.fork()
                if not pid:
                    os.execv(BIN[0], [*BIN, '--cover', s, '64', out])
                code.append(os.wait4(pid, 0))
            rc = os.waitstatus_to_exitcode(code[1][1])
            c = array.array('H', open(out, 'rb').read())[64 * 32 + 32] if rc == 0 else None
            return code[1][2].ru_maxrss - code[0][2].ru_maxrss, rc, c
        jpeg(d + '/folder.jpg', 20)
        grow, rc, c = peak(d)
        self.assertEqual(rc, 0)
        self.assertTrue(c & 31 > 20 and c >> 11 < 8, hex(c))  # blue: the track's embedded art
        self.assertLess(grow, 6 << 10, grow)                  # the 20 MB file never read
        os.remove(d + '/folder.jpg')
        jpeg(d + '/folder.jpg', 8)
        grow, rc, c = peak(d)
        self.assertEqual(rc, 0)
        self.assertTrue(c >> 11 > 20 and c & 31 < 8, hex(c))  # red: the folder image, 8 MB is under the cap
        self.assertLess(grow, 13 << 10, grow)                 # ~1x the file, was ~2x (16+ MB)

    @unittest.skipUnless(shutil.which('flac') and shutil.which('metaflac'), 'needs flac, metaflac')
    def test_cover_big_progressive_jpeg(self):
        """a progressive JPEG needs every coefficient of the whole image (ffmpeg's mjpegdec, lowres or not): a 3000 px
        progressive cover took the player from 7 to 38 MB on the DAP and the kernel killed it at each boot
        (2026-11-18). One over the 2.6 MP cap gives no picture (the folder: its track's embedded art); smaller
        progressive and big baseline JPEGs still decode"""
        from PIL import Image
        d = self.t + '/prog'
        os.makedirs(d)
        write_wav(d + '/t.wav', 44100, 16, 2, 2000, 1)
        subprocess.run(['flac', '-s', '-f', d + '/t.wav', '-o', d + '/t.flac'], check=True)
        os.remove(d + '/t.wav')
        Image.new('RGB', (300, 300), (0, 0, 255)).save(self.t + '/blue.png')
        subprocess.run(['metaflac', '--import-picture-from=' + self.t + '/blue.png', d + '/t.flac'], check=True)
        def peak(src):                                        # peak RSS above an idle run, kB; returncode; centre pixel
            out = self.t + '/p.raw'
            code = []
            for s in ('/nonexist', src):
                pid = os.fork()
                if not pid:
                    os.execv(BIN[0], [*BIN, '--cover', s, '64', out])
                code.append(os.wait4(pid, 0))
            rc = os.waitstatus_to_exitcode(code[1][1])
            c = array.array('H', open(out, 'rb').read())[64 * 32 + 32] if rc == 0 else None
            return code[1][2].ru_maxrss - code[0][2].ru_maxrss, rc, c
        red = lambda c: c >> 11 > 20 and c & 31 < 8
        Image.new('RGB', (3000, 3000), (255, 0, 0)).save(d + '/folder.jpg', progressive=True, quality=90)
        grow, rc, c = peak(d)
        self.assertEqual(rc, 0)
        self.assertTrue(c & 31 > 20 and c >> 11 < 8, hex(c))  # blue: the track's embedded art
        self.assertLess(grow, 6 << 10, grow)                  # was ~27 MB of coefficients (9 MP x 3 bytes)
        Image.new('RGB', (1200, 1200), (255, 0, 0)).save(d + '/folder.jpg', progressive=True, quality=90)
        grow, rc, c = peak(d)
        self.assertTrue(rc == 0 and red(c), hex(c or 0))       # under the cap: the folder image
        Image.new('RGB', (3000, 3000), (255, 0, 0)).save(d + '/folder.jpg', quality=90)
        grow, rc, c = peak(d)
        self.assertTrue(rc == 0 and red(c), hex(c or 0))       # baseline: decoded at 1/8, as before
        self.assertLess(grow, 6 << 10, grow)

    def test_cover_art_embedded_then_folder_image(self):
        from PIL import Image
        def img(path, rgb, size=(300, 200)):
            Image.new('RGB', size, rgb).save(path)
        def cover(src, n=16):
            out = self.t + '/cover.raw'
            r = subprocess.run([*BIN, '--cover', src, str(n), out])
            if r.returncode:
                return None
            px = array.array('H', open(out, 'rb').read())
            c = px[len(px) // 2]
            return (c >> 11) << 3, (c >> 5 & 63) << 2, (c & 31) << 3
        base = self.t + '/art'
        emb, fold, none = base + '/emb', base + '/fold', base + '/none'
        for d in (emb, fold, none):
            os.makedirs(d)
            write_wav(d + '/t.wav', 44100, 16, 2, 2000, 1)
            subprocess.run(['flac', '-s', '-f', d + '/t.wav', '-o', d + '/t.flac'], check=True)
            os.remove(d + '/t.wav')
        img(base + '/blue.png', (0, 0, 255))
        subprocess.run(['metaflac', '--import-picture-from=' + base + '/blue.png', emb + '/t.flac'], check=True)
        img(emb + '/folder.jpg', (255, 0, 0))                     # embedded wins over the folder image
        img(fold + '/Folder.JPG', (255, 0, 0))
        img(fold + '/front.png', (0, 255, 0))                     # folder.* outranks front.*
        def near(got, want):
            return got is not None and all(abs(a - b) < 24 for a, b in zip(got, want))
        self.assertTrue(near(cover(emb + '/t.flac'), (0, 0, 255)), cover(emb + '/t.flac'))
        self.assertTrue(near(cover(fold + '/t.flac'), (255, 0, 0)), cover(fold + '/t.flac'))
        self.assertTrue(near(cover(fold), (255, 0, 0)))
        self.assertTrue(near(cover(emb), (255, 0, 0)))            # folder row: image file first
        os.remove(emb + '/folder.jpg')
        self.assertTrue(near(cover(emb), (0, 0, 255)))            # no image file: first track's embedded art
        self.assertIsNone(cover(none + '/t.flac'))
        open(none + '/cover.jpg', 'wb').write(b'\xff\xd8junk')
        self.assertIsNone(cover(none))                            # broken image: no art, no crash
        img(none + '/cover.jpg', (0, 255, 0), (3000, 3000))
        self.assertTrue(near(cover(none), (0, 255, 0)))           # big JPEG: decoded at reduced scale
        os.remove(none + '/cover.jpg')
        img(none + '/back.jpg', (255, 0, 0))
        img(none + '/Moby - 18.png', (0, 0, 255), (1000, 1000))   # any image beats back/cd scans
        self.assertTrue(near(cover(none), (0, 0, 255)))
        img(none + '/a.png', (0, 255, 0), (1700, 1700))           # PNG over the stb cap (2.6 MP): read row by row
        self.assertTrue(near(cover(none), (0, 255, 0)))

    def test_album_cover_never_another_albums(self):
        """an album without art of its own shows none: a folder holding several albums gives each only its first
        track's embedded picture, not the folder image or another album's track (readdir order); a folder of one
        album keeps its image; one tag in two folders is one album (stock ALBUM_TABLE: PRIMARY KEY(album))"""
        from PIL import Image
        card = self.t + '/albart'
        def flac(path, album, pic=None):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            write_wav(path + '.wav', 44100, 16, 2, 4410, 1)
            tags = ['-T', 'ALBUM=' + album] if album else []
            subprocess.run(['flac', '-s', '-f', *tags, '-T', 'ARTIST=A', path + '.wav', '-o', path], check=True)
            os.remove(path + '.wav')
            if pic: subprocess.run(['metaflac', '--import-picture-from=' + pic, path], check=True)
        red = self.t + '/albart-red.png'
        Image.new('RGB', (300, 300), (255, 0, 0)).save(red)
        flac(card + '/Mixed/a.flac', 'Alpha', red)                        # its own embedded picture
        flac(card + '/Mixed/b.flac', 'Beta')                              # none: not the folder's, not Alpha's
        Image.new('RGB', (300, 300), (0, 255, 0)).save(card + '/Mixed/folder.jpg')
        flac(card + '/Own/c.flac', 'Gamma')                               # a folder of its own: its image
        Image.new('RGB', (300, 300), (0, 0, 255)).save(card + '/Own/cover.jpg')
        flac(card + '/Bare/d.flac', 'Delta')
        flac(card + '/Bare2/e.flac', 'Delta')                             # same tag, other folder: one album
        flac(card + '/Bare1/Delta/f.flac', None)                         # untagged, named by its folder: its own album
        self.run_ui('libwait\ntap 240 760\nlibtab Albums\nwait 2500\nexpect 5 albums\nlistart\nlistgo 4\nwait 1500\n'
                    'listart\nquit\n', roots=card)                     # two rows in view, then the third
        art = list({i: (t, c) for i, t, c in re.findall(r'^listart (\d+) (\S+) (\S+)$', self.ui_err, re.M)}.values())
        self.assertEqual([t for t, _ in art].count('Delta'), 2, art)
        art = dict(art)
        rgb = lambda c: (int(c, 16) >> 11, int(c, 16) >> 5 & 63, int(c, 16) & 31)
        self.assertEqual(sorted(art), ['Alpha', 'Beta', 'Delta', 'Gamma'])
        self.assertEqual((art['Beta'], art['Delta']), ('-', '-'))
        self.assertGreater(rgb(art['Alpha'])[0], 28); self.assertLess(rgb(art['Alpha'])[1], 8)    # red
        self.assertGreater(rgb(art['Gamma'])[2], 28); self.assertLess(rgb(art['Gamma'])[0], 4)    # blue
        out = subprocess.run([*BIN, '--libscan', card, self.t + '/albart.tsv'], capture_output=True, text=True).stdout
        sh = []
        for f in (l.split('\t') for l in out.splitlines()):
            if f[0] == 'album': sh.append((f[1], f[4], []))
            if f[0] == 'track': sh[-1][2].append(os.path.relpath(f[6], card))
        self.assertEqual(sorted(sh), [('Alpha', 'shared', ['Mixed/a.flac']), ('Beta', 'shared', ['Mixed/b.flac']),
                                      ('Delta', 'own', ['Bare/d.flac', 'Bare2/e.flac']),
                                      ('Delta', 'own', ['Bare1/Delta/f.flac']), ('Gamma', 'own', ['Own/c.flac'])])

    def test_settings_tabs_show_one_panel(self):
        # a control on a hidden tab can't be found (tapt fails -> exit 3); after its tab is opened it can
        self.run_ui('wait 300\ntapt Settings\nwait 300\ntapt Brightness\nquit\n', expect=3)
        self.run_ui('wait 300\ntapt Settings\nwait 300\ntapt System\nwait 300\ntapt Display\nwait 200\ntapt Brightness\nwait 100\n'
                    'back\ntapt MSEB\nwait 300\ntapt Bass extension\nwait 100\nback\ntapt EQ\nwait 300\ntapt 31 Hz\nquit\n')

    def test_mockup_pages_chips_rows_tabs(self):
        """the owner's mockup pages: a chip picks (Frost fill) and its card head shows the full name; the line-out
        question's Cancel puts the old port back, and a tap on the port already chosen asks nothing; a library-tab
        check chip shows its mark and the count; a setting row shows its value and follows a pick; the sub-tab shown
        is kept across a rebuild (the language changed and back)"""
        go = 'wait 300\ntapt Settings\nwait 300\ntapt Output\nwait 300\n'
        self.run_ui(go + 'tapt 3.5 mm PO\nwait 300\nchosen 3.5 mm PO\nexpect 3.5 mm headphone\ntapt 3.5 mm LO\nwait 300\nexpect Line out runs\n'
                    'expect 3.5 mm line out\ntapt Cancel\nwait 300\nchosen 3.5 mm PO\nchosen 3.5 mm LO\n'
                    'expect 3.5 mm headphone\nexpectno 3.5 mm line out\nstate port\n'
                    'tapt 3.5 mm LO\nwait 300\ntapt Switch\nwait 300\nchosen 3.5 mm LO\nstate port\n'
                    'tapt 3.5 mm LO\nwait 300\nexpectno Line out runs\nquit\n')
        self.assertEqual(re.findall(r'chosen 3.5 mm \w+=\d', self.ui_err),
                         ['chosen 3.5 mm PO=1', 'chosen 3.5 mm PO=1', 'chosen 3.5 mm LO=0', 'chosen 3.5 mm LO=1'])
        self.assertEqual(re.findall(r'state port=\d', self.ui_err), ['state port=0', 'state port=1'])
        self.run_ui('wait 300\ntapt Settings\nwait 300\ntapt Music mode\nwait 300\nexpect 7 / 7\ntapt Genres\n'
                    'wait 200\nexpect 6 / 7\nstate lib_genres\nquit\n', state={k: 1 for k in (
                        'lib_files', 'lib_albums', 'lib_artists', 'lib_genres', 'lib_songs', 'lib_aartists', 'lib_formats')})
        self.assertIn('state lib_genres=0', self.ui_err)
        self.run_ui('wait 300\ntapt Settings\nwait 300\ntapt Play\nwait 300\nexpect Gapless\ntapt Vol & DSD\n'
                    'wait 200\nexpectno Gapless\ntapt Last used\nwait 300\ntapt 30\nwait 300\nexpect 30\n'
                    'expectno Last used\nstate vol_boot\nback\nwait 300\ntapt System\nwait 300\ntapt Display\n'
                    'wait 200\ntapt English\nwait 300\ntapt Deutsch\nwait 600\ntapt Deutsch\nwait 300\ntapt English\nwait 600\nback\nwait 300\ntapt Play\nwait 300\n'
                    'expect Maximum volume\nexpectno Gapless\nquit\n')

    def test_albums_tab_grid_two_covers_a_row(self):
        """Albums tab: a grid of glass tiles, two a row, each with its cover 10 px in and the album and artist under it;
        pressing greys that tile only. Album lists inside an artist keep 56 px rows"""
        from PIL import Image
        card = self.t + '/grid'
        cols = [(0, 200, 0), (0, 200, 0), (0, 200, 0)]
        for k in range(3):
            d = f'{card}/Alb {k}'
            os.makedirs(d, exist_ok=True)
            ff('-f', 'lavfi', '-i', 'sine=frequency=440:duration=2', '-ar', '44100', '-metadata', f'album=Alb {k}',
               '-metadata', 'artist=Band', '-metadata', 'title=t', d + '/01.flac')
            Image.new('RGB', (300, 300), cols[k]).save(d + '/cover.jpg')
        root = self.run_ui('libwait\ntap 240 760\nlibtab Albums\nwait 1500\nlistinfo\nshot a\nhold Alb 1\nwait 200\nshot b\n'
                           'release\nwait 300\naudit\nquit\n', roots=card)
        m = re.search(r'listinfo n=3 objs=\d+ bound=3 h=(\d+) cols=2 tw=(\d+)', self.ui_err)
        self.assertTrue(m, self.ui_err[-800:])
        h, tw = int(m.group(1)), int(m.group(2))
        self.assertEqual(tw, (480 - 32 - 12) // 2, self.ui_err[-300:])  # three albums: no letter index; the page's
        cs = tw - 20                                                      # 16 px margins, 12 between; the cover
        img = lambda n: Image.open(root + f'/shots/{n}.png').convert('RGB')
        a, b = img('a'), img('b')
        green = lambda p: p[1] > 150 and p[0] < 80 and p[2] < 80
        def runs(line):
            out, i = [], 0
            while i < len(line):
                if line[i]:
                    j = i
                    while j < len(line) and line[j]: j += 1
                    out.append((i, j - i)); i = j
                i += 1
            return out
        col = runs([green(a.getpixel((27 + cs // 2, y))) for y in range(800)])       # down the left column
        self.assertEqual(len(col), 2, col); self.assertEqual(col[0][1], cs)        # rows 1 and 2 (album 0, 2)
        self.assertGreater(col[1][1], cs // 2)
        self.assertEqual(col[1][0] - col[0][0], h)
        y0 = col[0][0] + cs // 2
        self.assertEqual(runs([green(a.getpixel((x, y0))) for x in range(480)]), [(27, cs), (39 + tw, cs)])   # two a row,
                                                                                     # 10 px in from the tile's edge
        under = col[0][0] + cs + 6                                                   # the album name under the cover
        self.assertTrue(any(sum(a.getpixel((x, y))) > 600 for x in range(27, 27 + cs) for y in range(under, under + 26)))
        # pressed: tile 1 (right) greys under its text; tile 0 (left) keeps the card colour
        yt = under + 30
        self.assertNotEqual(b.getpixel((28 + 2 * tw - 4, yt)), b.getpixel((16 + tw - 4, yt)))
        self.assertEqual(a.getpixel((28 + 2 * tw - 4, yt)), a.getpixel((16 + tw - 4, yt)))
        self.assertNotIn('problems', ''.join(l for l in self.ui_err.splitlines() if ' 0 problems' not in l))
        # an artist's albums: rows with 56 px covers, not the grid
        root = self.run_ui('libwait\ntap 240 760\nlibtab Artists\nwait 300\ntapt Band\nwait 1500\nlistinfo\nshot c\nquit\n',
                           roots=card)
        self.assertIn('listinfo n=3 objs=', self.ui_err); self.assertIn('cols=1', self.ui_err)
        c = Image.open(root + '/shots/c.png').convert('RGB')
        col = runs([green(c.getpixel((40, y))) for y in range(800)])
        self.assertEqual([n for _, n in col], [56, 56, 56], col)
        self.assertEqual(runs([green(c.getpixel((x, col[0][0] + 28))) for x in range(240)]), [(29, 56)])   # in the card

    def test_cover_cache_is_bounded(self):
        """grid covers are ~75 KB each: the cache (on the card, <root>/.rs2art) stays under its cap (least recently
        used go first)"""
        card = self.t + '/many'
        self._albums(card)
        tw = (480 - 32 - 12) // 2                                          # one initial: no letter index
        cs = tw - 20                                                       # a tile's cover: 10 px in
        cap = 3 * cs * cs * 2 + 100                                       # room for three covers
        root = self.run_ui('libwait\ntap 240 760\nlibtab Albums\nwait 1500\nlistinfo\n' +
                           ''.join(f'listgo {i}\nwait 800\n' for i in range(0, 14, 2)) + 'quit\n',
                           roots=card, env_extra={'RS2_ART_MAX': str(cap)})
        self.assertIn(f'tw={tw}', self.ui_err)
        art = card + '/.rs2art'
        self.assertFalse(os.path.exists(root + '/data/rs2art'))          # a card's covers stay off /data
        files = [os.path.join(art, f) for f in os.listdir(art)]
        big = [f for f in files if f.endswith(f'-{cs}.565')]
        self.assertTrue(big)
        self.assertLessEqual(sum(os.path.getsize(f) for f in files), cap)
        # the cap is what the files take on the card (512 KB clusters on the 1 TB card), not their bytes
        self.assertLessEqual(sum(os.stat(f).st_blocks * 512 for f in files), cap)
        self.assertLess(len(big), 14)                                      # the old ones went
        newest = max(big, key=os.path.getmtime)
        self.assertEqual(os.path.getsize(newest), cs * cs * 2)

    @unittest.skipUnless(shutil.which('flac'), 'needs flac')
    def test_album_page_folder_headers(self):
        """an album from several folders (CD1 / CD2 without disc tags, Chapter 1 / 2, files beside a Bonus folder): its
        page has a header per folder (the name below their common parent, the track count), the folders one after
        another (they interleaved by track number); a header plays its folder, a track row its own track. One folder:
        no headers (CFW addition: stock lists an album by disc and track)"""
        card = self.t + '/hdrlib'
        def song(path, album, title, track):
            d = os.path.dirname(path)
            os.makedirs(d, exist_ok=True)
            write_wav(d + '/x.wav', 44100, 16, 2, 44100 * 3, track)
            subprocess.run(['flac', '-s', '-f', f'--tag=ALBUM={album}', '--tag=ARTIST=Band', f'--tag=TITLE={title}',
                            f'--tag=TRACKNUMBER={track}', d + '/x.wav', '-o', path], check=True)
            os.remove(d + '/x.wav')
        for disc in ('CD1', 'CD2'):
            for n in (1, 2): song(f'{card}/Big/{disc}/{n:02d}.flac', 'Big', f'{disc[-1]}-{n}', n)
        for ch in ('Chapter 2', 'Chapter 10'):                                    # natural order: 2 before 10
            song(f'{card}/Bible/{ch}/01.flac', 'Bible', f'{ch} song', 1)
        song(f'{card}/Mixed/01.flac', 'Mixed', 'Main', 1)
        song(f'{card}/Mixed/Bonus/01.flac', 'Mixed', 'Extra', 1)
        song(f'{card}/Solo/01.flac', 'Solo', 'Only', 1)
        for night in ('Night 1', 'Night 2'): song(f'{card}/Live/{night}/Set A/01.flac', 'Live', night, 1)
        page = lambda album, more='', go=0: (f'libwait\nlibtab Albums\nwait 400\nlistgo {go}\nwait 300\ntapt {album}\n'
                                             f'wait 400\nlistrows\n{more}quit\n')   # go: the tile's row in view
        rows = lambda: [re.sub(r'\|Added \d{4}-\d\d-\d\d$', '|+', x)           # a track: its date added ("+")
                        for x in re.findall(r'^row (.*)$', self.ui_err, re.M)]
        r = self.run_ui(page('Big'), roots=card)
        self.assertEqual(rows(), ['CD1|2 tracks', '01  1-1|+', '02  1-2|+', 'CD2|2 tracks', '01  2-1|+', '02  2-2|+'])
        self.run_ui(page('Bible'), roots=card, root=r)
        self.assertEqual(rows(), ['Chapter 2|1 track', '01  Chapter 2 song|+', 'Chapter 10|1 track',
                                  '01  Chapter 10 song|+'])
        self.run_ui(page('Mixed'), roots=card, root=r)
        self.assertEqual(rows(), ['Mixed|1 track', '01  Main|+', 'Bonus|1 track', '01  Extra|+'])   # its own folder: its name
        self.run_ui(page('Live'), roots=card, root=r)
        self.assertEqual(rows(), ['Night 1/Set A|1 track', '01  Night 1|+', 'Night 2/Set A|1 track', '01  Night 2|+'])
        self.run_ui(page('Solo', go=4), roots=card, root=r)
        self.assertEqual(rows(), ['01  Only|+'])                                   # one folder: as before
        play = lambda tap: self.run_ui(page('Big', f'tapt {tap}\nwait 300\nnowpath\nkey 163\nwait 300\nnowpath\n'),
                                       roots=card, root=r, state={'resume': 0}, env_extra=RT)
        np = lambda: [os.path.relpath(p, card) for p in re.findall(r'^nowpath (.*)$', self.ui_err, re.M)]
        play('2-1')
        self.assertEqual(np(), ['Big/CD2/01.flac', 'Big/CD2/02.flac'])              # a track: itself, then the next in order
        play('CD2')
        self.assertEqual(np(), ['Big/CD2/01.flac', 'Big/CD2/02.flac'])              # a header: its folder from the start
        play('1-2')
        self.assertEqual(np(), ['Big/CD1/02.flac', 'Big/CD2/01.flac'])              # past a header to the next folder

    @unittest.skipUnless(os.path.exists(os.path.join(HERE, 'out', 'rs2player-mipsel')), 'needs the MIPS build')
    def test_player_size_budget(self):
        """the DAP's /data (36 MB, ~6 MB free) holds the player and its .prev backup: unused code stays out (gc-sections,
        lv_conf's unused widgets off, ffmpeg in sections). 4.2 MB before; budget 3.8 MB leaves room to grow"""
        self.assertLess(os.path.getsize(os.path.join(HERE, 'out', 'rs2player-mipsel')), 3_800_000)

    @unittest.skipUnless(shutil.which('flac'), 'needs flac')
    def test_library_sort_by_date_added(self):
        """CFW addition with stock's words (order_by.ini): Albums, Artists, Genres and Songs each sort Alphabetical (the
        default), Date added ascending or descending; date = the file's mtime, a group's = its newest track's, ties
        alphabetical; the choice is kept per list; Songs play in the order shown; a date order's index is by year
        (stock has none for dates); no sort control inside an artist"""
        card = self.t + '/sortlib'
        when = {}
        for album, artist, genre, title, mtime in (('Bravo', 'Zed', 'Jazz', 'Kilo', 1000000000),
                                                   ('Alpha', 'Yan', 'Rock', 'Lima', 1700000000),
                                                   ('Charlie', 'Xia', 'Blues', 'Mike', 1500000000),
                                                   ('Delta', 'Xia', 'Jazz', 'Oscar', 1800000000),     # Xia, Jazz: their
                                                   ('Delta', 'Xia', 'Jazz', 'Papa', 1800000000)):     # newest; a tie
            d = f'{card}/{album}'
            os.makedirs(d, exist_ok=True)
            f = f'{d}/{title}.flac'
            write_wav(d + '/t.wav', 44100, 16, 2, 44100, 1)
            subprocess.run(['flac', '-s', '-f', f'--tag=ALBUM={album}', f'--tag=ARTIST={artist}', f'--tag=GENRE={genre}',
                            f'--tag=TITLE={title}', d + '/t.wav', '-o', f], check=True)
            os.remove(d + '/t.wav')
            os.utime(f, (mtime, mtime))
            when[title] = f
        rows = lambda: [r.split('|')[0] for r in re.findall(r'^row (.*)$', self.ui_err, re.M)]
        letters = lambda: re.search(r'^idxgeo -?\d+ -?\d+ -?\d+ ?(.*)$', self.ui_err, re.M).group(1)
        def lists(tab, pick=None):
            sc = f'libwait\nlibtab {tab}\nwait 400\n'
            if pick: sc += f'tapt A\u2013Z\nwait 300\ntapt {pick}\nwait 400\n'
            return sc + 'listrows\nidxgeo\nquit\n'
        want = {'Albums': (['Alpha', 'Bravo', 'Charlie', 'Delta'], ['Bravo', 'Charlie', 'Alpha', 'Delta'],
                           ['Delta', 'Alpha', 'Charlie', 'Bravo']),
                'Artists': (['Xia', 'Yan', 'Zed'], ['Zed', 'Yan', 'Xia'], ['Xia', 'Yan', 'Zed']),
                'Genres': (['Blues', 'Jazz', 'Rock'], ['Blues', 'Rock', 'Jazz'], ['Jazz', 'Rock', 'Blues'])}
        year = {'Kilo': '2001', 'Mike': '2017', 'Lima': '2023', 'Oscar': '2027', 'Papa': '2027'}   # UTC: the container's
        yr = {'Bravo': '2001', 'Charlie': '2017', 'Alpha': '2023', 'Delta': '2027', 'Zed': '2001', 'Yan': '2023',
              'Xia': '2027', 'Jazz': '2027', 'Rock': '2023', 'Blues': '2017'}
        years = lambda names: ''.join(dict.fromkeys(yr.get(x) or year[x] for x in names))   # each year once, in order
        for tab, (az, up, down) in want.items():
            r = self.run_ui(lists(tab), roots=card)
            self.assertEqual(rows(), az, tab)                                 # default: as before
            self.assertEqual(letters(), ''.join(x[0] for x in az), tab)      # with its letter index
            self.run_ui(lists(tab, 'Date added (ascending)'), roots=card, root=r)
            self.assertEqual(rows(), up, tab)
            self.assertEqual(letters(), years(up), tab)                       # a date order: its years
            self.run_ui(f'libwait\nlibtab {tab}\nwait 400\nlistrows\nstate {self.SORT[tab]}\nquit\n', roots=card, root=r)
            self.assertEqual(rows(), up, tab)                                 # kept
            self.assertIn(f'state {self.SORT[tab]}=1', self.ui_err)
            self.run_ui(f'libwait\nlibtab {tab}\nwait 400\ntapt \uf077\nwait 300\n'
                        'tapt Date added (descending)\nwait 400\nlistrows\nquit\n', roots=card, root=r)
            self.assertEqual(rows(), down, tab)
        r = self.run_ui(lists('Songs', 'Date added (descending)'), roots=card)
        self.assertEqual([x for x in rows() if x in when], ['Oscar', 'Papa', 'Lima', 'Mike', 'Kilo'])   # tie: A-Z
        self.assertEqual(letters(), '2027202320172001')                       # newest year first
        self.run_ui('libwait\nlibtab Songs\nwait 400\ntapt \uf078\nwait 300\n'
                    'tapt Date added (ascending)\nwait 400\nlistrows\nquit\n', roots=card, root=r)
        self.assertEqual([x for x in rows() if x in when], ['Kilo', 'Mike', 'Lima', 'Oscar', 'Papa'])
        self.run_ui('libwait\nlibtab Songs\nwait 400\ntapt Mike\nwait 300\nnowpath\nkey 163\nwait 300\nnowpath\nquit\n',
                    roots=card, root=r, env_extra=RT)   # real time: 1 s tracks don't run on by themselves
        self.assertEqual(re.findall(r'^nowpath (.*)$', self.ui_err, re.M), [when['Mike'], when['Lima']])   # plays as shown
        self.run_ui('libwait\nlibtab Albums\nwait 400\nlistrows\nquit\n', roots=card, root=r,
                    state={'resume': 0, 'sort_songs': 1})
        self.assertEqual(rows(), want['Albums'][0])                           # Songs by date, Albums its own: A-Z
        # worked out once per library and choice: visits reuse it, a rescan (a new library) works it out again
        self.run_ui('libwait\nlibtab Songs\nwait 300\nlibtab Albums\nwait 300\nlibtab Songs\nwait 300\n'
                    'tapt Settings\nwait 300\ntapt Music mode\nwait 300\ntapt Rescan library\nwait 300\nlibwait\n'
                    'tapt Library\nwait 300\nlistrows\nquit\n', roots=card, root=r, state={'resume': 0, 'sort_songs': 1})
        self.assertEqual(len(re.findall(r'by date: lib_songs,', self.ui_err)), 2, self.ui_err[-1500:])
        r = self.run_ui(lists('Artists', 'Date added (ascending)'), roots=card)
        self.run_ui('libwait\nlibtab Artists\nwait 400\ntapt Zed\nwait 400\nexpectno \uf077\n'
                    'listrows\nquit\n', roots=card, root=r)
        self.assertEqual(rows(), ['Bravo'])                                   # inside an artist: no control

    SORT = {'Albums': 'sort_albums', 'Artists': 'sort_artists', 'Genres': 'sort_genres', 'Songs': 'sort_songs'}

    def test_worker_ended_by_the_kernel_starts_again(self):
        """the DAP's kernel ended the cover worker inside stat() (a BUG in putname, 2026-12-03) and the player ran on
        with no covers. A worker ended so is noticed and started again; the kernel log is saved (failalloc.c:
        RS2_FAIL_PATH ends the named thread when it stats or opens a matching path)"""
        global BIN
        fb = failalloc_bin()
        card = self.t + '/kdie'
        self._albums(card, 4)
        sd = {'usr/data/sdboot/.keep': ''}
        old = BIN
        BIN = [fb]
        try:                                                              # the cover worker, on Alb 01's folder
            r = self.run_ui('libwait\ntap 240 760\nlibtab Albums\nwait 3000\nlistart\nquit\n', roots=card, files=sd,
                            env_extra={'RS2_FAIL_PATH': '/Alb 01', 'RS2_FAIL_THREAD': 'rs2-cover'})
            self.assertIn('failalloc: thread ends at', self.ui_err)
            self.assertIn('cover worker thread', self.ui_err)
            art = dict(re.findall(r'^listart \d+ (.+) (\S+)$', self.ui_err, re.M))
            self.assertEqual(sorted(art), ['Alb 00', 'Alb 01', 'Alb 02', 'Alb 03'])
            self.assertEqual(art['Alb 01'], '-')                          # its job: no art
            self.assertTrue(all(art[k] != '-' for k in ('Alb 00', 'Alb 02', 'Alb 03')), art)   # the rest still come
            self.assertTrue(open(r + '/usr/data/sdboot/kernel.log').read().startswith('rs2player: cover worker thread'))
            sc = (f'wait 300\ntapt {card}\nwait 300\ntapt Alb 00\nwait 300\ntapt 01 t\nwait 2000\nnpart\ntapt Library\n'
                  'wait 500\ntap 20 76\nwait 500\ntapt Alb 01\nwait 300\ntapt 01 t\nwait 2000\nnpart\nnowpath\nquit\n')
            self.run_ui(sc, roots=card, env_extra={'RS2_FAIL_PATH': '/Alb 01', 'RS2_FAIL_THREAD': 'rs2-cover'})    # Playing: Alb 00, then Alb 01's art
            self.assertIn('nowpath ' + card + '/Alb 01/01 t.wav', self.ui_err)
            a, b = (g['rgb'] for g in self.npart())                       # its job ended with the worker: no art,
            self.assertNotEqual(a, b)                                     # not Alb 00's left on Alb 01
            self.run_ui('libwait\nexpectno Scanning\ntapt Settings\nwait 300\ntapt Music mode\nwait 300\n'   # the library
                        'tapt Rescan library\nwait 300\nexpect Card error: restart the DAP to rescan or share the cards.\n'
                        'wait 1000\nquit\n', roots=card, files=sd,                                     # scan, on Alb 03
                        env_extra={'RS2_FAIL_PATH': 'Alb 03', 'RS2_FAIL_THREAD': 'rs2-scan'}, state={'lib_tab': 1})
            self.assertEqual(self.ui_err.count('library scan thread'), 1, self.ui_err[-800:])   # libwait ended: no
            # "Scanning" for ever, the shown library stays (none here: a new root). No second scan: it would die at the
            # same folder and leak again; Rescan says to restart
        finally:
            BIN = old

    def test_worker_ended_again_and_again_frees_its_stack(self):
        """every cover the worker opens ends it (failalloc.c, as the DAP's kernel did once): each one ended is joined,
        so its stack (8 MB of address space) goes back, and covers keep coming for as long as the player runs"""
        global BIN
        fb = failalloc_bin()
        card = self.t + '/kdie2'
        self._albums(card, 14)
        old = BIN
        BIN = [fb]
        try:
            self.run_ui('libwait\nmem\ntap 240 760\nlibtab Albums\nwait 4000\nlistart\nmem\nquit\n', roots=card,
                        env_extra={'RS2_FAIL_PATH': '/Alb ', 'RS2_FAIL_THREAD': 'rs2-cover'})
            ended = self.ui_err.count('cover worker thread')
            self.assertGreaterEqual(ended, 8, self.ui_err[-800:])          # one worker per album seen
            vs = [int(re.search(r'VmSize:\s+(\d+)', l).group(1)) for l in self.lines_of('mem')]
            self.assertLess(vs[-1] - vs[0], 32 * 1024, (ended, vs))        # not 8 MB a worker
        finally:
            BIN = old

    def test_usb_drive_card_held_by_an_ended_scan_says_restart(self):
        """a scan the kernel ended leaves its folders open on the card: the card can't be let go until the player
        restarts, and the USB drive says so instead of 'try again in a moment'"""
        global BIN
        env = self.ud_setup()
        open(self.ud['base'] + '/rc', 'w').write('4\n')                 # the umount fails: busy
        self.ud_set('configured')
        env.update({'RS2_FAIL_PATH': '/Artist/One', 'RS2_FAIL_THREAD': 'rs2-scan'})
        old = BIN
        BIN = [failalloc_bin()]
        try:
            sysp = 'libwait\nwait 300\ntapt Settings\nwait 300\ntapt System\nwait 300\n'
            self.run_ui(sysp + 'tapt Use as USB drive\nwait 4000\nexpect Card error: restart the DAP to rescan or share '
                        'the cards.\nexpectno is in use\nquit\n', roots=self.ud['tf1'], env_extra=env, state={'lib_tab': 1})
            self.assertIn('library scan thread', self.ui_err)
            self.assertEqual(self.ud_log(), ['on', 'on', 'on'])
        finally:
            BIN = old

    def out_of_memory(self, part):
        """a failed allocation in the library scan (part 0), the strings load (1), the library's date order (2) or the
        cover cache trim (3) is survived: each call site there fails in turn (failalloc.c), and the run ends normally.
        One test per part (test_out_of_memory_keeps_going_N): they spread over the workers"""
        global BIN
        fb = failalloc_bin()
        if part == 0:
            lib = self.t + '/oom'
            os.makedirs(lib + '/many'); os.makedirs(lib + '/cue')
            for i in range(70):                                               # past the first 64 names: the list grows
                open(f'{lib}/many/{i:02d} x.flac', 'w').close()
            sine_wav(lib + '/cue/album.wav', 44100, 440, 2)
            self.make_cue(lib + '/cue', 'album.wav')
            scan = lambda env: subprocess.run([fb, '--libscan', lib, self.t + '/oom.tsv'], capture_output=True, text=True,
                                              env=dict(os.environ, **env))
            sites = fail_sites(scan({'RS2_FAIL_TRACE': '1'}).stderr, lambda f, l: 'library.c:' in l)
            self.assertGreaterEqual(len(sites), 12, sites)                    # every allocation the scanner makes
            for s, n in sites.items():
                for k in range(1, n + 1):
                    p = scan({'RS2_FAIL_SITE': s, 'RS2_FAIL_NTH': str(k)})
                    self.assertIn(p.returncode, (0, 1), f'{s} call {k}: {p.stderr[-300:]}')   # 1: "out of memory", no crash
                    self.assertIn('failalloc: failing', p.stderr)
            return
        old = BIN
        BIN = [fb]
        try:
            if part == 1:
                lang = {'usr/share/rs2player/lang.tsv': open(os.path.join(HERE, 'lang.tsv'), encoding='utf-8').read()}
                self.run_ui('wait 300\nquit\n', state={'lang': 0}, files=lang, env_extra={'RS2_FAIL_TRACE': '1'})
                self.assertRegex(self.ui_err, r'language \S+, [1-9]\d+ strings')            # the table was read
                sites = fail_sites(self.ui_err, lambda f, l: f == 'lang_load')
                self.assertGreaterEqual(len(sites), 3, sites)                 # the table, the two strings
                for s, n in sites.items():
                    for k in sorted({1, n}):
                        self.run_ui('wait 300\nquit\n', state={'lang': 0}, files=lang,
                                    env_extra={'RS2_FAIL_SITE': s, 'RS2_FAIL_NTH': str(k)})
                        self.assertIn('failalloc: failing', self.ui_err)
            if part == 2:
                card = self.t + '/oomsort'                                    # the library sorted by date
                self._albums(card, 3)
                sc = 'libwait\nlibtab Albums\nwait 300\nlibtab Songs\nwait 300\nlistrows\nquit\n'
                st = {'sort_albums': 2, 'sort_songs': 1}
                self.run_ui(sc, roots=card, state=st, env_extra={'RS2_FAIL_TRACE': '1'})
                sites = fail_sites(self.ui_err, lambda f, l: f == 'date_order')
                self.assertGreaterEqual(len(sites), 3, sites)                 # the order, the dates, the dates in order
                for s, n in sites.items():
                    for k in sorted({1, n}):
                        self.run_ui(sc, roots=card, state=st, env_extra={'RS2_FAIL_SITE': s, 'RS2_FAIL_NTH': str(k)})
                        self.assertIn('failalloc: failing', self.ui_err)
                        self.assertEqual(len(re.findall(r'^row ', self.ui_err, re.M)), 6)   # all there, A-Z at worst
            if part == 3:
                card = self.t + '/oomart'
                self._albums(card, 4)
                os.makedirs(card + '/.rs2art')
                for i in range(3): open(f'{card}/.rs2art/old{i}.565', 'wb').write(b'\0' * 100)
                sc = 'libwait\ntap 240 760\nlibtab Albums\nwait 3000\nquit\n'
                r = self.run_ui(sc, roots=card, env_extra={'RS2_FAIL_TRACE': '1', 'RS2_ART_MAX': '1000000'})
                sites = fail_sites(self.ui_err, lambda f, l: f == 'cache_trim')
                self.assertEqual(len(sites), 1, sites)                        # the file list
                s, n = next(iter(sites.items()))
                for k in sorted({1, n}):
                    shutil.rmtree(card + '/.rs2art')                          # as before the trace: three old files
                    os.makedirs(card + '/.rs2art')
                    for i in range(3): open(f'{card}/.rs2art/old{i}.565', 'wb').write(b'\0' * 100)
                    self.run_ui(sc, roots=card, env_extra={'RS2_FAIL_SITE': s, 'RS2_FAIL_NTH': str(k), 'RS2_ART_MAX': '1000000'})
                    self.assertIn('failalloc: failing', self.ui_err)
        finally:
            BIN = old

    def out_of_memory_in_the_ui(self, run):
        """a failed allocation on the UI thread (a folder's list, playing a folder / an album / the songs list,
        lyrics, the next folder, the favourites) is survived: each call site there fails in turn, the run ends
        normally. One test per run (test_out_of_memory_in_the_ui_keeps_going_N): they spread over the workers"""
        global BIN
        fb = failalloc_bin()
        root, lib = self.t + '/oomui', self.t + '/oomlib'
        if not os.path.isdir(root):                                      # a worker's runs share it
            for i in range(300): os.makedirs(f'{root}/many/d{i:03d}')    # past the first 256 names: the list grows
            os.makedirs(root + '/A'); os.makedirs(root + '/B')
            sine_wav(root + '/A/song.wav', 44100, 440, 1)
            open(root + '/A/song.lrc', 'w').write(''.join(f'[00:00.{i:02d}]line {i}\n' for i in range(70)))
            sine_wav(root + '/B/next.wav', 44100, 440, 1)
            os.makedirs(root + '/C'); sine_wav(root + '/C/album.wav', 44100, 440, 2); self.make_cue(root + '/C', 'album.wav')
        if not os.path.isdir(lib): self._albums(lib, 2)
        favs = {'data/rs2fav.tsv': ''.join(f'{root}/x{i}.wav\n' for i in range(70))}   # past 64: the list grows
        runs = [  # script, roots, state, the functions whose sites fail, how many sites at least
            (f'wait 300\ntapt {root}\nwait 300\ntapt many\nwait 300\nquit\n', root, {},
             {'lib_build_files_at', 'files_dir', 'pl_add'}, 5),
            (f'wait 300\ntapt {root}\nwait 300\ntapt C\nwait 300\ntapt album.cue\nwait 300\ntapt Two\nwait 300\nquit\n',
             root, {}, {'lib_build_files_at', 'files_cards', 'files_cue', 'play_folder'}, 3),
            (f'wait 300\ntapt {root}\nwait 300\ntapt A\nwait 300\ntapt song\nwait 2500\nnowpath\nquit\n', root,
             {'file_skip': 1, 'lyrics': 1}, {'play_folder', 'lyrics_parse', 'subdirs'}, 4),
            ('libwait\nlibtab Albums\nwait 300\ntapt Alb 00\nwait 300\ntapt 01 t\nwait 300\nnowpath\nquit\n', lib, {},
             {'lib_play_ctx'}, 1),
            ('libwait\nlibtab Songs\nwait 300\ntapt 01 t\nwait 300\nnowpath\nquit\n', lib, {}, {'lib_play_songs'}, 1)]
        old = BIN
        BIN = [fb]
        try:
            for sc, roots, st, fns, least in runs[run:run + 1]:
                self.run_ui(sc, roots=roots, state=st, files=favs, env_extra={'RS2_FAIL_TRACE': '1'})
                sites = fail_sites(self.ui_err, lambda f, l: f in fns)
                self.assertGreaterEqual(len(sites), least, (fns, sites))
                for s, n in sites.items():
                    for k in sorted({1, n}):
                        self.run_ui(sc, roots=roots, state=st, files=favs, expect=(0, 3),   # 3: a list left short
                                    env_extra={'RS2_FAIL_SITE': s, 'RS2_FAIL_NTH': str(k)})
                        self.assertIn('failalloc: failing', self.ui_err)
        finally:
            BIN = old

    def test_out_of_memory_for_the_tapped_file_plays_nothing_else(self):
        """play_folder: the tapped file's path fails to allocate -> nothing plays (the next file took its index and
        played instead: audit 2026-12-30)"""
        global BIN
        fb = failalloc_bin()
        root = self.t + '/oomtap'
        os.makedirs(root + '/D')
        for n in ('qone', 'qtwo', 'qthree'): sine_wav(f'{root}/D/{n}.wav', 44100, 440, 5)   # still on it
        sc = f'wait 300\ntapt {root}\nwait 300\ntapt D\nwait 300\ntapt qtwo\nwait 500\nnowpath\nquit\n'
        old = BIN
        BIN = [fb]
        try:
            self.run_ui(sc, roots=root, env_extra={'RS2_FAIL_TRACE': '1'})
            self.assertIn(f'nowpath {root}/D/qtwo.wav', self.ui_err)
            per_file = [s for s, n in fail_sites(self.ui_err, lambda f, l: f == 'play_folder').items() if n == 3]
            self.assertEqual(len(per_file), 1)
            nth = str(sorted(('qone', 'qtwo', 'qthree')).index('qtwo') + 1)    # the list is sorted: qtwo's call
            self.run_ui(sc, roots=root, env_extra={'RS2_FAIL_SITE': per_file[0], 'RS2_FAIL_NTH': nth})
            self.assertIn('failalloc: failing', self.ui_err)
            self.assertEqual(re.search(r'^nowpath.*$', self.ui_err, re.M).group(0).strip(), 'nowpath')   # nothing
        finally:
            BIN = old

    def test_grid_covers_prefetched(self):
        """the Albums grid: covers of albums not yet scrolled to are decoded into the card's cache meanwhile, so
        scrolling reads them; the library scan does not pick up the cache folder"""
        card = self.t + '/pf'
        self._albums(card)
        tw = (480 - 32 - 12) // 2
        cs = tw - 20                                                      # prefetched at the size the tiles ask for
        self.run_ui('libwait\ntap 240 760\nlibtab Albums\nwait 3000\nlistinfo\nquit\n', roots=card)
        self.assertIn(f'tw={tw}', self.ui_err)
        art = card + '/.rs2art'
        big = sorted(f for f in os.listdir(art) if f.endswith(f'-{cs}.565'))
        self.assertEqual(len(big), 14)                                    # all, not only the rows in view
        self.assertTrue(all(os.path.getsize(os.path.join(art, f)) == cs * cs * 2 for f in big))
        out = subprocess.run([*BIN, '--libscan', card, self.t + '/pf.tsv'], capture_output=True, text=True).stdout
        self.assertNotIn('.rs2art', out)
        self.assertEqual(out.count('\nalbum\t') + out.startswith('album\t'), 14)

    def test_read_only_card_covers_read_from_its_own_cache(self):
        """a card mounted read-only (exFAT left dirty) still has the covers it cached while writable: they are read from
        <card>/.rs2art, and nothing is decoded again into /data (2026-12-04: 379 grid covers on the card, /data's 8 MB
        held 110, so scrolling decoded the rest again and again, 60-1540 ms each, and wrote each to the flash)"""
        card = self.t + '/roc'
        self._albums(card)
        cs = (480 - 32 - 12) // 2 - 20                                    # a tile's cover
        sc = ('libwait\ntap 240 760\nlibtab Albums\nwait 3000\n' + ''.join(f'listgo {i}\nwait 300\n' for i in (6, 12)) +
              'artstat\nlistart\nquit\n')
        self.run_ui(sc, roots=card)                                       # writable: every cover goes to the card
        self.assertEqual(len([f for f in os.listdir(card + '/.rs2art') if f.endswith(f'-{cs}.565')]), 14)
        root = self.run_ui(sc, roots=card, env_extra={'RS2_ART_RO': '1'})
        ram, disk, dec, wr = self.artstat()[-1]
        self.assertEqual((dec, wr), (0, 0), self.artstat())               # no decode, no write (prefetch neither)
        self.assertGreater(disk, 0)
        self.assertEqual(os.listdir(root + '/data/rs2art') if os.path.exists(root + '/data/rs2art') else [], [])
        art = re.findall(r'^listart \d+ .+ (\S+)$', self.ui_err, re.M)
        self.assertTrue(art)
        self.assertNotIn('-', art)
        self.run_ui('libwait\ntap 240 760\nlibtab Albums\nwait 3000\nartstat\nlistart\nquit\n', roots=card,
                    env_extra={'RS2_ART_RO': '1', 'RS2_ART_RAM': '0'})
        shown = re.findall(r'^listart \d+ .+ (\S+)$', self.ui_err, re.M)
        self.assertEqual(self.artstat()[-1][1], len(shown))               # the tiles in view only: the prefetch skips
        # what the card has (it read each one, for nothing)

    def _slow_albums(self, card, n):                  # n albums sharing one 1400 px noise PNG: ~40 ms a decode
        from PIL import Image
        g = Image.effect_noise((1400, 1400), 60)
        png = self.t + '/slow.png'
        if not os.path.exists(png): Image.merge('RGB', [g, g.rotate(90), g.rotate(180)]).save(png)
        for k in range(n):
            d = f'{card}/Alb {k:02d}'
            os.makedirs(d)
            write_wav(d + '/01 t.wav', 44100, 16, 2, 4410, 1)
            shutil.copy(png, d + '/cover.png')

    def test_grid_tile_scrolled_away_while_loading_gets_its_cover(self):
        """a tile whose cover was still queued when it scrolled out of view gets it when it comes back (it stayed blank
        for good: its job was dropped, and coming back to the same folder did not ask again)"""
        card = self.t + '/away'
        self._slow_albums(card, 14)
        self.run_ui('libwait\ntap 240 760\nlibtab Albums\nlistgo 13\nwait 100\nlistgo 0\nwait 5000\nlistart\nquit\n',
                    roots=card)
        art = dict(re.findall(r'^listart \d+ (.+) (\S+)$', self.ui_err, re.M))
        self.assertIn('Alb 00', art)
        self.assertNotIn('-', art.values(), art)

    def test_grid_covers_asked_top_left_first(self):
        """the tiles in view are asked for in reading order, not in the order of the 16 reused tile slots (below a
        multiple of 16 the bottom ones went first)"""
        card = self.t + '/ord'
        self._slow_albums(card, 24)
        self.run_ui('libwait\ntap 240 760\nlibtab Albums\nlistgo 12\nwait 3000\nquit\n', roots=card)
        art = card + '/.rs2art'
        t = lambda k: min(os.stat(os.path.join(art, f)).st_mtime_ns for f in os.listdir(art)
                          if f.startswith(self.art_key(f'{card}/Alb {k:02d}')))
        self.assertLess(t(12), t(16))                                     # slot 12 before slot 0 (item 16)
        self.assertLess(t(13), t(17))

    def test_grid_covers_shown_without_waiting_for_the_tick(self):
        """a finished cover is put up on the next pass of the main loop, not at the next 200 ms tick (RS2_TICK_MS
        stretches the tick here, so a cover that waited for it would not be up yet)"""
        card = self.t + '/tick'
        self._albums(card)
        sc = 'libwait\nwait 4300\ntap 240 760\nlibtab Albums\nwait 600\nlistart\n' + ''.join(   # the library: at the 1st tick
            f'listgo {i}\nwait 600\nlistart\n' for i in (4, 8, 12)) + 'quit\n'
        self.run_ui(sc, roots=card, env_extra={'RS2_TICK_MS': '4000'})  # the views: all before the 2nd, at 8 s
        art = re.findall(r'^listart (\d+) .+ (\S+)$', self.ui_err, re.M)   # three views: every tile has its cover
        self.assertEqual({int(i) for i, _ in art}, set(range(14)))
        self.assertNotIn('-', [c for _, c in art], art)

    def _albums(self, card, n=14):                   # n one-track albums "Alb NN", each with a 300 px cover.jpg
        from PIL import Image
        for k in range(n):
            d = f'{card}/Alb {k:02d}'
            os.makedirs(d, exist_ok=True)
            write_wav(d + '/01 t.wav', 44100, 16, 2, 4410, 1)
            Image.new('RGB', (300, 300), (k * 6, 100, 200)).save(d + '/cover.jpg')

    def artstat(self):                                 # (ram hits, cache reads, decodes, cache writes) per artstat
        return [tuple(map(int, m)) for m in re.findall(r'artstat ram=(\d+) disk=(\d+) dec=(\d+) write=(\d+)', self.ui_err)]

    @staticmethod
    def art_key(d):                                    # cover.c's cache file prefix for folder d
        h = 1469598103934665603
        for b in d.encode(): h = ((h ^ b) * 1099511628211) & 0xFFFFFFFFFFFFFFFF
        return f'v2-{h:016x}-'

    def test_grid_covers_kept_in_ram(self):
        """covers already shown come back from RAM when the grid scrolls back to them: no card read, no decode;
        past the RAM budget the oldest go and are read from the card again"""
        card = self.t + '/ram'
        self._albums(card, 40)
        # 16 pooled tiles: album 16 takes album 0's tile, so coming back rebinds the top ones
        s = ('libwait\ntap 240 760\nlibtab Albums\nwait 5000\nartstat\nlistgo 16\nwait 1000\nartstat\n'
             'listgo 0\nwait 1000\nartstat\nmem\nquit\n')
        self.run_ui(s, roots=card)
        a, b, c = self.artstat()
        self.assertEqual(a[2], 40, self.ui_err[-500:])                    # each cover decoded once (prefetch included)
        self.assertGreater(b[1], a[1])                                     # the middle rows: read from the cache files
        self.assertEqual((c[1], c[2]), (b[1], b[2]))                       # back at the top: no read, no decode
        self.assertGreaterEqual(c[0] - b[0], 4)                            # the tiles in view came from RAM
        n = 198 * 198 * 2                                                  # a tile's cover
        self.run_ui(s, roots=card, env_extra={'RS2_ART_RAM': str(3 * n)})   # room for three: the top ones went
        a, b, c = self.artstat()
        self.assertEqual(a[2], 0)                                          # all cached on the card by the first run
        self.assertGreater(c[1], b[1])
        self.run_ui(s, roots=card, env_extra={'RS2_ART_RAM': '0'})         # off
        self.assertEqual(self.artstat()[-1][0], 0)

    def test_cover_cache_hit_touches_old_files_only(self):
        """a cache hit refreshes the file's mtime (its last use, for the trim) only when it is over a day old: a hit
        is not a write on the card every time"""
        card = self.t + '/touch'
        self._albums(card, 4)
        s = 'libwait\ntap 240 760\nlibtab Albums\nwait 2000\nquit\n'
        self.run_ui(s, roots=card)
        art = card + '/.rs2art'
        files = sorted(f for f in os.listdir(art) if f.endswith('-198.565'))
        self.assertEqual(len(files), 4)
        now = time.time()
        set_t = {f: int(now - (100 if i % 2 else 3 * 86400)) for i, f in enumerate(files)}
        for f, t in set_t.items(): os.utime(os.path.join(art, f), (t, t))
        self.run_ui(s, roots=card, env_extra={'RS2_ART_RAM': '0'})
        for f, t in set_t.items():
            m = os.path.getmtime(os.path.join(art, f))
            if now - t < 86400: self.assertEqual(int(m), t, f)             # read, not touched
            else: self.assertGreater(m, now - 120, f)                      # stale: touched

    def test_prefetch_stops_when_the_cache_is_full(self):
        """a prefetch past the cap would evict the covers just shown (and churn the flash when a read-only card's
        covers go to /data): it fills the cache up to the cap and stops"""
        card = self.t + '/full'
        self._albums(card, 40)
        n = 198 * 198 * 2                                                  # a tile's cover
        cap = 10 * n + 100
        self.run_ui('libwait\ntap 240 760\nlibtab Albums\nwait 4000\nartstat\nquit\n', roots=card,
                    env_extra={'RS2_ART_MAX': str(cap)})
        (st,) = self.artstat()
        art = card + '/.rs2art'
        files = os.listdir(art)
        used = sum(os.stat(os.path.join(art, f)).st_blocks * 512 for f in files)
        self.assertLessEqual(used, cap)
        self.assertEqual(st[3], len(files), (st, files))                   # nothing written was evicted again
        self.assertEqual(len(files), cap // os.stat(os.path.join(art, files[0])).st_blocks // 512)   # filled up
        for k in range(4):                                                 # the covers in view are all there
            self.assertTrue(any(f.startswith(self.art_key(f'{card}/Alb {k:02d}')) for f in files), k)

    def test_source_lines_fit(self):
        """docs/code-guide.md: first-party C lines are at most 120 columns (pinyin.h is generated)"""
        long = [f'{os.path.basename(f)}:{n}' for f in sorted(glob.glob(os.path.join(HERE, '*.[ch]')))
                if not f.endswith('pinyin.h')
                for n, l in enumerate(open(f, encoding='utf-8'), 1) if len(l.rstrip('\n')) > 120]
        self.assertEqual(long, [])

    def test_palette_comfort(self):
        """Nord, the only palette: no pure black / white; body text 7..15:1 (WCAG AAA, short of black on white's 21:1
        glare); secondary text, the accent and the info / error colours >= 4.5:1 on every surface they sit on, the
        pressed grey included (Nord's own 434C5E left Frost at 4.31:1); dark text on the accent fill, pressed too"""
        src = open(os.path.join(HERE, 'rs2player.c')).read()
        c = {k: int(v, 16) for k, v in re.findall(r'^#define C_(\w+) 0x([0-9A-Fa-f]{6})', src, re.M)}
        def lum(c):
            f = lambda v: v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
            return 0.2126 * f((c >> 16 & 255) / 255) + 0.7152 * f((c >> 8 & 255) / 255) + 0.0722 * f((c & 255) / 255)
        cr = lambda a, b: (max(lum(a), lum(b)) + 0.05) / (min(lum(a), lum(b)) + 0.05)
        self.assertFalse({0x000000, 0xFFFFFF} & set(c.values()))
        self.assertIn('#define C_ONTEXT C_BG', src)
        self.assertTrue(7 <= cr(c['TEXT'], c['BG']) <= 15, cr(c['TEXT'], c['BG']))
        for surf in ('BG', 'KEY', 'PRESS', 'POPUP'):                               # a pressed row: both lines
            self.assertGreaterEqual(cr(c['TEXT'], c[surf]), 7)
            for k in ('MUTED', 'ACCENT', 'ERR') + (('INFO',) if surf != 'PRESS' else ()):   # info: never pressed
                self.assertGreaterEqual(cr(c[k], c[surf]), 4.5, (k, surf))
        for fill in ('ACCENT', 'ACC_PRESS'):
            self.assertGreaterEqual(cr(c['BG'], c[fill]), 4.5, fill)

    def npart(self):
        m = re.findall(r'npart sleeve (\d+) (\d+) (\d+) (\d+) disc (\d+) (\d+) (\d+) (\d+) label (\d+) (\d+) rgb (\w+) '
                       r'shown (\d)', self.ui_err)
        return [dict(sleeve=tuple(map(int, g[:4])), disc=tuple(map(int, g[4:8])), lab=int(g[8]), scale=int(g[9]),
                     rgb=int(g[10], 16), shown=int(g[11])) for g in m]

    def test_playing_sleeve_and_coloured_record(self):
        """Playing: the cover as a square sleeve, the record half out of it to the right, its centre on the sleeve's
        edge; the record takes the cover's main colour (black for a grey cover or none); the cover is its label"""
        from PIL import Image
        card = self.t + '/sleeve'
        for d, c in (('Red', (220, 30, 30)), ('Grey', (128, 128, 128)), ('Plain', None)):
            os.makedirs(f'{card}/{d}', exist_ok=True)
            write_wav(f'{card}/{d}/01 t.wav', 44100, 16, 2, 30000, 1)
            if c:
                im = Image.new('RGB', (400, 400), c)
                im.paste((240, 240, 240), (150, 150, 250, 250))     # a little white: the main colour still wins
                im.save(f'{card}/{d}/cover.jpg')
        for d in ('Red', 'Grey', 'Plain'):
            root = self.run_ui(f'wait 300\ntapt {card}\nwait 300\ntapt {d}\nwait 300\ntapt 01 t\nwait 2500\nnpart\n'
                               'shot a\naudit\nquit\n', roots=card)   # audit: over the cover backdrop
            g = self.npart()[0]
            a = Image.open(root + '/shots/a.png').convert('RGB')
            sx1, sy1, sx2, sy2 = g['sleeve']; dx1, dy1, dx2, dy2 = g['disc']
            with self.subTest(album=d):
                self.assertEqual(sx2 - sx1 + 1, 288); self.assertEqual(sy2 - sy1 + 1, 288)          # 60 % of 480
                self.assertEqual(dx2 - dx1 + 1, 270)                                               # 94 % of the sleeve
                self.assertLessEqual(abs((dx1 + dx2) / 2 - sx2), 1)                                # centre on its edge
                self.assertEqual((dy1 + dy2) // 2, (sy1 + sy2) // 2)
                self.assertGreaterEqual(sx1, 24); self.assertLessEqual(dx2, 480 - 24)              # in the page
                self.assertEqual(g['lab'], 97)                                                     # 36 % of the record
                cx, cy, r = (dx1 + dx2) // 2, (dy1 + dy2) // 2, (dx2 - dx1) // 2
                patch = [a.getpixel((x, y)) for x in range(cx + r // 2 - 5, cx + r // 2 + 5)
                         for y in range(cy + r // 2 - 5, cy + r // 2 + 5)]                         # record, lower right
                avg = [sum(p[i] for p in patch) / len(patch) for i in range(3)]
                sleeve = a.getpixel((sx1 + 20, sy1 + 20))
                if d == 'Red':
                    self.assertGreater(avg[0], 120, avg); self.assertGreater(avg[0], avg[1] + 80, avg)
                    self.assertGreater(sleeve[0], 180); self.assertLess(sleeve[1], 80)             # the cover itself
                    self.assertGreater(g['rgb'] >> 16, 170)
                else:
                    self.assertEqual(g['rgb'], 0x1C1C1E)
                    self.assertLess(max(avg), 90, avg); self.assertLess(max(avg) - min(avg), 15, avg)
                if d == 'Grey': self.assertTrue(all(abs(v - 128) < 20 for v in sleeve), sleeve)
                if d == 'Plain': self.assertTrue(40 < sleeve[0] < 110 and abs(sleeve[0] - sleeve[2]) < 15, sleeve)
                self.assertNotIn('problems', ''.join(l for l in self.ui_err.splitlines() if ' 0 problems' not in l))
        # lyrics: shown in the art's place (the Lyrics tab of the owner's mockup), the art hidden, not shrunk
        os.makedirs(card + '/Ly', exist_ok=True)
        write_wav(card + '/Ly/01 t.wav', 44100, 16, 2, 44100 * 3, 1)
        open(card + '/Ly/01 t.lrc', 'w').write('[00:00.00]la la\n')
        self.run_ui(f'wait 300\ntapt {card}\nwait 300\ntapt Ly\nwait 300\ntapt 01 t\nwait 1500\nnpart\nexpect la la\nquit\n',
                    roots=card, state={'lyrics': 1})
        self.assertEqual(self.npart()[0]['shown'], 0)

    def test_record_spins_on_tap_and_stops(self):
        from PIL import Image
        card = self.t + '/spin'
        os.makedirs(card + '/A', exist_ok=True)
        write_wav(card + '/A/01 t.wav', 44100, 16, 2, 30000, 1)
        im = Image.new('RGB', (400, 400), (0, 0, 255))
        im.paste((255, 0, 0), (0, 0, 200, 400))                 # half red, half blue: rotation is visible
        im.save(card + '/A/cover.jpg')
        root = self.run_ui(f'wait 300\ntapt {card}\nwait 300\ntapt A\nwait 300\ntapt 01 t\nwait 1500\nshot a\n'
                           'tap 240 230\nwait 3000\nshot b\ntap 240 230\nwait 500\nshot c\nwait 1500\nshot d\nquit\n', roots=card)
        def shot(n):                                            # the record's rows only (the clock keeps moving)
            b = open(root + f'/shots/{n}.ppm', 'rb').read()
            px = b[len(b) - 480 * 800 * 3:]
            return px[50 * 480 * 3:400 * 480 * 3]
        self.assertNotEqual(shot('a'), shot('b'))              # spinning
        self.assertEqual(shot('c'), shot('d'))                 # stopped where it was

    def cas_card(self, secs=20):
        from PIL import Image
        card = self.t + '/cas'
        os.makedirs(card + '/Red Album', exist_ok=True)
        if os.path.exists(card + '/Red Album/01 t.flac'): os.remove(card + '/Red Album/01 t.flac')   # a tagged one's
        write_wav(card + '/Red Album/01 t.wav', 44100, 16, 2, 44100 * secs, 1)
        Image.new('RGB', (400, 400), (220, 30, 30)).save(card + '/Red Album/cover.jpg')
        return card, f'wait 300\ntapt {card}\nwait 300\ntapt Red Album\nwait 300\ntapt 01 t\nwait 300\ntapt Playing\n'

    def test_settings_rebuild_stays_put(self):
        """a setting that rebuilds the screen (Language) leaves System where it was: no slide in again, same scroll
        position"""
        for pick, other in (('English', 'Deutsch'),):
            self.run_ui('wait 300\ntapt Settings\nwait 300\ntapt System\nwait 400\ntapt Display\nwait 300\ndrag 240 600 240 560 300\nwait 600\n'
                        f'tapt {pick}\nwait 300\nsysscroll\ntapt {other}\nwait 40\nsysscroll\nwait 400\nsysscroll\nquit\n')
            m = [tuple(map(int, g)) for g in re.findall(r'^sysscroll (-?\d+) tab (-?\d+) slides (\d+)$', self.ui_err, re.M)]
            with self.subTest(pick=pick):
                self.assertGreater(m[0][0], 0)                                     # scrolled down to it
                self.assertEqual(m[0][1], 5)
                self.assertEqual(m[1], m[0])                                       # rebuilt: same place, no slide
                self.assertEqual(m[2], m[1])

    def test_tapping_the_record_never_plays_or_pauses(self):
        """the picture on Playing is not a play button: paused stays paused, playing keeps playing (the record's
        tap only spins it)"""
        card, go = self.cas_card()
        self.run_ui(go + 'wait 800\nkey 164\nwait 300\nengstate\ntap 240 200\nwait 400\nengstate\ntap 120 220\n'
                    'wait 400\nengstate\nkey 164\nwait 300\nengstate\ntap 240 200\nwait 400\nengstate\nquit\n',
                    roots=card, env_extra=RT)
        s = [int(x) for x in re.findall(r'^engstate (\d)', self.ui_err, re.M)]
        self.assertEqual(s, [2, 2, 2, 1, 1])

    def test_playing_is_still_in_the_dark(self):
        """screen off while playing on Playing: not one frame, no timer faster than the 200 ms tick keeps the loop
        awake"""
        card, go = self.cas_card()
        self.run_ui(go + 'wait 1500\nkey 116\nwait 300\n' + 'wait 37\nframes\n' * 12 + 'quit\n', roots=card, env_extra=RT)
        f = [int(x) for x in re.findall(r'^frames (\d+) sleep \d+$', self.ui_err, re.M)]
        sl = [int(x) for x in re.findall(r'^frames \d+ sleep (\d+)$', self.ui_err, re.M)]
        self.assertEqual(len(set(f)), 1)                                     # dark: not one frame
        self.assertGreater(max(sl), 100, sl)                                 # no timer faster than the 200 ms tick

    def test_play_mode_picks(self):
        pick = lambda m, n, i, man: [int(x) for x in subprocess.run([*BIN, '--pick', str(m), str(n), str(i), str(man)],
                                                                     capture_output=True, text=True, check=True).stdout.split()]
        self.assertEqual(set(pick(0, 3, 1, 0)), {2}); self.assertEqual(set(pick(0, 3, 2, 0)), {-1})   # in order: stop at end
        self.assertEqual(set(pick(0, 3, 2, 1)), {-1})
        self.assertEqual(set(pick(1, 3, 2, 0)), {0}); self.assertEqual(set(pick(1, 3, 0, 1)), {1})     # repeat all: wraps
        self.assertEqual(set(pick(2, 3, 1, 0)), {1}); self.assertEqual(set(pick(2, 3, 2, 1)), {0})     # repeat one; Next moves on
        # shuffle, as stock (@0x439854, 0x439420): a play order from track 2 on; no track twice until all have played,
        # then a new order (not starting with the track just played); every round different
        sh = [2] + pick(3, 5, 2, 0)
        rounds = [sh[k:k + 5] for k in range(0, 200, 5)]
        for r in rounds: self.assertEqual(sorted(r), [0, 1, 2, 3, 4], r)
        self.assertTrue(all(sh[k] != sh[k + 1] for k in range(len(sh) - 1)))
        self.assertGreater(len({tuple(r) for r in rounds}), 10)
        self.assertEqual(set(pick(3, 1, 0, 0)), {-1}); self.assertEqual(set(pick(3, 0, 0, 1)), {-1})

    def test_undecodable_tracks_as_stock(self):
        """stock (@0x4380f8-0x438218): a track that can't be decoded goes on as Next would, so the play mode decides
        (Repeat all wraps); three failures in a row stop playback"""
        card = self.t + '/badtracks'
        os.makedirs(card, exist_ok=True)
        bad = lambda n: open(f'{card}/{n}.flac', 'wb').write(b'fLaC' + bytes(64))
        for n in ('t1', 't2', 't4', 't5', 't6'): bad(n)
        write_wav(card + '/t3.wav', 44100, 16, 2, 4410, 7); write_wav(card + '/t7.wav', 44100, 16, 2, 4410, 8)
        good = lambda n: self.decode(f'{card}/{n}.wav')[0]
        self.run_ui(f'wait 300\ntapt {card}\nwait 300\ntapt t1\nwait 1500\nengstate\nquit\n', roots=card, state={'gapless': 1})
        self.assertEqual(self.ui_out, good('t3'))                      # t1, t2 skipped; after t4-t6 failing: stop
        self.assertIn('engstate 0', self.ui_err)
        loop = self.t + '/badloop'
        os.makedirs(loop, exist_ok=True)
        write_wav(loop + '/u1.wav', 44100, 16, 2, 4410, 9); open(loop + '/u2.flac', 'wb').write(b'fLaC' + bytes(64))
        self.run_ui(f'wait 300\ntapt {loop}\nwait 300\ntapt u2\nwait 600\nquit\n', roots=loop, state={'play_mode': 1, 'gapless': 1})
        self.assertTrue(self.ui_out.startswith(self.decode(loop + '/u1.wav')[0]))   # Repeat all: the bad last -> the first

    def test_shuffle_previous_retraces_the_order(self):
        """stock shuffle: Next walks a play order without repeats, Previous steps back through it (not the list order)"""
        card = self.t + '/shuf'
        os.makedirs(card, exist_ok=True)
        for n in range(1, 7): write_wav(f'{card}/shuf{n}.wav', 44100, 16, 2, 44100 * 20, 5)
        self.run_ui(f'wait 300\ntapt {card}\nwait 300\ntapt shuf1\nwait 400\nnowpath\n' + 'key 163\nwait 400\nnowpath\n' * 4 +
                    'key 165\nwait 400\nnowpath\n' * 3 + 'quit\n', roots=card, state={'play_mode': 3},
                    env_extra=RT)
        p = [os.path.basename(x) for x in re.findall(r'^nowpath (.*)$', self.ui_err, re.M)]
        fwd, back = p[:5], p[5:]
        self.assertEqual(len(set(fwd)), 5, p)                      # no repeat inside the order
        self.assertEqual(back, fwd[3::-1][:3], p)                    # back through the same order

    def test_shuffle_order_kept_across_restart(self):
        """stock 1.3 (shuffle_order.bin): a resumed shuffle queue goes on through the order it had, no new one"""
        card = self.t + '/shufkeep'
        os.makedirs(card, exist_ok=True)
        for n in range(1, 9): write_wav(f'{card}/shuf{n}.wav', 44100, 16, 2, 44100 * 20, 5)
        st = {'play_mode': 3, 'resume': 1}
        names = lambda: [os.path.basename(x) for x in re.findall(r'^nowpath (.*)$', self.ui_err, re.M)]
        root = self.run_ui(f'wait 300\ntapt {card}\nwait 300\ntapt shuf1\nwait 400\nnowpath\n' +
                           'key 163\nwait 400\nnowpath\n' * 3 + 'quit\n', roots=card, state=st, env_extra=RT)
        before = names()
        d, n, *order = open(root + '/data/rs2player.shuffle').read().split('\n')[:-1]
        self.assertEqual((d, n, len(order)), (card, '8', 8))
        order = [f'shuf{int(k) + 1}.wav' for k in order]
        self.assertEqual(before, order[:4])                                   # the order played is the one saved
        self.run_ui('wait 400\nnowpath\n' + 'key 163\nwait 400\nnowpath\n' * 3 + 'quit\n', roots=card, root=root,
                    state=st, env_extra=RT)
        self.assertEqual(names(), order[3:7])                                  # resumed: on through the same order
        def resumed(saved_dir, make):                                          # a hand-made order file, then 6 x Next
            c = int(open(root + '/data/rs2player.resume').read().split('\n')[1].split()[0])   # the track resumed
            saved = make(c)
            open(root + '/data/rs2player.shuffle', 'w').write(f'{saved_dir}\n8\n' + ''.join(f'{k}\n' for k in saved))
            self.run_ui('wait 400\nnowpath\n' + 'key 163\nwait 400\nnowpath\n' * 6 + 'quit\n', roots=card, root=root,
                        state=st, env_extra=RT)
            got = names()
            self.assertEqual(got[0], f'shuf{c + 1}.wav')
            return got[1:], [f'shuf{k + 1}.wav' for k in saved[1:7]]
        got, theirs = resumed(card + '/elsewhere', lambda c: [c] + [k for k in range(8) if k != c][::-1])
        self.assertNotEqual(got, theirs)                                       # another queue's order: not taken
        got, _ = resumed(card, lambda c: [c] + [(c + 1) % 8] * 7)
        self.assertEqual(len(set(got)), 6)                                     # broken (repeats): a new order, no repeat

    def test_shortcut_panel(self):
        open_ = 'wait 300\ndrag 240 10 240 400\nwait 500\n'
        # pull down, toggle NOS, EQ, MSEB and play mode, swipe up; the settings follow and everything persists
        root = self.run_ui(open_ + 'tapt NOS\nwait 200\ntapt Equalizer\nwait 200\ntapt MSEB\nwait 200\ntapt In order\n'
                           'wait 300\nshot panel\ndrag 240 700 240 100\nwait 500\ntapt Settings\nwait 300\nshot after\nquit\n')
        st = dict(l.split('=') for l in open(root + '/data/rs2player.state').read().split())
        self.assertEqual((st['nos'], st['eq'], st['mseb'], st['play_mode']), ('1', '1', '1', '1'))
        self.assertEqual(open(root + '/sys/devices/platform/jz-spi0.0/spi_master/spi0/spi0.0/osr_bypass').read().strip(), '1')
        # closed: the panel's tiles are gone again (a hidden control can't be tapped -> exit 3)
        self.run_ui(open_ + 'drag 240 700 240 100\nwait 500\ntapt NOS\nquit\n', expect=3)
        # tap on the status bar opens it too; the handle closes it
        self.run_ui('wait 300\ntap 240 15\nwait 500\nexpect NOS\nquit\n')

    def test_shortcut_menu_pull_up_as_stock(self):
        """stock "Shortcut menu" (pull_menu_type, setting 111): Drop down (default, from the status bar) / Pull up (swipe up
        on the nav bar); the panel comes from that edge and the swipe back closes it. No USB mode tile (stock skips it)."""
        up, down = 'drag 240 790 240 300\nwait 500\n', 'drag 240 10 240 400\nwait 500\n'
        # Pull up: swipe up from the bottom opens it, the panel sits flush with the top, a swipe down closes it
        self.run_ui('wait 300\n' + up + 'expect NOS\nshot open\ndrag 240 200 240 700\nwait 500\ntapt NOS\nquit\n',
                    state={'pull_menu': 1}, expect=3)
        # Pull up: the status bar pull-down no longer opens it; a tap still does
        self.run_ui('wait 300\n' + down + 'tapt NOS\nquit\n', state={'pull_menu': 1}, expect=3)
        self.run_ui('wait 300\ntap 240 15\nwait 500\nexpect NOS\nquit\n', state={'pull_menu': 1})
        # Drop down: the bottom swipe does nothing
        self.run_ui('wait 300\n' + up + 'tapt NOS\nquit\n', expect=3)
        # the setting: stock's two entries; picking Pull up stores pull_menu=1
        self.run_ui('wait 300\ntapt Settings\nwait 300\ntapt System\nwait 300\ntapt Shortcuts\nwait 200\ntapt Drop down\nwait 300\n'
                    'tapt Pull up\nwait 300\nstate pull_menu\nquit\n')
        self.assertIn('state pull_menu=1', self.ui_err)
        self.assertNotIn('USB mode', open('rs2player.c').read().split('static void build_panel')[1].split('static void build_ui')[0])

    def test_sleep_tile_cycles(self):
        # icon (the moon) or caption, each tap moves one step: off -> 15 -> 30 -> 60 -> 90 -> off; a missing label exits 3
        pw = PX['SLEEP']
        self.run_ui('wait 300\ndrag 240 10 240 400\nwait 500\n'
                    f'tapt {pw}\nwait 200\ntapt 15 min\nwait 200\ntapt {pw}\nwait 200\ntapt 60 min\nwait 200\n'
                    'tapt 90 min\nwait 200\nshot off\ntapt Sleep timer\nwait 200\ntapt 15 min\nwait 200\nquit\n')

    def test_settings_built_on_first_open(self):
        # Play and System are built when first opened (0.47 s of the DAP's start); a rebuild (language) clears Play's
        # widgets that other code updates, so nothing writes to the deleted ones
        self.run_ui('wait 300\nobjs\ntapt Settings\nwait 300\ntapt Play\nwait 300\nexpect Gapless playback\nobjs\n'
                    'back\nwait 300\ntapt System\nwait 300\ntapt Display\nwait 300\ntapt Language\nwait 300\n'
                    'tapt Deutsch\nwait 800\nobjs\nback\nwait 300\ntapt Play\nwait 300\nobjs\nquit\n',   # (tests: English)
                    state={'lang': 0})
        o = [tuple(map(int, l.split()[1::2])) for l in self.ui_err.splitlines() if l.startswith('objs ')]
        self.assertEqual(len(o), 4, self.ui_err[-600:])
        self.assertEqual(o[0][1], 0)                                        # at start: Play not built
        self.assertGreater(o[1][0] - o[0][0], 100)                          # opened: its rows now
        self.assertEqual(o[1][1], 3)
        self.assertEqual(o[2][1], 0)                                        # rebuilt (System open): Play's cleared
        self.assertEqual(o[3][1], 3)                                        # and built again when opened

    def test_panel_tap_sweep(self):
        # gain icon cycles, brightness slider follows a tap on its rail, play mode steps; the panel stays open throughout
        root = self.run_ui('wait 300\ndrag 240 10 240 400\nwait 500\ntapt Gain\nwait 200\ntapt Gain\nwait 200\n'
                           f'tapr {PX["BRIGHT"]}\nwait 300\ntapt In order\nwait 200\ntapt Repeat all\nwait 200\n'
                           'tapt Screen off\nwait 200\nquit\n', state={'gain': 0, 'tile0': 1, 'tile8': 0})   # 8 tiles max
        st = dict(l.split('=') for l in open(root + '/data/rs2player.state').read().split())
        self.assertEqual(st['play_mode'], '2')
        self.assertGreater(int(st['brightness']), 75)
        self.assertEqual(open(root + '/sys/class/backlight/backlight_pwm0/brightness').read().strip(), '0')

    def test_sleep_timer_pauses_then_powers_off(self):
        conf = {'sleep_minute_ms': 100, 'sleep_grace_ms': 1500}
        card = self.t + '/sleep'
        os.makedirs(card, exist_ok=True)
        write_wav(card + '/long.wav', 44100, 16, 2, 44100 * 30, 1)
        play = f'wait 300\ntapt {card}\nwait 300\ntapt long\nwait 300\n' + 'drag 240 10 240 400\nwait 500\ntapt Sleep timer\n'
        self.run_ui(play + 'wait 3800\nquit\n', roots=card, conf=conf, expect=44)   # power off: 15 "min" = 1.5 s + 1.5 s
        self.run_ui(play + 'wait 2000\nshot asked\ntapt Cancel\nwait 2000\nquit\n', roots=card, conf=conf)

    # --- this iteration: Play / System settings, text size, small-screen audit
    @unittest.skipUnless(shutil.which('flac') and shutil.which('metaflac'), 'needs flac, metaflac')
    def test_replaygain_and_balance(self):
        s = write_wav(self.f + '/rg.wav', 44100, 16, 2, 20000, 21)
        tags = ['--tag=REPLAYGAIN_TRACK_GAIN=-6.02 dB', '--tag=REPLAYGAIN_TRACK_PEAK=0.500000',
                '--tag=REPLAYGAIN_ALBUM_GAIN=+3.00 dB', '--tag=replaygain_album_peak=0.95']   # keys: any case
        subprocess.run(['flac', '-s', '-f', *tags, self.f + '/rg.wav', '-o', self.f + '/rg.flac'], check=True)
        base = array.array('i', expected_s32(s, 16, 2))
        def dec(gain, path=self.f + '/rg.flac'):
            out = os.path.join(self.t, 'rg.raw')
            p = subprocess.run([*BIN, '--decode', path, out], capture_output=True, text=True,
                               env=dict(os.environ, RS2_GAIN=gain))
            self.assertEqual(p.returncode, 0, p.stderr)
            return array.array('i', open(out, 'rb').read()), p.stdout
        def near(got, gl, gr):
            want = [max(-2 ** 31, min(2 ** 31 - 1, round(v * (gr if i & 1 else gl)))) for i, v in enumerate(base)]   # saturates
            self.assertEqual(len(got), len(want))
            self.assertLessEqual(max(abs(a - b) for a, b in zip(got, want)), 1 << 9)   # float tag vs double
        raw, info = dec('0,0')
        self.assertEqual(raw, base)                                    # off: bit-perfect
        for k, v in (('rg0', '-6.0200'), ('rg1', '0.5000'), ('rg2', '3.0000'), ('rg3', '0.9500')):
            self.assertIn(f'{k} {v}', info)
        near(dec('0,1')[0], 10 ** (-6.02 / 20), 10 ** (-6.02 / 20))   # track gain
        near(dec('0,2')[0], 1 / 0.95, 1 / 0.95)                       # album +3 dB held to the 0.95 tagged peak
                                                                       # (this noise really peaks at 1.0: saturates)
        near(dec('4,0')[0], 10 ** (-4 / 20), 1)                        # balance right: left 4 dB down
        near(dec('-3,0')[0], 1, 10 ** (-3 / 20))
        self.assertEqual(dec('0,1', self.d + '/03 third.flac')[0].tobytes(), self.decode(self.d + '/03 third.flac')[0])   # untagged
        if FFMPEG:                                                     # ffmpeg path: APEv2 tags in WavPack
            ff('-i', self.f + '/rg.wav', '-c:a', 'wavpack', '-metadata', 'REPLAYGAIN_TRACK_GAIN=-3.00 dB', self.f + '/rg.wv')
            raw, info = dec('0,1', self.f + '/rg.wv')
            self.assertIn('rg0 -3.0000', info)
            near(raw, 10 ** (-3 / 20), 10 ** (-3 / 20))
        # and in playback: Play > ReplayGain + Balance reach the engine
        card = self.t + '/rgcard'
        os.makedirs(card, exist_ok=True)
        shutil.copy(self.f + '/rg.flac', card + '/rg.flac')
        self.run_ui(f'wait 300\ntapt {card}\nwait 300\ntapt rg.flac\nwait 1500\nquit\n', roots=card, state={'rg': 1, 'balance': 4})
        want = dec('4,1')[0].tobytes()
        self.assertEqual(self.ui_out, want)

    def test_resume_last_position_and_track_start(self):
        card = self.t + '/resume'
        os.makedirs(card, exist_ok=True)
        s = write_wav(card + '/long.wav', 44100, 16, 2, 44100 * 4, 22)
        want = expected_s32(s, 16, 2)
        root = self.run_ui(f'wait 300\ntapt {card}\nwait 300\ntapt long\nwait 700\nkey 164\nwait 400\nquit\n',
                           roots=card, state={'resume': 2}, env_extra=RT)
        out1 = self.ui_out
        self.assertGreater(len(out1), 0)
        d, at = open(root + '/data/rs2player.resume').read().split('\n')[:2]
        self.assertEqual((d, at), (card, f'0 {len(out1) // 8}'))
        self.run_ui('wait 400\nexpect long\nkey 164\nwait 600\nkey 164\nwait 300\nquit\n', roots=card, root=root,
                    env_extra=RT)
        out2 = self.ui_out                                             # restored paused, play continues
        self.assertGreater(len(out2), 0)
        self.assertEqual(out1 + out2, want[:len(out1) + len(out2)])
        self.run_ui('wait 400\nkey 164\nwait 400\nkey 164\nwait 300\nquit\n', roots=card, root=root, state={'resume': 1},
                    env_extra=RT)
        self.assertEqual(self.ui_out, want[:len(self.ui_out)])        # track start
        self.run_ui('wait 400\nexpect Storage\nquit\n', roots=card, root=root, state={'resume': 0})   # off: library
        shutil.rmtree(card)
        self.run_ui('wait 400\nexpect No card\nquit\n', roots=card, root=root, state={'resume': 2})   # card gone

    def test_volume_max_and_power_on_volume(self):
        self.run_ui('wait 300\n' + 'key 106\n' * 12 + 'wait 200\nexpect VOL 30\nstate volume\nquit\n',
                    state={'vol_lock': 0, 'volume': 25, 'max_vol': 30})
        self.assertIn('state volume=30', self.ui_err)
        self.run_ui('wait 300\nexpect VOL 40\nquit\n', state={'vol_lock': 0, 'volume': 80, 'max_vol': 40})   # capped at start
        self.run_ui('wait 300\nexpect VOL 40\nquit\n', state={'vol_lock': 0, 'volume': 70, 'vol_boot': 4})   # fixed power-on level
        self.run_ui('wait 300\ntapt Settings\nwait 200\ntapt Play\nwait 200\ntapt Vol & DSD\nwait 200\ntapt Last used\nwait 300\n'
                    'tapt 30\nwait 300\nstate vol_boot\nquit\n', state={'vol_lock': 0})
        self.assertIn('state vol_boot=3', self.ui_err)

    def test_volume_stock_scale_tops_out_at_50(self):
        """stock: knob ±1 a click on 0..50, index = mixer value (VOLUMES table identity) -> never above 50 of 100
        (region lock off, as stock outside the EU / China: test_volume_region_lock_and_hearing_warning has it on)"""
        self.run_ui('wait 300\n' + 'key 106\n' * 20 + 'wait 200\nexpect VOL 50\nstate volume\nquit\n', state={'vol_lock': 0, 'volume': 40})
        self.assertIn('state volume=50', self.ui_err)                          # 10 clicks to 50, then stays
        self.run_ui('wait 300\n' + 'key 105\n' * 3 + 'wait 200\nexpect VOL 47\nquit\n', state={'vol_lock': 0, 'volume': 50})   # 1 a click
        self.run_ui('wait 300\nexpect VOL 50\nquit\n', state={'vol_lock': 0, 'volume': 80})                     # saved > 50: capped
        self.run_ui('wait 300\nexpect VOL 50\nquit\n', state={'vol_lock': 0, 'volume': 70, 'max_vol': 100})     # old 0..100 cap: 50
        res = os.environ.get('STOCK_RES')                                      # stock usr/resource
        if res:
            vols = json.load(open(res + '/ot_devices.json'))['VOLUMES']
            hw = next(v for v in vols if v['Name'] == 'HW')
            for g in hw['Gains']:
                self.assertEqual(g['Values'], list(range(101)), g['Name'])     # index -> mixer value is the identity
            cfg = json.load(open(res + '/config.json'))
            dv = next(x for x in cfg if x.get('type') == 'volume')['default_vol']
            self.assertIn({'headset': 20}, dv)                                 # first-run level 20, as stock

    def tz_root(self, zone, state=None):
        """a root whose stock time zone link (/usr/data/localtime) points at zone (None: no link)"""
        r = self.run_ui('quit\n', state=state)
        os.makedirs(r + '/usr/data', exist_ok=True)
        if zone:
            os.symlink('/usr/share/zoneinfo/' + zone, r + '/usr/data/localtime')
        return r

    def test_volume_region_lock_and_hearing_warning(self):
        """stock: region lock (setting 117) caps at lock_vol 45 / 40; above warn_vol 35 / 30 the hearing warning asks
        once per boot (OK: level = warn_vol, disarmed; Cancel / 5 s countdown: unchanged); a zone outside EU / China
        turns the lock off for good"""
        up = lambda n: 'key 106\n' * n
        for zone in ('Europe/Berlin', None, 'Asia/Shanghai', 'Asia/Taipei'):
            r = self.tz_root(zone, state={'volume': 34})
            self.run_ui('wait 300\n' + up(1) + 'wait 200\nexpectno hearing damage\nexpect VOL 35\n' + up(1) +
                        'wait 200\nexpect hearing damage\nexpect VOL 35\ntapt OK\nwait 300\nexpectno hearing damage\n'
                        'expect VOL 35\n' + up(20) + 'wait 300\nexpectno hearing damage\nexpect VOL 45\nquit\n', root=r)
            self.assertIn('volume warning at 36 (warn_vol 35)', self.ui_err)
            self.run_ui('wait 300\nkey 105\nwait 200\nexpect hearing damage\nexpect VOL 45\nquit\n', root=r)   # next boot:
            # asks again, also on the way down (stock checks the new level, 44 > 35)
        r = self.tz_root('Europe/Paris', state={'volume': 35})
        self.run_ui('wait 300\n' + up(1) + 'wait 200\ntapt Cancel\nwait 300\nexpect VOL 35\n' + up(1) +
                    'wait 200\nexpect hearing damage\nquit\n', root=r)             # Cancel: same level, still armed
        self.run_ui('wait 300\n' + up(1) + 'wait 150\nexpect hearing damage\nwait 700\nexpectno hearing damage\n'
                    'expect VOL 35\nquit\n', root=r, conf={'second_ms': 100})     # countdown (5 x 100) runs out: unchanged
        r = self.tz_root('Europe/Paris', state={'volume': 30, 'port': 2})        # 4.4 mm balanced: 30 / 40
        self.run_ui('wait 300\n' + up(1) + 'wait 200\nexpect hearing damage\ntapt OK\nwait 300\n' + up(20) +
                    'wait 300\nexpect VOL 40\nquit\n', root=r)
        r = self.tz_root('Europe/Paris', state={'volume': 30, 'port': 1})        # line out: no lock_vol / warn_vol
        self.run_ui('wait 300\n' + up(25) + 'wait 300\nexpectno hearing damage\nexpect VOL 50\nquit\n', root=r)
        for zone in ('Asia/Tbilisi', 'Europe/Moscow', 'Atlantic/Reykjavik', 'America/New_York'):
            r = self.tz_root(zone, state={'volume': 34})
            self.run_ui('wait 300\n' + up(20) + 'wait 300\nexpectno hearing damage\nexpect VOL 50\nstate vol_lock\nquit\n',
                        root=r)
            self.assertIn('state vol_lock=0', self.ui_err)
            os.remove(r + '/usr/data/localtime')                                    # one way: off stays off
            os.symlink('/usr/share/zoneinfo/Europe/Berlin', r + '/usr/data/localtime')
            self.run_ui('wait 300\n' + up(5) + 'wait 300\nexpect VOL 50\nexpectno hearing damage\nquit\n', root=r)
        res = os.environ.get('STOCK_RES')
        if res:                                                                      # the levels are stock's config.json
            v = next(x for x in json.load(open(res + '/config.json')) if x.get('type') == 'volume')
            self.assertEqual(v['vol_warn_enable'], 1)
            self.assertEqual(v['lock_vol'], [{'headset': 45}, {'balance': 40}])
            self.assertEqual(v['warn_vol'], [{'headset': 35}, {'balance': 30}])
            self.assertEqual(v['default_vol'], [{'headset': 20}, {'balance': 15}])

    def test_volume_back_to_default_after_20h_armed(self):
        """stock @0x488818: while the hearing warning is armed, uptime adds up; every 20 h (72000 s; vol_dose_s here)
        a level above the output's default_vol (headset 20, balance 15) puts every output back to its default.
        Not when disarmed (OK in the warning), not at / below the default, not on outputs without a default"""
        dose = {'vol_dose_s': 2}
        r = self.tz_root('Europe/Berlin', state={'volume': 34, 'vol_k2': 33})
        self.run_ui('wait 300\nexpect VOL 34\nwait 3500\nexpect VOL 20\nstate vol_k0\nstate vol_k2\nquit\n',
                    root=r, conf=dose)
        self.assertIn('volume back to 20 after 20 h', self.ui_err)
        self.assertIn('state vol_k0=20', self.ui_err)
        self.assertIn('state vol_k2=15', self.ui_err)                          # the 4.4 mm level too
        r = self.tz_root('Europe/Berlin', state={'volume': 30, 'port': 2})    # 4.4 mm: default 15
        self.run_ui('wait 3500\nexpect VOL 15\nquit\n', root=r, conf=dose)
        r = self.tz_root('Europe/Berlin', state={'volume': 35})
        self.run_ui('wait 300\nkey 106\nwait 200\nexpect hearing damage\ntapt OK\nwait 3500\nexpect VOL 35\nquit\n',
                    root=r, conf=dose)                                          # disarmed: stays
        for zone, st in (('Europe/Berlin', {'volume': 18}),                     # at / below the default
                         ('Europe/Berlin', {'volume': 40, 'port': 1}),          # line out: no default_vol
                         ('Asia/Tbilisi', {'volume': 34})):                     # no lock region: never armed
            r = self.tz_root(zone, state=st)
            self.run_ui(f'wait 3500\nexpect VOL {st["volume"]}\nquit\n', root=r, conf=dose)
            self.assertNotIn('volume back to', self.ui_err)

    def test_dsd_gain_as_stock(self):
        """stock @0x47aea0: ALSA "DSD Gain" = setting / 2 (0..6 -> 0,0,1,1,2,2,3); the kernel adds it to the volume index
        for DoP (+0..3 steps, capped at 50), so the slider shows volume steps in DoP mode and dB in PCM mode"""
        for ui, k in zip(range(7), (0, 0, 1, 1, 2, 2, 3)):
            self.run_ui('wait 300\nquit\n', state={'dsd_gain': ui})
            self.assertIn(f'DSD Gain {k} (setting {ui})', self.ui_err)
        play = 'wait 300\ntapt Settings\nwait 300\ntapt Play\nwait 300\ntapt Vol & DSD\nwait 200\n'
        self.run_ui(play + 'expect +1 VOL\nquit\n', state={'dsd_gain': 3, 'dsd_mode': 1})
        self.run_ui(play + 'expect +3 dB\nexpectno +1 VOL\nquit\n', state={'dsd_gain': 3, 'dsd_mode': 2})

    def test_volume_per_output_memory(self):
        """stock setting 115: each output keeps its own level; switching back returns it"""
        r = self.tz_root('Asia/Tbilisi', state={'volume': 30})
        dev = 'tapt Settings\nwait 200\ntapt Output\nwait 300\n'
        self.run_ui('wait 300\n' + dev + 'tapt Analog\nwait 300\ntapt S/PDIF\nwait 300\nexpect VOL 30\n' +
                    'key 105\n' * 20 + 'wait 300\nexpect VOL 10\ntapt S/PDIF\nwait 300\ntapt Analog\nwait 300\n'
                    'expect VOL 30\ntapt Analog\nwait 300\ntapt S/PDIF\nwait 300\nexpect VOL 10\nquit\n', root=r)

    def test_language(self):
        """stock sys_set language: stock's 13 languages less Thai, in language.ini's order; the CFW's strings from lang.tsv, stock's own
        wording where it has the same English; a change rebuilds the UI; every screen still fits (audit)"""
        tsv = open(os.path.join(HERE, 'lang.tsv'), encoding='utf-8').read()
        rows = [l.split('\t') for l in tsv.rstrip('\n').split('\n')]
        self.assertEqual(rows[0], ['en', 'sc', 'tc', 'jp', 'korean', 'french', 'german', 'spain', 'italian',
                                   'poland', 'russian', 'ukrainian'])
        spec = re.compile(r'%[-+#0]*\d*(?:\.\d+)?[diuxXfgsc%]')
        for r in rows[1:]:
            self.assertLess(len('\t'.join(r).encode()), 8192, r[0])               # lang_load's line buffer
            self.assertEqual(len(r), 12, r[0])
            for c in r[1:]:
                self.assertTrue(c, r[0])                                        # every language has it
                self.assertEqual(sorted(spec.findall(c)), sorted(spec.findall(r[0])), (r[0], c))   # printf-safe
                self.assertEqual(c.count('\\n'), r[0].count('\\n'), (r[0], c))                 # same option count
        files = {'usr/share/rs2player/lang.tsv': tsv}
        tr = {r[0]: r for r in rows[1:]}
        col = LANG_COL
        w = lambda en, lang: tr[en][rows[0].index(col[lang])]
        r = self.run_ui(self.SYSP + 'tapt Display\nwait 200\ntapt English\nwait 300\nexpect Polski\nexpectno \u0e20\u0e32\u0e29\u0e32\u0e44\u0e17\u0e22\ntapt Deutsch\nwait 600\nexpect Sprache / Language\n'
                        f'expect {w("Playing", 6)}\nexpect {w("Library", 6)}\ntapt {w("Device", 6)}\nwait 200\n'
                        f'expect {w("Time zone: %s", 6) % "UTC"}\n'
                        'state lang\nquit\n', files=files)
        self.assertIn('state lang=6', self.ui_err)
        self.assertIn('language german', self.ui_err)
        res = os.environ.get('STOCK_RES')
        if res:                                                                  # "Sprache / Language" is stock's own
            st = open(res + '/str/german/sys_set.ini', 'rb').read().decode('utf-16')
            self.assertIn('>Sprache / Language<', st)
        self.run_ui(f'wait 600\nexpect {w("Library", 6)}\ntapt {w("Settings", 6)}\nwait 300\ntapt {w("System", 6)}\nwait 300\n'
                    f'tapt {w("Display", 6)}\nwait 200\ntapt Deutsch\nwait 300\ntapt English\nwait 600\nexpect Library\n'
                    'expectno Mediathek\nquit\n', root=r)                       # (tapt scrolls the open list to English)

    def language_fits(self, lang):
        """Big text in each language: every label still fits, every section, the shortcut panel"""
        tsv, rows, tr = lang_table()
        files = {'usr/share/rs2player/lang.tsv': tsv}
        w = lambda en, lang: tr[en][rows[0].index(LANG_COL[lang])]
        sc = (f'wait 600\nexpect {w("Library", lang)}\naudit\ntapt {w("Settings", lang)}\nwait 300\n' +
              ''.join(f'tapt {w(x, lang)}\nwait 300\naudit\n' + ''.join(f'tapt {w(t, lang)}\nwait 300\naudit\n' for t in sub) +
                      'back\nwait 300\n'
                      for x, sub in (('Output', ()), ('Music mode', ()), ('EQ', ('Parametric EQ',)), ('MSEB', ()),
                                     ('Play', ('Vol & DSD', 'Lyrics')),
                                     ('System', ('Display', 'Shortcuts', 'Device')))) +
              f'tapt {w("Playing", lang)}\nwait 300\naudit\n'
              f'tapt {w("Library", lang)}\nwait 300\nlibtab {w("Albums", lang)}\nwait 300\n'
              f'tapt A\u2013Z\nwait 300\naudit\nquit\n')                       # the sort choices, open
        for script in (sc, 'wait 600\ndrag 240 10 240 400\nwait 600\naudit\nquit\n'):   # + the shortcut panel
            self.run_ui(script, files=files, state={'lang': lang, 'text_size': 2})
            self.assertNotIn('problems', ''.join(l for l in self.ui_err.splitlines() if ' 0 problems' not in l), lang)
            self.assertIn(' 0 problems', self.ui_err)

    def test_time_zone_picker(self):
        """stock Time setting > zone: CLDR names from zones.txt, set as /usr/data/localtime -> /usr/share/zoneinfo/X"""
        zones = ('\ufeffen{\n    zoneStrings{\n        "Asia:Tbilisi" {\n            ec{"Tbilisi"}\n        }\n'
                 '        "Atlantic:Reykjavik" {\n            ec{"Reykjavík"}\n        }\n'
                 '        "Europe:Berlin" {\n            ec{"Berlin"}\n        }\n        "Europe:Gone" {\n'
                 '            ec{"Not installed"}\n        }\n        "Europe:Paris" {\n            ec{"Paris"}\n        }\n')
        files = {'usr/resource/str/english/zones.txt': zones, 'usr/data/.keep': ''}
        for z in ('Asia/Tbilisi', 'Atlantic/Reykjavik', 'Europe/Berlin', 'Europe/Paris'):
            files['usr/share/zoneinfo/' + z] = 'TZif'
        r = self.run_ui(self.SYSP + 'tapt Device\nwait 200\n' + 'tapt Time zone: UTC\nwait 300\ntapt Asia\nwait 300\ntapt Europe\nwait 300\n'
                        'expectno Not installed\ntapt Berlin\nwait 300\ntapt Paris\nwait 300\ntapt Set\nwait 300\n'
                        'expect Time zone: Europe/Paris\nstate vol_lock\nquit\n', files=files)
        self.assertEqual(os.readlink(r + '/usr/data/localtime'), '/usr/share/zoneinfo/Europe/Paris')
        self.assertNotIn('state vol_lock=0', self.ui_err)                             # EU: the lock stays (default on)
        self.run_ui(self.SYSP + 'tapt Device\nwait 200\n' + 'tapt Time zone: Europe/Paris\nwait 300\ntapt Europe\nwait 300\ntapt Atlantic\nwait 300\n'
                    'expect Reykjav\ntapt Set\nwait 300\nexpect Time zone: Atlantic/Reykjavik\nstate vol_lock\nquit\n', root=r)
        self.assertEqual(os.readlink(r + '/usr/data/localtime'), '/usr/share/zoneinfo/Atlantic/Reykjavik')
        self.assertIn('state vol_lock=0', self.ui_err)                                # outside: lock off (stock @0x42b310)
        self.run_ui(self.SYSP + 'tapt Device\nwait 200\n' + 'tapt Time zone\nwait 300\ntapt Cancel\nwait 300\nquit\n', root=r)
        self.assertEqual(os.readlink(r + '/usr/data/localtime'), '/usr/share/zoneinfo/Atlantic/Reykjavik')

    def test_screen_timeout_and_screen_off_keys(self):
        bl = lambda r: int(open(r + '/sys/class/backlight/backlight_pwm0/brightness').read())
        root = self.run_ui('wait 1000\nquit\n', conf={'second_ms': 20}, state={'screen_to': 1})   # 15 "s" = 300 ms
        self.assertEqual(bl(root), 0)
        root = self.run_ui('wait 1000\nkey 116\nwait 100\nquit\n', conf={'second_ms': 20}, state={'screen_to': 1})
        self.assertGreater(bl(root), 0)                                # knob press wakes it
        root = self.run_ui('wait 1000\nquit\n', conf={'second_ms': 20}, state={'screen_to': 0})
        self.assertGreater(bl(root), 0)                                # Never
        self.run_ui('wait 300\nkey 116\nkey 106\nkey 106\nwait 300\nexpect VOL 20\nkey 116\nkey 106\nwait 300\n'
                    'expect VOL 21\nquit\n', state={'volume': 20, 'vol_off': 0})
        play, pause = PX['PLAY'], PX['PAUSE']                # on the play button
        card = self.t + '/keys'
        os.makedirs(card, exist_ok=True)
        write_wav(card + '/long.wav', 44100, 16, 2, 44100 * 20, 23)
        go = f'wait 300\ntapt {card}\nwait 300\ntapt long\nwait 400\n'
        # real time (RT): still playing at the key press
        # labels are not redrawn in the dark (stock blanks the fb): each check wakes the screen first
        self.run_ui(go + f'key 116\nkey 164\nwait 300\nkey 116\nwait 300\nexpect {pause}\nkey 164\nwait 300\n'
                    f'expect {play}\nquit\n', roots=card, state={'keys_off': 0}, env_extra=RT)   # play key ignored while off
        self.run_ui(go + f'key 116\nkey 164\nwait 300\nkey 116\nwait 300\nexpect {play}\nquit\n', roots=card,
                    env_extra=RT)                                                                    # default: it pauses

    def test_screen_off_draws_nothing_and_wakes_current(self):
        # stock's display layer powers the panel down when the screen goes off (FBIOBLANK); the CFW also stops
        # drawing: the position keeps moving and the record keeps its spin, but nothing is rendered until the wake,
        # which repaints the screen with the current state
        card = self.t + '/dark'
        os.makedirs(card, exist_ok=True)
        write_wav(card + '/song.wav', 44100, 16, 2, 44100 * 6, 24)
        # waits on the engine, not the clock (a fixed wait for "0:01" failed in 2 of 3 full runs): playing 1 s in, then
        # dark; on the wake the time shown is the engine's own, 2.5 s+ on
        self.run_ui(f'wait 300\ntapt {card}\nwait 300\ntapt song\nwait 300\ntapt Playing\nwaitpos 1000\nengstate\n'
                    'key 116\nwait 200\nframes\nwait 2250\n' + 'wait 37\nframes\n' * 7 +
                    'key 116\nwait 400\nframes\nengstate\nquit\n',
                    roots=card, env_extra=RT)
        e = [(int(p), int(r), t) for p, r, t in re.findall(r'^engstate 1 pos (\d+) rate (\d+) shown (\S+)$', self.ui_err, re.M)]
        self.assertEqual(len(e), 2, self.ui_err[-800:])                  # playing both times
        sec = lambda t: int(t.split(':')[0]) * 60 + int(t.split(':')[1])
        self.assertGreaterEqual(e[1][0] - e[0][0], e[0][1] * 2.5)       # the music went on in the dark
        self.assertIn(sec(e[1][2]), (e[1][0] // e[1][1] - 1, e[1][0] // e[1][1]))   # the wake shows where it is
        f = [int(x) for x in re.findall(r'^frames (\d+) sleep \d+$', self.ui_err, re.M)]
        sl = [int(x) for x in re.findall(r'^frames \d+ sleep (\d+)$', self.ui_err, re.M)]
        self.assertEqual(len(set(f[:8])), 1, self.ui_err[-800:])         # 2.5 s in the dark: not one frame
        self.assertGreater(max(sl[1:8]), 100, sl)                        # no refresh / touch / animation timer: the loop
        self.assertLessEqual(sl[8], 40)                                  # may sleep to the next tick (one sample can land
        self.assertGreater(f[8], f[7])                                   # just before it); awake: short; the wake draws
        self.assertEqual(self.ui_err.count('screen off, fb blanked'), 1)
        self.assertEqual(self.ui_err.count('screen on'), 1)
        self.assertGreater(len(self.ui_out), 44100 * 8 * 2)             # and the music played on in the dark

    def test_fn_key_actions_and_key_lock(self):
        """stock Fn key (setting 144, list @0x4eed60, press @0x460cc0): Key lock (default) / Screen on/off /
        Vertical flip (180°). The Fn key is KEY_FN 464 on md-gpio-keys; it still works while the keys are locked."""
        bl = lambda r: int(open(r + '/sys/class/backlight/backlight_pwm0/brightness').read())
        # default = Key lock: Fn locks (touch and volume ignored), Fn again unlocks
        self.run_ui('wait 300\nkey 464\nwait 300\nexpect LOCKED\ntapt Settings\nwait 300\nexpect Storage\nkey 106\n'
                    'wait 300\nexpect VOL 20\nkey 464\nwait 300\nexpectno LOCKED\ntapt Settings\nwait 300\n'
                    'expect Music mode\nquit\n', state={'volume': 20})
        # Screen on / off: off, then on again
        root = self.run_ui('wait 300\nkey 464\nwait 200\nquit\n', state={'fn_mode': 1})
        self.assertEqual(bl(root), 0)
        root = self.run_ui('wait 300\nkey 464\nwait 200\nkey 464\nwait 200\nquit\n', state={'fn_mode': 1})
        self.assertGreater(bl(root), 0)
        # Vertical flip: the rotation setting toggles, and the picture is drawn flipped
        r0 = self.run_ui('wait 400\nshot s\nquit\n')
        r1 = self.run_ui('wait 400\nkey 464\nwait 300\nshot s\nstate rotation\nkey 464\nwait 300\nstate rotation\nquit\n',
                         state={'fn_mode': 2})
        self.assertIn('state rotation=1', self.ui_err)
        self.assertIn('state rotation=0', self.ui_err)
        a = open(r0 + '/shots/s.ppm', 'rb').read().split(b'\n255\n', 1)[1]
        b = open(r1 + '/shots/s.ppm', 'rb').read().split(b'\n255\n', 1)[1]
        W, H = 480, 800
        pix = lambda img, x, y: img[(y * W + x) * 3:(y * W + x) * 3 + 3]
        same = sum(pix(a, x, y) == pix(b, W - 1 - x, H - 1 - y) for y in range(0, H, 9) for x in range(0, W, 7))
        self.assertGreater(same / ((H // 9 + 1) * (W // 7 + 1)), 0.95)
        # Fn works while locked; the other keys don't
        self.run_ui('wait 300\nkey 464\nwait 200\nkey 115\nwait 200\nexpect VOL 20\nkey 464\nwait 200\nkey 115\n'
                    'wait 200\nexpect VOL 21\nquit\n', state={'volume': 20})
        # the setting: stock's three entries; picking one stores fn_mode
        play = 'wait 300\ntapt Settings\nwait 300\ntapt System\nwait 300\ntapt Hardware\nwait 200\n'
        self.run_ui(play + 'tapt Key lock\nwait 300\ntapt Vertical flip (180\u00b0)\nwait 300\nstate fn_mode\nquit\n')
        self.assertIn('state fn_mode=2', self.ui_err)
        self.run_ui(play + 'expect Screen on / off\nquit\n', state={'fn_mode': 1})

    def test_inline_remote_as_stock(self):
        """stock "In-line remote" (line_control, @0x47bb00): default off; "on" / "off" into the earpods ADC switch at start
        and on change; off = the remote's keys are ignored, the device keys still work"""
        sw = 'sys/devices/platform/earpods_adc/earpods_adc/earpods_adc_sw'
        f = {sw: '0\n'}
        r = self.run_ui('wait 300\nrkey 115\nwait 300\nexpect VOL 20\nkey 115\nwait 300\nexpect VOL 21\nquit\n',
                        state={'volume': 20}, files=f)
        self.assertEqual(open(r + '/' + sw).read().strip(), 'off')                    # default off, written at start
        r = self.run_ui('wait 300\nrkey 115\nwait 300\nexpect VOL 21\nquit\n', state={'volume': 20, 'remote': 1}, files=f)
        self.assertEqual(open(r + '/' + sw).read().strip(), 'on')
        self.run_ui('wait 300\ntapt Settings\nwait 300\ntapt System\nwait 300\ntapt Hardware\nwait 200\ntapt In-line remote\nwait 300\n'
                    'state remote\nquit\n', root=r)
        self.assertIn('state remote=0', self.ui_err)
        self.assertEqual(open(r + '/' + sw).read().strip(), 'off')                    # switched off in Settings

    def test_idle_power_off(self):
        conf = {'sleep_minute_ms': 100, 'sleep_grace_ms': 500}         # 10 "min" idle = 1 s, then 0.5 s countdown
        self.run_ui('wait 1300\nexpect Nothing playing\nwait 900\nquit\n', conf=conf, state={'idle_off': 1}, expect=44)
        self.run_ui('wait 1300\ntapt Cancel\nwait 900\nquit\n', conf=conf, state={'idle_off': 1})   # Cancel restarts the idle clock
        self.run_ui('wait 2000\nquit\n', conf=conf, state={'idle_off': 0})

    def test_idle_power_off_never_on_external_power(self):
        """the owner's rule: with a computer or a charger on the cable the DAP never offers to power off when idle, and
        a countdown already up when one is plugged in goes away (CFW differs: stock powers off on a charger)"""
        conf = {'sleep_minute_ms': 100, 'sleep_grace_ms': 1500, 'charge_poll_ms': 50}
        ac = dict(self.chg_files(online=0), **{self.PS + 'ac/online': '1\n'})
        for name, files in (('computer', self.chg_files(udc='configured')), ('usb charger', self.chg_files()),
                            ('wall adapter', ac)):
            self.run_ui('wait 2500\nexpectno Nothing playing\nquit\n', conf=conf, state={'idle_off': 1}, files=files)
            self.assertNotIn('power-off countdown', self.ui_err, name)    # not even for a moment
        self.run_ui('wait 1300\nexpect Nothing playing\nwait 1500\nquit\n', conf=conf, state={'idle_off': 1},
                    files=self.chg_files(online=0), expect=44)            # no cable: powers off
        r = self.run_ui('wait 200\nquit\n', files=self.chg_files(online=0), conf=conf)
        th = threading.Thread(target=lambda: (time.sleep(1.6), open(r + '/' + self.PS + 'usb/online', 'w').write('1\n')))
        th.start()                                                        # charger plugged in mid-countdown
        self.run_ui('wait 1300\nexpect Nothing playing\nwait 1200\nexpectno Nothing playing\nwait 1000\nquit\n',
                    root=r, conf=conf, state={'idle_off': 1})
        th.join()

    def test_battery_log_as_stock(self):
        """stock @0x4877c0: TF1's battery_log.txt, if there, gets "date time N%" whenever the percent changes; the CFW
        adds the mV and "charging", writes at each start, and never creates the file"""
        log = 'usr/data/mnt/sd_0/battery_log.txt'
        files = dict(self.chg_files(cap=57), **{self.PS + 'battery/voltage_now': '4041000\n',
                                                 self.PS + 'battery/status': 'Charging\n',
                                                 'usr/data/mnt/sd_0/song.txt': ''})   # TF1's dir is there
        r = self.run_ui('wait 500\nquit\n', files=files)
        self.assertFalse(os.path.exists(r + '/' + log))                   # no file: no log, none made
        th = threading.Thread(target=lambda: (time.sleep(1.0), open(r + '/' + log, 'w').close()))
        th.start()                                    # no file at the check: TF1 isn't asked again (5x a second) until
        self.run_ui('wait 3000\nquit\n', root=r)       # the percent changes (audit 2026-12-30)
        th.join()
        self.assertEqual(open(r + '/' + log).read(), '')
        os.remove(r + '/' + log)
        files[log] = ''
        r = self.run_ui('wait 300\nquit\n', files=files)
        line = r'\d{4}-\d\d-\d\d \d\d:\d\d:\d\d '
        self.assertRegex(open(r + '/' + log).read(), '^' + line + '57% 4041 mV charging\n$')
        th = threading.Thread(target=lambda: (time.sleep(1.0), open(r + '/' + self.PS + 'battery/status', 'w').write('Full\n'),
                                              open(r + '/' + self.PS + 'battery/capacity', 'w').write('58\n')))
        th.start()
        self.run_ui('wait 7000\nquit\n', root=r)                          # a start writes; then only a change does
        th.join()
        self.assertRegex(open(r + '/' + log).read(),
                         '^' + line + '57% 4041 mV charging\n' + line + '57% 4041 mV charging\n' + line + '58% 4041 mV\n$')

    def test_battery_low_warnings_and_charging_symbol(self):
        """stock @0x4877c0: off power, "Low power / Please recharge battery" once on entering 15..11, 10..6, 5..1 %;
        0 % -> "Battery exhausted", power off after 5 s; none of it on power. Charging (battery/status): the status
        line shows the charge symbol (stock's reads mp2731-charger/status, absent on the RS2 II)"""
        conf = {'charge_poll_ms': 50, 'exhaust_ms': 800}
        low = 'toast: Low power\nPlease recharge battery'
        r = self.run_ui('wait 1000\nquit\n', conf=conf, files=self.chg_files(cap=14, online=0))
        self.assertEqual(self.ui_err.count(low), 1)                       # once, not every check
        th = threading.Thread(target=lambda: (time.sleep(1.0),
                                              open(r + '/' + self.PS + 'battery/capacity', 'w').write('9\n')))
        th.start()                                                        # next band down: warned again
        self.run_ui('wait 7000\nquit\n', root=r, conf=conf)
        th.join()
        self.assertEqual(self.ui_err.count(low), 2)
        for cap, online in ((20, 0), (14, 1)):                            # above 15 %, or charging: quiet
            self.run_ui('wait 1000\nquit\n', conf=conf, files=self.chg_files(cap=cap, online=online))
            self.assertNotIn(low, self.ui_err, (cap, online))
        self.run_ui('wait 500\nexpect Battery exhausted\nwait 1000\nquit\n', conf=conf,
                    files=self.chg_files(cap=0, online=0), expect=44)
        self.run_ui('wait 1500\nexpectno Battery exhausted\nquit\n', conf=conf, files=self.chg_files(cap=0, online=1))
        chg = dict(self.chg_files(cap=57), **{self.PS + 'battery/status': 'Charging\n'})
        self.run_ui('wait 500\nexpect \uf0e7 57%\nquit\n', conf=conf, files=chg)
        chg[self.PS + 'battery/status'] = 'Full\n'
        self.run_ui('wait 500\nexpect 57%\nexpectno \uf0e7\nquit\n', conf=conf, files=chg)

    def test_sleep_timer_pause_only(self):
        card = self.t + '/sleep2'
        os.makedirs(card, exist_ok=True)
        write_wav(card + '/long.wav', 44100, 16, 2, 44100 * 30, 25)
        root = self.run_ui(f'wait 300\ntapt {card}\nwait 300\ntapt long\nwait 300\ndrag 240 10 240 400\nwait 500\n'
                           f'tapt Sleep timer\nwait 2500\nexpectno Shutting down\nexpect {PX["PLAY"]}\n'
                           'wait 600\nquit\n', roots=card, conf={'sleep_minute_ms': 100, 'sleep_grace_ms': 300},
                           state={'sleep_action': 1}, env_extra=RT)   # exit 0: no power-off

    def test_restore_defaults(self):
        sysp = 'wait 300\ntapt Settings\nwait 300\ntapt System\nwait 300\ntapt Device\nwait 200\ntapt Restore defaults\nwait 300\n'
        root = self.run_ui(sysp + 'tapt Cancel\nwait 300\nquit\n', state={'volume': 33})
        self.assertTrue(os.path.exists(root + '/data/rs2player.state'))
        open(root + '/data/rs2player.resume', 'w').write('/x\n0 0\n')
        self.run_ui(sysp + 'shot restore\ntapt Reset\nwait 300\nquit\n', root=root, expect=43)
        self.assertFalse(os.path.exists(root + '/data/rs2player.state'))
        self.assertFalse(os.path.exists(root + '/data/rs2player.resume'))

    def test_about_and_battery_percent(self):
        bat = {'sys/class/power_supply/battery/capacity': '57\n'}
        self.run_ui('wait 300\nexpect 57%\ntapt Settings\nwait 300\ntapt System\nwait 300\ntapt Device\nwait 200\nexpect rs2player 0.2\n'
                    'expect GB free of\nexpect Battery: 57 %\nquit\n', files=bat)
        self.run_ui('wait 300\nexpectno 57%\nquit\n', files=bat, state={'bat_pct': 0})
        self.run_ui('wait 300\ntapt Settings\nwait 300\ntapt System\nwait 300\ntapt Display\nwait 200\ntapt Battery %\nwait 300\n'
                    'expectno 57%\nstate bat_pct\nquit\n', files=bat)
        self.assertIn('state bat_pct=0', self.ui_err)

    # --- TF1 / TF2: real mounts at sd_0 / sd_1 (tmpfs gives each card its own size)
    def cards(self, *sizes, music=None):
        """sizes: tmpfs size per card (None: not inserted, empty mount point); music: {card: [album folders]}"""
        base = tempfile.mkdtemp(dir=self.t)
        roots = []
        for i, size in enumerate(sizes):
            m = f'{base}/data/mnt/sd_{i}'
            os.makedirs(m)
            if size:
                subprocess.run(['mount', '-t', 'tmpfs', '-o', 'size=' + size, 'tmpfs', m], check=True)
                self.addCleanup(subprocess.run, ['umount', '-l', m])
                for n, al in enumerate((music or {}).get(i, [])):
                    os.makedirs(f'{m}/Artist/{al}')
                    write_wav(f'{m}/Artist/{al}/song {i}{n}.wav', 44100, 16, 2, 4410, 40 + n)
            roots.append(m)
        return ':'.join(roots)

    ABOUT = 'wait 300\ntapt Settings\nwait 300\ntapt System\nwait 300\ntapt Device\nwait 200\n'

    @unittest.skipUnless(os.geteuid() == 0, 'needs root (tmpfs mounts)')
    def test_tf1_tf2_different_sizes(self):
        r = self.cards('2000000000', '5000000000', music={0: ['One'], 1: ['Two']})
        self.run_ui('libwait\nexpect TF1\nexpect TF2\nlibtab Albums\nexpect 2 albums\nexpect One\nexpect Two\n'
                    'libtab Files\ntapt TF2\nexpect Artist\nquit\n', roots=r)
        self.run_ui(self.ABOUT + 'expect TF1: 2.0 GB free of 2.0 GB\nexpect TF2: 5.0 GB free of 5.0 GB\nquit\n', roots=r)

    @unittest.skipUnless(os.geteuid() == 0, 'needs root (tmpfs mounts)')
    def test_tf1_tf2_same_size_clones_stay_apart(self):
        r = self.cards('4000000000', '4000000000', music={0: ['Same'], 1: ['Same']})
        self.run_ui('libwait\nexpect TF1\nexpect TF2\nlibtab Albums\nexpect 2 albums\nquit\n', roots=r)   # one per card
        self.run_ui(self.ABOUT + 'expect TF1: 4.0 GB free of 4.0 GB\nexpect TF2: 4.0 GB free of 4.0 GB\nquit\n', roots=r)
        self.run_ui('libwait\ntapt TF2\ntapt Artist\ntapt Same\ntapt song 10\nwait 600\nquit\n', roots=r,
                    env_extra=RT)
        self.assertTrue(self.ui_log.startswith('open 44100'), self.ui_log)   # TF2's copy plays

    @unittest.skipUnless(os.geteuid() == 0, 'needs root (tmpfs mounts)')
    def test_tf1_only(self):
        r = self.cards('3000000000', None, music={0: ['One']})
        self.run_ui('libwait\nexpect TF1\nexpectno TF2\nlibtab Albums\nexpect 1 albums\nquit\n', roots=r)
        self.run_ui(self.ABOUT + 'expect TF1: 3.0 GB free of 3.0 GB\nexpectno TF2:\nquit\n', roots=r)

    @unittest.skipUnless(os.geteuid() == 0, 'needs root (tmpfs mounts)')
    def test_tf2_only(self):
        r = self.cards(None, '3000000000', music={1: ['Two']})
        self.run_ui('libwait\nexpectno TF1\nexpect TF2\nlibtab Albums\nexpect 1 albums\nexpect Two\nquit\n', roots=r)
        self.run_ui(self.ABOUT + 'expectno TF1:\nexpect TF2: 3.0 GB free of 3.0 GB\nquit\n', roots=r)

    @unittest.skipUnless(os.geteuid() == 0, 'needs root (tmpfs mounts)')
    def test_tf2_out_between_boots_then_back(self):
        r = self.cards('2000000000', '5000000000', music={0: ['One'], 1: ['Two']})
        tf2 = r.split(':')[1]
        root = self.run_ui('libwait\ntapt TF2\ntapt Artist\ntapt Two\ntapt song 10\nwait 600\nquit\n', roots=r,
                           state={'resume': 2}, env_extra=RT)                   # left playing a TF2 track
        subprocess.run(['umount', tf2], check=True)                             # TF2 out
        self.run_ui('libwait\nexpect TF1\nexpectno TF2\nlibtab Albums\nexpect 1 albums\nexpectno Two\nquit\n',
                    roots=r, root=root, state={'resume': 2}, env_extra=RT)      # no crash, TF2's album gone
        self.assertIn(tf2 + '/Artist/Two', open(root + '/data/rs2lib.tsv').read())   # its tags are kept
        subprocess.run(['mount', '-t', 'tmpfs', '-o', 'size=5000000000', 'tmpfs', tf2], check=True)
        os.makedirs(tf2 + '/Artist/Two')
        write_wav(tf2 + '/Artist/Two/song 10.wav', 44100, 16, 2, 4410, 40)
        self.run_ui('libwait\nexpect TF2\nlibtab Albums\nexpect 2 albums\nquit\n', roots=r, root=root, state={'resume': 0})

    MMC = 'sys/devices/platform/md_ingenic,{}/'
    MMC_D = 'sys/bus/platform/drivers/md_ingenic,mmc/'

    def mmc_card(self, host, n, name, serial):
        c = self.MMC.format(host) + f'mmc_host/mmc{n}/mmc{n}:d555/'
        return {c + 'name': name + '\n', c + 'serial': serial + '\n'}

    def test_card_misread_reread(self):
        """boot misread (warm reboots, the 1 TB card, either slot): the kernel names the card "SD032" with serial
        0xffffffff. Stock has no software re-read, its driver reads a card again only when it goes in (2026-12-18).
        So the player reboots, and the Reboot cuts the card power, as a power-on: at most 2 in a row
        (/usr/data/sdboot/reread), then the old controller restart (unbind + bind, at most 3), which the stock driver
        doesn't undo cleanly. A card read right clears the count"""
        bad, good = ('SD032', '0xffffffff'), ('SN01T', '0x8ee3acab')
        log = 'usr/data/sdboot/log'
        def run(cards, reread=None, expect=0, script='wait 2600\nquit\n'):
            files = {self.MMC_D + 'unbind': '', self.MMC_D + 'bind': '', log: ''}
            for c in cards:
                files.update(c)
            if reread is not None: files['usr/data/sdboot/reread'] = reread
            root = self.run_ui(script, files=files, expect=expect)
            rr = root + '/usr/data/sdboot/reread'
            return (open(root + '/' + self.MMC_D + 'unbind').read(), open(root + '/' + self.MMC_D + 'bind').read(),
                    open(rr).read() if os.path.exists(rr) else None, open(root + '/' + log).read())
        u, b, rr, bl = run([self.mmc_card('mmc.1', 1, *bad)], expect=43)          # TF1: a reboot, not a restart
        self.assertEqual((u, b, rr), ('', '', '1\n'))
        self.assertRegex(bl, r'^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d TF1 misread \(SD032, serial ffffffff\): '
                             r're-reading it \(card power off, reboot\), try 1\n$')
        self.assertEqual(run([self.mmc_card('mmc.1', 1, *bad)], '1\n', 43)[2], '2\n')      # the second try
        u, b, rr, bl = run([self.mmc_card('mmc.1', 1, *bad)], '2\n', script='wait 4600\nquit\n')   # then the old way
        self.assertEqual((u, b, rr, bl), ('md_ingenic,mmc.1', 'md_ingenic,mmc.1', '2\n', ''))
        self.assertEqual(self.ui_err.count('re-identifying'), 3)
        self.assertEqual(run([self.mmc_card('mmc.1', 1, *good)], '2\n'), ('', '', None, ''))   # read right: count cleared
        u, b, rr, bl = run([self.mmc_card('mmc.1', 1, *good), self.mmc_card('mmc.0', 0, *bad)], expect=43)
        self.assertEqual((u, b, rr), ('', '', '1\n'))                                     # TF2 too, TF1 in or not
        self.assertIn(' TF2 misread (SD032, serial ffffffff): re-reading it', bl)
        self.assertEqual(run([], '1\n'), ('', '', '1\n', ''))                              # no card: count kept

    def test_card_in_but_not_read_reread(self):
        """the driver saw a card go in ("present" Y) but it never came up (2026-12-18: "card never left busy state",
        error -145, three times, then no card): after 10 s the same re-read as a misread. "present" N (empty slot) or a
        card that came up: nothing"""
        pres = lambda host, v: {self.MMC.format(host) + 'present': v + '\n'}
        r = self.run_ui('wait 9000\nquit\n', files={**pres('mmc.1', 'Y')})              # not yet: the kernel retries
        self.assertNotIn('re-reading', self.ui_err)
        c = {'unread_ms': 2000}                                                          # the rest: a 2 s wait
        r = self.run_ui('wait 3500\nquit\n', conf=c, files={**pres('mmc.1', 'Y'), 'usr/data/sdboot/log': ''}, expect=43)
        self.assertIn('rs2player: TF1 in but not read: re-reading it (card power off, reboot), try 1', self.ui_err)
        self.assertEqual(open(r + '/usr/data/sdboot/reread').read(), '1\n')
        self.run_ui('wait 3500\nquit\n', conf=c, files={**pres('mmc.1', 'N'), **pres('mmc.0', 'N')})
        d = self.MMC_D
        r = self.run_ui('wait 3500\nquit\n', conf=c, files={**pres('mmc.1', 'Y'), 'usr/data/sdboot/reread': '2\n',
                                                     d + 'unbind': '', d + 'bind': ''})
        self.assertEqual(open(r + '/' + d + 'unbind').read(), '')   # 2 tries done: no controller restart (misreads only)
        self.run_ui('wait 3500\nquit\n', conf=c, files={**pres('mmc.1', 'Y'), **self.mmc_card('mmc.1', 1, 'SN01T', '0x8ee3acab')})
        self.assertNotIn('re-reading', self.ui_err)

    def mem_word(self, root):                       # GPIO port C PxPAT0C, as card_power_off() writes it
        with open(root + '/dev/mem', 'rb') as f:
            f.seek(0x10010248)
            return struct.unpack('<I', f.read(4))[0]

    def fake_mem(self, root):
        os.makedirs(root + '/dev', exist_ok=True); os.makedirs(root + '/proc', exist_ok=True)
        with open(root + '/dev/mem', 'wb') as f: f.truncate(0x10011000)     # sparse

    def test_reboot_cuts_card_power_once_cards_unmounted(self):
        """Reboot (the re-read, and every Reboot): the shutdown helper drives the shared card power (GPIO PC27) low once
        rcK runs and no card is mounted. Never while a card is in /proc/mounts, nor before rcK: the kernel drops the
        mount from /proc/mounts while exFAT's umount still writes the volume clean (seen on the DAP, 18153a41). Power
        off and an unreadable /proc/mounts: no cut"""
        d = tempfile.mkdtemp(dir=self.t)                # the shutdown's processes, as the helper sees them
        rck = lambda: subprocess.Popen([d + '/rcK', '30'], executable='/bin/sleep')
        root = tempfile.mkdtemp(dir=self.t)
        self.fake_mem(root)
        mounts = root + '/proc/mounts'
        open(mounts, 'w').write('ubi0:data /usr/data ubifs rw 0 0\n/dev/mmcblk0p1 /usr/data/mnt/sd_0 exfat rw 0 0\n')
        log = root + '/s.log'
        env = dict(os.environ, RS2_SYSROOT=root, RS2_CARD_CYCLE='1', RS2_TRACE_ONLY=d)
        tr = subprocess.Popen([*BIN, '--shutdown-trace', log, '3500'], env=env)
        time.sleep(0.8)
        self.assertEqual(self.mem_word(root), 0)                                  # a card mounted: power stays
        open(mounts, 'w').write('ubi0:data /usr/data ubifs rw 0 0\n')
        time.sleep(0.6)
        self.assertEqual(self.mem_word(root), 0)                                  # gone from mounts, no rcK yet: stays
        k = rck(); self.addCleanup(k.kill)
        time.sleep(0.5)
        self.assertEqual(self.mem_word(root), 1 << 27)                            # rcK runs: PC27 cleared
        tr.wait()
        self.assertEqual(open(log).read().count('card power off'), 1)             # once
        k2 = rck(); self.addCleanup(k2.kill)                                      # rcK running in the cases below
        r2 = tempfile.mkdtemp(dir=self.t)
        self.fake_mem(r2)
        open(r2 + '/proc/mounts', 'w').write('/dev/mmcblk0p1 /usr/data/mnt/sd_0 exfat ro 0 0\n')   # still mounted
        subprocess.run([*BIN, '--shutdown-trace', r2 + '/s.log', '600'], env=dict(env, RS2_SYSROOT=r2))
        self.assertEqual(self.mem_word(r2), 0, 'mounted')
        for kind, extra in (('no RS2_CARD_CYCLE', {}), ('no mounts', {'RS2_CARD_CYCLE': '1'})):
            r2 = tempfile.mkdtemp(dir=self.t)
            self.fake_mem(r2)
            if kind == 'no RS2_CARD_CYCLE': open(r2 + '/proc/mounts', 'w').write('')
            e = dict(os.environ, RS2_SYSROOT=r2, RS2_TRACE_ONLY=d, **extra)
            subprocess.run([*BIN, '--shutdown-trace', r2 + '/s.log', '600'], env=e)
            self.assertEqual(self.mem_word(r2), 0, kind)
        # through the player: Reboot asks for the cut, Power off doesn't
        for script, code, word in (('tapt Reboot\nwait 300\ntapt OK\n', 43, 1 << 27), ('tapt Power off\nwait 300\ntapt Power off\n', 44, 0)):
            r3 = self.run_ui('quit\n')
            self.fake_mem(r3)
            open(r3 + '/proc/mounts', 'w').write('')
            self.run_ui(self.SYSP + 'tapt Device\nwait 200\n' + script + 'wait 300\nquit\n', root=r3, expect=code,
                        env_extra={'RS2_TRACE_MS': '700', 'RS2_TRACE_ONLY': d})
            t0 = time.time()
            while time.time() - t0 < 3 and self.mem_word(r3) != word: time.sleep(0.05)
            time.sleep(0.8)
            self.assertEqual(self.mem_word(r3), word, code)

    def test_tf2_hot_plug_while_running(self):
        # a change in /sys/class/block's mmc devices runs /etc/sdboot/cards; then Files, About and the library follow
        base = tempfile.mkdtemp(dir=self.t)
        tf1, tf2, blk = base + '/data/mnt/sd_0', base + '/data/mnt/sd_1', base + '/sysblk'
        for d in (tf1, tf2, blk): os.makedirs(d)
        os.makedirs(tf1 + '/Artist/One'); write_wav(tf1 + '/Artist/One/a.wav', 44100, 16, 2, 4410, 50)
        os.symlink('x', blk + '/mmcblk0'); os.symlink('x', blk + '/mmcblk0p1'); os.symlink('x', blk + '/loop0')
        cmd = base + '/cards'                       # stands in for /etc/sdboot/cards: "mounts" TF2 by its music
        open(cmd, 'w').write(f'#!/bin/sh\necho run >> {base}/log\nif [ -L {blk}/mmcblk1 ]; then mkdir -p {tf2}/Artist/Two; '
                             f'cp {tf1}/Artist/One/a.wav {tf2}/Artist/Two/b.wav; else rm -rf {tf2}/Artist; fi\n')
        os.chmod(cmd, 0o755)

        def plug():
            time.sleep(2.5); os.symlink('x', blk + '/mmcblk1'); os.symlink('x', blk + '/mmcblk1p1')   # TF2 in
            time.sleep(4.5); os.remove(blk + '/mmcblk1p1'); os.remove(blk + '/mmcblk1')            # and out
        th = threading.Thread(target=plug); th.start()
        try:
            self.run_ui('libwait\nexpect TF1\nexpectno TF2\nlibtab Albums\nexpect 1 albums\nwait 4000\nexpect 2 albums\n'
                        'expect Two\nlibtab Files\nexpect TF2\nwait 4500\nexpectno TF2\nlibtab Albums\nexpect 1 albums\n'
                        'expectno Two\nquit\n', roots=f'{tf1}:{tf2}',
                        env_extra={'RS2_BLOCK_DIR': blk, 'RS2_CARDS_CMD': cmd})
        finally:
            th.join()
        self.assertEqual(open(base + '/log').read().split(), ['run', 'run'])   # once per change, not every second

    def test_card_mounted_late_keeps_its_tags_and_resumes(self):
        """boot misread: the player starts before TF1 is mounted (re-identified, mounted ~3 s later). The rescan takes
        the card's tags from the cache (no full re-read) and the saved queue comes back, paused, once the card is in"""
        base = tempfile.mkdtemp(dir=self.t)
        tf1, blk, stash = base + '/data/mnt/sd_0', base + '/sysblk', base + '/stash'
        for d in (tf1, blk, stash): os.makedirs(d)
        os.makedirs(stash + '/Artist/One')
        smp = {}
        for k, n in enumerate('ab'):
            smp[n] = write_wav(f'{stash}/Artist/One/{n}.wav', 44100, 16, 2, 44100, 50 + k)
            os.utime(f'{stash}/Artist/One/{n}.wav', (1700000000, 1700000000))
        sz = os.path.getsize(stash + '/Artist/One/a.wav')
        rows = ''.join(f'{tf1}/Artist/One/{n}.wav\t{sz}\t1700000000\t{k + 1}\t1\tCached {n}\tCached Artist\tCached Album'
                       f'\tCached Artist\tCached Genre\n' for k, n in enumerate('ab'))
        os.symlink('x', blk + '/loop0')
        cmd = base + '/cards'                       # stands in for /etc/sdboot/cards: TF1 "mounts" once its device is back
        open(cmd, 'w').write(f'#!/bin/sh\n[ -L {blk}/mmcblk0 ] && mv {stash}/Artist {tf1}/\n')
        os.chmod(cmd, 0o755)

        def card_back():
            time.sleep(2.5); os.symlink('x', blk + '/mmcblk0'); os.symlink('x', blk + '/mmcblk0p1')
        th = threading.Thread(target=card_back); th.start()
        try:
            self.run_ui('wait 300\nkey 164\nwait 300\nwait 5000\nkey 164\nwait 400\nkey 164\nwait 200\ntapt Library\n'
                        'wait 300\nlibtab Albums\nwait 300\nexpect Cached Album\nquit\n', roots=tf1,
                        env_extra={'RS2_BLOCK_DIR': blk, 'RS2_CARDS_CMD': cmd, 'RS2_SINK_RT': '1'},
                        files={'data/rs2lib.tsv': 'rs2lib 1\n' + rows,
                               'data/rs2player.resume': '@lib\tCached Album\tCached Artist\t\n1 0\n'})
        finally:
            th.join()
        self.assertGreater(len(self.ui_out), 0)        # play before the card: nothing; after: the saved track b
        self.assertEqual(self.ui_out, expected_s32(smp['b'], 16, 2)[:len(self.ui_out)])

    def test_usb_disk_hot_plug_while_running(self):
        # a USB disk (sd*) in / out runs /etc/sdboot/cards like a card; its music shows as "USB" (udisk_0/disk_N);
        # partitions (sda1) and non-disks (loop0) change nothing
        base = tempfile.mkdtemp(dir=self.t)
        tf1, ud, blk = base + '/data/mnt/sd_0', base + '/data/mnt/udisk_0', base + '/sysblk'
        for d in (tf1, ud, blk): os.makedirs(d)
        os.makedirs(tf1 + '/Artist/One'); write_wav(tf1 + '/Artist/One/a.wav', 44100, 16, 2, 4410, 52)
        os.symlink('x', blk + '/mmcblk0'); os.symlink('x', blk + '/loop0')
        cmd = base + '/cards'
        open(cmd, 'w').write(f'#!/bin/sh\necho run >> {base}/log\nif [ -L {blk}/sda ]; then mkdir -p {ud}/disk_1/Artist/Usb; '
                             f'cp {tf1}/Artist/One/a.wav {ud}/disk_1/Artist/Usb/u.wav; else rm -rf {ud}/disk_1; fi\n')
        os.chmod(cmd, 0o755)

        def plug():
            time.sleep(2.5); os.symlink('x', blk + '/sda'); os.symlink('x', blk + '/sda1')   # disk in
            time.sleep(1.5); os.symlink('x', blk + '/loop1')                                # not a disk
            time.sleep(3.0); os.remove(blk + '/sda1'); os.remove(blk + '/sda')              # and out
        th = threading.Thread(target=plug); th.start()
        try:
            self.run_ui('libwait\nexpectno USB\nlibtab Albums\nexpect 1 albums\nwait 4000\nexpect 2 albums\nexpect Usb\n'
                        'libtab Files\nexpect USB\nwait 4500\nexpectno USB\nlibtab Albums\nexpect 1 albums\nquit\n',
                        roots=f'{tf1}:{ud}', env_extra={'RS2_BLOCK_DIR': blk, 'RS2_CARDS_CMD': cmd})
        finally:
            th.join()
        self.assertEqual(open(base + '/log').read().split(), ['run', 'run'])

    def test_usb_disk_pulled_while_playing_from_it(self):
        # the disk goes mid-track (cards: lazy detach; reads end): playback stops at the cut, the next track (gone too)
        # is not played, the UI stays up, the USB root leaves Files, the card's music stays
        import glob
        base = tempfile.mkdtemp(dir=self.t)
        tf1, ud, blk = base + '/data/mnt/sd_0', base + '/data/mnt/udisk_0', base + '/sysblk'
        alb = ud + '/disk_1/Artist/Usb'
        for d in (tf1 + '/Artist/One', alb, blk): os.makedirs(d)
        write_wav(tf1 + '/Artist/One/c.wav', 44100, 16, 2, 4410, 52)
        write_wav(alb + '/01 a.wav', 44100, 16, 2, 44100 * 6, 53)            # 6 s each
        write_wav(alb + '/02 b.wav', 44100, 16, 2, 44100 * 6, 54)
        full = os.path.getsize(alb + '/01 a.wav') - 44
        os.symlink('x', blk + '/mmcblk0'); os.symlink('x', blk + '/sda'); os.symlink('x', blk + '/sda1')
        cmd = base + '/cards'
        open(cmd, 'w').write(f'#!/bin/sh\necho run >> {base}/log\n'); os.chmod(cmd, 0o755)
        before, done, cut = set(glob.glob(self.t + '/*/out.raw')), threading.Event(), {}

        def pull():                                    # 1.5 s after the first samples reach the sink
            while not done.is_set():
                new = [f for f in glob.glob(self.t + '/*/out.raw') if f not in before and os.path.getsize(f) > 0]
                if new: break
                time.sleep(0.05)
            else:
                return
            time.sleep(1.5)
            with open(alb + '/01 a.wav', 'r+b') as f: f.truncate(0)          # the open file: no more data
            shutil.rmtree(ud + '/disk_1')                                      # mount point gone (lazy detach)
            os.remove(blk + '/sda1'); os.remove(blk + '/sda')
            cut['at'] = os.path.getsize(new[0])
        th = threading.Thread(target=pull); th.start()
        try:
            self.run_ui('libwait\nwait 1500\nlibtab Files\nwait 300\ntapt USB\nwait 300\ntapt disk_1\nwait 300\ntapt Artist\n'
                        'wait 300\ntapt Usb\nwait 300\ntapt 01 a\nwait 7000\ntapt Library\nwait 300\nlibtab Files\nwait 300\n'
                        'hdr\nlistinfo\nexpectno USB\nexpect TF1\nquit\n',
                        roots=f'{tf1}:{ud}', env_extra={'RS2_BLOCK_DIR': blk, 'RS2_CARDS_CMD': cmd, 'RS2_SINK_RT': '1'})
        finally:
            done.set(); th.join()
        self.assertIn('at', cut, 'playback never started')
        self.assertGreater(len(self.ui_out), 0)
        self.assertLess(len(self.ui_out), cut['at'] + full * 0.25)            # stopped at the cut, b never played
        self.assertIn('run', open(base + '/log').read())                      # the pull was seen
        self.assertIn('hdr  Library|Files|0|Storage', self.ui_err)          # Files back at the storage list

    def test_files_climbs_out_of_a_folder_that_went(self):
        # second USB disk: disk_1 goes, disk_2 stays -> Files moves up to the USB root (still there), not to Storage
        base = tempfile.mkdtemp(dir=self.t)
        tf1, ud, blk = base + '/data/mnt/sd_0', base + '/data/mnt/udisk_0', base + '/sysblk'
        for d in (tf1 + '/Artist/One', ud + '/disk_1/Deep', ud + '/disk_2/Other', blk): os.makedirs(d)
        write_wav(tf1 + '/Artist/One/c.wav', 44100, 16, 2, 4410, 52)
        write_wav(ud + '/disk_1/Deep/a.wav', 44100, 16, 2, 4410, 53)
        write_wav(ud + '/disk_2/Other/b.wav', 44100, 16, 2, 4410, 54)
        for n in ('mmcblk0', 'sda', 'sdb'): os.symlink('x', blk + '/' + n)
        cmd = base + '/cards'
        open(cmd, 'w').write(f'#!/bin/sh\nif [ ! -L {blk}/sda ]; then rm -rf {ud}/disk_1; fi\n'); os.chmod(cmd, 0o755)

        def pull():
            time.sleep(7.0); os.remove(blk + '/sda')            # after the first hdr (~4 s)
        th = threading.Thread(target=pull); th.start()
        try:
            self.run_ui('libwait\nwait 1500\nlibtab Files\nwait 300\ntapt USB\nwait 300\ntapt disk_1\nwait 300\n'
                        'tapt Deep\nwait 300\nhdr\nwait 7000\nhdr\nexpect disk_2\nexpectno disk_1\n'
                        'quit\n', roots=f'{tf1}:{ud}', env_extra={'RS2_BLOCK_DIR': blk, 'RS2_CARDS_CMD': cmd})
        finally:
            th.join()
        h = [l for l in self.ui_err.splitlines() if l.startswith('hdr')]
        self.assertEqual(h[0].split('|')[1], 'Deep')
        self.assertEqual(h[1].split('|')[1], 'USB')                            # the USB root, its other disk listed

    # --- USB drive (stock "USB device mode: Storage"): /etc/sdboot/usbdrive is a stub that logs and plays the gadget
    def ud_setup(self, secs=8):
        base = tempfile.mkdtemp(dir=self.t)
        tf1, blk, g, log = base + '/data/mnt/sd_0', base + '/sysblk', base + '/gadget', base + '/log'
        os.makedirs(tf1 + '/Artist/One'); os.makedirs(blk); os.symlink('x', blk + '/mmcblk0')
        write_wav(tf1 + '/Artist/One/01 a.wav', 44100, 16, 2, 44100 * secs, 61)
        write_wav(tf1 + '/Artist/One/02 b.wav', 44100, 16, 2, 4410, 62)
        st = base + '/udc'; open(st, 'w').write('not attached\n')
        cmd = base + '/usbdrive'
        open(cmd, 'w').write(f'#!/bin/sh\necho "$1" >> {log}\nif [ "$1" = on ]; then rc=$(cat {base}/rc 2>/dev/null || echo 0)\n'
                             f'[ "$rc" = 0 ] && mkdir -p {g}/functions/mass_storage.0/lun.0 && echo /dev/mmcblk0 > '
                             f'{g}/functions/mass_storage.0/lun.0/file\nexit $rc\nfi\nrm -rf {g}\n')
        cards = base + '/cards'
        open(cards, 'w').write(f'#!/bin/sh\necho cards >> {log}\n')
        for c in (cmd, cards): os.chmod(c, 0o755)
        env = {'RS2_UDC_STATE': st, 'RS2_USBDRIVE_GADGET': g, 'RS2_USBDRIVE_CMD': cmd, 'RS2_SINK_RT': '1',
               'RS2_BLOCK_DIR': blk, 'RS2_CARDS_CMD': cards}
        self.ud = dict(base=base, tf1=tf1, st=st, g=g, log=log, blk=blk)
        return env

    def ud_set(self, state):
        with open(self.ud['st'] + '.n', 'w') as f: f.write(state + '\n')
        os.replace(self.ud['st'] + '.n', self.ud['st'])

    def ud_log(self):
        return open(self.ud['log']).read().split() if os.path.exists(self.ud['log']) else []

    def ud_wait(self, pred, t=30):
        end = time.time() + t
        while time.time() < end and not pred(): time.sleep(0.05)
        return pred()

    PLAY_A = 'libwait\nwait 1500\nlibtab Files\nwait 300\ntapt TF1\nwait 300\ntapt Artist\nwait 300\ntapt One\nwait 300\ntapt 01 a\n'

    def test_usb_drive_asked_on_plug_in_never_at_start(self):
        env = self.ud_setup()
        self.ud_set('configured')                                              # a computer already there (adb)

        def cable():
            time.sleep(2.0); self.ud_set('not attached')                       # out...
            time.sleep(3.0); self.ud_set('configured')                         # ...and in again
        th = threading.Thread(target=cable); th.start()
        try:
            self.run_ui('wait 1800\nexpectno USB device mode\nwait 5500\nexpect USB device mode\nexpect Not now\n'
                        'tapt Not now\nwait 2500\nexpectno USB device mode\nquit\n', roots=self.ud['tf1'], env_extra=env)
        finally:
            th.join()
        self.assertEqual(self.ud_log(), [])                                    # "Not now": nothing handed over

    def test_usb_drive_session_playback_stops_cards_back_queue_back(self):
        env = self.ud_setup()
        before = set(glob.glob(self.t + '/*/out.raw'))
        sink = {}

        def host():
            def playing():
                n = [f for f in glob.glob(self.t + '/*/out.raw') if f not in before and os.path.getsize(f) > 0]
                if n: sink['f'] = n[0]
                return bool(n)
            if not self.ud_wait(playing): return
            time.sleep(1.0); self.ud_set('configured')                         # the computer is plugged in
            if not self.ud_wait(lambda: 'on' in self.ud_log()): return
            sink['at_on'] = os.path.getsize(sink['f'])
            time.sleep(2.5)
            with open(self.ud['g'] + '/functions/mass_storage.0/lun.0/file', 'w') as f: f.write('\n')   # ejected
            time.sleep(2.0); self.ud_set('not attached')                       # cable out
        th = threading.Thread(target=host); th.start()
        try:
            self.run_ui(self.PLAY_A + 'wait 3500\nexpect USB device mode\ntapt Storage\nwait 1500\nexpect USB connected\n'
                        'expect TF1 on the computer\nwait 3000\nexpect USB cable may now be disconnected\nwait 4500\n'
                        'expectno USB connected\nexpectno cable may\nquit\n', roots=self.ud['tf1'], env_extra=env,
                        state={'resume': 2})
        finally:
            th.join()
        self.assertEqual(self.ud_log(), ['on', 'off'])
        self.assertLess(len(self.ui_out), sink['at_on'] + 44100 * 4 * 1.5)   # stopped at the hand-over (+ queued)
        resume = open(os.path.dirname(sink['f']) + '/data/rs2player.resume').read().split('\n')   # this run's
        self.assertEqual(resume[0], self.ud['tf1'] + '/Artist/One')            # the queue's place kept for the return
        self.assertEqual(self.ui_err.count('usb drive exit 0'), 2)

    def test_usb_drive_disconnect_before_eject_asks_first(self):
        env = self.ud_setup()
        self.ud_set('configured')
        sysp = 'libwait\nwait 300\ntapt Settings\nwait 300\ntapt System\nwait 300\n'
        self.run_ui(sysp + 'tapt Use as USB drive\nwait 1500\nexpect USB connected\ntapt Disconnect\nwait 300\n'
                    'expect Disconnect USB?\ntapt Cancel\nwait 300\nexpect USB connected\ntapt Disconnect\nwait 300\n'
                    'tapt Disconnect\nwait 1500\nexpectno USB connected\nquit\n', roots=self.ud['tf1'], env_extra=env)
        self.assertEqual(self.ud_log(), ['on', 'off'])

    def test_usb_drive_busy_card_three_tries_then_says_so(self):
        env = self.ud_setup()
        open(self.ud['base'] + '/rc', 'w').write('4\n')
        self.ud_set('configured')
        sysp = 'libwait\nwait 300\ntapt Settings\nwait 300\ntapt System\nwait 300\n'
        self.run_ui(sysp + 'tapt Use as USB drive\nwait 4000\nexpect TF1 is in use. Try again in a moment.\n'
                    'expectno USB connected\nquit\n', roots=self.ud['tf1'], env_extra=env)
        self.assertEqual(self.ud_log(), ['on', 'on', 'on'])

    def test_usb_drive_needs_a_computer_and_a_card(self):
        env = self.ud_setup()
        sysp = 'libwait\nwait 300\ntapt Settings\nwait 300\ntapt System\nwait 300\n'
        self.run_ui(sysp + 'tapt Use as USB drive\nwait 300\nexpect Connect a computer first.\nquit\n',
                    roots=self.ud['tf1'], env_extra=env)
        self.ud_set('configured')
        empty = self.ud['base'] + '/data/mnt/sd_1'; os.makedirs(empty)          # an empty mount point: no card
        self.run_ui(sysp + 'tapt Use as USB drive\nwait 300\nexpect No card to share.\nquit\n', roots=empty,
                    env_extra=env)
        self.assertEqual(self.ud_log(), [])

    def test_usb_drive_cards_left_alone_while_on_quit_gives_them_back(self):
        env = self.ud_setup()
        self.ud_set('configured')

        def plug():                                    # a card change while the cards are on the computer
            if self.ud_wait(lambda: 'on' in self.ud_log()):
                time.sleep(1.0); os.symlink('x', self.ud['blk'] + '/mmcblk1')
        th = threading.Thread(target=plug); th.start()
        sysp = 'libwait\nwait 300\ntapt Settings\nwait 300\ntapt System\nwait 300\n'
        try:
            self.run_ui(sysp + 'tapt Use as USB drive\nwait 4000\nexpect USB connected\nquit\n', roots=self.ud['tf1'],
                        env_extra=env)
        finally:
            th.join()
        self.assertEqual(self.ud_log(), ['on', 'off'])                         # no cards run; off on the way out

    def test_usb_drive_slow_to_give_cards_back_at_quit_is_no_hang(self):
        """quitting, the UI no longer comes round: a slow step on the way out (cards back from the computer) is not
        taken for a hang by the UI watchdog"""
        env = self.ud_setup()
        self.ud_set('configured')
        cmd = self.ud['base'] + '/usbdrive'
        body = open(cmd).read().split('\n', 1)
        open(cmd, 'w').write(body[0] + '\n[ "$1" = off ] && sleep 3\n' + body[1])
        sysp = 'libwait\nwait 300\ntapt Settings\nwait 300\ntapt System\nwait 300\n'
        self.run_ui(sysp + 'tapt Use as USB drive\nwait 2000\nexpect USB connected\nquit\n', roots=self.ud['tf1'],
                    env_extra={**env, 'RS2_WATCH_MS': '1500'})
        self.assertNotIn('UI stalled', self.ui_err)
        self.assertEqual(self.ud_log(), ['on', 'off'])

    def usb_drive_fits(self, lang):
        # the USB drive screen and its confirm, at Big text in each language: nothing cut, targets, contrast
        tsv, rows, tr = lang_table()
        col = LANG_COL
        w = lambda en, lang: en if lang == 2 else tr[en][rows[0].index(col[lang])]
        env = self.ud_setup()
        self.ud_set('configured')
        open(self.ud['log'], 'w').close()
        self.run_ui(f'libwait\nwait 300\ntapt {w("Settings", lang)}\nwait 300\ntapt {w("System", lang)}\nwait 300\n'
                    f'tapt {w("Use as USB drive", lang)}\nwait 1500\nexpect {w("USB connected", lang)}\naudit\n'
                    f'tapt {w("Disconnect", lang)}\nwait 300\nexpect {w("Disconnect USB?", lang)}\naudit\nquit\n',
                    roots=self.ud['tf1'], env_extra=env, files={'usr/share/rs2player/lang.tsv': tsv},
                    state={'lang': lang, 'text_size': 2})
        self.assertNotIn('problems', ''.join(l for l in self.ui_err.splitlines() if ' 0 problems' not in l), lang)
        self.assertEqual(self.ud_log(), ['on', 'off'], lang)

    def uac_stream(self, rate, frames, dop=False, fmt=0, bits=24):
        """stands in for /dev/uac_sa: format, rate, bits, then the host's stereo S32 frames"""
        w = []
        for i in range(frames):
            if dop:
                m = 0x05 if i % 2 == 0 else 0xFA
                w += [(m << 24) | (i & 0xffff) << 8, (m << 24) | ((~i) & 0xffff) << 8]
            else:
                w += [(i * 4099) & 0x7fffff00, (-(i * 131)) & 0xffffff00]
        data = struct.pack(f'<{len(w)}I', *w)
        return struct.pack('<3i', fmt, rate, bits) + data, data

    def usbdac_env(self, root_files, stream):
        log = self.t + '/usbdac.log'
        cmd = self.t + '/usbdac'
        open(cmd, 'w').write(f'#!/bin/sh\necho "$1" >> {log}\n'); os.chmod(cmd, 0o755)
        if os.path.exists(log): os.remove(log)
        root_files['uac'] = stream
        return log, {'RS2_USBDAC_CMD': cmd, 'RS2_UAC_DEV': 'fake:{root}/uac', 'RS2_SINK_RT': '1'}

    def test_usb_dac_pcm_bit_perfect_and_adb_back(self):
        """the host's PCM untouched; the Type-C port a sink while the DAC is on (as stock), so another dual-role DAP
        has to be the host; dual again after"""
        files = {'sys/class/typec/port0/port_type': '[dual] source sink\n'}
        raw, data = self.uac_stream(96000, 48000)                                # 0.5 s from the host
        log, env = self.usbdac_env(files, raw)
        open(env['RS2_USBDAC_CMD'], 'w').write(f'#!/bin/sh\necho "$1 $(cat $RS2_SYSROOT/sys/class/typec/port0/port_type)" >> {log}\n')
        self.run_ui(self.DAC_ON +
                    'wait 300\nexpect USB DAC 96 kHz\nwait 900\nexpectno USB DAC 96\nexpect USB DAC\n'
                    'tapt USB DAC (adb off while on)\nwait 300\nexpectno USB DAC  \nquit\n', files=files, env_extra=env)
        self.assertEqual(self.ui_out, data)                                       # every host sample, untouched
        self.assertEqual(self.ui_log, 'open 96000 0,0\n')                         # analog out, PCM
        self.assertEqual(open(log).read().splitlines(), ['on sink', 'off dual'])   # the role set before the gadget
        self.assertIn('usb dac format:0, rate:96000, bits:24', self.ui_err)

    def test_usb_dac_transport_keys_go_to_the_host(self):
        """stock DAC page (@0x5354e0 -> report_hid_key @0x47c9c0): play/pause, next, prev go to the host as HID usages on
        /dev/hidg0 (16-bit LE, then 00 00) and not to the DAP's player; next / prev swap with the screen turned 180°;
        DAC off: the keys are the player's again"""
        card = self.t + '/hid'
        os.makedirs(card, exist_ok=True)
        sine_wav(card + '/song.wav', 44100, 440, 6)
        for rot, want in ((0, 'cd000000b5000000b6000000'), (1, 'cd000000b6000000b5000000')):
            files = {'dev/hidg0': b''}
            raw, _ = self.uac_stream(44100, 4410)
            log, env = self.usbdac_env(files, raw)
            sysp = 'tapt Settings\nwait 300\ntapt System\nwait 300\n'
            r = self.run_ui(f'wait 300\ntapt {card}\nwait 300\ntapt song\nwait 500\n' + sysp +
                            'tapt USB DAC (adb off while on)\nwait 400\nengstate\nkey 164\nkey 163\nkey 165\nwait 300\n'
                            'engstate\ntapt USB DAC (adb off while on)\nwait 300\nkey 164\nwait 300\nengstate\nquit\n',
                            roots=card, files=files, env_extra=env, state={'rotation': rot})
            with self.subTest(rotation=rot):
                self.assertEqual(open(r + '/dev/hidg0', 'rb').read().hex(), want)
                st = [int(x) for x in re.findall(r'^engstate (\d)', self.ui_err, re.M)]
                self.assertEqual(st, [2, 2, 1])                  # paused by the DAC; the keys don't play; off: they do

    def dsd_tail(self, data, rate):
        """out = data, then 40 ms of DoP DSD silence (0x69) whose markers go on alternating (stock @0x7314d8)"""
        self.assertEqual(self.ui_out[:len(data)], data)
        w = array.array('I', self.ui_out[len(data):])
        self.assertEqual(len(w), rate // 25 * 2)
        last = array.array('I', data[-8:])[0] >> 24
        for i in range(0, len(w), 2):
            m = 0x05 if (last == 0xfa) == (i // 2 % 2 == 0) else 0xfa
            self.assertEqual((w[i], w[i + 1]), (m << 24 | 0x696900,) * 2, i)

    def test_usb_dac_dop_goes_out_as_dop(self):
        files = {}
        raw, data = self.uac_stream(176400, 88200, dop=True)                  # 0.5 s
        log, env = self.usbdac_env(files, raw)
        self.run_ui('wait 300\nquit\n', files=files, env_extra=env, state={'usbdac': 1})
        self.assertEqual(self.ui_out, b'')                                        # never on at start: adb comes back
        self.assertFalse(os.path.exists(log))
        self.run_ui(self.DAC_ON +
                    'wait 250\nexpect USB DAC 176.4 kHz DoP\nwait 700\nquit\n', files=files, env_extra=env)
        self.dsd_tail(data, 176400)                                               # then DSD silence
        self.assertEqual(self.ui_log, 'open 176400 0,0 dop\n')                    # DOP_EN: the DAC sees DSD

    SYSP = 'wait 300\ntapt Settings\nwait 300\ntapt System\nwait 300\n'
    DAC_ON = SYSP + 'drag 240 700 240 100\nwait 400\ndrag 240 700 240 100\nwait 400\ntapt USB DAC (adb off while on)\n'

    def test_usb_dac_dop_detect_as_stock(self):
        """stock DoP detect (@0x731164-0x7312b8): only at 176.4 / 352.8 kHz; silence (zero words) in a DoP stream keeps
        it DoP (no PCM reopen in between); DoP-looking words at 88.2 kHz stay PCM, bit-perfect"""
        raw, data = self.uac_stream(176400, 88201, dop=True)                      # odd: the last frame's marker 0x05
        h = len(data) // 2 // 8 * 8
        data = data[:h] + bytes(8 * 4410) + data[h:]                             # 25 ms of zeros mid-stream
        files = {}
        log, env = self.usbdac_env(files, raw[:12] + data)
        self.run_ui(self.DAC_ON + 'wait 1000\nquit\n', files=files, env_extra=env)
        self.assertEqual(self.ui_log, 'open 176400 0,0 dop\n')                    # one open: DoP all through
        self.dsd_tail(data, 176400)
        raw, data = self.uac_stream(88200, 44100, dop=True)
        files = {}
        log, env = self.usbdac_env(files, raw)
        self.run_ui(self.DAC_ON + 'wait 800\nquit\n', files=files, env_extra=env)
        self.assertEqual(self.ui_log, 'open 88200 0,0\n')
        self.assertEqual(self.ui_out, data)                                       # PCM: every word as sent

    def test_usb_dac_eq_and_peq_on_pcm_as_stock(self):
        """stock's DAC chain (@0x732960: PEQ Combined, graphic_equalizer): the user's EQ and PEQ apply to the host's PCM
        (off: bit-perfect, test_usb_dac_pcm_bit_perfect_and_adb_back)"""
        n = 24000                                                                 # 0.5 s of 1 kHz at 48 kHz
        w = [int(0.25 * 2147483647 * math.sin(2 * math.pi * 1000 * i / 48000)) & 0xffffff00 for i in range(n)]
        data = struct.pack(f'<{2 * n}i', *[x for v in w for x in (v - (1 << 32) if v >= 1 << 31 else v,) * 2])
        for st, ratio in (({'eq': 1, 'eq5': -12}, 10 ** (-15 / 20)),                       # -12 dB band, -3 dB headroom
                          ({'peq': 1, 'peq_pre': -60, 'peq5t': 1, 'peq5f': 1000, 'peq5g': 0, 'peq5q': 100}, 10 ** (-6 / 20))):
            files = {}
            log, env = self.usbdac_env(files, struct.pack('<3i', 0, 48000, 32) + data)
            self.run_ui(self.DAC_ON + 'wait 900\nquit\n', files=files, env_extra=env, state=st)
            with self.subTest(st=st):
                self.assertEqual(len(self.ui_out), len(data))
                self.assertAlmostEqual(rms(self.ui_out, 4800) / rms(data, 4800), ratio, delta=0.03)

    def test_usb_dac_nothing_plugged_never_streams_to_the_board(self):
        """USB DAC with nothing in either jack: the host's audio is dropped, the output never opened (the unpowered board
        resets the DAP when streamed to; stock routes S/PDIF then); headphones in: it plays"""
        SW = 'sys/class/switch/'
        for hs, opened in ((0, False), (1, True)):
            raw, data = self.uac_stream(96000, 48000)
            files = {SW + 'balance/state': '0\n', SW + 'headset/state': f'{hs}\n'}
            log, env = self.usbdac_env(files, raw)
            self.run_ui(self.DAC_ON + 'wait 900\nquit\n', files=files, env_extra=env, conf={'jack_poll_ms': 50})
            with self.subTest(headset=hs):
                self.assertEqual('open ' in self.ui_log, opened)
                self.assertEqual(self.ui_out, data if opened else b'')

    def test_usb_dac_mode_as_stock(self):
        """stock DAC page: "USB does not charge" (setting 95, @0x47c4c0) cuts the host's charging; unplugging the cable
        ends the mode (USB_REMOVE_MSG @0x48ba90; adb back); no auto power-off while it is on (@0x4895a0)"""
        conf = {'charge_poll_ms': 50, 'sleep_minute_ms': 100, 'sleep_grace_ms': 500}
        for nc, want in ((1, (10, 100, 0)), (0, (500, 500, 500))):
            files = self.chg_files(udc='configured')
            raw, _ = self.uac_stream(176400, 88200, dop=True)
            log, env = self.usbdac_env(files, raw)
            r = self.run_ui(self.DAC_ON + 'wait 600\nquit\n', files=files, env_extra=env, conf=conf,
                            state={'dac_nocharge': nc})
            with self.subTest(nocharge=nc):
                self.assertEqual(self.chg(r), want)
        files = self.chg_files(udc='configured')
        raw, _ = self.uac_stream(44100, 441)
        log, env = self.usbdac_env(files, raw)
        r = self.run_ui('wait 100\nquit\n', files=files, env_extra=env)
        out = lambda: (open(r + '/' + self.PS + 'usb/online', 'w').write('0\n'), open(r + '/' + self.UDC, 'w').write('not attached\n'))
        def unplug():                                    # 3 s after the DAC came on (the saved state says so)
            for _ in range(200):
                if 'usbdac=1' in open(r + '/data/rs2player.state').read(): break
                time.sleep(0.05)
            time.sleep(3.0); out()
        th = threading.Thread(target=unplug)
        th.start()
        self.run_ui(self.DAC_ON + 'wait 2500\nexpectno Nothing playing\nstate usbdac\nwait 1500\nstate usbdac\nquit\n',
                    root=r, env_extra=env, conf=conf, state={'idle_off': 3})   # 30 "min" = 3 s
        th.join()
        self.assertEqual(re.findall(r'state usbdac=(\d)', self.ui_err), ['1', '0'])    # on, idle: still on; cable out
        self.assertEqual(open(log).read().split(), ['on', 'off'])
        self.assertIn('usb dac: cable out', self.ui_err)

    def test_usb_dac_native_dsd_goes_out_as_dop(self):
        """stock native DSD (format 2, @0x7313cc): 32 DSD bits a channel a frame, bytes in time order; out as DoP at
        twice the host's rate, 16 bits a DoP frame, earliest byte on top, markers alternating across reads"""
        rnd = random.Random(7)
        frames = 44100                                                            # 0.5 s of DSD64 (host rate 88.2 kHz)
        data = bytes(rnd.randrange(256) for _ in range(frames * 8))
        want, m = [], 0x05
        for i in range(frames):
            f = data[8 * i:8 * i + 8]
            for h in (0, 2):
                want += [(m << 24) | f[h] << 16 | f[h + 1] << 8, (m << 24) | f[4 + h] << 16 | f[5 + h] << 8]
                m ^= 0x05 ^ 0xFA
        files = {}
        log, env = self.usbdac_env(files, struct.pack('<3i', 2, 88200, 32) + data)
        self.run_ui(self.DAC_ON +
                    'wait 250\nexpect USB DAC DSD64\nwait 700\nquit\n', files=files, env_extra=env)
        self.dsd_tail(struct.pack(f'<{len(want)}I', *want), 176400)            # then DSD silence
        self.assertEqual(self.ui_log, 'open 176400 0,0 dop\n')                    # DOP_EN at 2 x 88.2 kHz
        self.assertIn('usb dac format:2, rate:88200, bits:32', self.ui_err)

    def test_usb_dac_holds_the_library_player(self):
        files = {}
        raw, data = self.uac_stream(44100, 22050)
        log, env = self.usbdac_env(files, raw)
        go = f'wait 400\ntapt {self.t}/card\nwait 300\ntapt Artist\nwait 300\ntapt Album\nwait 300\ntapt 01 first\nwait 300\n'
        self.run_ui(go + 'key 164\nwait 200\ntapt Settings\nwait 300\ntapt System\nwait 300\ndrag 240 700 240 100\nwait 400\n'
                    'drag 240 700 240 100\nwait 400\ntapt USB DAC (adb off while on)\nwait 100\nkey 164\nwait 1500\nquit\n',
                    files=files, env_extra=env)                                   # play pressed during the DAC: held
        self.assertTrue(self.ui_log.endswith('open 44100 0,0\n'), self.ui_log)  # the host's stream, after the track
        self.assertTrue(self.ui_out.endswith(data))

    def test_tf2_unreadable_hint_and_quick_reseat(self):
        # TF2's controller has a block device but nothing is mounted (the card was misidentified at boot): Files and
        # About say so; a re-seat that brings back the same name (new sysfs inode) still runs the cards step
        base = tempfile.mkdtemp(dir=self.t)
        tf1, tf2, blk = base + '/data/mnt/sd_0', base + '/data/mnt/sd_1', base + '/sysblk'
        for d in (tf1, tf2, blk): os.makedirs(d)
        os.makedirs(tf1 + '/Artist/One'); write_wav(tf1 + '/Artist/One/a.wav', 44100, 16, 2, 4410, 51)
        os.symlink('../../devices/platform/md_ingenic,mmc.1/mmc_host/mmc1/mmc1:d555/block/mmcblk1', blk + '/mmcblk1')
        tf2link = '../../devices/platform/md_ingenic,mmc.0/mmc_host/mmc0/mmc0:d555/block/mmcblk0'
        os.symlink(tf2link, blk + '/mmcblk0')
        cmd = base + '/cards'
        open(cmd, 'w').write(f'#!/bin/sh\necho run >> {base}/log\nmkdir -p {tf2}/Artist/Two; cp {tf1}/Artist/One/a.wav {tf2}/Artist/Two/b.wav\n')
        os.chmod(cmd, 0o755)
        env = {'RS2_BLOCK_DIR': blk, 'RS2_CARDS_CMD': cmd}
        roots = f'{tf1}:{tf2}'
        self.run_ui('libwait\nexpect TF1\nexpect TF2 can\'t be read\nexpect Take the card out\ntapt TF2 can\'t be read\nwait 300\n'
                    'expect Storage\nexpect TF1\naudit\ntapt Settings\nwait 300\ntapt System\nwait 300\ntapt Device\nwait 200\n'
                    'expect TF2: can\'t be read\nquit\n', roots=roots, env_extra={'RS2_BLOCK_DIR': blk, 'RS2_CARDS_CMD': '/none'})

        def reseat():                                   # out and back in within one poll: same name, new inode
            time.sleep(2.5)
            os.remove(blk + '/mmcblk0'); open(blk + '/x', 'w').close(); os.symlink(tf2link, blk + '/mmcblk0')
        th = threading.Thread(target=reseat); th.start()
        try:
            self.run_ui('libwait\nexpect TF2 can\'t be read\nwait 4000\nexpectno TF2 can\'t be read\nexpect TF2\n'
                        'libtab Albums\nexpect 2 albums\nquit\n', roots=roots, env_extra=env)
        finally:
            th.join()
        self.assertEqual(open(base + '/log').read().split(), ['run'])
        self.run_ui('libwait\nexpectno can\'t be read\nquit\n', roots=roots, env_extra=env)   # TF2 in: no hint
        # TF1 misread at power-on (the CFW now boots from internal flash and runs on without it): the same hint for TF1
        os.rename(tf1, base + '/tf1-out'); os.makedirs(tf1)
        self.run_ui('libwait\nexpect TF1 can\'t be read\nexpect TF2\ntapt Settings\nwait 300\ntapt System\nwait 300\ntapt Device\nwait 200\n'
                    'expect TF1: can\'t be read\nquit\n', roots=roots, env_extra={'RS2_BLOCK_DIR': blk, 'RS2_CARDS_CMD': '/none'})

    def test_play_mode_dropdown_syncs_panel(self):
        self.run_ui('wait 300\ntapt Settings\nwait 300\ntapt Play\nwait 300\ntapt In order\nwait 300\n'
                    'tapt Shuffle\nwait 300\nstate play_mode\ndrag 240 10 240 400\nwait 600\nexpect Shuffle\n'
                    'tapt Shuffle\nwait 300\nstate play_mode\nquit\n')    # panel button steps it on: Shuffle -> In order
        self.assertIn('state play_mode=3', self.ui_err)
        self.assertIn('state play_mode=0', self.ui_err)
        self.run_ui('wait 300\ntapt Settings\nwait 300\ntapt Play\nwait 300\ntapt Vol & DSD\nwait 200\ntapt Off\nwait 300\ntapt Album gain\n'
                    'wait 300\nstate rg\nquit\n')
        self.assertIn('state rg=2', self.ui_err)

    def test_text_size_live_and_saved(self):
        root = self.run_ui('wait 300\naudit\ntapt Settings\nwait 300\ntapt System\nwait 300\ntapt Display\nwait 200\ntapt Default\nwait 300\n'
                           'tapt Big\nwait 300\nstate text_size\naudit\nshot big\nquit\n')
        self.assertIn('text 22/27/37 px lines', self.ui_err)          # Source Code Pro 18 / 22, Semibold 30
        self.assertIn('state text_size=2', self.ui_err)
        self.assertIn('text 28/35/47 px lines', self.ui_err)          # resized in place
        self.run_ui('wait 300\naudit\nquit\n', root=root)
        self.assertIn('text 28/35/47 px lines', self.ui_err)          # and after a restart

    def test_settings_pages_whole_at_every_text_size(self):
        # a row name too long for one line wraps whole (LVGL 9.2 sized one with a % max width as one line, hiding the
        # second); a pill's text keeps 12 px from its round ends and 8 px from its check mark: the audit checks both
        pages = ('tapt Play\nwait 300\naudit\nexpect When the sleep timer ends\ntapt Vol & DSD\nwait 300\naudit\n',
                 'tapt System\nwait 300\naudit\nexpect Hardware\nexpect Shortcuts\ntapt Device\nwait 300\naudit\n',
                 'tapt Music mode\nwait 300\naudit\nexpect Album Artist\n',
                 'tapt Output\nwait 300\naudit\n')
        for size in (0, 2):
            for sc in pages:
                with self.subTest(size=size, page=sc.split('\n')[0]):
                    self.run_ui('wait 300\ntapt Settings\nwait 300\n' + sc + 'quit\n', state={'text_size': size})
                    self.assertIn(' 0 problems', self.ui_err)

    def test_slider_hit_area_reaches_past_the_rail(self):
        # the 10 px rail answers 31 px around it: a tap on the title just above it (left end) moves it to the left
        self.run_ui('wait 300\ntapt Settings\nwait 300\ntapt System\nwait 300\ntapt Display\nwait 200\ntapt Brightness\nwait 300\n'
                    'state brightness\ntapt Text size\nwait 300\nstate text_size\nquit\n', state={'brightness': 90})
        b = int(self.ui_err.split('state brightness=')[1].split()[0])
        self.assertLess(b, 40)
        self.assertIn('state text_size=-1', self.ui_err)           # a dropdown's title is not part of it

    # --- stock items, second round: DSD as PCM, PEQ, fades, digital volume, folders, lyrics, display, power
    def sdm_dff(self, path, amp_l=0.5, amp_r=0.25, secs=0.2, freq=1000):
        def sdm(amp):                                  # 2nd-order sigma-delta at DSD64
            out, i1, i2, y, byte = [], 0.0, 0.0, 1.0, 0
            for n in range(int(2822400 * secs)):
                x = amp * math.sin(2 * math.pi * freq * n / 2822400)
                i1 += x - y; i2 += i1 - y
                y = 1.0 if i2 >= 0 else -1.0
                byte = byte << 1 | (y > 0)
                if n % 8 == 7: out.append(byte); byte = 0
            return out
        write_dff(path, sdm(amp_l), sdm(amp_r))

    def dec_env(self, path, **env):
        out = os.path.join(self.t, 'env.raw')
        p = subprocess.run([*BIN, '--decode', path, out], capture_output=True, text=True, env=dict(os.environ, **env))
        self.assertEqual(p.returncode, 0, p.stderr)
        return array.array('i', open(out, 'rb').read()), p.stdout

    def test_dsd_output_mode_as_stock(self):
        """stock Play > DSD output mode: Native / DoP / PCM. On the analog outs stock's Native is DoP as well
        (ot_devices.json AnalogDsdNative = "dop"): Native and DoP give the same bytes; PCM converts. An older state
        file's dsd_out (0 DoP, 1 PCM) is honoured until the mode is picked."""
        self.sdm_dff(self.f + '/sdm.dff')
        card = self.t + '/dmode'
        os.makedirs(card, exist_ok=True)
        shutil.copy(self.f + '/sdm.dff', card + '/sdm.dff')
        go = f'wait 300\ntapt {card}\nwait 300\ntapt sdm\nwait 1500\nquit\n'
        outs = {}
        for name, st in (('native', {'dsd_mode': 0}), ('dop', {'dsd_mode': 1}), ('default', {}),
                         ('old-dop', {'dsd_out': 0}), ('pcm', {'dsd_mode': 2}), ('old-pcm', {'dsd_out': 1}),
                         ('mode-wins', {'dsd_mode': 0, 'dsd_out': 1})):
            self.run_ui(go, roots=card, state=st)
            outs[name] = (self.ui_log, self.ui_out)
        for name in ('native', 'dop', 'default', 'old-dop', 'mode-wins'):
            self.assertEqual(outs[name][0], 'open 176400 0,0 dop\n', name)
            self.assertEqual(outs[name][1], outs['dop'][1], name)        # Native = DoP, bit for bit
        for name in ('pcm', 'old-pcm'):
            self.assertEqual(outs[name][0], 'open 176400 0,0\n', name)
        self.assertEqual(outs['pcm'][1], outs['old-pcm'][1])
        # the dropdown: stock's three entries, old PCM shown as PCM, picking one stores dsd_mode
        play = 'wait 300\ntapt Settings\nwait 300\ntapt Play\nwait 300\ntapt Vol & DSD\nwait 200\n'
        self.run_ui(play + 'expect DSD output mode\nexpect DoP\nquit\n')
        self.run_ui(play + 'expect PCM\nexpectno DoP\nquit\n', state={'dsd_out': 1})
        self.run_ui(play + 'tapt DoP\nwait 300\ntapt Native\nwait 300\nstate dsd_mode\nquit\n')
        self.assertIn('state dsd_mode=0', self.ui_err)
        self.run_ui(play + 'tapt DoP\nwait 300\ntapt PCM\nwait 300\nstate dsd_mode\nquit\n')
        self.assertIn('state dsd_mode=2', self.ui_err)

    def test_dsd_to_pcm(self):
        self.sdm_dff(self.f + '/sdm.dff')
        a, info = self.dec_env(self.f + '/sdm.dff', RS2_DSD='0')
        self.assertIn('rate 176400', info)                              # DSD64 / 16
        L, R = a[0::2][20000:], a[1::2][20000:]                         # past the filter's start
        pk = lambda v: max(abs(x) for x in v) / 2 ** 31
        self.assertAlmostEqual(pk(L), 0.25, delta=0.01)                 # full modulation = -6 dBFS
        self.assertAlmostEqual(pk(R), 0.125, delta=0.01)
        zc = sum(1 for i in range(1, len(L)) if L[i - 1] < 0 <= L[i])
        self.assertAlmostEqual(zc / (len(L) / 176400), 1000, delta=10)  # the tone survives
        b, _ = self.dec_env(self.f + '/sdm.dff', RS2_DSD='6')           # DSD gain compensation +6 dB
        self.assertAlmostEqual(pk(b[0::2][20000:]), 0.5, delta=0.02)
        dop, info = self.dec_env(self.f + '/sdm.dff')                   # default: DoP, untouched
        self.assertIn('rate 176400', info)
        # in playback: Play > DSD output mode = PCM
        card = self.t + '/d2p'
        os.makedirs(card, exist_ok=True)
        shutil.copy(self.f + '/sdm.dff', card + '/sdm.dff')
        self.run_ui(f'wait 300\ntapt {card}\nwait 300\ntapt sdm\nwait 1500\nexpect PCM 176.4\nquit\n', roots=card,
                    state={'dsd_mode': 2})
        self.assertEqual(self.ui_log, 'open 176400 0,0\n')               # PCM, not "dop"
        self.assertEqual(self.ui_out, a.tobytes())
        self.run_ui(f'wait 300\ntapt {card}\nwait 300\ntapt sdm\nwait 1500\nquit\n', roots=card)
        self.assertEqual(self.ui_log, 'open 176400 0,0 dop\n')

    def test_dsd_to_pcm_matches_reference_fir(self):
        # random DSD64 / DSD128 / DSD256 bits; the table FIR must equal the direct 1-bit FIR (taps per d2p_setup)
        rnd = random.Random(7)
        for dsd, K, fc in ((64, 32, 50000), (128, 64, 50000), (256, 64, 60000)):
            n = 1600 * dsd // 64
            L, R = bytes(rnd.getrandbits(8) for _ in range(n)), bytes(rnd.getrandbits(8) for _ in range(n))
            write_dsf(self.f + f'/r{dsd}.dsf', L, R, rate=44100 * dsd)
            dop, _ = self.dec_env(self.f + f'/r{dsd}.dsf')
            pcm, info = self.dec_env(self.f + f'/r{dsd}.dsf', RS2_DSD='0')
            self.assertIn('rate 176400', info)
            N, fs = K * 8, 44100.0 * dsd
            h = [(1 if m == (N - 1) / 2 else math.sin(math.pi * 2 * fc / fs * (m - (N - 1) / 2)) / (math.pi * 2 * fc / fs * (m - (N - 1) / 2)))
                 * (0.42 - 0.5 * math.cos(2 * math.pi * m / (N - 1)) + 0.08 * math.cos(4 * math.pi * m / (N - 1))) for m in range(N)]
            h = [x / sum(h) for x in h]
            D = dsd // 32
            for ch in (0, 1):
                by = [0x69] * K + [b for v in dop[ch::2] for b in ((v >> 16) & 255, (v >> 8) & 255)]   # idle history first
                for o in range(K, len(pcm) // 2, 37):
                    p = K + (o + 1) * D - 1
                    ref = sum(h[8 * k + j] * (1 if by[p - k] >> j & 1 else -1) for k in range(K) for j in range(8))
                    self.assertAlmostEqual(pcm[2 * o + ch] / 2 ** 30, ref, delta=1e-6, msg=(dsd, ch, o))

    # --- library: Albums / Artists / Genres (stock music categories)
    def big_card(self, n=20000):
        """n tracks in one folder (the worst case for Files) tagged as n/20 albums, 400 artists, 12 genres, titles
        over every letter and digits; 1-byte files whose tags are in the returned cache (size + mtime match: no reads)"""
        c = os.path.join(self.t, f'big{n}')
        if os.path.isdir(c):
            return c, open(c + '.tsv').read()
        os.makedirs(c + '/All')
        L = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'
        lines = ['rs2lib 1']
        for i in range(n):
            a = i // 20
            p = f'{c}/All/{i:05d}.flac'
            with open(p, 'wb') as f:
                f.write(b'x')
            st = os.stat(p)
            title = f'{i % 100:02d} Song {i:05d}' if i % 50 == 0 else f'{L[(i * 7) % 26]}song {i:05d}'
            lines.append('\t'.join([p, str(st.st_size), str(int(st.st_mtime)), str(i % 20 + 1), '1', title,
                                    f'{L[a % 400 % 26]}rtist {a % 400:03d}', f'{L[(a * 11) % 26]}lbum {a:04d}', '',
                                    f'Genre {a % 12:02d}']))
        tsv = '\n'.join(lines) + '\n'
        open(c + '.tsv', 'w').write(tsv)
        return c, tsv

    def lib_card(self):
        c = os.path.join(self.t, 'libcard')
        if os.path.isdir(c):
            return c
        def tone(path, **tags):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            md = [x for k, v in tags.items() for x in ('-metadata', f'{k}={v}')]
            ff('-f', 'lavfi', '-i', 'sine=frequency=440:duration=6', '-ar', '44100', *md, path)   # outlasts the script waits
        tone(c + '/Two Disc/d2t1.flac', title='Disc2 One', artist='Band', album='Double', disc='2', track='1', genre='Rock')
        tone(c + '/Two Disc/d1t2.flac', title='Disc1 Two', artist='Band', album='Double', disc='1', track='2', genre='Rock')
        tone(c + '/Two Disc/d1t1.flac', title='Disc1 One', artist='Band', album='Double', disc='1', track='1/9', genre='Jazz')
        tone(c + '/Two Disc/zz.flac', title='Disc1 Bonus', artist='Band', album='Double', disc='1', genre='Rock')
        tone(c + '/Comp/a.mp3', title='Comp A', artist='A', album='Comp', album_artist='Various Artists', track='1')
        tone(c + '/Comp/b.mp3', title='Comp B', artist='B', album='Comp', album_artist='Various Artists', track='2')
        tone(c + '/Hits1/h.mp3', title='Hit X1', artist='X', album='Hits', track='1')
        tone(c + '/Hits1/CD2/h.mp3', title='Hit X2', artist='x', album='HITS', track='2', disc='2')   # disc folder, case
        for i, a in enumerate(('Lead', 'Lead/Guest', 'Lead', 'Other/Lead')):   # per-track album artist (seen on a card)
            tone(c + f'/Feat/{i}.mp3', title=f'Feat {i}', artist=a, album='Feat', album_artist=a, track=str(i + 1))
        tone(c + '/Hits3/h.mp3', title='Hit Z', artist='X', album='Hits')                 # same name, other folder
        tone(c + '/Hits2/h.mp3', title='Hit Y', artist='Y', album='Hits')                 # same name, other artist
        tone(c + '/Loose/untagged.wav')
        os.makedirs(c + '/DSD')
        rnd = random.Random(5)
        L = bytes(rnd.getrandbits(8) for _ in range(9000))
        write_dsf(c + '/DSD/t.dsf', L, L, id3=id3v23(TIT2='Dsd Song', TPE1='Dsd Artist', TALB='Dsd Album', TRCK='3',
                                                     TCON='Classical'))
        tone(c + '/Cue/image.flac')
        open(c + '/Cue/image.cue', 'w').write('REM GENRE "Ambient"\nPERFORMER "Cue Artist"\nTITLE "Cue Album"\n'
                                              'FILE "image.flac" WAVE\n  TRACK 01 AUDIO\n    TITLE "Cue T1"\n'
                                              '    INDEX 01 00:00:00\n  TRACK 02 AUDIO\n    TITLE "Cue T2"\n'
                                              '    INDEX 01 00:00:15\n')
        return c

    def libscan(self, roots, cache):
        p = subprocess.run([*BIN, '--libscan', roots, cache], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        albums, artists, genres, cur = [], [], [], None
        for ln in p.stdout.splitlines():
            f = ln.split('\t')
            if f[0] == 'album': cur = (f[1], f[2], []); albums.append(cur)
            if f[0] == 'track': cur[2].append((f[3], f[1], f[2], f[4], f[5], f[6]))   # title disc track artist genre path
            if f[0] == 'artist': artists.append(f[1])
            if f[0] == 'genre': genres.append(f[1])
        reads = int(p.stderr.split('read=')[1].split()[0])
        return albums, artists, genres, reads

    def test_library_index_compares_little(self):
        # the index at start (1.0 of the DAP's 2.6 s to the first frame, 10000 tracks): an album's tracks share their
        # genre, format and names (pooled strings), so they are compared once per album, not once per track
        d = self.t + '/many'
        os.makedirs(d, exist_ok=True)
        rows, genres = ['rs2lib 1'], ['Rock', 'Jazz', 'Blues', 'Pop', 'Folk', 'Metal', 'Soul', 'Funk']
        for a in range(60):
            os.makedirs(f'{d}/Album {a:02}', exist_ok=True)
            for k in range(20):
                f = f'{d}/Album {a:02}/{k + 1:02}.flac'
                with open(f, 'wb') as h: h.write(b'fLaC0000')
                st = os.stat(f)
                rows.append(f'{f}\t{st.st_size}\t{int(st.st_mtime)}\t{k + 1}\t0\tSong {k}\tBand {a % 7}\t'
                            f'Album {a:02}\tBand {a % 7}\t{genres[a % 8]}')
        cache = self.t + '/many.tsv'
        with open(cache, 'w') as h: h.write('\n'.join(rows) + '\n')
        p = subprocess.run([*BIN, '--libscan', d, cache], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('read=0 ', p.stderr)                                  # the tags from the cache, as at start
        self.assertEqual(p.stdout.count('album\t'), 60)
        self.assertEqual(sorted(l[6:] for l in p.stdout.splitlines() if l.startswith('genre\t')), sorted(genres))
        cmp = int(p.stderr.split('cmp=')[1].split()[0])
        self.assertLess(cmp, 20800, p.stderr)                               # 1200 tracks: 20212 (was 54562)

    def test_library_scan_skips_android_app_data(self):
        # <card>/Android/data and /obb hold phone apps' private files (a Spotify cache took 2.5 of 6.8 s of a rescan
        # of the DAP's 1 TB card); Android's media scanner skips them too. Anything else named so stays in.
        c = self.t + '/andcard'
        for f, title in (('Android/data/com.spotify.music/cache/a.wav', 'app data'), ('Android/obb/x/b.wav', 'obb'),
                         ('Android/Music/c.wav', 'android music'), ('Music/Android/data/d.wav', 'deeper data'),
                         ('Album/e.wav', 'album')):
            os.makedirs(os.path.dirname(f'{c}/{f}'), exist_ok=True)
            write_wav(f'{c}/{f}', 44100, 16, 2, 441, 7)
        albums, _, _, reads = self.libscan(c, self.t + '/and.tsv')
        paths = sorted(os.path.relpath(t[5], c) for _, _, ts in albums for t in ts)
        self.assertEqual(paths, ['Album/e.wav', 'Android/Music/c.wav', 'Music/Android/data/d.wav'])
        self.assertEqual(reads, 3)

    def test_library_scan(self):
        c = self.lib_card()
        snap = lambda: sorted((os.path.relpath(os.path.join(d, f), c), os.stat(os.path.join(d, f)).st_size,
                               os.stat(os.path.join(d, f)).st_mtime_ns) for d, _, fs in os.walk(c) for f in fs)
        before = snap()
        cache = self.t + '/libcache.tsv'
        if os.path.exists(cache): os.remove(cache)
        albums, artists, genres, reads = self.libscan(c, cache)
        self.assertEqual(snap(), before)                                 # the card is only read
        self.assertEqual(reads, 16)                                      # 16 files (the cue's image is its tracks)
        al = {(a, ar): [t[0] for t in ts] for a, ar, ts in albums}
        keys = [(a, ar) for a, ar, _ in albums]
        self.assertEqual(keys, sorted(keys, key=lambda k: (k[0].lower(), k[1].lower())))
        # disc, then track number, untagged numbers last in their disc (stock: "ORDER BY dis_id, ck_id")
        self.assertEqual(al[('Double', 'Band')], ['Disc1 One', 'Disc1 Two', 'Disc1 Bonus', 'Disc2 One'])
        self.assertEqual(al[('Comp', 'Various Artists')], ['Comp A', 'Comp B'])   # album artist holds a compilation
        hits = [(a, ar, [t[0] for t in ts]) for a, ar, ts in albums if a.lower() == 'hits']
        # one album per tag (stock ALBUM_TABLE: PRIMARY KEY(album), no case): the CD2 subfolder, the other case, the
        # other folders and artists all in it; by folder, then disc and track (stock: extract_dir(path), dis_id, ck_id)
        self.assertEqual(hits, [('Hits', 'X', ['Hit X1', 'Hit X2', 'Hit Y', 'Hit Z'])])
        self.assertEqual(al[('Feat', 'Lead')], ['Feat 0', 'Feat 1', 'Feat 2', 'Feat 3'])   # one album, main artist
        self.assertEqual(al[('Loose', 'Unknown artist')], ['untagged'])            # untagged: folder, file name
        self.assertEqual(al[('Dsd Album', 'Dsd Artist')], ['Dsd Song'])            # DSF ID3
        self.assertEqual(al[('Cue Album', 'Cue Artist')], ['Cue T1', 'Cue T2'])    # cue sheet tracks
        self.assertEqual(len(albums), 7)
        paths = [t[5] for _, _, ts in albums for t in ts]
        self.assertNotIn(c + '/Cue/image.flac', paths)
        self.assertIn(c + '/Cue/image.cue#2', paths)
        self.assertEqual(artists, ['Band', 'Cue Artist', 'Dsd Artist', 'Lead', 'Unknown artist', 'Various Artists',
                                   'X'])                            # album artists, not every featured one
        self.assertEqual(genres, ['Ambient', 'Classical', 'Jazz', 'Rock', 'Unknown genre'])
        trk = {t[0]: t for _, _, ts in albums for t in ts}
        self.assertEqual((trk['Dsd Song'][2], trk['Dsd Song'][4]), ('3', 'Classical'))
        self.assertEqual(trk['Comp B'][3], 'B')
        # cache: unchanged files are not opened again; a changed one is
        self.assertEqual(self.libscan(c, cache)[3], 0)
        f = c + '/Comp/b.mp3'
        st = os.stat(f)
        os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns + 10 ** 9))
        a2, _, _, reads = self.libscan(c, cache)
        self.assertEqual(reads, 1)
        self.assertEqual(a2, self.libscan(c, cache)[0])
        # a card that is out keeps its tags in the cache; its tracks leave the library until it is back
        c2 = self.t + '/libcard2'
        shutil.rmtree(c2, ignore_errors=True)
        shutil.copytree(c + '/Comp', c2 + '/Comp')
        roots = c + ':' + c2
        self.assertEqual(self.libscan(roots, cache)[3], 2)
        shutil.move(c2 + '/Comp', self.t + '/libcomp')                  # card out: mount point empty
        a3, _, _, reads = self.libscan(roots, cache)
        self.assertEqual(reads, 0)
        self.assertNotIn(c2 + '/Comp/a.mp3', [t[5] for _, _, ts in a3 for t in ts])
        self.assertIn(c2 + '/Comp/a.mp3', open(cache).read())
        shutil.move(self.t + '/libcomp', c2 + '/Comp')                  # back in: no tag reads
        a4, _, _, reads = self.libscan(roots, cache)
        self.assertEqual(reads, 0)
        self.assertIn(c2 + '/Comp/a.mp3', [t[5] for _, _, ts in a4 for t in ts])
        shutil.rmtree(c2)

    def test_library_album_artists_and_formats(self):
        # stock ALBUM_ARTIST_TABLE (album artist tags, empty ones left out) and FORMAT_TABLE (the extension in capitals)
        c = self.lib_card()
        p = subprocess.run([*BIN, '--libscan', c, self.t + '/aafmt.tsv'], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        rows = [l.split('\t') for l in p.stdout.splitlines()]
        self.assertEqual([r[1] for r in rows if r[0] == 'albumartist'], ['Cue Artist', 'Lead', 'Lead/Guest', 'Other/Lead', 'Various Artists'])   # a cue sheet's PERFORMER too
        self.assertEqual([r[1] for r in rows if r[0] == 'format'], ['CUE', 'DSF', 'FLAC', 'MP3', 'WAV'])
        d = os.path.join(self.t, 'fmtcard')
        os.makedirs(d + '/a.b', exist_ok=True)
        for n in ('Song #1.flac', 'x.Aif', 'noext'):
            write_wav(os.path.join(d, 'a.b', n), 8000, 16, 1, 800, 1)
        p = subprocess.run([*BIN, '--libscan', d, self.t + '/fmt2.tsv'], capture_output=True, text=True)
        fm = [l.split('\t')[1] for l in p.stdout.splitlines() if l.startswith('format\t')]
        self.assertIn('FLAC', fm)                      # a '#' in a file name is not a cue track number
        self.assertIn('AIF', fm)
        self.assertNotIn('B/NOEXT', fm)                # a dot in a folder name is not an extension

    def test_album_artist_and_format_tabs(self):
        c = self.lib_card()
        # Album Artist: the tags (stock ALBUM_ARTIST_TABLE) -> that album artist's tracks by disc, track, title; the queue
        # is that list (stock "album_artist = ? ORDER BY dis_id, ck_id, pinyin_charater")
        r = self.run_ui('libwait\nlibtab Album Artist\nexpect 5 artists\nexpect Various Artists\ntapt Lead\nexpect Feat 0\n'
                        'expect Feat 2\nexpectno Feat 1\nexpectno Feat 3\ntapt Feat 0\nwait 800\nexpect Feat 0\nkey 163\n'
                        'wait 800\nexpect Feat 2\ntap 240 760\nwait 300\nback\nwait 200\n'
                        'libtab Format\nexpect 5 formats\nexpect FLAC\ntapt DSF\nexpect Dsd Song\nexpectno Disc1 One\nquit\n',
                        roots=c, env_extra=RT, state={'lib_formats': 1, 'lib_aartists': 1})
        self.assertNotIn('Feat 1', self.ui_log)
        # resume: the album artist's queue comes back after a restart
        self.run_ui('libwait\ntap 240 760\nwait 300\nlibtab Album Artist\ntapt Lead\ntapt Feat 2\nwait 800\nquit\n', root=r, roots=c, env_extra=RT)
        self.run_ui('wait 800\nexpect Feat 2\nkey 164\nwait 400\nkey 163\nwait 800\nexpect Feat 2\nquit\n', root=r, roots=c,
                    env_extra=RT)       # Feat 2 is the list's last track: next stays in it (Feat 3 is another album artist)
        # an album artist's tracks: disc, then track, then title (stock "ORDER BY dis_id, ck_id, pinyin_charater")
        z = os.path.join(self.t, 'aacard')
        if not os.path.isdir(z):
            for f, ti, d, tr in (('x/1.mp3', 'B one', '1', '1'), ('x/2.mp3', 'A two', '1', '2'), ('y/3.mp3', 'C three', '2', '1'),
                                 ('y/4.mp3', 'A four', '2', '1')):
                os.makedirs(os.path.dirname(os.path.join(z, f)), exist_ok=True)
                ff('-f', 'lavfi', '-i', 'sine=duration=1', '-metadata', f'title={ti}', '-metadata', 'album_artist=Zed',
                   '-metadata', f'disc={d}', '-metadata', f'track={tr}', '-metadata', f'album=Al{f[0]}', os.path.join(z, f))
        self.run_ui('libwait\nlibtab Album Artist\ntapt Zed\nwait 300\nlistrows\nquit\n', roots=z, state={'lib_aartists': 1})
        self.assertEqual([l.split('|')[0] for l in self.ui_err.splitlines() if l.startswith('row ')],
                         ['row B one', 'row A two', 'row A four', 'row C three'])
        # by default as stock's category screen: Album Artist on, Format off
        self.run_ui('libwait\nback\nwait 300\nexpect Songs\nexpect Album Artist\nexpectno Format\nquit\n', roots=c)

    def test_favorites(self):
        c = self.lib_card()
        heart = '\u2665'                                  # the font has no outline heart (U+2661): grey off, red on
        # Playing: the heart adds the track (toast as stock), the Favorites tab lists it; the heart then is red
        r = self.run_ui(f'libwait\nlibtab Songs\ntapt Comp A\nwait 600\ntint {heart}\ntapt {heart}\nwait 300\ntint {heart}\n'
                        'wait 2000\ntap 240 760\nwait 300\nexpect Favorites\nexpect 1 songs\ntapt Favorites\nexpect Comp A\nexpectno Comp B\n'
                        'back\nwait 300\nexpect Shuffle all\nquit\n', roots=c, env_extra=RT)
        self.assertIn('toast: Added to My Favorites', self.ui_err)
        self.assertEqual(re.findall(r'^tint \S+=(\w+)$', self.ui_err, re.M)[:2], ['c0c8d6', 'eba5ab'])   # muted, red
        fav = open(r + '/data/rs2fav.tsv').read()
        self.assertEqual(fav, c + '/Comp/a.mp3\n')
        # kept across a restart, in the order added; a tap plays the list from there; a hold asks to remove,
        # Cancel keeps it, OK removes it; the hold itself plays nothing
        open(r + '/data/rs2fav.tsv', 'a').write(c + '/Two Disc/d1t1.flac\n' + c + '/gone.flac\n')
        self.run_ui('libwait\ntap 240 760\nwait 300\nlibtab Songs\ntapt Favorites\nexpect Comp A\nexpect Disc1 One\nlistrows\n'
                    'hold Comp A\nwait 900\nrelease\nwait 300\nexpect Remove from My Favorites?\ntapt Cancel\nwait 300\n'
                    'expect Comp A\nhold Comp A\nwait 900\nrelease\nwait 300\ntapt OK\nwait 300\nexpectno Comp A\n'
                    'tapt Disc1 One\nwait 600\nexpect Disc1 One\nquit\n', root=r, roots=c, env_extra=RT)
        self.assertEqual([l for l in self.ui_err.splitlines() if l.startswith('row ')][:2], ['row Comp A|A', 'row Disc1 One|Band'])
        self.assertEqual(len([l for l in self.ui_err.splitlines() if l.startswith('row ')]), 2)   # the gone file: not listed
        self.assertNotIn('Comp A', self.ui_log)
        self.assertEqual(open(r + '/data/rs2fav.tsv').read(), c + '/Two Disc/d1t1.flac\n' + c + '/gone.flac\n')
        # the full heart asks before removing (stock "Remove from My Favorites?")
        self.run_ui(f'wait 800\nexpect {heart}\ntapt {heart}\nwait 300\nexpect Remove from My Favorites?\ntapt OK\nwait 400\n'
                    f'expect {heart}\nquit\n', root=r, roots=c, env_extra=RT)
        self.assertEqual(open(r + '/data/rs2fav.tsv').read(), c + '/gone.flac\n')

    def test_most_played(self):
        c = self.lib_card()
        a, b = c + '/Comp/a.mp3', c + '/Comp/b.mp3'
        # stock @0x437da0: a play counts once, when the position passes half the track and played_min_ms (stock 10 s)
        r = self.run_ui('libwait\nlibtab Songs\ntapt Comp A\nwait 4000\nkey 163\nwait 1500\nquit\n', roots=c, env_extra=RT,
                        conf={'played_min_ms': 1000})
        self.assertEqual(self.ui_err.count('played '), 1, self.ui_err[-2000:])
        self.assertEqual(open(r + '/data/rs2played.tsv').read(), f'1\t{a}\n')
        # the minimum holds even past half the track
        self.run_ui('libwait\nlibtab Songs\ntapt Comp B\nwait 4000\nquit\n', roots=c, env_extra=RT, conf={'played_min_ms': 5000})
        self.assertNotIn('played ', self.ui_err)
        # the list: most first, a tie in the order first played, files not in the library left out; a track started
        # from the Most played list doesn't count (stock @0x43d588)
        open(r + '/data/rs2played.tsv', 'w').write(f'1\t{b}\n3\t{a}\n2\t{c}/gone.flac\n1\t{c}/Hits2/h.mp3\n')
        self.run_ui('libwait\ntap 240 760\nwait 300\nlibtab Songs\ntapt Most played\nlistrows\ntapt Comp B\nwait 4000\nquit\n',
                    root=r, roots=c, env_extra=RT, conf={'played_min_ms': 1000})
        self.assertNotIn('played ', self.ui_err)
        rows = [l[4:] for l in self.ui_err.splitlines() if l.startswith('row ')]
        self.assertEqual(rows, ['Comp A|A \u00b7 \u00d73', 'Comp B|B \u00b7 \u00d71', 'Hit Y|Y \u00b7 \u00d71'])
        self.assertIn(f'3\t{a}\n', open(r + '/data/rs2played.tsv').read())

    def test_library_mockup_card_marks_counts(self):
        """Nord Glass library (round 5): the album page's card (cover, artist, tracks and format; Play all from the
        first track, Shuffle in shuffle mode) and "Songs  01-NN" under it (round 6), each row's end mark (play / open,
        the playing one a Frost badge, moving with the track), artists' and genres' album and track counts, the
        section tiles' counts"""
        from PIL import Image
        c = self.lib_card()
        Image.new('RGB', (300, 300), (255, 0, 0)).save(c + '/Two Disc/cover.jpg')
        rows = lambda: re.findall(r'^row (.*)$', self.ui_err, re.M)
        marks = lambda: re.findall(r'^mark (\d+) (.)$', self.ui_err, re.M)
        self.run_ui('libwait\nhdr\nexpect 7 albums\nexpect 7 artists\nexpect 5 genres\nexpect 18 songs\n'
                    'libtab Albums\ntapt Double\nwait 1500\nexpect Band\nexpect 4 tracks \u00b7 FLAC\nexpect 01\u201304\n'
                    'listart\nlistmarks\n'
                    'tapt Play all\nwait 600\nnowpath\nlistmarks\nkey 163\nwait 600\nlistmarks\nstate play_mode\n'
                    'tapt Shuffle\nwait 600\nstate play_mode\nquit\n',
                    roots=c, state={'lib_tab': -1, 'resume': 0, 'auto_np': 0}, env_extra=RT)
        self.assertEqual(self.hdrs()[0], ['-', 'Library', '0', '18 tracks'])           # the tiles' counts after the scan
        head = re.findall(r'^listart head (\S+)$', self.ui_err, re.M)
        self.assertEqual(len(head), 1); self.assertNotEqual(head[0], '-')
        self.assertGreater(int(head[0], 16) >> 11, 28)                                 # its own cover: red
        m = marks()
        self.assertEqual(m[:4], [('0', 'p'), ('1', 'p'), ('2', 'p'), ('3', 'p')])     # nothing playing yet
        self.assertEqual(m[4:8], [('0', 'n'), ('1', 'p'), ('2', 'p'), ('3', 'p')])    # Play all: the first track
        self.assertEqual(m[8:12], [('0', 'p'), ('1', 'n'), ('2', 'p'), ('3', 'p')])   # next: the mark moves
        self.assertTrue(re.search(r'^nowpath .*/Two Disc/d1t1\.flac$', self.ui_err, re.M), self.ui_err[-500:])
        self.assertEqual(re.findall(r'state play_mode=(-?\d)', self.ui_err), ['-1', '3'])   # Shuffle: ENG_SHUFFLE
        self.run_ui('libwait\nlibtab Artists\nwait 300\nlistrows\nlistmarks\nlibtab Genres\nwait 300\nlistrows\n'
                    'libtab Songs\nwait 300\nlistrows\nlibtab Files\nwait 300\nlistrows\nquit\n', roots=c)
        r = rows()
        self.assertIn(f'{c}|', '\n'.join(r))                                          # a card: its room left
        self.assertTrue(any(re.fullmatch(re.escape(c) + r'\|\d+\.\d GB free of \d+\.\d GB', x) for x in r), r)
        self.assertIn('Band|1 album \u00b7 4 tracks', r)
        self.assertIn('Various Artists|1 album \u00b7 2 tracks', r)
        self.assertTrue(any(re.fullmatch(r'Jazz\|\d{4}-\d\d-\d\d\|1', x) for x in r), r)   # a genre tile: date, tracks
        self.assertTrue(any(re.fullmatch(r'Rock\|\d{4}-\d\d-\d\d\|3', x) for x in r), r)
        self.assertIn('Disc1 One|Band \u00b7 FLAC', r)                                 # a song: artist, format
        self.assertEqual({k for _, k in marks()}, {'o'})                              # artists open
        for size in (0, 2):     # an album page (track numbers, the playing badge) and the genre tiles (three lines) fit
            self.run_ui('libwait\nlibtab Albums\ntapt Double\nwait 600\ntapt Disc1 Two\nwait 600\nlistmarks\naudit\n'
                        'libtab Genres\nwait 300\naudit\nquit\n', roots=c, state={'text_size': size, 'auto_np': 0})
            self.assertIn('n', [k for _, k in marks()])                                # a playing row: its badge
            self.assertEqual(self.ui_err.count(' 0 problems'), 2, (size, self.ui_err[-800:]))

    def test_icons_drawn_whole_and_centred(self):
        """the PRAXIS icon set (icons.py, the owner's mockup) drawn from its font: Playing's play key holds the icon at
        its 30 px size, centred in the key at Default and Big text (px_glyph_dsc centres it in the text font's line)"""
        from PIL import Image
        # the play triangle (7,5 19,12 7,19 in the 24-unit box) with its 1.75 stroke, at 30 px: 1.25 px a unit
        gw, gh, gx, gy = 13.75 * 1.25, 15.75 * 1.25, (13 - 12) * 1.25, 0      # size; centre's offset from the cell's
        for size in (0, 2):
            root = self.run_ui(f'wait 300\ntapt Playing\nwait 300\nbtn {PX["PLAY"]}\nshot p\nquit\n', state={'text_size': size})
            x1, y1, x2, y2 = map(int, re.search(r'^btn (\d+) (\d+) (\d+) (\d+)$', self.ui_err, re.M).groups())
            cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
            im = Image.open(root + '/shots/p.png').convert('RGB')
            dark = [(x, y) for y in range(int(cy) - 27, int(cy) + 28) for x in range(int(cx) - 27, int(cx) + 28)
                    if sum(im.getpixel((x, y))) < 3 * 115]                        # the icon, dark on the Frost key
            self.assertTrue(dark, size)
            xs, ys = [x for x, _ in dark], [y for _, y in dark]
            self.assertLessEqual(abs(max(xs) - min(xs) + 1 - gw), 1.5, (size, max(xs) - min(xs) + 1))   # whole
            self.assertLessEqual(abs(max(ys) - min(ys) + 1 - gh), 1.5, (size, max(ys) - min(ys) + 1))
            self.assertLessEqual(abs((min(xs) + max(xs)) / 2 - (cx + gx)), 1.5, size)   # its cell centred in the key
            self.assertLessEqual(abs((min(ys) + max(ys)) / 2 - (cy + gy)), 1.5, size)

    def test_genre_tiles(self):
        """Genres (the owner's mockup): a glass tile each with the genre's icon in two colours (the base light, the
        accent the genre's), its track count, its name and its newest track's date; the icon from the name's words"""
        from PIL import Image
        c = self.t + '/genres'
        want = {'Death Metal': ('METAL', 'BF616A'), 'Indie Pop': ('INDIE', '88C0D0'), 'Post-Rock': ('POSTROCK', '88C0D0'),
                'R&B': ('SOUL', 'B48EAD'), 'Drum & Bass': ('DNB', '88C0D0'), 'Synth-pop': ('OTHER', '88C0D0'),
                'Trip-Hop': ('TRIPHOP', '8FBCBB'), 'Hip Hop': ('HIPHOP', 'EBCB8B'), 'Soundtrack': ('SCORE', '88C0D0'),
                'Ambient': ('AMBIENT', '88C0D0')}
        os.makedirs(c, exist_ok=True)
        for i, g in enumerate(want):
            ff('-f', 'lavfi', '-i', 'sine=frequency=440:duration=1', '-ar', '44100', '-metadata', f'title=T{i}',
               '-metadata', f'genre={g}', f'{c}/{i}.flac')
        os.utime(f'{c}/0.flac', (1000000000, 1000000000))                         # Death Metal: 2001-09-09
        root = self.run_ui('libwait\nlibtab Genres\nwait 400\nlistrows\nshot g\naudit\nquit\n', roots=c)
        got = {n: (int(i), col) for n, i, col in re.findall(r'^rowicon (.+) (\d+) ([0-9A-F]{6})$', self.ui_err, re.M)}
        names = [k for k, _ in icons.ICONS]
        self.assertEqual({n: (names[i], col) for n, (i, col) in got.items()}, want)
        rows = re.findall(r'^row (.*)$', self.ui_err, re.M)
        self.assertIn('Death Metal|' + time.strftime('%Y-%m-%d', time.localtime(1000000000)) + '|1', rows)
        self.assertIn(' 0 problems', self.ui_err)
        im = Image.open(root + '/shots/g.png').convert('RGB')
        near = lambda p, q: all(abs(a - b) < 40 for a, b in zip(p, q))
        red = [(x, y) for y in range(100, 600) for x in range(480) if near(im.getpixel((x, y)), (0xBF, 0x61, 0x6A))]
        self.assertGreater(len(red), 10)                                         # Death Metal's accent, Aurora red
        mx, my = sum(x for x, _ in red) / len(red), sum(y for _, y in red) / len(red)
        light = [(x, y) for y in range(int(my) - 20, int(my) + 20) for x in range(int(mx) - 20, int(mx) + 20)
                 if near(im.getpixel((x, y)), (0xEC, 0xEF, 0xF4))]
        self.assertGreater(len(light), 10)                                       # and its base, light, with it
        count = [(x, y) for y in range(int(my) - 12, int(my) + 12) for x in range(int(mx) + 120, int(mx) + 190)
                 if near(im.getpixel((x, y)), (0xC0, 0xC8, 0xD6))]
        self.assertGreater(len(count), 5)                                        # the count at the tile's right end

    def test_library_categories(self):
        c = self.lib_card()
        r = self.run_ui('libwait\nlibtab Albums\nexpect Double\nexpect Band\nexpect Cue Album\nexpect Cue Artist\n'
                        'expect 7 albums\ntapt Double\nexpect Disc1 Two\nexpect Disc1 Bonus\n'
                        'tapt Disc1 Two\nwait 800\nexpect Disc1 Two\nkey 163\nwait 800\nexpect Disc1 Bonus\n'
                        'key 163\nwait 800\nexpect Disc2 One\n'           # album order across discs
                        'tap 240 760\nwait 300\nback\nwait 200\nlibtab Artists\nexpect 7 artists\n'
                        'tapt Various Artists\nexpect Comp\nexpectno Double\ntapt Comp\nexpect Comp A\n'
                        'back\nback\nwait 200\nlibtab Genres\nexpect 5 genres\ntapt Jazz\nexpect Double\n'
                        'expectno Hits\ntapt Double\nexpect Disc1 One\nexpectno Disc1 Two\n'   # album AND genre
                        'tapt Disc1 One\nwait 800\nkey 163\nwait 800\nexpect Disc1 One\n'          # queue = Jazz only
                        'quit\n', roots=c, env_extra=RT)
        # resume: the album queue comes back (paused) after a restart
        self.run_ui('libwait\ntap 240 760\nwait 300\nlibtab Albums\ntapt Cue Album\ntapt Cue T2\nwait 800\nquit\n', root=r, roots=c,
                    env_extra=RT)
        self.run_ui('wait 600\nexpect Cue T2\nstate lib_tab\nkey 164\nwait 600\nexpect Cue T2\nquit\n', root=r, roots=c,
                    env_extra=RT)
        self.assertIn('state lib_tab=1', self.ui_err)                   # the sub-tab is remembered
        self.assertTrue(self.ui_log.startswith('open 44100'), self.ui_log)   # play resumes the album queue

    def test_library_tabs_setting(self):
        c = self.lib_card()
        # Settings > Music mode: Genres off -> its row is gone from the list of sections, the rest stay
        r = self.run_ui('libwait\ntapt Settings\nwait 200\ntapt Music mode\nwait 200\ntapt Genres\nwait 200\n'
                        'tap 240 760\nwait 300\nback\nwait 300\nexpect Artists\nexpectno Genres\nstate lib_genres\nquit\n',
                        roots=c)
        self.assertIn('state lib_genres=0', self.ui_err)
        # one tab left: no tab bar, that category is the library
        self.run_ui('libwait\nhdr\nexpectno Files\nexpectno Genres\nexpect 7 albums\nquit\n', roots=c,
                    state={'lib_files': 0, 'lib_albums': 1, 'lib_artists': 0, 'lib_genres': 0, 'lib_songs': 0, 'lib_aartists': 0,
                           'lib_tab': 0})
        self.assertEqual(self.hdrs()[0], ['-', 'Albums', '0', '7 albums'])   # no list of sections, no back control
        # the open section turned off in Settings: back at the list of sections
        self.run_ui('libwait\nlibtab Albums\ntapt Settings\nwait 200\ntapt Music mode\nwait 200\ntapt Albums\nwait 200\n'
                    'tap 240 760\nwait 300\nhdr\nexpectno Albums\nquit\n', roots=c)
        self.assertEqual(self.hdrs()[-1][:2], ['-', 'Library'])
        # all off: Files comes back on
        self.run_ui('wait 300\nexpect Storage\nstate lib_files\nquit\n', roots=c,
                    state={'lib_files': 0, 'lib_albums': 0, 'lib_artists': 0, 'lib_genres': 0, 'lib_songs': 0, 'lib_aartists': 0})
        self.assertIn('state lib_files=1', self.ui_err)
        # turning the last one off from Settings: refused, the switch flips back on
        self.run_ui('wait 300\ntapt Settings\nwait 200\ntapt Music mode\nwait 200\ntapt Files\nwait 300\n'
                    'state lib_files\nquit\n', roots=c,
                    state={'lib_files': 1, 'lib_albums': 0, 'lib_artists': 0, 'lib_genres': 0, 'lib_songs': 0, 'lib_aartists': 0})
        self.assertIn('state lib_files=1', self.ui_err)

    def test_library_list_of_sections(self):
        # Library as Settings: a list of the sections (a row each, "›"), a section's top has "‹ Library"; back, swipe
        # right or holding back in a section return to the list; the list is remembered
        c = self.lib_card()
        r = self.run_ui('libwait\nhdr\nback\nwait 300\nhdr\nexpect Album Artist\nexpectno Format\nexpect 5 artists\naudit\n'
                        'tapt Genres\nwait 300\nhdr\nexpect Jazz\ndrag 40 300 420 310\nwait 400\nhdr\n'
                        'tapt Albums\ntapt Double\nwait 300\nhdr\nbackhold\nwait 400\nhdr\nstate lib_tab\nquit\n',
                        roots=c, state={'lib_tab': 1})
        h = self.hdrs()
        self.assertEqual([[x[0], x[1], x[3]] for x in h],                  # the level, its count (an album: card, format)
                         [['\uf053 Library', 'Albums', '7 albums'], ['-', 'Library', '18 tracks'],
                          ['\uf053 Library', 'Genres', '5 genres'], ['-', 'Library', '18 tracks'],
                          ['\uf053 Albums', 'Album', f'{c} \u00b7 FLAC'], ['-', 'Library', '18 tracks']])
        self.assertIn('state lib_tab=-1', self.ui_err)
        self.run_ui('libwait\nhdr\nquit\n', root=r, roots=c)          # comes back to the list
        self.assertEqual(self.hdrs()[-1][:2], ['-', 'Library'])
        for size in (0, 2):                                                 # rows not cut, targets, contrast
            self.run_ui('libwait\nback\nwait 300\naudit\nquit\n', roots=c, state={'text_size': size, 'lib_formats': 1})

    def test_start_trace(self):
        # one line at the first frame: each start-up step's ms, in order (the DAP's log says where the boot waits)
        self.run_ui('wait 300\nquit\n')
        lines = [l for l in self.ui_err.splitlines() if l.startswith('rs2player: start ms ')]
        self.assertEqual(len(lines), 1, self.ui_err[-500:])
        w = lines[0].split()[3:]
        steps = w[0::2]                                                     # these in order (finer ones may come between)
        want = ['hw', 'display', 'fonts', 'lang', 'restore', 'library', 'lists', 'playing', 'browse', 'settings', 'panel',
                'open', 'resume', 'frame']
        self.assertEqual([x for x in steps if x in want], want)
        self.assertTrue(all(v.isdigit() for v in w[1::2]), w)

    def test_library_audit(self):
        from PIL import Image
        c = self.lib_card()
        for d in ('Comp', 'Two Disc'):                                      # Most played, Favorites: rows with covers
            Image.new('RGB', (300, 300), (200, 60, 60)).save(f'{c}/{d}/cover.jpg')
        for size in (0, 2):
            self.run_ui('libwait\nlibtab Albums\naudit\ntapt Double\naudit\nlibtab Artists\naudit\nlibtab Genres\naudit\n'
                        'libtab Album Artist\naudit\ntapt Lead\naudit\nlibtab Format\naudit\ntapt FLAC\naudit\n'
                        'libtab Songs\naudit\ntapt Most played\nwait 800\naudit\nlistart\nback\nwait 300\ntapt Favorites\nwait 800\naudit\nlistart\n'
                        'hold Disc1 One\nwait 900\nrelease\nwait 300\naudit\n'
                        'tapt Cancel\nwait 300\ntapt Disc1 One\nwait 600\naudit\n'
                        'tapt Settings\nwait 200\ntapt Music mode\nwait 200\ntapt Rescan library\nwait 300\naudit\nquit\n',
                        roots=c, state={'text_size': size, 'lib_formats': 1, 'lib_aartists': 1},
                        files={'data/rs2fav.tsv': c + '/Two Disc/d1t1.flac\n', 'data/rs2played.tsv': f'2\t{c}/Comp/a.mp3\n'})
            art = [l.split()[-1] for l in self.ui_err.splitlines() if l.startswith('listart ') and 'head' not in l]
            self.assertEqual(len(art), 2, art)                              # Most played, Favorites: one song each
            self.assertTrue(all(a != '-' for a in art), art)                # with its album's cover beside

    # --- navigation (iPod nano / iOS): back control, swipe back, letter index, Songs, settings drill-down, slides
    def hdrs(self):
        return [l[4:].split('|') for l in self.ui_err.splitlines() if l.startswith('hdr ')]

    def nav_card(self):
        c = os.path.join(self.t, 'navcard')
        if not os.path.isdir(c):
            os.makedirs(c + '/Many'); os.makedirs(c + '/Few/Sub')
            n = 0
            for ch in '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ':          # 0-9 -> '#', 26 letters: 27 initials
                for k in (1, 2):
                    write_wav(c + f'/Many/{ch}{k} song.wav', 8000, 16, 1, 800, n); n += 1
            os.makedirs(c + '/Mid')
            for ch in 'ABCDEFGHIJKLMNOPQRSTUV':                         # 22 initials: all fit at Default and Big
                write_wav(c + f'/Mid/{ch} song.wav', 8000, 16, 1, 800, 3)
            write_wav(c + '/Few/a.wav', 8000, 16, 1, 800, 1)
            write_wav(c + '/Few/Sub/b.wav', 8000, 16, 1, 800, 2)
        return c

    def test_nav_back_control(self):
        c = self.nav_card()
        # files: the back control is named after the level above; none at the top; hold = the top level
        self.run_ui(f'wait 300\nhdr\ntapt {c}\nhdr\ntapt Few\nhdr\ntapt Sub\nhdr\nback\nhdr\nback\nhdr\nback\nhdr\n'
                    f'libtab Files\ntapt {c}\ntapt Few\ntapt Sub\nbackhold\nhdr\nquit\n', roots=c)
        self.assertEqual([[h[0], h[1], h[3] if h[0] != '-' else ''] for h in self.hdrs()],   # the folder; its path
                         [['\uf053 Library', 'Files', 'Storage'], ['\uf053 Storage', c, c],
                          [f'\uf053 {c}', 'Few', f'{c}/Few'], ['\uf053 Few', 'Sub', f'{c}/Few/Sub'],
                          [f'\uf053 {c}', 'Few', f'{c}/Few'], ['\uf053 Storage', c, c],
                          ['\uf053 Library', 'Files', 'Storage'], ['-', 'Library', '']])
        # (the storage list is Files' top: back there = the list of sections; held = the list)
        self.assertEqual(self.hdrs()[0][2], '0')
        self.assertEqual(self.hdrs()[3][2], '0')                         # a short name is never cut
        self.run_ui('wait 300\nback\nwait 300\nback\nquit\n', roots=c, expect=3)   # the list of sections: no control

    def test_swipe_right_goes_back_and_never_opens_a_row(self):
        c = self.nav_card()
        # in a folder: swipe right starting on a file row = back; the file is not played
        self.run_ui(f'wait 300\ntapt {c}\ntapt Few\ndrag 40 220 420 230\nwait 300\nhdr\nquit\n', roots=c)
        self.assertEqual(self.hdrs()[-1][1], c)
        self.assertEqual(self.ui_log, '')
        # a slow swipe (2 s; LVGL's own gesture needs speed and missed it on the device: the row got a click)
        self.run_ui(f'wait 300\ntapt {c}\ntapt Few\ndrag 40 220 420 230 2000\nwait 300\nhdr\nquit\n', roots=c)
        self.assertEqual(self.hdrs()[-1][1], c)
        self.assertEqual(self.ui_log, '')
        # a sideways drag to the left is no tap either, and doesn't go anywhere
        self.run_ui(f'wait 300\ntapt {c}\ntapt Few\ndrag 420 220 40 230 1000\nwait 300\nhdr\nquit\n', roots=c)
        self.assertEqual(self.hdrs()[-1][1], 'Few')
        self.assertEqual(self.ui_log, '')
        # at a section's top: swipe right = the list of sections (as Settings); the card row is not opened
        self.run_ui('wait 300\ndrag 40 220 420 230\nwait 300\nhdr\nquit\n', roots=c)
        self.assertEqual(self.hdrs()[-1][:2], ['-', 'Library'])
        # vertical drags scroll, they don't go back
        self.run_ui(f'wait 300\ntapt {c}\ntapt Many\ndrag 200 650 210 250\nwait 600\ndrag 200 250 200 650\nwait 600\nhdr\n'
                    'quit\n', roots=c)
        self.assertEqual(self.hdrs()[-1][1], 'Many')
        # settings: dragging a slider right moves the slider, the section stays; elsewhere it goes back
        self.run_ui('wait 300\ntapt Settings\ntapt Play\nwait 300\ntapt Vol & DSD\nwait 200\ndragslider 1\nwait 300\nhdr\nstate balance\n'
                    'drag 40 140 420 150\nwait 300\nhdr\nquit\n', roots=c)   # slider 1: Balance (0: Maximum volume)
        h = self.hdrs()
        self.assertEqual(h[0][1], 'Play')                               # the drag on the Balance slider
        self.assertNotIn('state balance=0', self.ui_err)
        self.assertEqual(h[1][:2], ['-', 'Settings'])                    # the drag on a heading: back
        # an album opened from Albums: a slow swipe over a track row goes back, the track is not played
        lc = self.lib_card()
        self.run_ui('libwait\nlibtab Albums\ntapt Double\nwait 300\ndrag 40 400 420 400 2000\nwait 400\nhdr\n'
                    'quit\n', roots=lc)
        self.assertEqual(self.hdrs()[-1][:2], ['\uf053 Library', 'Albums'])   # Albums' top
        self.assertEqual(self.ui_log, '')

    def test_letter_index(self):
        c = self.nav_card()
        for size in (0, 2):
            with self.subTest(text_size=size):
                self.run_ui(f'wait 300\ntapt {c}\nidx\ntapt Many\nidx\naudit\nhold H\nidxbig\nlisttop\nrelease\n'
                            'idxbig\nhold #\nlisttop\nrelease\nhold Z\nidxbig\nrelease\nback\ntapt Few\nidx\nquit\n',
                            roots=c, state={'text_size': size})
                idx = [l[4:] for l in self.ui_err.splitlines() if l.startswith('idx ')]
                big = [l[7:] for l in self.ui_err.splitlines() if l.startswith('idxbig ')]
                top = [l[8:] for l in self.ui_err.splitlines() if l.startswith('listtop ')]
                self.assertEqual(idx[0], '-')                            # the card's root: 2 folders, no index
                self.assertEqual(idx[2], '-')                            # a short folder: no index
                letters = idx[1]
                self.assertEqual(letters[0], '#')
                self.assertTrue(set(letters) <= set('#ABCDEFGHIJKLMNOPQRSTUVWXYZ') and list(letters) == sorted(letters))
                if size == 0: self.assertIn('H', letters)
                self.assertEqual(big[0], 'H' if 'H' in letters else big[0])
                if 'H' in letters: self.assertTrue(top[0].startswith('H1'), top)   # the H rows at the top
                self.assertEqual(big[1], '-')                            # gone on release
                self.assertTrue(top[1].startswith('01'), top)
                self.assertNotIn(' problems', ''.join(l for l in self.ui_err.splitlines()
                                                      if l.startswith('audit') and ' 0 problems' not in l))

    def test_letter_index_follows_text_size(self):
        # index on screen, text size changed in Settings, back to the library: the strip is laid out again
        c = self.nav_card()
        self.run_ui(f'wait 300\ntapt {c}\ntapt Many\nidx\ntapt Settings\ntapt System\ntapt Display\nwait 200\ntapr Default\nwait 300\n'
                    'tapt Big\nwait 500\ntap 240 760\nwait 300\nidx\naudit\nquit\n', roots=c)
        idx = [l[4:] for l in self.ui_err.splitlines() if l.startswith('idx ')]
        self.assertEqual(idx[0], '#ABCDEFGHIJKLMNOPQRSTUVWXYZ')         # 27 initials: all fit at Default
        self.assertLess(len(idx[1]), len(idx[0]))                       # bigger letters: fewer fit
        self.assertIn(' 0 problems', self.ui_err)                       # letters fit the strip (not clipped)

    def lines_of(self, tag):
        return [l[len(tag) + 1:] for l in self.ui_err.splitlines() if l.startswith(tag + ' ')]

    def test_library_20000_tracks(self):
        """20 000 tracks (one folder): the library is in at once (tag cache, no reads), every list keeps the same
        row pool, a scroll frame costs what one in an 18-song list does, the index reaches every initial, memory is
        bounded, the end of the list is reachable"""
        c, tsv = self.big_card()
        self.run_ui('libwait\nmem\ntap 240 760\nlibtab Songs\nexpect 20000 songs\nlistinfo\nidxgeo\nidx\nwait 300\nperf\n'
                    'drag 200 650 200 250 400\nwait 1500\nperf\nlistgo 30000\nlisttop\n'
                    'libtab Albums\nexpect 1000 albums\nlistinfo\nlibtab Artists\nexpect 400 artists\nlistinfo\n'
                    f'libtab Genres\nexpect 12 genres\nlistinfo\nlibtab Files\nlisttop\ntapt {c}\ntapt All\nlistinfo\nidx\nmem\nquit\n',
                    roots=c, files={'data/rs2lib.tsv': tsv})
        self.assertLess(int(self.lines_of('libwait')[0].split()[0]), 3000)     # start -> 20 000 tracks shown, rescanned
        info = [dict(kv.split('=') for kv in l.split()) for l in self.lines_of('listinfo')]
        self.assertEqual([i['n'] for i in info], ['20003', '1000', '400', '12', '20000'])   # songs + Shuffle all,
                                                                                            # Favorites, Most played
        self.assertEqual({i['objs'] for i in info}, {'18'})                    # 16 pooled rows, the spacer (the card),
                                                                               # the album card: always
        self.assertTrue(all(int(i['bound']) <= 16 for i in info))
        titles = sorted((l.split('\t')[5] for l in tsv.splitlines()[1:]), key=str.lower)
        top = self.lines_of('listtop')
        self.assertIn(top[0], titles[-8:])                                     # the end is reachable
        self.assertEqual(top[1], c)                                           # Files: the cards
        big = float(self.lines_of('perf')[1].split()[1].split('=')[1])
        hwm_big = int(self.lines_of('mem')[-1].split()[1])
        geo = self.lines_of('idxgeo')[0].split()
        x, y1, y2, keys = int(geo[0]), int(geo[1]), int(geo[2]), geo[3]
        self.assertEqual(keys, '#' + 'ABCDEFGHIJKLMNOPQRSTUVWXYZ')
        self.assertLessEqual(len(self.lines_of('idx')[0]), len(keys))         # drawn: as many as fit
        # every initial is reachable along the strip, drawn or not; the large letter names it
        sc = 'libwait\ntap 240 760\nlibtab Songs\n' + ''.join(
            f'holdxy {x + 26} {y1 + (2 * k + 1) * (y2 - y1) // (2 * len(keys))}\nwait 150\nidxbig\nlisttop\nrelease\nwait 200\n'
            for k in range(len(keys))) + 'quit\n'
        self.run_ui(sc, roots=c, files={'data/rs2lib.tsv': tsv})
        self.assertEqual(self.lines_of('idxbig'), list(keys))
        for k, top in zip(keys, self.lines_of('listtop')):
            self.assertTrue(top[0] == k if k != '#' else top[0].isdigit() or top == 'Shuffle all', (k, top))
        # the same scroll in an 18-song library: frame cost and memory don't grow with the list
        self.run_ui('libwait\nmem\ntap 240 760\nlibtab Songs\nwait 300\nperf\ndrag 200 650 200 250 400\nwait 1500\nperf\nmem\n'
                    'quit\n', roots=self.lib_card())
        small = float(self.lines_of('perf')[1].split()[1].split('=')[1])
        hwm_small = int(self.lines_of('mem')[-1].split()[1])
        self.assertLess(big, 3 * small + 1.0, (big, small))
        # kB on a 64-bit host (32-bit device: less). Was 24 MB: strdup per tag, and a rescan held three libraries
        if 'asan' not in ' '.join(BIN):                                       # its red zones and quarantine inflate it
            self.assertLess(hwm_big - hwm_small, 12000, (hwm_big, hwm_small))

    def test_songs_tab_and_shuffle_all(self):
        c = self.lib_card()
        r = self.run_ui('libwait\nlibtab Songs\nlisttop\nexpect 18 songs\ntapt Comp A\nwait 700\nexpect Comp A\n'
                        'key 163\nwait 700\nexpect Comp B\nquit\n', roots=c, env_extra=RT)
        self.assertIn('Shuffle all', [l[8:] for l in self.ui_err.splitlines() if l.startswith('listtop ')][0])
        self.assertIn('@songs', open(r + '/data/rs2player.resume').read())
        self.run_ui('wait 600\nexpect Comp B\nquit\n', root=r, roots=c)  # resume: the Songs queue
        self.run_ui('libwait\nlibtab Songs\ntapt Shuffle all\nwait 700\nstate play_mode\nquit\n', roots=c,
                    env_extra=RT)
        self.assertIn('state play_mode=3', self.ui_err)
        self.assertTrue(self.ui_log.startswith('open'), self.ui_log)

    def test_settings_drill_down(self):
        sections = ('Output', 'Music mode', 'EQ', 'MSEB', 'Play', 'System')
        sc = 'wait 300\ntapt Settings\nhdr\n'
        for t in sections:
            sc += f'tapt {t}\nhdr\nback\nhdr\n'
        sc += 'tapt EQ\ndrag 40 120 420 130\nwait 300\nhdr\ntapt MSEB\nbackhold\nhdr\n'
        sc += 'tapt System\ntapt Display\nwait 200\ntapr Default\nwait 300\ntapt Big\nwait 500\nhdr\naudit\nback\naudit\nquit\n'
        self.run_ui(sc)
        h = self.hdrs()
        self.assertEqual(h[0][:2], ['-', 'Settings'])
        for i, t in enumerate(sections):
            self.assertEqual(h[1 + 2 * i][:2], [' Settings', t])
            self.assertEqual(h[2 + 2 * i][:2], ['-', 'Settings'])
        self.assertEqual(h[13][:2], ['-', 'Settings'])                   # swipe right
        self.assertEqual(h[14][:2], ['-', 'Settings'])                   # hold back
        self.assertEqual(h[15], [' Settings', 'System', '0', ''])  # Big text: the name whole, no line under it
        self.assertEqual(self.ui_err.count(' 0 problems'), 2)
        # Language: the UI is rebuilt and comes back in System, with its back control (and the script goes on: a
        # slide on a deleted object must not leave the script waiting)
        self.run_ui('wait 300\ntapt Settings\ntapt System\ntapt Display\nwait 200\n' + 'tapt English\nwait 300\ntapt Deutsch\nwait 600\ntapt Deutsch\nwait 300\ntapt English\nwait 600\n' + 'hdr\nback\nhdr\nquit\n')
        self.assertEqual([x[:2] for x in self.hdrs()], [[' Settings', 'System'], ['-', 'Settings']])

    def test_slides_end_in_place(self):
        # every drill-in / back slides; afterwards nothing is left shifted (the audit flags anything off screen)
        c = self.nav_card()
        self.run_ui(f'wait 300\ntapt {c}\naudit\ntapt Many\naudit\nback\naudit\nback\naudit\ntapt Settings\ntapt EQ\naudit\n'
                    'back\naudit\nquit\n', roots=c)
        self.assertEqual(self.ui_err.count(' 0 problems'), 6)

    def test_peq(self):
        sine_wav(self.f + '/s1k.wav', 44100, 1000, 0.5)
        base, _ = self.dec_env(self.f + '/s1k.wav')
        r = lambda a: rms(a.tobytes(), 4410)
        a, _ = self.dec_env(self.f + '/s1k.wav', RS2_PEQ='0;1,1000,60,100')        # peak +6 dB at 1 kHz
        self.assertAlmostEqual(r(a) / r(base), 10 ** (6 / 20), delta=0.03)
        a, _ = self.dec_env(self.f + '/s1k.wav', RS2_PEQ='0;0,100,60,71')          # low shelf 100 Hz: 1 kHz ~ flat
        self.assertAlmostEqual(r(a) / r(base), 1, delta=0.05)
        a, _ = self.dec_env(self.f + '/s1k.wav', RS2_PEQ='0;2,200,-60,71')         # high shelf 200 Hz -6 dB
        self.assertAlmostEqual(r(a) / r(base), 10 ** (-6 / 20), delta=0.05)
        a, _ = self.dec_env(self.f + '/s1k.wav', RS2_PEQ='-60;1,1000,0,100')       # pre-amp only
        self.assertAlmostEqual(r(a) / r(base), 0.5, delta=0.01)
        a, _ = self.dec_env(self.f + '/s1k.wav', RS2_PEQ='0;1,1000,0,100')         # flat: bit-perfect
        self.assertEqual(a, base)
        a, _ = self.dec_env(self.f + '/s1k.wav', RS2_PEQ='0;1,1000,60,100,0')      # stock: a band off does nothing
        self.assertEqual(a, base)
        # in playback, from the EQ tab's settings
        card = self.t + '/peq'
        os.makedirs(card, exist_ok=True)
        shutil.copy(self.f + '/s1k.wav', card + '/s1k.wav')
        band6 = {'peq': 1, 'peq_pre': -20, 'peq5t': 1, 'peq5f': 1000, 'peq5g': 60, 'peq5q': 100}
        self.run_ui(f'wait 300\ntapt {card}\nwait 300\ntapt s1k\nwait 1500\nquit\n', roots=card, state={**band6, 'peq5e': 1})
        want, _ = self.dec_env(self.f + '/s1k.wav', RS2_PEQ='-20;0,31,0,20;0,62,0,20;0,125,0,20;0,250,0,20;0,500,0,20;1,1000,60,100')
        self.assertEqual(self.ui_out, want.tobytes())
        self.run_ui(f'wait 300\ntapt {card}\nwait 300\ntapt s1k\nwait 1500\nquit\n', roots=card, state=band6)
        want, _ = self.dec_env(self.f + '/s1k.wav', RS2_PEQ='-20;1,1000,0,100')      # band 6 not switched on: pre-amp only
        self.assertEqual(self.ui_out, want.tobytes())
        self.run_ui(f'wait 300\ntapt {card}\nwait 300\ntapt s1k\nwait 1500\nquit\n', roots=card,
                    state={**band6, 'peq5e': 1, 'peq': 0})
        self.assertEqual(self.ui_out, base.tobytes())                          # PEQ off: band and pre-amp ignored
        # the UI writes band values: band 6 = index 5
        self.run_ui('wait 300\ntapt Settings\nwait 300\ntapt EQ\nwait 300\ntapt Parametric EQ\nwait 300\n'
                    'tapt Band 1\nwait 300\ntapt Band 6\nwait 300\n'
                    'tapt Low shelf\nwait 300\ntapt High shelf\nwait 300\nstate peq5t\ntapt Band on\nwait 300\nstate peq5e\n'
                    'tapt Band 6\nwait 300\ntapt Band 10\nwait 300\nstate peq9e\nquit\n')
        self.assertIn('state peq5t=2', self.ui_err)                          # stock default type 0 (low shelf)
        self.assertIn('state peq5e=1', self.ui_err)                          # the band's own switch
        self.assertIn('state peq9e=-1', self.ui_err)                         # a 10th band

    def test_eq_page_steps_chips_curve(self):
        """EQ page (the owner's Nord Glass mockup, UI only): a style chip picks the style; - / + move a band one dB (a
        style's band: Custom from the style's values, as the slider does); the curve follows the bands"""
        go = 'wait 300\ntapt Settings\nwait 300\ntapt EQ\nwait 300\n'
        self.run_ui(go + 'tapt Rock\nwait 200\nstate eq_style\ntapt +\nwait 200\nstate eq_style\nstate eq0\nstate eq1\n'
                    'tapt \u2212\nwait 200\ntapt \u2212\nwait 200\nstate eq0\ntapt 1k \u2013 16k Hz\nwait 300\ntapt +\n'
                    'wait 200\nstate eq5\nquit\n')
        self.assertEqual(re.findall(r'state (eq\w*=-?\d+)', self.ui_err),
                         ['eq_style=5', 'eq_style=0', 'eq0=-1', 'eq1=0', 'eq0=-3', 'eq5=-1'])   # Rock: -2 0 .. -2 ..
        from PIL import Image
        def dot_y(db):                                          # band 1's dot in the curve (x = 24 + 1 + 12 + 12)
            a = Image.open(self.run_ui(go + 'shot c\nquit\n', state={'eq_style': 0, 'eq0': db}) + '/shots/c.png')
            px = a.convert('RGB').getpixel
            self.assertEqual(px((32, 330)), (0x3B, 0x42, 0x52))       # inside the glass card: C_KEY, not the page
            ys = [y for y in range(200, 470) if all(abs(c - v) <= 24 for c, v in zip(px((49, y)), (0x88, 0xC0, 0xD0)))]
            self.assertTrue(ys, db)
            ys = [y for i, y in enumerate(ys) if y - ys[0] == i]           # the first run down the column: the dot
            return sum(ys) / len(ys)
        self.assertAlmostEqual(dot_y(0) - dot_y(6), 6 * 36 / 12, delta=3)   # 3 px a dB, up
        self.run_ui(go + 'tapt Parametric EQ\nwait 300\ntapt +\nwait 200\nstate peq0f\ntapt \u2212\nwait 200\n'
                    'tapt \u2212\nwait 200\nstate peq0f\nquit\n')                # band 1's frequency: up a step, down two
        f = [int(v) for v in re.findall(r'state peq0f=(\d+)', self.ui_err)]
        self.assertTrue(31 < f[0] < 40 and f[1] < 31, f)

    def test_eq_chips_refit_after_text_size(self):
        """the EQ page's chips and the switch rows' names are fitted again when System > Text size changes live: German's "Custom"
        (stock: "Benutzer") fits at Default, not at Big, and must not be split in two there"""
        tsv, rows, tr = lang_table()
        w = lambda en: tr[en][rows[0].index('german')]
        size = w('Default\\nMiddle\\nBig').split('\\n')              # one row in the table: the options
        self.run_ui(f'wait 300\ntapt {w("Settings")}\nwait 300\ntapt {w("EQ")}\nwait 300\naudit\nback\nwait 300\n'
                    f'tapt {w("System")}\nwait 300\ntapt {w("Display")}\nwait 200\ntapt {size[0]}\nwait 300\ntapt {size[2]}\nwait 600\n'
                    f'back\nwait 300\ntapt {w("EQ")}\nwait 300\naudit\nexpect {w("Custom")}\nstate text_size\n'
                    f'back\nwait 300\ntapt {w("System")}\nwait 300\ntapt {w("Hardware")}\nwait 300\naudit\nquit\n',
                    files={'usr/share/rs2player/lang.tsv': tsv}, state={'lang': LANG_COL.index('german')})
        self.assertIn('state text_size=2', self.ui_err)                          # + a switch row's long word, refitted
        self.assertEqual(self.ui_err.count(' 0 problems'), 3, [l for l in self.ui_err.splitlines() if 'audit' in l])

    def test_eq_styles_as_stock(self):
        """stock "Equalizer style" (names @0x810dc0, gains @0x812d70): Pop is 3 1 0 -2 -4 -4 -2 0 1 2 dB, the same sound as
        those gains in Custom; moving a band in a style turns it Custom from the style's values"""
        card = os.path.join(self.t, 'eqstyle'); os.makedirs(card, exist_ok=True)
        sine_wav(card + '/sine1k.wav', 48000, 1000, 1.0)
        dry = self.decode(card + '/sine1k.wav')[0]
        play = f'wait 300\ntapt {card}\nwait 300\ntapt sine1k.wav\nwait 2000\nquit\n'
        self.run_ui(play, state={'eq': 1, 'eq_style': 1}, roots=card)
        pop = self.ui_out
        self.run_ui(play, state={'eq': 1, 'eq_style': 0, **{f'eq{i}': v for i, v in enumerate((3, 1, 0, -2, -4, -4, -2, 0, 1, 2))}},
                    roots=card)
        self.assertEqual(pop, self.ui_out)                               # Pop = those gains as Custom
        self.assertLess(rms(pop[:len(dry)], 4800) / rms(dry, 4800), 10 ** (-9 / 20))   # 1 kHz well down
        self.run_ui('wait 300\ntapt Settings\nwait 300\ntapt EQ\nwait 300\ntapt Custom\nwait 300\ntapt Pop\nwait 300\n'
                    'state eq_style\ntapt 125 Hz\nwait 300\ndragslider 0\nwait 300\nstate eq_style\nstate eq0\nstate eq1\nstate eq4\nquit\n')
        self.assertEqual(re.findall(r'state eq_style=(-?\d+)', self.ui_err), ['1', '0'])
        self.assertGreater(int(re.search(r'state eq0=(-?\d+)', self.ui_err).group(1)), 3)   # the moved band, from Pop's 3
        self.assertIn('state eq1=1', self.ui_err); self.assertIn('state eq4=-4', self.ui_err)   # the rest: Pop's

    def test_peq_presets_and_autoeq_as_stock(self):
        """stock PEQ presets: /data/peq/<name>.peq in stock's JSON (bands: filter / freq / gain / on / q, pre_amp);
        Load reads one (a stock-written file too), the bin removes it; AutoEQ text from /data/peq (stock) or <card>/peq
        sets the bands (Preamp, Filter N: ON PK Fc .. Gain .. Q ..) and is kept as a preset"""
        go = 'wait 300\ntapt Settings\nwait 300\ntapt EQ\nwait 300\ntapt Parametric EQ\nwait 300\n'
        r = self.run_ui(go + 'tapt Save PEQ preset\nwait 300\ntype Mine\ntapt OK\nwait 300\nexpect Saved\ntapt OK\nquit\n',
                        state={'peq_pre': -35, 'peq3t': 1, 'peq3f': 260, 'peq3g': 45, 'peq3q': 140, 'peq3e': 1})
        js = open(r + '/data/peq/Mine.peq').read()
        self.assertIn('"pre_amp":\t-3.5', js)
        self.assertEqual(json.loads(js)['bands'][3], {'filter': 1, 'freq': 260, 'gain': 4.5, 'on': 1, 'q': 1.4})
        self.assertEqual(len(json.loads(js)['bands']), 10)
        self.assertEqual(json.loads(js)['bands'][0], {'filter': 0, 'freq': 31, 'gain': 0, 'on': 0, 'q': 0.2})   # stock defaults
        self.assertEqual(json.loads(js)['bands'][9]['freq'], 16000)
        stock = {'bands': [{'filter': 2, 'freq': 9000 + k, 'gain': -2.5, 'on': k % 2, 'q': 0.5} for k in range(10)], 'pre_amp': 1.5}
        open(r + '/data/peq/Theirs.peq', 'w').write(json.dumps(stock, indent='\t'))
        self.run_ui(go + 'tapt Load PEQ preset\nwait 300\ntapt Theirs\nwait 300\nexpect Loaded\ntapt OK\n'
                    'state peq_pre\nstate peq9f\nstate peq9g\nstate peq9e\nstate peq8e\nstate peq0t\nstate peq0q\nquit\n', root=r)
        for k, v in (('peq_pre', 15), ('peq9f', 9009), ('peq9g', -25), ('peq9e', 1), ('peq8e', 0), ('peq0t', 2), ('peq0q', 50)):
            self.assertIn(f'state {k}={v}', self.ui_err)
        self.run_ui(go + 'tapt Load PEQ preset\nwait 300\ntapt \uf2ed\nwait 300\ntapt OK\nwait 300\nquit\n', root=r)
        self.assertEqual(sorted(os.listdir(r + '/data/peq')), ['Theirs.peq'])                # the first (Mine) removed
        open(r + '/data/peq/Broken.peq', 'w').write('{"bands": [{"filter": 1, "freq": 777, "gain": 3, "on": 1, "q": 1}]}')
        self.run_ui(go + 'tapt Load PEQ preset\nwait 300\ntapt Broken\nwait 300\nexpect Couldn\'t load.\ntapt OK\n'
                    'state peq0f\nquit\n', root=r)
        self.assertIn('state peq0f=9000', self.ui_err)                    # a bad file changes nothing (Theirs stays)
        open(r + '/data/peq/a_b.peq', 'w').write(json.dumps(stock))
        self.run_ui(go + 'tapt Save PEQ preset\nwait 300\ntype a/b\ntapt OK\nwait 300\n'
                    'expect Do you want to overwrite this setting?\ntapt Cancel\nquit\n', root=r)   # "a/b" is file a_b
        card = self.t + '/autoeq'
        os.makedirs(card + '/peq', exist_ok=True)
        open(card + '/peq/HD 600.txt', 'w').write('Preamp: -6.2 dB\nFilter 1: ON LSC Fc 105 Hz Gain 5.5 dB Q 0.70\n'
                                                  'Filter 2: ON PK Fc 2400 Hz Gain -3.1 dB Q 1.80\nFilter 3: ON HSC Fc 10000 Hz Gain 12 dB Q 0.70\n')
        r = self.run_ui(go + 'tapt Import AutoEQ\nwait 300\ntapt HD 600.txt\nwait 400\nexpect Saved\ntapt OK\n'
                        'state peq_pre\nstate peq0t\nstate peq0f\nstate peq0g\nstate peq0e\nstate peq1q\nstate peq2t\nstate peq2g\n'
                        'state peq3e\nquit\n', roots=card, state={'peq3e': 1, 'peq3g': 30})
        for k, v in (('peq_pre', -62), ('peq0t', 0), ('peq0f', 105), ('peq0g', 55), ('peq0e', 1), ('peq1q', 180), ('peq2t', 2),
                     ('peq2g', 90), ('peq3e', 0)):                        # +12 dB held at stock's +9; band 4 off
            self.assertIn(f'state {k}={v}', self.ui_err)
        self.assertTrue(os.path.exists(r + '/data/peq/HD 600.peq'))

    def test_dsp_order_as_stock(self):
        """stock chain (@0x47f0f8): MSEB -> PEQ -> graphic EQ. A +9 dB PEQ boost on a loud 1 kHz sine clips before the
        EQ's -12 dB cut: 3 kHz appears (EQ first would cut, then boost cleanly)"""
        card = os.path.join(self.t, 'order'); os.makedirs(card, exist_ok=True)
        n = 48000
        frames = [int(0.9 * 2147483647 * math.sin(2 * math.pi * 1000 * i / 48000)) for i in range(n)]
        with wave.open(card + '/loud.wav', 'wb') as w:
            w.setnchannels(2); w.setsampwidth(4); w.setframerate(48000)
            w.writeframes(struct.pack(f'<{2 * n}i', *[v for f in frames for v in (f, f)]))
        self.run_ui(f'wait 300\ntapt {card}\nwait 300\ntapt loud.wav\nwait 2500\nquit\n', roots=card,
                    state={'eq': 1, 'eq5': -12, 'peq': 1, 'peq5t': 1, 'peq5f': 1000, 'peq5g': 90, 'peq5q': 100, 'peq5e': 1})
        x = array.array('i', self.ui_out)[2 * 9600:2 * 9600 + 2 * 4800:2]          # 100 ms, left, past the start
        mag = lambda f: math.hypot(sum(v * math.cos(2 * math.pi * f * i / 48000) for i, v in enumerate(x)),
                                   sum(v * math.sin(2 * math.pi * f * i / 48000) for i, v in enumerate(x)))
        self.assertGreater(mag(3000) / mag(1000), 0.2)                    # clipped in the PEQ, then cut

    def test_fade_on_pause_and_resume(self):
        card = self.t + '/fade'
        os.makedirs(card, exist_ok=True)
        sine_wav(card + '/tone.wav', 44100, 1000, 10, amp=0.5)
        go = f'wait 300\ntapt {card}\nwait 300\ntapt tone\nwait 3600\nkey 164\nwait 700\n'
        self.run_ui(go + 'quit\n', roots=card, state={'fade': 1}, env_extra=RT)
        a = array.array('i', self.ui_out)[0::2]
        tail = a[-2000:]                                                 # the last 45 ms: faded to silence
        self.assertLess(max(abs(x) for x in tail[-50:]), 2 ** 31 * 0.01)
        self.assertGreater(max(abs(x) for x in a[-int(44100 * 0.6):-int(44100 * 0.4)]), 2 ** 31 * 0.2)   # ramp
        self.run_ui(go + 'quit\n', roots=card, state={'fade': 0}, env_extra=RT)
        a = array.array('i', self.ui_out)[0::2]
        self.assertGreater(max(abs(x) for x in a[-500:]), 2 ** 31 * 0.4)        # no fade: cut at full level
        self.run_ui(go + 'key 164\nwait 600\nquit\n', roots=card, state={'fade': 1}, env_extra=RT)
        a = array.array('i', self.ui_out)[0::2]
        quiet = [i for i in range(len(a) - 1) if abs(a[i]) < 2 ** 31 * 0.001 and abs(a[i + 1]) < 2 ** 31 * 0.001]
        self.assertTrue(quiet)                                           # paused at silence, resumed from it
        after = a[quiet[-1]:quiet[-1] + 300]
        self.assertLess(max(abs(x) for x in after), 2 ** 31 * 0.1)       # fades in, no jump

    def test_crossfade_track_fades_as_stock(self):
        """stock Crossfade (cmd 529 track fade 3000, gain loop @0x675978): every track of >= 6 s fades in linearly over
        its first 3 s and out over its last 3 s (no overlap: the next track starts from silence); shorter tracks are
        left alone; off = untouched"""
        card = self.t + '/xf'
        os.makedirs(card, exist_ok=True)
        sine_wav(card + '/a long.wav', 44100, 1000, 8, amp=0.5)
        sine_wav(card + '/b short.wav', 44100, 1000, 5, amp=0.5)
        go = f'wait 300\ntapt {card}\nwait 300\ntapt a long\nwait 2500\nquit\n'
        full = 0.5 * 2 ** 31
        pk = lambda a, t, w=0.01: max(abs(x) for x in a[int(44100 * (t - w)):int(44100 * (t + w))]) / full
        self.run_ui(go, roots=card, state={'fade': 1, 'gapless': 0})
        a = array.array('i', self.ui_out)[0::2]
        long_, rest = a[:44100 * 8], a[44100 * 8:]
        self.assertLess(max(abs(x) for x in long_[:441]) / full, 0.01)               # starts from silence
        self.assertAlmostEqual(pk(long_, 1.5), 0.5, delta=0.03)                       # linear: half way at 1.5 s
        self.assertGreater(pk(long_, 4.0, 0.5), 0.99)                                 # full level in the middle
        self.assertAlmostEqual(pk(long_, 6.5), 0.5, delta=0.03)                       # 1.5 s left: half
        self.assertLess(max(abs(x) for x in long_[-441:]) / full, 0.01)              # ends in silence
        rest = rest[next(i for i, x in enumerate(rest) if x):]                        # the gap before the next track
        self.assertGreater(max(abs(x) for x in rest[:441]) / full, 0.9)               # 5 s track: no fade
        self.run_ui(go, roots=card, state={'fade': 0, 'gapless': 0})
        a = array.array('i', self.ui_out)[0::2]
        self.assertGreater(max(abs(x) for x in a[:441]) / full, 0.9)                  # off: untouched
        self.assertGreater(max(abs(x) for x in a[44100 * 8 - 441:44100 * 8]) / full, 0.9)

    def test_transport_buttons_seek_and_seek_fade(self):
        """Playing's buttons: next / prev (within 3 s: the track before; later: restart = a seek, which with Crossfade
        on fades in over 3 s from silence, stock cmd 530); the seek bar seeks"""
        card = self.t + '/tp'
        os.makedirs(card, exist_ok=True)
        for n in ('a', 'b', 'c'):
            sine_wav(card + f'/{n} tone.wav', 44100, 1000, 12, amp=0.5)
        PREV, PLAY, PAUSE, NEXT = PX['PREV'], PX['PLAY'], PX['PAUSE'], PX['NEXT']
        go = f'wait 300\ntapt {card}\nwait 300\ntapt b tone\nwait 700\n'
        self.run_ui(go + f'tapt {NEXT}\nwait 700\nexpect c tone\ntapt {PREV}\nwait 700\nexpect b tone\n'
                    f'tapt {PAUSE}\nwait 500\nengstate\ntapt {PLAY}\nwait 300\nengstate\nquit\n', roots=card, env_extra=RT)
        self.assertEqual(re.findall(r'engstate (\d)', self.ui_err), ['2', '1'])         # play button pauses, resumes
        self.run_ui(go + 'dragslider 0\nwait 1200\nexpect c tone\nquit\n', roots=card, env_extra=RT)   # to its end: next
        self.run_ui(go + f'wait 3800\ntapt {PREV}\nwait 3500\nquit\n', roots=card,
                    state={'fade': 1, 'gapless': 0}, env_extra=RT)
        a = array.array('i', self.ui_out)[0::2]
        full = 0.5 * 2 ** 31
        start = 44100 * 4                                                               # played > 3 s before prev
        dip = next(i for i in range(start, len(a) - 441) if max(abs(x) for x in a[i:i + 441]) < 0.02 * full)
        seg = a[dip:]
        pk = lambda t: max(abs(x) for x in seg[int(44100 * t) - 441:int(44100 * t) + 441]) / full
        self.assertAlmostEqual(pk(1.5), 0.5, delta=0.05)                                # restart: linear 3 s fade in
        self.assertGreater(pk(3.2), 0.97)

    def test_eq_mseb_peq_controls_store_settings(self):
        """the EQ / MSEB / PEQ pages' own controls: switches, a band slider, MSEB range (a narrower range clamps the
        sliders, as stock), PEQ switch and its pre-amp slider"""
        eq = 'wait 300\ntapt Settings\nwait 300\ntapt EQ\nwait 300\n'
        self.run_ui(eq + 'tapt Equalizer (PCM only)\nwait 200\ntapt 125 Hz\nwait 300\ndragslider 0\nwait 600\nstate eq\nstate eq0\nquit\n')
        self.assertIn('state eq=1', self.ui_err)
        self.assertGreaterEqual(int(re.search(r'state eq0=(-?\d+)', self.ui_err).group(1)), 10)   # band 1 dragged up
        self.run_ui(eq + 'tapt Parametric EQ\nwait 300\ntapt Parametric EQ (PEQ)\nwait 300\nstate peq\nquit\n')
        self.assertIn('state peq=1', self.ui_err)
        ms = 'wait 300\ntapt Settings\nwait 300\ntapt MSEB\nwait 300\n'
        self.run_ui(ms + f'tap 412 166\nwait 200\ntapt {PX["SETTINGS"]}\nwait 300\ntapt Excessive\nwait 300\n'
                    'tapt Fine-tuning (-20...+20)\nwait 300\nstate mseb\nstate mseb_range\nstate ms0\nstate ms9\nquit\n',
                    state={'mseb_range': 2, 'ms0': 60, 'ms9': -5})
        for want in ('state mseb=1', 'state mseb_range=0', 'state ms0=20', 'state ms9=-5'):   # 60 clamped to 20
            self.assertIn(want, self.ui_err)

    def test_digital_volume_on_digital_outputs(self):
        card = self.t + '/dvol'
        os.makedirs(card, exist_ok=True)
        s = write_wav(card + '/t.wav', 44100, 16, 2, 20000, 31)
        want = array.array('i', expected_s32(s, 16, 2))
        go = f'wait 300\ntapt {card}\nwait 300\ntapt t.wav\nwait 1500\nquit\n'
        self.run_ui(go, roots=card, state={'device': 1, 'volume': 50, 'dvol_max': 1})
        self.assertEqual(self.ui_out, want.tobytes())                    # max digital volume: bit-perfect
        self.run_ui(go, roots=card, state={'device': 1, 'volume': 25, 'dvol_max': 0})   # 25 of stock's 50 = 50 %
        g = 10 ** (-50 * 0.6 / 20)
        got = array.array('i', self.ui_out)
        self.assertLessEqual(max(abs(a - round(b * g)) for a, b in zip(got, want)), 1)
        self.run_ui(go, roots=card, state={'device': 0, 'volume': 50, 'dvol_max': 0})
        self.assertEqual(self.ui_out, want.tobytes())                    # analog: the hardware volume does it

    def test_play_through_folders(self):
        root = self.t + '/thru'
        for d in ('A/one', 'A/two', 'B/x/y', 'C'):
            os.makedirs(os.path.join(root, d), exist_ok=True)
        s1 = write_wav(root + '/A/one/1.wav', 44100, 16, 2, 3000, 41)
        s2 = write_wav(root + '/A/one/2.wav', 44100, 16, 2, 3000, 42)
        s3 = write_wav(root + '/A/two/3.wav', 44100, 16, 2, 3000, 43)
        s4 = write_wav(root + '/B/x/y/4.wav', 44100, 16, 2, 3000, 44)
        s5 = write_wav(root + '/C/5.wav', 44100, 16, 2, 3000, 45)
        go = f'wait 300\ntapt {root}\nwait 300\ntapt A\nwait 300\ntapt one\nwait 300\ntapt 1.wav\nwait 3000\nquit\n'
        self.run_ui(go, roots=root, state={'file_skip': 1})
        self.assertEqual(self.ui_out, b''.join(expected_s32(x, 16, 2) for x in (s1, s2, s3, s4, s5)))
        self.run_ui(go, roots=root, state={'file_skip': 0})
        self.assertEqual(self.ui_out, b''.join(expected_s32(x, 16, 2) for x in (s1, s2)))
        # repeat all = stock "Loop list": the same walk through the folders, then the last one wraps (C/5 again)
        self.run_ui(go, roots=root, state={'file_skip': 1, 'play_mode': 1})
        all5 = b''.join(expected_s32(x, 16, 2) for x in (s1, s2, s3, s4, s5))
        self.assertTrue(self.ui_out.startswith(all5))
        self.assertEqual(self.ui_out[len(all5):len(all5) + len(expected_s32(s5, 16, 2))], expected_s32(s5, 16, 2))

    def _albskip(self):                                # three albums of two 0.2 s tracks: Alpha, Gamma (Pat), Beta (Quinn)
        c = self.t + '/albskip'
        if not os.path.isdir(c):
            for folder, alb, art in (('a', 'Alpha', 'Pat'), ('b', 'Beta', 'Quinn'), ('g', 'Gamma', 'Pat')):
                for n in (1, 2):
                    os.makedirs(f'{c}/{folder}', exist_ok=True)
                    ff('-f', 'lavfi', '-i', 'sine=frequency=440:duration=0.2', '-ar', '44100', '-metadata',
                       f'title={alb} {n}', '-metadata', f'album={alb}', '-metadata', f'artist={art}', '-metadata',
                       f'track={n}', f'{c}/{folder}/{n}.flac')
        return c

    def test_play_through_albums(self):
        """stock album_skip: an album's last track -> the next album of the list it was opened from (order mode)"""
        c = self._albskip()
        nxt = lambda: re.findall(r'play through albums: (\w+)', self.ui_err)
        self.run_ui('libwait\nlibtab Albums\nwait 200\ntapt Alpha\nwait 200\ntapt Alpha 1\nwait 2500\nquit\n', roots=c,
                    state={'album_skip': 1})
        self.assertEqual(nxt(), ['Beta', 'Gamma'])                                   # all albums, list order
        self.assertEqual(len(self.ui_out), 6 * 8820 * 8)                            # all 6 tracks, 0.2 s each (S32 stereo)
        self.run_ui('libwait\nlibtab Artists\nwait 200\ntapt Pat\nwait 200\ntapt Alpha\nwait 200\ntapt Alpha 2\n'
                    'wait 2000\nquit\n', roots=c, state={'album_skip': 1})
        self.assertEqual(nxt(), ['Gamma'])                                           # the artist's albums only
        self.run_ui('libwait\nlibtab Albums\nwait 200\ntapt Alpha\nwait 200\ntapt Alpha 1\nwait 1500\nquit\n', roots=c,
                    state={'album_skip': 0})
        self.assertEqual(nxt(), [])                                                  # off (default): the album ends
        # repeat all = stock "Loop list": play through albums applies too (@0x439700 asks it in modes 0 and 3); after
        # the last album there is nothing next and the list wraps (Gamma again)
        self.run_ui('libwait\nlibtab Albums\nwait 200\ntapt Alpha\nwait 200\ntapt Alpha 1\nwait 2500\nquit\n', roots=c,
                    state={'album_skip': 1, 'play_mode': 1})
        self.assertEqual(nxt()[:3], ['Beta', 'Gamma', 'Gamma'])                    # Gamma again: the list wraps
        self.run_ui('libwait\nlibtab Albums\nwait 200\ntapt Alpha\nwait 200\ntapt Alpha 1\nwait 1500\nquit\n', roots=c,
                    state={'album_skip': 0, 'play_mode': 1})
        self.assertEqual(nxt(), [])                                                  # off: loop list wraps the album
        self.assertGreater(len(self.ui_out), 3 * 8820 * 8)

    def test_one_track_album_repeat_all_goes_on(self):
        """the DAP bug: a one-track album in Repeat all with Play through albums on replayed its track; stock (loop
        list) plays the next album"""
        c = self.t + '/onetrk'
        for folder, alb in (('a', 'Alpha'), ('b', 'Beta')):
            os.makedirs(f'{c}/{folder}', exist_ok=True)
            ff('-f', 'lavfi', '-i', 'sine=frequency=440:duration=0.2', '-ar', '44100', '-metadata', f'album={alb}',
               '-metadata', 'artist=Pat', '-metadata', f'title={alb} 1', f'{c}/{folder}/1.flac')
        self.run_ui('libwait\nlibtab Albums\nwait 200\ntapt Alpha\nwait 200\ntapt Alpha 1\nwait 1000\nquit\n', roots=c,
                    state={'album_skip': 1, 'play_mode': 1})
        self.assertEqual(re.findall(r'play through albums: (\w+)', self.ui_err)[:1], ['Beta'])   # not Alpha again

    def test_play_through_albums_same_name_twice(self):
        """two albums with one name and artist (a tag, and an untagged folder of that name) sit next to each other in
        the list: after the second, play goes on to the next album, not to the second one again (it looped forever)"""
        c = self.t + '/albtwin'
        for path, alb in (('a/1.flac', 'Alpha'), ('x/1.flac', 'Delta'), ('Delta/1.flac', None), ('z/1.flac', 'Zeta')):
            os.makedirs(os.path.dirname(f'{c}/{path}'), exist_ok=True)
            tags = ['-metadata', f'album={alb}'] if alb else []
            ff('-f', 'lavfi', '-i', 'sine=frequency=440:duration=0.2', '-ar', '44100', *tags, '-metadata', 'artist=Pat',
               '-metadata', f'title={alb or "Untagged"} 1', f'{c}/{path}')
        self.run_ui('libwait\nlibtab Albums\nwait 200\ntapt Alpha\nwait 200\ntapt Alpha 1\nwait 3000\nquit\n', roots=c,
                    state={'album_skip': 1})
        self.assertEqual(re.findall(r'play through albums: (\w+)', self.ui_err), ['Delta', 'Delta', 'Zeta'])
        self.assertEqual(len(self.ui_out), 4 * 8820 * 8)                            # each track once, 0.2 s S32 stereo

    def test_playing_cover_never_another_albums(self):
        """Playing follows the album grid's rule: an album sharing its folder with another album shows only its own
        embedded picture (none: a plain record), not the folder image; an album alone in its folder keeps that image"""
        from PIL import Image
        c = self.t + '/npcov'
        red = self.t + '/npcov-red.png'
        Image.new('RGB', (300, 300), (255, 0, 0)).save(red)
        for path, alb, pic in (('Mixed/a.flac', 'Alpha', red), ('Mixed/b.flac', 'Beta', None), ('Own/c.flac', 'Gamma', None)):
            os.makedirs(os.path.dirname(f'{c}/{path}'), exist_ok=True)
            ff('-f', 'lavfi', '-i', 'sine=frequency=440:duration=3', '-ar', '44100', '-metadata', f'album={alb}',
               '-metadata', 'artist=Pat', '-metadata', f'title={alb} 1', f'{c}/{path}')
            if pic: subprocess.run(['metaflac', '--import-picture-from=' + pic, f'{c}/{path}'], check=True)
        Image.new('RGB', (300, 300), (0, 255, 0)).save(c + '/Mixed/folder.jpg')       # Alpha's folder, and Beta's
        Image.new('RGB', (300, 300), (0, 0, 255)).save(c + '/Own/cover.jpg')
        rgb = {}
        for alb in ('Alpha', 'Beta', 'Gamma'):
            self.run_ui(f'libwait\nlibtab Albums\nwait 200\ntapt {alb}\nwait 200\ntapt {alb} 1\nwait 300\n'
                        'tapt Playing\nwait 1500\nnpart\nquit\n', roots=c)
            rgb[alb] = self.npart()[0]['rgb']
        ch = lambda v: (v >> 16 & 255, v >> 8 & 255, v & 255)
        r, g, b = ch(rgb['Alpha']); self.assertGreater(r, 2 * max(g, b), rgb)       # its own red
        r, g, b = ch(rgb['Gamma']); self.assertGreater(b, 2 * max(r, g), rgb)       # its folder's blue
        r, g, b = ch(rgb['Beta']); self.assertLess(g, 2 * max(r, b, 8), rgb)        # never the green folder image

    def test_playing_mode_keys_and_album_key(self):
        """the owner's mockup: shuffle (on / off) left of prev, repeat (off / all / one) right of next, lit Frost when
        on; the four modes are stock's (iv_play_mode). No tabs over the record: the album key (stock more > Album) left
        of the title, the heart right of it, a wide heart, both on the title's row"""
        from PIL import Image
        c = self._albskip()
        sh, lp, l1, al = PX['SHUFFLE'], PX['REPEAT'], PX['REPEAT1'], PX['ALBUMS']
        st = 'wait 300\nstate play_mode\n'
        root = self.run_ui(f'libwait\nlibtab Albums\nwait 200\ntapt Beta\nwait 200\ntapt Beta 2\nwait 300\ntapt Playing\n'
                    f'wait 300\ntint {sh}\ntapt {sh}\n{st}tint {sh}\ntapt {sh}\n{st}tapt {lp}\n{st}tint {lp}\ntapt {lp}\n{st}tint {l1}\n'
                    f'tapt {l1}\n{st}tint {lp}\ntapt {sh}\n{st}tapt {lp}\n{st}'
                    'expectno Record\nexpectno Cassette\nexpectno Lyrics\nexpectno Album\n'
                    f'btn {al}\nbtn \u2665\nshot h\nlistinfo\ntapt {al}\nwait 600\nlistinfo\nexpect Beta 1\nexpect Beta 2\n'
                    'expectno Alpha 1\nhdr\nback\nwait 400\nhdr\nquit\n', roots=c)
        self.assertEqual(re.findall(r'state play_mode=(\d)', self.ui_err), ['3', '0', '1', '2', '0', '3', '1'])
        self.assertEqual(re.findall(r'^tint \S+=(\w+)$', self.ui_err, re.M),
                         ['c0c8d6', '88c0d0', '88c0d0', '88c0d0', 'c0c8d6'])   # off; shuffle, all, one: lit; off
        b = [tuple(map(int, g)) for g in re.findall(r'^btn (-?\d+) (-?\d+) (-?\d+) (-?\d+)$', self.ui_err, re.M)]
        self.assertEqual(b[0][0], 24); self.assertEqual(b[1][2], 455)        # the album key left, the heart right
        self.assertEqual((b[0][1], b[0][3]), (b[1][1], b[1][3]))             # one row
        self.assertLess(b[0][1], 400)                                        # just under the record: no tab bar
        im = Image.open(root + '/shots/h.png').convert('RGB')
        xs = [x for x in range(b[1][0], b[1][2] + 1) for y in range(b[1][1], b[1][3] + 1) if min(im.getpixel((x, y))) > 150]
        self.assertGreaterEqual(max(xs) - min(xs) + 1, 26)                    # wide: the glyph alone is 20 px
        h = re.findall(r'^hdr (.*)$', self.ui_err, re.M)
        self.assertIn('|Album|', h[0]); self.assertIn('3 albums', h[1])            # the album's page; back: Albums
        n = [int(x) for x in re.findall(r'^listinfo .* builds=(\d+)$', self.ui_err, re.M)]
        self.assertEqual(n[1] - n[0], 1)                     # the album only: the Albums grid first cost ~0.25 s
        self.run_ui(f'libwait\nwait 300\ntapt Playing\nwait 300\ntint {sh}\nquit\n', roots=c, state={'play_mode': 3})
        self.assertIn(f'tint {sh}=88c0d0', self.ui_err)     # the saved mode shows at start

    def test_playing_format_two_centred_lines(self):
        """the format under the title, no box around it: the file on one line, the way out (output width, NOS, EQ,
        MSEB) on the next, each centred; on the screen at the biggest text. The play key 80 px (the mockup's)"""
        from PIL import Image
        c = self.lib_card()
        go = 'libwait\nlibtab Albums\nwait 300\ntapt Double\nwait 400\ntapt Disc1 One\n'
        for size in (0, 2):
            root = self.run_ui(go + 'wait 1500\nexpect FLAC 16/44.1 kHz\nexpect out 32-bit \u00b7 NOS \u00b7 EQ \u00b7 MSEB\n'
                               f'audit\nbtn {PX["PAUSE"]}\nbtn FLAC 16/44.1 kHz\nshot f\nquit\n', roots=c, env_extra=RT,
                               state={'text_size': size, 'eq': 1, 'mseb': 1, 'nos': 1})
            self.assertIn(' 0 problems', self.ui_err)
            (x1, _, x2, _), (p1, q1, p2, q2) = [tuple(map(int, g)) for g in
                                                re.findall(r'^btn (-?\d+) (-?\d+) (-?\d+) (-?\d+)$', self.ui_err, re.M)]
            self.assertEqual(x2 - x1 + 1, 80)                                    # the play key: the mockup's size
            self.assertEqual((p1, p2), (24, 455))                                # the lines' box: the page's width
            im, y = Image.open(root + '/shots/f.png').convert('RGB'), (q1 + q2) // 2
            self.assertEqual(im.getpixel((p1 + 4, y)), im.getpixel((p1 - 20, y)))   # and nothing drawn: no pill
        self.run_ui(go + 'wait 1500\nexpect FLAC 16/44.1 kHz\nexpectno NOS\nexpectno MSEB\nquit\n', roots=c,
                    env_extra=RT, state={'eq': 0, 'mseb': 0, 'nos': 0})

    def test_lyrics(self):
        card = self.t + '/lyr'
        os.makedirs(card, exist_ok=True)
        sine_wav(card + '/song.wav', 44100, 440, 4)
        open(card + '/song.lrc', 'w').write('[ti:Song]\n[00:00.00]First line\n[00:01.20][00:03.00]Second line\n')
        self.run_ui(f'wait 300\ntapt {card}\nwait 300\ntapt song\nwait 500\nexpect First line\nexpectno Second line\n'
                    'wait 1200\nexpect Second line\naudit\nlyricpx\nquit\n', roots=card, env_extra=RT,
                    state={'text_size': 2, 'lyric_size': 3, 'lyrics': 1})  # biggest text, biggest lyrics: still fits
        self.assertNotIn('problems', ''.join(l for l in self.ui_err.splitlines() if ' 0 problems' not in l))
        px = {}
        for ls in (2, 3):                                                # stock's four sizes: Extra large > Large
            self.run_ui(f'wait 300\ntapt {card}\nwait 300\ntapt song\nwait 500\nlyricpx\nquit\n', roots=card,
                        env_extra=RT, state={'lyric_size': ls, 'lyrics': 1})
            px[ls] = int(re.search(r'lyricpx (\d+)', self.ui_err).group(1))
        self.assertGreater(px[3], px[2])
        if shutil.which('flac'):                                         # embedded LYRICS tag
            os.remove(card + '/song.lrc')
            subprocess.run(['flac', '-s', '-f', '--tag=LYRICS=[00:00.00]Tagged line', card + '/song.wav', '-o',
                            card + '/song.flac'], check=True)
            os.remove(card + '/song.wav')
            self.run_ui(f'wait 300\ntapt {card}\nwait 300\ntapt song\nwait 500\nexpect Tagged line\nquit\n',
                        roots=card, env_extra=RT, state={'lyrics': 1})

    def test_lyrics_off_by_default_switch_in_play(self):
        """stock hides lyrics until asked for: off by default (record full size), Settings > Play > Lyrics turns them on"""
        card = self.t + '/lyo'
        os.makedirs(card, exist_ok=True)
        sine_wav(card + '/song.wav', 44100, 440, 10)
        open(card + '/song.lrc', 'w').write('[00:00.00]First line\n')
        self.run_ui(f'wait 300\ntapt {card}\nwait 300\ntapt song\nwait 800\nexpectno First line\nnpart\n'
                    'tapt Settings\nwait 300\ntapt Play\nwait 300\ntapt Lyrics\nwait 200\ntapt Show lyrics\nwait 200\nstate lyrics\n'
                    'tap 90 760\nwait 800\nexpect First line\nquit\n', roots=card, env_extra=RT)
        self.assertIn('state lyrics=1', self.ui_err)
        self.assertEqual(self.npart()[0]['shown'], 1)                              # lyrics off: the art shows

    def test_nord_glass(self):
        """the owner's Nord Glass design, the only theme: Polar Night page, Frost accent; the status bar a pill as wide
        as its text on the right (not "..."), the nav a dock off the side edges with the current page a filled Frost
        pill; switches: dark knob on the Frost fill. An old state file's Dark / Light (theme 0 / 1) is ignored. No
        Theme colour setting"""
        from PIL import Image
        root = self.run_ui('wait 300\ntapt Settings\nwait 300\ntapt System\nwait 300\nexpectno Theme colour\n'
                           'tapt Library\nwait 300\nstatus\nshot a\naudit\nquit\n', state={'theme': 1})
        self.assertIn(' 0 problems', self.ui_err)
        self.assertRegex(re.search(r'status "(.*)"', self.ui_err).group(1), r'VOL \d+')
        a = Image.open(root + '/shots/a.png').convert('RGB')
        near = lambda xy, c: all(abs(a.getpixel(xy)[i] - (c >> (16 - 8 * i) & 255)) <= 4 for i in range(3))
        self.assertTrue(near((240, 400), 0x2E3440))                               # the page: Polar Night
        pill = [x for x in range(480) if near((x, 20), 0x3B4252)]
        self.assertTrue(pill and pill[-1] >= 455 and 120 < pill[0] < 400, pill[:1] + pill[-1:])
        self.assertTrue(near((3, 760), 0x2E3440) and near((12, 760), 0x3B4252))   # the dock, 8 px off the edge
        self.assertTrue(near((240, 735), 0x88C0D0))                               # Library: the filled pill
        self.assertTrue(near((90, 735), 0x3B4252))                                # Playing: plain on the dock
        root = self.run_ui('wait 300\ntapt Settings\nwait 300\ntapt Output\nwait 300\nshot b\nquit\n')
        a = Image.open(root + '/shots/b.png').convert('RGB')
        self.assertTrue(near((375, 544), 0x88C0D0) and near((415, 544), 0x2E3440))   # follows the jack: on, dark knob
        root = self.run_ui('wait 300\ntapt Playing\nwait 300\nholdxy 238 648\nwait 200\nshot c\nrelease\nquit\n')
        a = Image.open(root + '/shots/c.png').convert('RGB')
        self.assertTrue(near((238, 620), 0x81A1C1), a.getpixel((238, 620)))       # play, pressed: deeper Frost

    def test_rotation_180(self):
        r0 = self.run_ui('wait 400\nshot s\nquit\n')
        r1 = self.run_ui('wait 400\nshot s\naudit\nquit\n', state={'rotation': 1})
        a = open(r0 + '/shots/s.ppm', 'rb').read().split(b'\n255\n', 1)[1]
        b = open(r1 + '/shots/s.ppm', 'rb').read().split(b'\n255\n', 1)[1]
        W, H = 480, 800
        flip = b''.join(b[((H - 1 - y) * W + (W - 1 - x)) * 3:((H - 1 - y) * W + (W - 1 - x)) * 3 + 3]
                        for y in range(0, H, 7) for x in range(0, W, 5))
        same = b''.join(a[(y * W + x) * 3:(y * W + x) * 3 + 3] for y in range(0, H, 7) for x in range(0, W, 5))
        diff = [abs(p - q) for p, q in zip(flip, same)]                 # every pixel at (W-1-x, H-1-y); the
        self.assertLess(sum(diff) / len(diff), 1.5)                      # backdrop's dither follows the panel
        self.assertGreater(sum(d <= 12 for d in diff) / len(diff), 0.995)
        self.assertIn(' 0 problems', self.ui_err)                        # audit reads through the flip too

    def test_screensaver_album_cover(self):
        card = self.t + '/saver'
        os.makedirs(card, exist_ok=True)
        sine_wav(card + '/song.wav', 44100, 440, 20)
        ppm = card + '/c.ppm'
        open(ppm, 'wb').write(b'P6\n32 32\n255\n' + bytes([200, 60, 40]) * 1024)
        ppm_to_png(ppm, card + '/cover.png'); os.remove(ppm)
        bl = lambda r: int(open(r + '/sys/class/backlight/backlight_pwm0/brightness').read())
        go = f'wait 300\ntapt {card}\nwait 300\ntapt song\n'
        conf = {'second_ms': 50}                 # 15 "s" = 750 ms
        r = self.run_ui(go + 'wait 1100\nquit\n', roots=card, conf=conf, env_extra=RT, state={'screen_to': 1, 'saver': 1})
        self.assertGreater(bl(r), 0)                                     # cover up, screen on
        r = self.run_ui(go + 'wait 1900\nquit\n', roots=card, conf=conf, env_extra=RT, state={'screen_to': 1, 'saver': 1})
        self.assertEqual(bl(r), 0)                                       # then off after one more period
        r = self.run_ui(go + 'wait 1100\nquit\n', roots=card, conf=conf, env_extra=RT, state={'screen_to': 1, 'saver': 0})
        self.assertEqual(bl(r), 0)                                       # no screensaver: straight off

    def saver_cards(self):
        """TF1 with screensavers/ a.png (red) b.png (green) + a text file and a hidden picture; TF2 with c.png (blue)"""
        tf1, tf2 = self.t + '/s_tf1', self.t + '/s_tf2'
        for d, pics in ((tf1, {'b.png': (0, 255, 0), 'a.png': (255, 0, 0), '.x.png': (255, 255, 255)}),
                        (tf2, {'c.png': (0, 0, 255)})):
            os.makedirs(d + '/screensavers', exist_ok=True)
            for n, rgb in pics.items():
                ppm = d + '/p.ppm'
                open(ppm, 'wb').write(b'P6\n40 60\n255\n' + bytes(rgb) * 2400)
                ppm_to_png(ppm, d + '/screensavers/' + n); os.remove(ppm)
        open(tf1 + '/screensavers/notes.txt', 'w').write('not a picture')
        return tf1, tf2

    def test_screensaver_dynamic_cover(self):
        """stock's Dynamic cover: pictures from screensavers/ on TF1 then TF2 (jpg / png, no hidden files), the next
        every 4 s; the band shows the time, 12 h with AM / PM"""
        import re
        tf1, tf2 = self.saver_cards()
        conf = {'second_ms': 100}                # 15 "s" = 1.5 s to the saver, 1.5 s up; a picture every 400 ms
        st = {'screen_to': 1, 'saver': 2}
        self.run_ui('wait 1400\n' + 'saver\nwait 100\n' * 16 + 'quit\n', roots=f'{tf1}:{tf2}', conf=conf, state=st)
        got = [g for g in re.findall(r'saver up (\d) n (\d+) i (\d+) px (\w+) edge \w+ time "([^"]*)"', self.ui_err)
               if g[0] == '1']
        seq = [g[2:4] for k, g in enumerate(got) if not k or g[2] != got[k - 1][2]]   # each picture once, in order
        self.assertEqual(seq[:4], [('0', 'f80000'), ('1', '00fc00'), ('2', '0000f8'), ('0', 'f80000')][:len(seq)])
        self.assertGreaterEqual(len(seq), 3)
        self.assertTrue(all(g[1] == '3' for g in got))                    # a, b (TF1, by name), c (TF2); no others
        self.assertRegex(got[0][4], r'^\d\d:\d\d$')
        self.run_ui('wait 1800\nsaver\nset clock 2\nwait 400\nsaver\nquit\n', roots=f'{tf1}:{tf2}', conf=conf, state=st)
        t = re.findall(r'saver up 1 n 3 .* time "([^"]*)"', self.ui_err)
        self.assertRegex(t[0], r'^\d\d:\d\d$')
        self.assertRegex(t[1], r'^\d{1,2}:\d\d [AP]M$')                 # kept current while up: now 12 h
        self.run_ui('wait 300\nsaver\nquit\n', roots=f'{tf1}:{tf2}', conf=conf, state=st)
        self.assertIn('saver up 0 ', self.ui_err)                          # not before the timeout

    def test_screensaver_dynamic_cover_without_pictures(self):
        """no pictures: the saver still comes up (stock: its background and the time); an unreadable file is skipped, so
        one good picture stays"""
        import re
        d = self.t + '/s_none'
        os.makedirs(d, exist_ok=True)
        self.run_ui('wait 1800\nsaver\nquit\n', roots=d, conf={'second_ms': 100}, state={'screen_to': 1, 'saver': 2})
        self.assertRegex(self.ui_err, r'saver up 1 n 0 i 0 px 000000 edge 000000 time "\d\d:\d\d"')
        tf1, _ = self.saver_cards()
        os.remove(tf1 + '/screensavers/b.png')
        open(tf1 + '/screensavers/0bad.png', 'wb').write(b'\x89PNG not really')    # unreadable: skipped
        self.run_ui('wait 1800\nsaver\nwait 600\nsaver\nquit\n', roots=tf1, conf={'second_ms': 100},
                    state={'screen_to': 1, 'saver': 2})
        self.assertEqual(re.findall(r'saver up 1 n 2 i (\d) px (\w+)', self.ui_err), [('1', 'f80000')] * 2)

    def test_screensaver_picture_fills_the_screen(self):
        """a wide picture: its middle part, cropped to the screen's 480:800 and scaled up, fills the screen (a square
        crop would bring the red and blue ends in)"""
        d = self.t + '/s_wide'
        os.makedirs(d + '/screensavers', exist_ok=True)
        row = bytes((255, 0, 0)) * 38 + bytes((0, 255, 0)) * 24 + bytes((0, 0, 255)) * 38   # 100 x 40: 24 = 40 * 480 / 800
        open(d + '/w.ppm', 'wb').write(b'P6\n100 40\n255\n' + row * 40)
        ppm_to_png(d + '/w.ppm', d + '/screensavers/w.png'); os.remove(d + '/w.ppm')
        self.run_ui('wait 1800\nsaver\nquit\n', roots=d, conf={'second_ms': 100}, state={'screen_to': 1, 'saver': 2})
        self.assertIn('saver up 1 n 1 i 0 px 00fc00 edge 00fc00 ', self.ui_err)

    def test_screensaver_dynamic_cover_makes_the_folder(self):
        """stock @0x4e80b4: choosing Dynamic cover with no screensavers folder on TF1 (mounted) makes it and says where
        the pictures go; with the folder there, or no card in TF1, nothing"""
        go = self.SYSP + 'tapt Display\nwait 300\ntapt Screensaver\nwait 300\ntapt Dynamic cover\nwait 400\n'
        tf1 = self.t + '/s_mk'
        os.makedirs(tf1, exist_ok=True)
        mounts = {'proc/mounts': f'/dev/mmcblk0p1 {tf1} exfat rw 0 0\n'}
        self.run_ui(go + 'expect screensavers folder\nstate saver\nquit\n', roots=tf1, files=mounts)
        self.assertTrue(os.path.isdir(tf1 + '/screensavers'))
        self.assertIn('saver=2', self.ui_err.replace(' ', ''))
        self.run_ui(go + 'expectno screensavers folder\nquit\n', roots=tf1, files=mounts)   # already there
        bare = self.t + '/s_bare'
        os.makedirs(bare, exist_ok=True)
        self.run_ui(go + 'expectno screensavers folder\nquit\n', roots=bare)              # not a mounted card
        self.assertFalse(os.path.exists(bare + '/screensavers'))

    def test_clock_and_set_time(self):
        import re
        self.run_ui('wait 300\nstatus\nquit\n')
        self.assertRegex(self.ui_err, r'status "\d\d:\d\d  ')            # default 24 h
        self.run_ui('wait 300\nstatus\nquit\n', state={'clock': 2})
        self.assertRegex(self.ui_err, r'status "\d{1,2}:\d\d [AP]M  ')
        self.run_ui('wait 300\nstatus\nquit\n', state={'clock': 0})
        self.assertNotRegex(self.ui_err, r'status "\d')
        env = {'RS2_DATE_CMD': "echo '%s' > {root}/date"}
        r = self.run_ui('wait 300\ntapt Settings\nwait 300\ntapt System\nwait 300\ntapt Device\nwait 200\ntapt Set date and time\nwait 400\n'
                        'audit\ntapt Set\nwait 300\nquit\n', env_extra=env)
        got = open(r + '/date').read().strip()
        self.assertRegex(got, r'^\d{4}-\d\d-\d\d \d\d:\d\d:00$')
        import datetime
        now = datetime.datetime.now()
        self.assertLess(abs((datetime.datetime.strptime(got, '%Y-%m-%d %H:%M:%S') - now).total_seconds()), 120)
        self.assertIn(' 0 problems', self.ui_err)                        # rollers: one row = one target

    def test_led_status_as_stock(self):
        """stock LED (@0x487520): switch off -> pattern 5 (off); playing -> by format: <= 48 kHz 2, <= 192 kHz 3,
        < 2822400 Hz 4, DSD / >= 2822400 Hz 11; paused / stopped 1; charging (mp2731-charger "Charging", capacity < 100)
        6 whatever the switch; USB DAC: the host's rate class"""
        k = 'sys/class/leds/sgm31324-leds/led_pattern'
        rd = lambda r: open(os.path.join(r, k)).read().strip()
        pats = lambda: [l.split()[-1] for l in self.ui_err.splitlines() if 'LED status' in l]
        chg = lambda st, cap: {k: '9\n', 'sys/class/power_supply/mp2731-charger/status': st + '\n',
                               'sys/class/power_supply/battery/capacity': f'{cap}\n'}
        self.assertEqual(rd(self.run_ui('wait 300\nquit\n', files={k: '1\n'}, state={'led': 0})), '5')
        self.assertEqual(rd(self.run_ui('wait 300\nquit\n', files={k: '9\n'})), '1')                # idle
        self.assertEqual(rd(self.run_ui('wait 300\nquit\n', files=chg('Charging', 50))), '6')
        self.assertEqual(rd(self.run_ui('wait 300\nquit\n', files=chg('Charging', 50), state={'led': 0})), '6')
        self.assertEqual(rd(self.run_ui('wait 300\nquit\n', files=chg('Charging', 100))), '1')       # full
        self.assertEqual(rd(self.run_ui('wait 300\nquit\n', files=chg('Charging', 100), state={'led': 0})), '5')
        self.assertEqual(rd(self.run_ui('wait 300\nquit\n', files=chg('Not charging', 50))), '1')
        r = self.run_ui(self.SYSP + 'tapt LED indicator\nwait 1200\n', files={k: '9\n'})
        self.assertEqual(rd(r), '5')
        self.run_ui(self.SYSP + 'tapt LED indicator\nwait 1200\nquit\n', root=r)
        self.assertEqual(rd(r), '1')
        # playing, by format; pause -> idle
        card = self.t + '/ledc'
        os.makedirs(card, exist_ok=True)
        for n, rate in (('a48', 48000), ('b96', 96000), ('c192', 192000), ('d384', 384000)):
            write_wav(f'{card}/{n}.wav', rate, 24, 2, rate * 3, 1)
        L = bytes(range(256)) * 6000                                    # 4.4 s of DSD64
        write_dsf(card + '/e dsd.dsf', L, L)
        for n, want in (('a48', '2'), ('b96', '3'), ('c192', '3'), ('d384', '4'), ('e dsd', '11')):
            r = self.run_ui(f'wait 300\ntapt {card}\nwait 300\ntapt {n}\nwait 1500\nkey 164\nwait 1500\nquit\n',
                            roots=card, env_extra=RT, files={k: '9\n'})
            self.assertEqual(pats(), ['1', want, '1'], n)
            self.assertEqual(rd(r), '1', n)
        # USB DAC: the host's rate class (native DSD64 comes as 88.2 kHz: 3), playing or not
        for rate, fmt, bits, want in ((44100, 0, 24, '2'), (96000, 0, 24, '3'), (88200, 2, 32, '3')):
            files = {k: '9\n'}
            raw, _ = self.uac_stream(rate, rate * 2, fmt=fmt, bits=bits)
            log, env = self.usbdac_env(files, raw)
            self.run_ui(self.SYSP + 'drag 240 700 240 100\nwait 400\ndrag 240 700 240 100\nwait 400\n'
                        'tapt USB DAC (adb off while on)\nwait 1500\nquit\n', files=files, env_extra=env)
            self.assertIn(want, pats()[1:], (rate, fmt, pats()))

    PS = 'sys/class/power_supply/'
    CHG = ('sys/kernel/config/usb_gadget/android0/configs/c.1/MaxPower', PS + 'usb/charge_control_limit_max',
           PS + 'usb/constant_charge_current_max')
    UDC = 'sys/class/udc/13500000.otg_new/state'

    def chg(self, r):
        return tuple(int(open(os.path.join(r, f)).read()) for f in self.CHG)

    def chg_files(self, cap=50, online=1, udc='not attached', temp=None):
        f = {self.PS + 'battery/capacity': f'{cap}\n', self.PS + 'usb/online': f'{online}\n', self.UDC: udc + '\n',
             self.CHG[0]: '120\n', self.CHG[1]: '500\n', self.CHG[2]: '780\n'}
        if temp is not None:
            f[self.PS + 'axp_battery/temp'] = f'{temp}\n'
        return f

    def test_charge_values_written_back_as_stock(self):
        """stock @0x47c020 reads each charging value back: one changed under the player is written again"""
        conf = {'charge_poll_ms': 50}
        r = self.run_ui('wait 300\nquit\n', files=self.chg_files(udc='configured'), conf=conf)
        th = threading.Thread(target=lambda: (time.sleep(1.0), open(r + '/' + self.CHG[2], 'w').write('100\n')))
        th.start()
        self.run_ui('wait 2000\nquit\n', root=r, conf=conf)
        th.join()
        self.assertEqual(self.chg(r), (500, 500, 500))
        self.assertEqual(self.ui_err.count('set max_power='), 2)          # first write, then the one restore

    def test_charge_profile_as_stock(self):
        """stock @0x47c460: computer (UDC configured/connected) 500/500/500, charger 2000/0/2000, no cable 10/100/0"""
        conf = {'charge_poll_ms': 50}
        for udc in ('configured', 'CONNECTED'):
            r = self.run_ui('wait 400\nquit\n', files=self.chg_files(udc=udc), conf=conf)
            self.assertEqual(self.chg(r), (500, 500, 500), udc)
        r = self.run_ui('wait 400\nquit\n', files=self.chg_files(), conf=conf)
        self.assertEqual(self.chg(r), (2000, 0, 2000))
        self.assertIn('set max_power=2000,limit_max=0 current_max=2000', self.ui_err)
        r = self.run_ui('wait 400\nquit\n', files=self.chg_files(online=0), conf=conf)
        self.assertEqual(self.chg(r), (10, 100, 0))
        th = threading.Thread(target=lambda: (time.sleep(1.5), open(r + '/' + self.PS + 'usb/online', 'w').write('1\n')))
        th.start()
        self.run_ui('wait 1200\nexpect Settings\nwait 1300\nquit\n', root=r, conf=conf)
        th.join()
        self.assertEqual(self.chg(r), (2000, 0, 2000))                       # plugged in while running
        self.assertIn('set max_power=10', self.ui_err)

    def test_charge_idle_computer_stays_computer(self):
        """a computer's link that idles (UDC suspended) keeps the computer's 500 mA until the cable goes; stock took it
        for a charger (2000); a cable that never enumerated is a charger"""
        conf = {'charge_poll_ms': 50}
        r = self.run_ui('wait 300\nquit\n', files=self.chg_files(udc='configured'), conf=conf)
        w = lambda f, v: open(r + '/' + f, 'w').write(v + '\n')
        steps = [(1.4, lambda: w(self.UDC, 'suspended')),                          # computer idles: stays 500
                 (2.2, lambda: self.assertEqual(self.chg(r), (500, 500, 500))),
                 (2.3, lambda: (w(self.PS + 'usb/online', '0'), w(self.UDC, 'not attached'))),   # cable out
                 (3.0, lambda: self.assertEqual(self.chg(r), (10, 100, 0))),
                 (3.1, lambda: (w(self.PS + 'usb/online', '1'), w(self.UDC, 'suspended')))]       # a charger
        err = []
        def run():
            t0 = time.time()
            for at, f in steps:
                time.sleep(max(0, at - (time.time() - t0)))
                try: f()
                except AssertionError as e: err.append(e)
        th = threading.Thread(target=run)
        th.start()
        self.run_ui('wait 1200\nexpect Settings\nwait 3100\nquit\n', root=r, conf=conf)
        th.join()
        self.assertEqual(err, [])
        self.assertEqual(self.chg(r), (2000, 0, 2000))

    def test_charge_protection(self):
        conf = {'charge_poll_ms': 50}
        r = self.run_ui('wait 400\nquit\n', files=self.chg_files(cap=85, udc='configured'), conf=conf,
                        state={'charge_prot': 1})                             # 80 %
        self.assertEqual(self.chg(r), (10, 100, 0))
        self.assertIn('hold at 85%', self.ui_err)
        self.run_ui('wait 400\nquit\n', root=r, conf=conf, files={self.PS + 'battery/capacity': '78\n'})
        self.assertEqual(self.chg(r)[2], 0)                                   # restarted, still above resume
        self.run_ui('wait 400\nquit\n', root=r, conf=conf, files={self.PS + 'battery/capacity': '74\n'})   # 5 % below
        self.assertEqual(self.chg(r), (500, 500, 500))
        r = self.run_ui('wait 400\nquit\n', files=self.chg_files(cap=85), conf=conf, state={'charge_prot': 0})
        self.assertEqual(self.chg(r), (2000, 0, 2000))                       # off: the profile

    def test_charge_thermal_regulation_as_stock(self):
        """stock: battery >= 50 C off, 40..49 C capped 1000/1000/1000 (if the profile is above), < 40 C the profile"""
        conf = {'charge_poll_ms': 50}
        r = self.run_ui('wait 400\nquit\n', files=self.chg_files(temp=372), conf=conf)
        self.assertEqual(self.chg(r), (2000, 0, 2000))
        self.run_ui('wait 400\nquit\n', root=r, conf=conf, files={self.PS + 'axp_battery/temp': '415\n'})
        self.assertEqual(self.chg(r), (1000, 1000, 1000))
        self.assertIn('battery 41 C: charging capped at 1000', self.ui_err)
        self.run_ui('wait 400\nquit\n', root=r, conf=conf, files={self.PS + 'axp_battery/temp': '503\n'})
        self.assertEqual(self.chg(r), (10, 100, 0))
        self.run_ui('wait 400\nquit\n', root=r, conf=conf, files={self.PS + 'axp_battery/temp': '450\n'})
        self.assertEqual(self.chg(r), (1000, 1000, 1000))                     # under 50: resumes capped
        self.run_ui('wait 400\nquit\n', root=r, conf=conf, files={self.PS + 'axp_battery/temp': '390\n'})
        self.assertEqual(self.chg(r), (2000, 0, 2000))
        r = self.run_ui('wait 400\nquit\n', files=self.chg_files(temp=450, udc='configured'), conf=conf)
        self.assertEqual(self.chg(r), (500, 500, 500))                       # a computer: already under the cap
        r = self.run_ui('wait 400\nquit\n', files=self.chg_files(temp=550, udc='configured'), conf=conf)
        self.assertEqual(self.chg(r), (10, 100, 0))
        r = self.run_ui('wait 400\nquit\n', files=self.chg_files(), conf=conf)
        self.assertEqual(self.chg(r), (2000, 0, 2000))                       # no sensor: 25 C, as stock
        r = self.run_ui('wait 400\nquit\n', files=self.chg_files(cap=85, temp=450), conf=conf, state={'charge_prot': 1})
        self.assertEqual(self.chg(r), (10, 100, 0))                           # protection hold wins
        self.run_ui('wait 400\nquit\n', root=r, conf=conf, files={self.PS + 'battery/capacity': '70\n'})
        self.assertEqual(self.chg(r), (1000, 1000, 1000))                     # hold over, still warm

    def test_analog_board_powered_only_to_play_as_stock(self):
        """stock (ot_device, CloseDelay 30): port "none" while nothing plays, so the driver keeps the analog board
        (FPGA, DAC, amps) unpowered; the port is written to play; 30 s after a pause / stop it goes back to none.
        The CFW had the port set from boot: board powered all the time."""
        card = self.t + '/board'
        os.makedirs(card, exist_ok=True)
        write_wav(card + '/long.wav', 44100, 16, 2, 44100 * 60, 7)
        self.run_ui(f'wait 600\ntapt {card}\nwait 300\ntapt long\nwait 1500\nengstate\n'
                    'key 164\nwait 3000\nengstate\n'                     # paused: off after board_off_ms (+ <= 1 s)
                    'key 164\nwait 1500\nengstate\nquit\n',
                    roots=card, conf={'board_off_ms': 1000}, env_extra=RT)
        self.assertEqual(re.findall(r'analog board (on|off)', self.ui_err), ['off', 'on', 'off', 'on'], self.ui_err[-1500:])
        self.assertEqual(re.findall(r'engstate (\d)', self.ui_err), ['1', '2', '1'])
        b = self.ui_err.index('analog board on')                                # nothing powers it before a track
        self.assertLess(self.ui_err.index('analog board off'), b)
        self.run_ui('wait 1500\ntapt Settings\nwait 300\nquit\n')            # browsing only: never on
        self.assertEqual(re.findall(r'analog board (on|off)', self.ui_err), ['off'])

    def test_nothing_plugged_never_plays_through_the_board(self):
        """nothing in either jack = no port: the board stays unpowered, and streaming to it reset the DAP (seen on the
        device: play, a seek or restarting the track rebooted it). Play, seek, next, previous: paused, with the
        reason, nothing opened; plug headphones in and play works"""
        SW = 'sys/class/switch/'
        jacks = lambda bal, hs: {SW + 'balance/state': f'{bal}\n', SW + 'headset/state': f'{hs}\n'}
        card = self.t + '/np'
        os.makedirs(card, exist_ok=True)
        for n in ('01 a', '02 b'): write_wav(f'{card}/{n}.wav', 44100, 16, 2, 44100 * 30, 3)
        r = self.run_ui(f'wait 300\ntapt {card}\nwait 300\ntapt 01 a\nwait 500\nengstate\ntapt Playing\nwait 300\n'
                        'expect Nothing plugged in\ntap 330 525\nwait 400\nengstate\nkey 163\nwait 400\nengstate\n'
                        'key 165\nwait 400\nengstate\nkey 164\nwait 400\nengstate\nquit\n',
                        files=jacks(0, 0), conf={'jack_poll_ms': 50}, roots=card, env_extra=RT)
        self.assertEqual(re.findall(r'engstate (\d)', self.ui_err), ['2'] * 5, self.ui_err[-1500:])
        self.assertNotIn('open ', self.ui_log)                              # the output was never opened
        for k, v in jacks(0, 1).items(): open(r + '/' + k, 'w').write(v)  # headphones in
        self.run_ui('wait 400\ntapt Playing\nwait 200\nkey 164\nwait 600\nengstate\nquit\n', root=r,
                    conf={'jack_poll_ms': 50}, roots=card, env_extra=RT)
        self.assertIn('engstate 1', self.ui_err)
        self.assertIn('open ', self.ui_log)
        self.assertNotIn('Nothing plugged in', self.ui_err.split('engstate 1')[-1])

    def test_line_out_question_leaves_other_dialogs_working(self):
        """after the "Line out" question (Cancel or Switch), the power, reboot and stock-firmware questions still open
        (the question's box was left marked as open, so every later one was silently refused)"""
        for answer in ('Cancel', 'Switch'):
            self.run_ui('wait 300\ntapt Settings\nwait 300\ntapt Output\nwait 300\n'
                        f'tapt 3.5 mm LO\nwait 300\nexpect Line out runs at full fixed level\ntapt {answer}\nwait 300\n'
                        'back\nwait 300\ntapt System\nwait 300\ntapt Device\nwait 200\ntapt Power off\nwait 300\nexpect Turn the player off?\n'
                        'tapt Cancel\nwait 300\nquit\n')

    def test_output_follows_the_jack_as_stock(self):
        """stock: 4.4 plugged -> balanced (or balanced line out if that jack was set to line out), else 3.5 ->
        headphone (or line out), else no port; each output keeps its own volume; unplugging while playing pauses;
        the switch off = the Settings port only"""
        SW = 'sys/class/switch/'
        jacks = lambda bal, hs: {SW + 'balance/state': f'{bal}\n', SW + 'headset/state': f'{hs}\n'}
        conf = {'jack_poll_ms': 50}
        log = lambda: re.findall(r'jack: ([^\n]+)', self.ui_err)
        r = self.run_ui('wait 400\nstate port\nstate volume\nquit\n', files=jacks(1, 0), conf=conf,
                        state={'port': 0, 'volume': 12, 'vol_k2': 30})
        self.assertEqual(log(), ['4.4 mm balanced'])
        self.assertIn('state port=2', self.ui_err)
        self.assertIn('state volume=30', self.ui_err)                     # the balanced output's own level
        sched = [(1.0, (0, 1)), (3.0, (0, 0))]
        card = self.t + '/jk'
        os.makedirs(card, exist_ok=True)
        write_wav(card + '/long.wav', 44100, 16, 2, 44100 * 60, 3)
        def plug():
            t0 = time.time()
            for at, (b, h) in sched:
                time.sleep(max(0, at - (time.time() - t0)))
                for k, v in jacks(b, h).items(): open(r + '/' + k, 'w').write(v)
        th = threading.Thread(target=plug)
        th.start()
        self.run_ui('wait 200\nstate volume\nwait 1200\nstate port\nstate volume\n'      # 3.5 plugged: headphone
                    f'tapt {card}\nwait 300\ntapt long\nwait 400\nengstate\n'
                    'wait 1500\nengstate\nstate port\nquit\n',                            # unplugged: paused
                    root=r, conf=conf, roots=card, env_extra=RT)
        th.join()
        self.assertEqual(log(), ['4.4 mm balanced', '3.5 mm headphone', 'nothing plugged'], self.ui_err[-1500:])
        self.assertEqual(re.findall(r'state volume=(\d+)', self.ui_err), ['30', '12'])     # 3.5 back to its 12
        self.assertEqual(re.findall(r'state port=(\d+)', self.ui_err), ['0', '0'])          # last real port kept
        self.assertEqual(re.findall(r'engstate (\d)', self.ui_err), ['1', '2'])
        # line out kept per jack: picked once for the 3.5 jack, chosen again when 3.5 is plugged
        self.run_ui('wait 400\nstate port\nquit\n', files=jacks(0, 1), conf=conf, state={'lo35': 1})
        self.assertEqual(log(), ['3.5 mm line out'])
        self.run_ui('wait 400\nstate port\nquit\n', files=jacks(1, 1), conf=conf, state={'lo44': 1})
        self.assertEqual(log(), ['4.4 mm balanced line out'])              # 4.4 wins over 3.5
        self.run_ui('wait 400\nstate port\nquit\n', files=jacks(1, 0), conf=conf, state={'port_auto': 0, 'port': 1})
        self.assertEqual(log(), [])
        self.assertIn('state port=1', self.ui_err)                          # off: the Settings port stays

    def test_mseb_presets_save_load_as_stock(self):
        """stock MSEB settings (tune_set.dlg, from the title bar's settings icon): Presets = Hiby seeds / OFF as hiby_player's handler @0x55c300 (seeds
        loads sa_mseb_defaul_value[1] over the user's values, OFF puts them back), the adjustment range, Save (name,
        overwrite asks), Load (pick, remove)"""
        seeds = [2, -3, 4, 0, 1, 5, -6, 7, 3, -1]                      # a fake hiby_player's table (the real one: below)
        hp = {'usr/bin/hiby_player': fake_hiby_player(seeds)}
        go = f'wait 300\ntapt Settings\nwait 300\ntapt MSEB\nwait 300\ntapt {PX["SETTINGS"]}\nwait 300\n'   # title bar: settings
        q = ''.join(f'state ms{i}\n' for i in range(10))
        vals = lambda: [int(x) for x in re.findall(r'state ms\d=(-?\d+)', self.ui_err)]
        f = lambda r: open(r + '/data/rs2mseb.tsv').read() if os.path.exists(r + '/data/rs2mseb.tsv') else ''
        own = [4, 0, -3, 0, 0, 0, 0, 0, 0, 1]
        r = self.run_ui(go + 'expectno Knight\ntapt OFF\nwait 200\ntapt Hiby seeds\nwait 300\n' + q + 'quit\n',
                        state={'mseb': 1, **{f'ms{i}': v for i, v in enumerate(own)}}, files=hp)
        self.assertEqual(vals(), seeds)                                                # read on the device, not built in
        pick = go + 'tapt OFF\nwait 200\ntapt Hiby seeds\nwait 300\n' + q + 'quit\n'
        self.run_ui(pick, state={'mseb': 1, 'ms0': 4})                                 # no hiby_player: flat, said
        self.assertEqual(vals(), [0] * 10)
        self.assertIn('no MSEB preset table in hiby_player', self.ui_err)
        self.run_ui(pick, state={'mseb': 1, 'ms0': 4}, files={'usr/bin/hiby_player': fake_hiby_player(seeds, row0=1)})
        self.assertEqual(vals(), [0] * 10)                                             # not the table: row 0 isn't zeros
        if HIBY:                                                                       # stock's own file: its row 1
            self.run_ui(pick, state={'mseb': 1}, files={'usr/bin/hiby_player': open(HIBY, 'rb').read()})
            self.assertEqual(vals(), list(struct.unpack_from('<10i', elf_at(open(HIBY, 'rb').read(), 0x7f2a10 + 40))))
        self.run_ui(go + 'tapt Hiby seeds\nwait 200\ntapt OFF\nwait 300\n' + q + 'state ms_mode\nquit\n', root=r)
        self.assertEqual(vals(), own)                                                  # OFF puts the user's back
        self.assertIn('state ms_mode=0', self.ui_err)
        mine = [60, -5, 0, 0, 0, 0, 0, 0, 0, 2]
        self.run_ui(go + 'expect OFF\ntapt Save\nwait 300\ntype  My set \ntapt OK\nwait 300\nexpect Saved\n'
                    'tapt OK\nwait 200\nquit\n', root=r, state={'mseb_range': 2, **{f'ms{i}': v for i, v in enumerate(mine)}})
        self.assertEqual(f(r), 'My set\t' + '\t'.join(map(str, mine)) + '\n')          # name trimmed
        mine2 = [-7] * 10
        self.run_ui(go + 'tapt Save\nwait 300\ntype My set\ntapt OK\nwait 300\n'
                    'expect Do you want to overwrite this setting?\ntapt OK\nwait 300\nexpect Saved\nquit\n',
                    root=r, state={f'ms{i}': v for i, v in enumerate(mine2)})
        self.assertEqual(f(r), 'My set\t' + '\t'.join(['-7'] * 10) + '\n')           # one entry, overwritten
        self.run_ui(go + 'tapt Save\nwait 300\ntype Other\ntapt OK\nwait 300\ntapt OK\nquit\n', root=r,
                    state={f'ms{i}': v for i, v in enumerate(mine)})
        self.run_ui(go + 'tapt Load\nwait 300\ntapt Other\nwait 300\nexpect Loaded\n' + q + 'state mseb_range\nquit\n',
                    root=r, state={'mseb_range': 0, **{f'ms{i}': 0 for i in range(10)}})
        self.assertEqual(vals(), mine)
        self.assertIn('state mseb_range=2', self.ui_err)                                 # 60 needs the wide range
        self.run_ui(go + 'tapt Load\nwait 300\ntapr Other\nwait 300\nexpect Do you want to remove this preset?\n'
                    'tapt OK\nwait 300\nexpect My set\nquit\n', root=r)
        self.assertEqual(f(r).count('\n'), 1)
        self.assertNotIn('Other', f(r))
        self.run_ui(go + 'tapt Load\nwait 300\ntapr My set\nwait 300\ntapt OK\nwait 300\nexpect No records\nquit\n', root=r)
        self.assertEqual(f(r), '')

    def test_mseb_screen_as_stock(self):
        """stock MSEB screen (hiby_tune.view + hiby_tune_title.view): each bar with stock's name, value and both ends;
        title bar reset ("Reset all changes?": all to 0) and master switch; a bar doesn't move with MSEB off ("Please
        turn on master switch first") or a preset in use ("Exit pre-set tuning mode for manual adjustments"), as
        @0x557f00"""
        go = 'wait 300\ntapt Settings\nwait 300\ntapt MSEB\nwait 300\n'
        q = ''.join(f'state ms{i}\n' for i in range(10))
        vals = lambda: [int(x) for x in re.findall(r'state ms\d=(-?\d+)', self.ui_err)]
        self.run_ui(go + 'expect Overall Temperature\nexpect Cool / Bright\nexpect Warm / Dark\nexpect Bass extension\n'
                    'expect Deep\nexpectno Presets\nquit\n')
        self.run_ui(go + 'dragslider 0\nwait 600\nstate ms0\nquit\n', state={'ms0': 0})   # off: stays, says why
        self.assertEqual(self.ui_err.count('toast: Please turn on master switch first'), 1)
        self.assertIn('state ms0=0', self.ui_err)
        self.run_ui(go + 'dragslider 0\nwait 600\nstate ms0\nquit\n', state={'mseb': 1, 'ms_mode': 1, 'ms0': 1})
        self.assertIn('toast: Exit pre-set tuning mode for manual adjustments', self.ui_err)
        self.assertIn('state ms0=1', self.ui_err)                                       # a preset: stays
        self.run_ui(go + 'dragslider 0\nwait 600\nstate ms0\nquit\n', state={'mseb': 1})
        self.assertGreaterEqual(int(re.search(r'state ms0=(-?\d+)', self.ui_err).group(1)), 15)    # on: moves
        self.run_ui(go + 'tapt \uf021\nwait 300\nexpect Reset all changes?\ntapt OK\nwait 300\n' + q + 'state ms_mode\nquit\n',
                    state={'mseb': 1, 'ms_mode': 1, 'ms0': 5, 'ms9': -3})
        self.assertEqual(vals(), [0] * 10)
        self.assertIn('state ms_mode=0', self.ui_err)
        self.run_ui(go + 'tap 412 166\nwait 300\nstate mseb\nquit\n', state={'mseb': 1})      # title bar switch
        self.assertIn('state mseb=0', self.ui_err)

    def test_shortcut_tiles_selection(self):
        pn = 'drag 240 10 240 400\nwait 600\n'
        self.run_ui('wait 300\n' + pn + 'expect NOS\nquit\n')
        self.run_ui('wait 300\n' + pn + 'expectno NOS\nexpect MSEB\nquit\n', state={'tile2': 0})
        self.run_ui('wait 300\ntapt Settings\nwait 300\ntapt System\nwait 300\ntapt Shortcuts\nwait 200\ntapt Tile: NOS\nwait 300\n'
                    'tapt Playing\nwait 300\n' + pn + 'expectno NOS\nquit\n')

    def test_shortcut_tiles_balance_fade_gapless(self):
        """stock's balance / crossfade / gapless tiles: crossfade and gapless switch on a tap and the Settings > Play
        switches follow (a later tap on the Settings row flips it back); balance shows its side and opens Play
        settings; 11 tiles fit the panel at Big text; each has its System > tile switch"""
        pn = 'drag 240 10 240 400\nwait 600\n'
        play = 'tapt Settings\nwait 300\ntapt Play\nwait 300\n'
        self.run_ui('wait 300\n' + pn + 'expect Crossfade\nexpect Gapless\nexpect R 3 dB\naudit\ntapt Crossfade\nwait 200\n'
                    'state fade\nstate gapless\ntapt Gapless\nwait 200\nstate fade\nstate gapless\n'
                    'drag 240 700 240 100\nwait 500\n' + play +
                    'tapt Crossfade\nwait 300\nstate fade\nstate gapless\ntapt Gapless playback\nwait 300\n'
                    'state fade\nstate gapless\nquit\n', state={'balance': 3, 'text_size': 2})
        self.assertEqual(re.findall(r'state (fade|gapless)=(\d)', self.ui_err),            # exclude each other, as stock
                         [('fade', '1'), ('gapless', '0'), ('fade', '0'), ('gapless', '1'),
                          ('fade', '1'), ('gapless', '0'), ('fade', '0'), ('gapless', '1')])
        self.run_ui('wait 300\n' + pn + 'expect L 4 dB\ntapt L 4 dB\nwait 500\nexpect Maximum volume\nhdr\nquit\n',
                    state={'balance': -4})                                       # opens Settings > Play
        self.assertRegex(self.ui_err, r'hdr .*Play')
        self.run_ui('wait 300\n' + pn + 'expect Balance\nquit\n', state={'balance': 0})
        self.run_ui('wait 300\ntapt Settings\nwait 300\ntapt System\nwait 300\ntapt Shortcuts\nwait 200\ntapt Tile: Gapless playback\nwait 300\n'
                    'tapt Tile: Crossfade\nwait 300\ntapt Tile: Balance\nwait 300\ntapt Playing\nwait 300\n' + pn +
                    'expectno Gapless\nexpectno Crossfade\nexpectno Balance\nexpect NOS\nquit\n')
        # 8 at most (the panel's two rows): by default screen off, output and digital filter are out; a 9th is refused
        self.run_ui('wait 300\n' + pn + 'expectno Screen off\nexpectno Digital filter\nexpect Sleep timer\n'
                    'drag 240 700 240 100\nwait 500\ntapt Settings\nwait 300\ntapt System\nwait 300\ntapt Shortcuts\nwait 200\n'
                    'tapt Tile: Screen off\nwait 300\nexpect Up to 8 tiles\ntapt OK\nwait 300\nstate tile0\n'
                    'tapt Tile: NOS\nwait 300\ntapt Tile: Screen off\nwait 300\nexpectno Up to 8 tiles\nstate tile0\n'
                    'tapt Playing\nwait 300\n' + pn + 'expect Screen off\nexpectno NOS\nquit\n')
        self.assertEqual(re.findall(r'state tile0=(-?\d)', self.ui_err), ['-1', '1'])

    def test_cfw_update_from_card(self):
        # the CFW is in internal flash: a new player from TF1/cfw/update goes to /usr/data (no flash write), checked
        # by its md5; rs2ii.upt on TF1 goes to HiBy's own updater (stock's bootmode.sh Recovery), as stock does it
        env = {'RS2_CARD': '/card', 'RS2_BOOTMODE': 'touch {root}/recovery'}
        sysp = 'wait 300\ntapt Settings\nwait 300\ntapt System\nwait 300\ntapt Device\nwait 200\ntapt Install CFW update\nwait 300\n'
        self.run_ui(sysp + 'expect No update found\nexpect rs2ii.upt\ntapt OK\nwait 300\nquit\n', env_extra=env)
        bin_ = os.urandom(5000)
        good = {'card/cfw/update/rs2player': bin_, 'card/cfw/update/rs2player.md5': hashlib.md5(bin_).hexdigest() + '  rs2player\n',
                'card/cfw/update/lang.tsv': 'lang\tzh\n', 'usr/data/sdboot/log': ''}   # /usr/data exists on the DAP
        bad = dict(good, **{'card/cfw/update/rs2player.md5': '0' * 32 + '  rs2player\n'})
        r = self.run_ui(sysp + 'tapt Install\nwait 500\nexpect match its md5\nquit\n', env_extra=env, files=bad)
        self.assertFalse(os.path.exists(r + '/usr/data/rs2player.override'))        # nothing changed
        r = self.run_ui(sysp + 'shot upd\ntapt Install\nwait 500\nquit\n', env_extra=env, files=good, expect=43)
        self.assertEqual(open(r + '/usr/data/rs2player.override', 'rb').read(), bin_)
        self.assertTrue(os.stat(r + '/usr/data/rs2player.override').st_mode & 0o111)
        self.assertEqual(open(r + '/usr/data/rs2player.lang.tsv').read(), 'lang\tzh\n')
        self.assertFalse(os.path.exists(r + '/usr/data/rs2player.override.new'))
        self.assertEqual(open(r + '/card/cfw/update/rs2player', 'rb').read(), bin_)   # the card is only read
        self.assertFalse(os.path.exists(r + '/recovery'))
        # rs2ii.upt: asks, then the ota flag and a reboot; Cancel changes nothing
        upt = {'card/rs2ii.upt': b'CD001'}
        r = self.run_ui(sysp + 'expect Flash rs2ii.upt\ntapt Cancel\nwait 300\nquit\n', env_extra=env, files=upt)
        self.assertFalse(os.path.exists(r + '/recovery'))
        r = self.run_ui(sysp + 'tapt Flash\nwait 500\nquit\n', env_extra=env, files=upt, expect=43)
        self.assertTrue(os.path.exists(r + '/recovery'))
        r = self.run_ui(sysp + 'tapt Flash\nwait 500\nexpect Couldn\'t start\nquit\n', files=upt,
                        env_extra=dict(env, RS2_BOOTMODE='false'))                    # flag not set: stays, says so
        self.assertFalse(os.path.exists(r + '/recovery'))
        # the updater can return without writing: a note with the new rootfs' md5 + size for boot.sh to check
        self.assertFalse(os.path.exists(r + '/usr/data/sdboot/flash'))                # no ota_update.in: unchecked
        ota = (b'CD001' + b'\0' * 40000 + b'ota_version=0\n\nimg_type=kernel\nimg_name=xImage\nimg_size=3764288\n'
               b'img_md5=aa595e9f0b55326e4f97a8e5f41223fb\n\nimg_type=rootfs\nimg_name=rootfs.squashfs\n'
               b'img_size=37203968\nimg_md5=77ab8456713df8d83c86f5e3fd752076\n' + b'\0' * 9000)
        r = self.run_ui(sysp + 'tapt Flash\nwait 500\nquit\n', env_extra=env, files=dict(upt, **{'card/rs2ii.upt': ota, 'usr/data/sdboot/log': ''}), expect=43)
        self.assertEqual(open(r + '/usr/data/sdboot/flash').read(), '77ab8456713df8d83c86f5e3fd752076 37203968 1\n')
        r = self.run_ui('wait 400\nexpect didn\'t install after 3 tries\ntapt OK\nwait 200\nquit\n',
                        files={'usr/data/sdboot/flash.failed': '77ab8456713df8d83c86f5e3fd752076\n'})
        self.assertFalse(os.path.exists(r + '/usr/data/sdboot/flash.failed'))          # said once

    def test_player_update_strings_override(self):
        # a player update's own lang.tsv (on internal storage) wins over the flash's
        flash = open(os.path.join(HERE, 'lang.tsv'), encoding='utf-8').read()
        new = '\n'.join('\t'.join(['Settings'] + ['SETTINGS-NEW'] * (l.count('\t'))) if l.startswith('Settings\t') else l
                        for l in flash.split('\n'))
        files = {'usr/share/rs2player/lang.tsv': flash}
        self.run_ui('wait 600\nexpectno SETTINGS-NEW\nquit\n', state={'lang': 0}, files=files)
        self.run_ui('wait 600\nexpect SETTINGS-NEW\nquit\n', state={'lang': 0},
                    files=dict(files, **{'usr/data/rs2player.lang.tsv': new}))

    def test_certification_image(self):
        ppm = self.t + '/cert.ppm'
        open(ppm, 'wb').write(b'P6\n48 80\n255\n' + bytes([200, 100, 50]) * (48 * 80))
        os.makedirs(self.t + '/certsrc', exist_ok=True)
        ppm_to_png(ppm, self.t + '/certsrc/c.png')
        png = open(self.t + '/certsrc/c.png', 'rb').read()
        sysp = 'wait 300\ntapt Settings\nwait 300\ntapt System\nwait 300\ntapt Device\nwait 200\ntapt Certification\nwait 400\n'
        r = self.run_ui(sysp + 'shot cert\naudit\ntap 240 400\nwait 400\nshot back\nquit\n',
                        files={'usr/resource/litegui/theme1/certificate/certificate.png': png})
        px = lambda name, x, y: open(r + f'/shots/{name}.ppm', 'rb').read().split(b'\n255\n', 1)[1][(y * 480 + x) * 3:(y * 480 + x) * 3 + 3]
        self.assertLessEqual(max(abs(a - b) for a, b in zip(px('cert', 240, 400), (200, 100, 50))), 8)
        self.assertGreater(max(abs(a - b) for a, b in zip(px('back', 240, 400), (200, 100, 50))), 40)   # closed
        self.run_ui(sysp + 'expect Not in this firmware\nquit\n')

    def test_play_defaults_as_stock(self):
        """stock's defaults (hiby_player defaults @0x42c200): auto_scroll_playplane off (@0x42c490: a tapped track
        leaves the list on screen), gapless_play off (@0x42c27c: the gap between two tracks), break_point off
        (@0x42c270: nothing resumes), timed pause only pauses (@0x45f750)"""
        go = f'wait 400\ntapt {self.t}/card\nwait 300\ntapt Artist\nwait 300\ntapt Album\nwait 300\ntapt 01 first\nwait 400\n'
        r = self.run_ui(go + 'expect 02 second\nwait 2500\nquit\n', stock_defaults=True)     # still the folder list
        t = [self.decode(self.d + n + self.ext())[0] for n in ('/01 first', '/02 second')]
        gap = bytes(96000 * 320 // 1000 * 8)
        self.assertTrue(self.ui_out.startswith(t[0] + gap + t[1]))                       # gapless off
        self.run_ui('wait 800\nengstate\nquit\n', root=r)
        self.assertIn('engstate 0', self.ui_err)                                        # no resume: nothing queued
        card = self.t + '/sleepdef'
        os.makedirs(card, exist_ok=True)
        write_wav(card + '/long.wav', 44100, 16, 2, 44100 * 30, 25)
        self.run_ui(f'wait 300\ntapt {card}\nwait 300\ntapt long\nwait 300\ndrag 240 10 240 400\nwait 500\n'
                    'tapt Sleep timer\nwait 2500\nexpectno Shutting down\nwait 600\nengstate\nquit\n', roots=card,
                    conf={'sleep_minute_ms': 100, 'sleep_grace_ms': 300}, env_extra=RT,
                    stock_defaults=True)                                                # paused, no power-off (exit 0)
        self.assertIn('engstate 2', self.ui_err)

    def test_open_playing_toggle(self):
        go = f'wait 400\ntapt {self.t}/card\nwait 300\ntapt Artist\nwait 300\ntapt Album\nwait 300\ntapt 01 first\nwait 400\n'
        self.run_ui(go + 'expectno 02 second\nquit\n')                                # Playing page
        self.run_ui(go + 'expect 02 second\nquit\n', state={'auto_np': 0})          # stays in the folder list

    def ui_audit(self, size):
        """small-screen rules (rs2player.c audit()): 72 px targets, no overlaps, >= 21 px text lines,
           WCAG contrast, nothing clipped or off screen. Library, Playing, all six settings tabs scrolled end to end,
           dialogs (power, date and time), an open dropdown, the shortcut panel."""
        tabs = ('Output', 'Music mode', 'EQ', 'MSEB', 'Play', 'System')
        sc = f'wait 400\ntapt {self.t}/card\nwait 300\ntapt Artist\nwait 300\ntapt Album\nwait 300\naudit\n'
        sc += 'tapt 01 first\nwait 300\naudit\nkey 164\ntapt Settings\nwait 300\n'
        n = 2
        for t in tabs:
            steps = 6 if t in ('EQ', 'Play', 'System') else 1
            sc += f'tapt {t}\nwait 300\naudit\n' + 'drag 240 700 240 150\nwait 600\naudit\n' * steps
            n += 1 + steps
            if t == 'EQ':                                           # the other half, the Parametric EQ tab
                sc += ('tapt 1k \u2013 16k Hz\nwait 300\naudit\ntapt Parametric EQ\nwait 300\naudit\n' +
                       'drag 240 700 240 150\nwait 600\naudit\n' * 3)
                n += 5
            sc += 'back\nwait 200\n'
        sc += 'audit\n'                                               # the list of sections
        sc += 'tapt System\nwait 300\ntapt Device\nwait 200\ntapt Power off\nwait 300\naudit\ntapt Cancel\nwait 300\n'
        sc += 'tapt Set date and time\nwait 400\naudit\ntapt Cancel\nwait 300\n'
        sc += 'back\nwait 200\ntapt Output\nwait 300\ntapt Analog (PO\nwait 300\naudit\ntapt S/PDIF\nwait 300\n'
        sc += 'drag 240 10 240 400\nwait 600\naudit\nexpect Equalizer\nexpect Crossfade\nquit\n'   # whole, not "..."
        n += 5
        self.run_ui(sc, state={'text_size': size})
        bad = [l for l in self.ui_err.splitlines() if l.startswith('audit: ') and ' 0 problems' not in l]
        self.assertEqual(bad, [])
        self.assertEqual(self.ui_err.count(' 0 problems'), n)

    def audit_contrast_cut(self, part):
        """the audit's contrast rule skips a label with under half a line in view (the EQ tabs cut by the list's top
        edge after a slow drag), and on a label cut further down samples its ring only where the label shows: past the
        edge is the header, not what is behind the text. The size-2 sweep failed now and then on "Custom" left there
        (round 4: 10-14 px of it, round 5: 17 px), the CJK sweeps on a 2 px row at the dock. Drags of 40-74 px in
        three tests (test_audit_contrast_of_text_cut_by_a_scrolled_list_N): they spread over the workers"""
        sc = 'wait 300\ntapt Settings\nwait 300\ntapt EQ\nwait 300\n'
        ds = range(40 + 12 * part, 52 + 12 * part, 2)
        for d in ds:
            sc += f'drag 240 600 240 {600 - d} 1500\nwait 400\naudit\ndrag 240 300 240 {300 + d} 1500\nwait 400\n'
        self.run_ui(sc + 'quit\n', state={'text_size': 2})
        self.assertEqual(self.ui_err.count(' 0 problems'), len(ds), [l for l in self.ui_err.splitlines() if 'audit' in l])

    def test_stock_firmware_button_exits_42(self):
        # 42 -> run-player sets a one-shot next=stock and reboots into stock (tested in upt/test_sdboot.py)
        self.run_ui(self.SYSP + 'tapt Device\nwait 200\n' + 'tapt Stock firmware\nwait 300\nshot stock\ntapt OK\nwait 300\nquit\n', expect=42)
        self.run_ui(self.SYSP + 'tapt Device\nwait 200\n' + 'tapt Stock firmware\nwait 300\ntapt Cancel\nwait 300\nquit\n', expect=0)
        self.run_ui(self.SYSP + 'tapt Device\nwait 200\n' + 'tapt Reboot\nwait 300\ntapt OK\nwait 300\nquit\n', expect=43)

    def test_power_off_button_asks_first(self):
        sysp = 'wait 300\ntapt Settings\nwait 300\ntapt System\nwait 300\ntapt Device\nwait 200\ntapt Power off\nwait 300\n'
        self.run_ui(sysp + 'tapt Cancel\nwait 300\nquit\n')
        self.run_ui(sysp + 'shot ask\ntapt Power off\nwait 500\nquit\n', expect=44)   # dialog's button: run-player powers off

    def test_shutdown_trace(self):
        """a power-off hung after the player was gone (2026-11-22): each shutdown step goes to /usr/data/sdboot/shutdown.log,
        the last trace to .prev. The tracer inherits no file (a playing track would keep the card busy), and writes
        nothing once rcK is over (init then unmounts /usr/data), except a swapoff / umount stuck for 3 s"""
        def wait(path, text, secs=8):
            t0 = time.time()
            while time.time() - t0 < secs:
                if os.path.exists(path) and text in open(path).read(): return open(path).read()
                time.sleep(0.05)
            self.fail(f'{text!r} not in {path}: {open(path).read() if os.path.exists(path) else "(no file)"}')
        card = self.t + '/trace'
        os.makedirs(card, exist_ok=True)
        sine_wav(card + '/long.wav', 44100, 440, 20)
        sysp = (f'wait 300\ntapt {card}\nwait 300\ntapt long\nwait 500\ntapt Settings\nwait 300\ntapt System\nwait 300\n'
                'tapt Device\nwait 200\n')
        r = self.run_ui(sysp + 'tapt Power off\nwait 300\ntapt Power off\nwait 300\nquit\n', roots=card, expect=44,
                        files={'usr/data/sdboot/shutdown.log': 'the last trace\n'}, state={'auto_np': 0},
                        env_extra={'RS2_TRACE_MS': '400', 'RS2_SINK_RT': '1', 'RS2_TRACE_DELAY_MS': '300', 'RS2_TRACE_ONLY': '/no-such-step'})
        self.assertIn('shutdown trace running', self.ui_err)    # the player left only after the copy let go of the card
        log = r + '/usr/data/sdboot/shutdown.log'
        head = wait(log, 'trace end').split('\n')[0]
        held = set(head.split('inherited files:')[1].split()) - {'none', os.path.realpath(BIN[0])}   # (Rosetta holds the binary)
        self.assertEqual(held, set())                                                   # no playing track: the card stays free
        self.assertEqual(open(log + '.prev').read(), 'the last trace\n')
        self.run_ui(sysp + 'tapt Power off\nwait 300\ntapt Power off\nwait 300\nquit\n', roots=card, expect=44,
                    state={'auto_np': 0}, env_extra={'RS2_TRACE_MS': '100', 'RS2_TRACE_DELAY_MS': '1500', 'RS2_TRACE_ONLY': '/no-such-step'})
        self.assertIn('shutdown trace late', self.ui_err)       # a stuck copy holds up the power-off 1 s at most
        wait(log, 'trace end')
        open(log + '.prev', 'w').write('the last trace\n')
        self.run_ui('wait 200\nquit\n', root=r, env_extra={'RS2_TRACE_MS': '400'})       # a plain quit: no trace
        time.sleep(0.6)
        self.assertEqual(open(log + '.prev').read(), 'the last trace\n')
        d = self.t + '/trace2'                                                          # the steps, from fake ones
        os.makedirs(d + '/init.d', exist_ok=True)
        for name, body in (('rcK', f'#!/bin/sh\n{d}/init.d/S50x stop\nsleep 0.4\n'), ('init.d/S50x', '#!/bin/sh\nsleep 0.5\n'),
                           ('swapoff', '#!/bin/sh\nsleep 4\n'), ('sync', '#!/bin/sh\nsleep 0.4\n')):
            open(f'{d}/{name}', 'w').write(body); os.chmod(f'{d}/{name}', 0o755)
        out = d + '/s.log'
        tr = subprocess.Popen([*BIN, '--shutdown-trace', out, '7000'], env=dict(os.environ, RS2_TRACE_ONLY=d))
        time.sleep(0.25)
        subprocess.run([d + '/rcK'])
        time.sleep(0.3)
        before = open(out).read()
        subprocess.run([d + '/sync'])
        self.assertEqual(open(out).read(), before)                                       # rcK is over: nothing written
        self.assertIn('init.d/S50x stop', before)
        self.assertNotIn('swapoff', before)
        subprocess.Popen([d + '/swapoff'])
        time.sleep(1.2)
        self.assertEqual(open(out).read(), before)                                       # a passing swapoff: not written
        self.assertIn('stuck: ', wait(out, 'stuck: '))
        self.assertEqual(tr.wait(timeout=5), 0)

    def test_shutdown_watchdog_safety_net(self):
        """after an SD controller restart 2 of 5 shutdowns froze in the kernel (2026-11-22). On those boots only, the
        shutdown helper arms the watchdog once rcK runs (the card is unmounted by then), feeds it for a limited time and
        never disarms it ('V'). A Power off it had to rescue is finished at the next boot (fresh note + watchdog reset)"""
        d = self.t + '/wd'
        os.makedirs(d, exist_ok=True)
        wd = d + '/watchdog'
        open(wd, 'w').close()
        open(d + '/rcK', 'w').write('#!/bin/sh\nsleep 2.6\n'); os.chmod(d + '/rcK', 0o755)
        tr = subprocess.Popen([*BIN, '--shutdown-trace', d + '/w.log', '4500', wd, '1500'], env=dict(os.environ, RS2_TRACE_ONLY=d))
        time.sleep(0.4)
        self.assertEqual(os.path.getsize(wd), 0)                                  # before rcK: not armed
        subprocess.run([d + '/rcK'])
        self.assertEqual(tr.wait(timeout=6), 0)
        fed = open(wd, 'rb').read()
        self.assertEqual(fed, bytes(len(fed)))                                    # keepalives, never the 'V' that stops it
        self.assertEqual(len(fed), 2)                                             # 1.5 s of feeding, once a second: then none
        P = 'sys/devices/platform/md_ingenic,mmc.1/mmc_host/mmc1/mmc1:d555/'
        D = 'sys/bus/platform/drivers/md_ingenic,mmc/'
        note = 'usr/data/sdboot/poweroff.pending'
        off = ('wait 1500\ntapt Settings\nwait 300\ntapt System\nwait 300\ntapt Device\nwait 200\ntapt Power off\nwait 300\ntapt Power off\nwait 300\nquit\n')
        env = {'RS2_TRACE_MS': '100', 'RS2_TRACE_ONLY': d}
        keep = {'usr/data/sdboot/.keep': '', 'dev/watchdog': ''}
        rk = subprocess.Popen([d + '/rcK', '30'], executable='/bin/sleep')         # the shutdown scripts, running
        self.addCleanup(rk.kill)
        def fed(root):
            t0 = time.time()
            while time.time() - t0 < 1.5 and not os.path.getsize(root + '/dev/watchdog'): time.sleep(0.05)
            return os.path.getsize(root + '/dev/watchdog') > 0
        r = self.run_ui(off, expect=44, env_extra=env, files={**keep, D + 'unbind': '', D + 'bind': '', P + 'name': 'SD032\n',
                                                              P + 'serial': '0xffffffff\n',
                                                              'usr/data/sdboot/reread': '2\n'})   # re-reads used up: a restart
        self.assertLess(abs(int(open(f'{r}/{note}').read()) - time.time()), 30)   # a boot with a restart: the note
        self.assertTrue(fed(r))                                                   # and the watchdog armed
        r2 = self.run_ui(off, expect=44, env_extra=env, files=keep)
        self.assertFalse(os.path.exists(f'{r2}/{note}'))                          # a normal boot: no note
        self.assertFalse(fed(r2))                                                 # and the watchdog untouched
        rk.kill(); rk.wait()
        start = lambda rsr, age: self.run_ui('wait 300\nexpect Library\nquit\n', files={**keep, note: f'{int(time.time()) - age}\n'},
                                             env_extra={'RS2_RSR': rsr}, expect=44 if (int(rsr, 0) & 2 and age < 60) else 0)
        for rsr, age in (('3', 5), ('1', 5), ('3', 120), ('2', 5)):               # watchdog + fresh: off at once
            root = start(rsr, age)
            self.assertFalse(os.path.exists(f'{root}/{note}'), (rsr, age))        # the note is used once
            self.assertEqual('the watchdog reset it' in self.ui_err, int(rsr) & 2 == 2 and age < 60, (rsr, age))

    def test_ui_stall_logged_then_reboot(self):
        """the UI thread stops (2026-12-18: a knob press with the screen off left it dark for good, nothing of that boot
        survived): after RS2_WATCH_MS the watchdog writes every thread's state, kernel function, system call, kernel
        stack, the last key and the kernel log to /usr/data/sdboot/hang.log, a line to the boot log, and exits 43:
        run-player unmounts the cards and reboots"""
        sd = {'usr/data/sdboot/log': 'boot\n'}
        root = self.run_ui('wait 300\nkeydown 116\nkeyup 116\nwait 100\nstall 4000\nquit\n', expect=43, files=sd,
                           env_extra={'RS2_WATCH_MS': '1500'})
        self.assertIn('UI stalled', self.ui_err)
        self.assertNotIn('kernel reboot', self.ui_err)                    # in user space: the process can end
        log = open(root + '/usr/data/sdboot/hang.log').read()
        self.assertRegex(log.splitlines()[0], r'UI thread \d+ stalled \d+ ms, state S; screen off; last key 116/0 \d+ ms before')
        ui = re.search(r'UI thread (\d+) ', log).group(1)
        self.assertRegex(log, rf'\nthread {ui} state S\n  comm:\n')           # every thread with its state and name:
        self.assertRegex(log, r'\nthread \d+ state R\n  comm:\n    rs2-watch\n')   # the watchdog, reading, runs
        for part in ('  wchan:', '  syscall:', '  stack:', 'kernel log:'):
            self.assertIn(part, log)
        self.assertRegex(open(root + '/usr/data/sdboot/log').read(),
                         r'\d\d:\d\d:\d\d rs2player: UI stalled \d+ s, state S: hang.log, rebooting')

    def test_ui_stall_in_the_kernel_reboots_the_kernel(self):
        """stuck in a system call that can't be interrupted (state D) the process can't end, so run-player would wait
        for ever: the watchdog syncs and reboots through the kernel (tests: says so, no reboot(2); RS2_WATCH_STATE stands in
        for the state, which can't be made on demand)"""
        root = self.run_ui('wait 300\nstall 4000\nquit\n', expect=43, files={'usr/data/sdboot/log': ''},
                           env_extra={'RS2_WATCH_MS': '1500', 'RS2_WATCH_STATE': 'D'})
        self.assertIn('watchdog: kernel reboot', self.ui_err)
        self.assertIn(', state D;', open(root + '/usr/data/sdboot/hang.log').read().splitlines()[0])

    def test_ui_watchdog_quiet_while_the_ui_runs(self):
        """a UI that keeps coming round (screen off and on, waits longer than the limit) is never taken for a hang"""
        root = self.run_ui('wait 300\nkeydown 116\nkeyup 116\nwait 3000\nkeydown 116\nkeyup 116\nwait 300\nquit\n',
                           files={'usr/data/sdboot/log': ''}, env_extra={'RS2_WATCH_MS': '1500'})
        self.assertNotIn('UI stalled', self.ui_err)
        self.assertFalse(os.path.exists(root + '/usr/data/sdboot/hang.log'))

    def test_knob_short_press_screen_long_press_power_menu(self):
        bl = lambda r: int(open(r + '/sys/class/backlight/backlight_pwm0/brightness').read())
        hold = 'keydown 116\nwait 2300\nkeyup 116\nwait 300\n'
        root = self.run_ui('wait 300\nkey 116\nwait 300\nquit\n')                    # short: screen off
        self.assertEqual(bl(root), 0)
        root = self.run_ui('wait 300\nkey 116\nwait 300\nkey 116\nwait 300\nquit\n')   # and on again
        self.assertGreater(bl(root), 0)
        root = self.run_ui('wait 300\n' + hold + 'shot menu\ntapt Cancel\nwait 300\nquit\n')
        self.assertGreater(bl(root), 0)                                                   # a hold never blanks
        self.run_ui('wait 300\nkey 116\nwait 300\n' + hold + 'tapt Power off\nwait 500\nquit\n', expect=44)   # from screen-off too
        self.run_ui('wait 300\n' + hold + 'tapt Reboot\nwait 300\nquit\n', expect=43)
        self.run_ui('wait 300\nkeydown 116\nwait 1000\nkeyup 116\nwait 300\ntapt Power off\nquit\n', expect=3)   # 1 s: no menu


# long sweeps as one test per case, so a parallel run (run_tests.py) spreads them over the workers
for _i in range(3):
    setattr(T, f'test_audit_contrast_of_text_cut_by_a_scrolled_list_{_i}', lambda self, i=_i: self.audit_contrast_cut(i))
for _i in range(4):
    setattr(T, f'test_out_of_memory_keeps_going_{_i}', lambda self, i=_i: self.out_of_memory(i))
for _i in range(5):
    setattr(T, f'test_out_of_memory_in_the_ui_keeps_going_{_i}', lambda self, i=_i: self.out_of_memory_in_the_ui(i))
LANG_COL = ['sc', 'tc', 'en', 'jp', 'korean', 'french', 'german', 'spain', 'italian', 'poland', 'russian', 'ukrainian']
for _sz in (0, 1, 2):
    setattr(T, f'test_ui_audit_every_screen_size{_sz}', lambda self, b=_sz: self.ui_audit(b))
for _i, _c in enumerate(LANG_COL):
    setattr(T, f'test_usb_drive_screens_fit_{_c}', lambda self, i=_i: self.usb_drive_fits(i))
    if _c != 'en':                                     # English: every other test
        setattr(T, f'test_language_fits_big_text_{_c}', lambda self, i=_i: self.language_fits(i))


if __name__ == '__main__':
    unittest.main()
