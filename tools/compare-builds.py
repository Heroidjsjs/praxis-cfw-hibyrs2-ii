"""compare-builds.py OLD_DIR NEW_DIR: two player builds give the same audio bytes (the MIPS build under qemu: 13 formats,
seek, PEQ, gain / balance, DSD -> PCM, MSEB at two rates) and the same screens (the host build: 13 screens, below the
status bar, whose clock moves). For changes that must not change behaviour: build flags, size work, refactors.
Each dir holds rs2player-mipsel and rs2player-host. In the container: ./dev.sh sh -c 'cd player && python3
../tools/compare-builds.py OLD NEW'. Exit 1 on any difference."""
import hashlib, os, random, shutil, subprocess, sys, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'player'))
import test_player as tp

old, new = sys.argv[1], sys.argv[2]
w = tempfile.mkdtemp()
md5 = lambda b: hashlib.md5(b).hexdigest()
bad = []

# ---- audio inputs
tp.write_wav(w + '/w16.wav', 44100, 16, 2, 44100, 1)
tp.write_wav(w + '/w24.wav', 96000, 24, 2, 48000, 2)
tp.write_wav(w + '/w32.wav', 192000, 32, 2, 48000, 3)
tp.sine_wav(w + '/sine.wav', 44100, 1000, 2)
tp.write_aiff(w + '/a.aiff', 48000, 16, 2, [random.Random(4).randrange(-30000, 30000) for _ in range(48000 * 2)])
subprocess.run(['flac', '-s', '-f', '--tag=TITLE=T', '--tag=REPLAYGAIN_TRACK_GAIN=-6.02 dB', w + '/w24.wav', '-o', w + '/f.flac'], check=True)
subprocess.run(['lame', '--quiet', w + '/sine.wav', w + '/m.mp3'], check=True)
for ext, args in (('m4a', ['-c:a', 'aac']), ('opus', ['-c:a', 'libopus']), ('ogg', ['-c:a', 'libvorbis']),
                  ('wv', ['-c:a', 'wavpack']), ('alac.m4a', ['-c:a', 'alac'])):
    try: tp.ff('-i', w + '/sine.wav', *args, w + '/s.' + ext)
    except Exception as e: print('skip', ext, e)
rnd = random.Random(5)
L = bytes(rnd.randrange(256) for _ in range(9000)); R = bytes(rnd.randrange(256) for _ in range(9000))
tp.write_dsf(w + '/d.dsf', L, R); tp.write_dff(w + '/d.dff', L, R)
cases = [(f, {}) for f in sorted(os.listdir(w)) if not f.endswith('.wav') or f in ('w16.wav', 'w24.wav', 'w32.wav')]
cases += [('f.flac', {'RS2_SEEK': '7000'}), ('sine.wav', {'RS2_PEQ': '-20;1,1000,60,100;0,100,30,71;2,8000,-40,71'}),
          ('f.flac', {'RS2_GAIN': '4,1'}), ('d.dsf', {'RS2_DSD': '0'}), ('d.dff', {'RS2_DSD': '6'})]
def dec(binary, f, env):
    o = w + '/out.raw'
    if os.path.exists(o): os.remove(o)
    p = subprocess.run(['qemu-mipsel', binary, '--decode', w + '/' + f, o], capture_output=True, text=True, env=dict(os.environ, **env))
    return p.returncode, p.stdout, md5(open(o, 'rb').read()) if os.path.exists(o) else '-'
for f, env in cases:
    a, b = dec(old + '/rs2player-mipsel', f, env), dec(new + '/rs2player-mipsel', f, env)
    print(('ok  ' if a == b else 'DIFF'), f, env, a[2][:8], a[0])
    if a != b: bad.append((f, env, a, b))
raw = open(w + '/w16.wav', 'rb').read()[44:]
s32 = b''.join(int.from_bytes(raw[i:i + 2], 'little', signed=True).to_bytes(2, 'little', signed=True).rjust(4, b'\0') for i in range(0, len(raw), 2))
open(w + '/in.s32', 'wb').write(s32)
for vals in ('3,7,5,5,2,-1,2,3,2,4', '-20,20,0,10,-10,5,-5,0,8,-8', '1,9,7,5,5,7,-6,10,7,-1'):
    for rate in ('44100', '96000'):
        r = []
        for binary in (old, new):
            subprocess.run(['qemu-mipsel', binary + '/rs2player-mipsel', '--mseb', vals, rate, w + '/in.s32', w + '/ms.raw'], check=True,
                           capture_output=True)
            r.append(md5(open(w + '/ms.raw', 'rb').read()))
        print(('ok  ' if r[0] == r[1] else 'DIFF'), 'mseb', vals, rate)
        if r[0] != r[1]: bad.append(('mseb', vals, rate))

# ---- UI screenshots (below the status bar: the clock moves)
tp.T.setUpClass()
t = tp.T('test_library_sort_by_date_added')
card = t.t + '/ui'
t._albums(card, 6)
screens = {'library': 'libwait\nwait 300\nshot s\nquit\n',
           'albums': 'libwait\nlibtab Albums\nwait 1500\nshot s\nquit\n',
           'songs': 'libwait\nlibtab Songs\nwait 400\nshot s\nquit\n',
           'sortdlg': 'libwait\nlibtab Albums\nwait 1500\ntapt A–Z\nwait 300\nshot s\nquit\n',
           'playing': 'wait 300\ntapt Playing\nwait 300\nshot s\nquit\n',
           **{f'set-{x}': f'wait 300\ntapt Settings\nwait 300\ntapt {x}\nwait 400\nshot s\nquit\n'
              for x in ('Output', 'Music mode', 'EQ', 'MSEB', 'Play', 'System')},
           'keyboard': 'wait 300\ntapt Settings\nwait 300\ntapt MSEB\nwait 300\ntapt \nwait 300\ntapt Save\nwait 400\nshot s\nquit\n',
           'dropdown': 'wait 300\ntapt Settings\nwait 300\ntapt Play\nwait 300\ntapt In order\nwait 300\nshot s\nquit\n'}
for name, sc in screens.items():
    px = []
    for binary in (old, new):
        tp.BIN = [binary + '/rs2player-host']
        r = t.run_ui(sc, roots=card)
        b = open(r + '/shots/s.ppm', 'rb').read().split(b'\n255\n', 1)[1]
        px.append(b[480 * 3 * 48:])
    print(('ok  ' if px[0] == px[1] else 'DIFF'), 'ui', name, md5(px[0])[:8])
    if px[0] != px[1]: bad.append(('ui', name))
print('RESULT', 'all identical' if not bad else f'{len(bad)} differ: {bad}')
shutil.rmtree(w, ignore_errors=True)
sys.exit(1 if bad else 0)
