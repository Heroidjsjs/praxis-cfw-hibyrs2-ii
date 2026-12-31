"""Tests for mkupt.py: the .upt is fed to HiBy's own stock OTA scripts (from the stock rootfs) running under
busybox ash, with the NAND partitions simulated as files.

run as root:  STOCK_SQSH=../out/stock/rootfs.squashfs STOCK_OTA=../out/stock/ota_v0 STOCK_KERNEL=../out/stock/xImage \
              python3 -m unittest test_upt -v
needs: squashfs-tools, xorriso, busybox
"""
import glob, hashlib, json, os, re, shutil, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import mkupt  # noqa: E402

E = os.environ.get
STOCK_SQSH = E('STOCK_SQSH', os.path.join(HERE, '../out/stock/rootfs.squashfs'))
STOCK_OTA = E('STOCK_OTA', os.path.join(HERE, '../out/stock/ota_v0'))
STOCK_KERNEL = E('STOCK_KERNEL', os.path.join(HERE, '../out/stock/xImage'))
STOCK_GAUGE = E('STOCK_GAUGE', '')  # HiBy 1.3's module_driver/cw2015.sh (test.sh: from build.sh's GAUGE_UPT)
ORIGINAL_UPT = E('ORIGINAL_UPT', '')  # HiBy's own rs2ii.upt (test.sh: ORIGINAL_UPT=path)
PLAYER = E('RS2PLAYER_MIPSEL', os.path.join(HERE, '../../plbuild/out/rs2player-mipsel'))  # the real build: real size
BB = shutil.which('busybox')
QEMU = shutil.which('qemu-mipsel')
DEVICE_BB = bool(E('DEVICE_BB')) and QEMU  # DEVICE_BB=1: run the stock scripts with the device's own busybox
ready = (os.geteuid() == 0 and BB and shutil.which('xorriso') and shutil.which('genisoimage') and shutil.which('unsquashfs')
         and os.path.exists(STOCK_SQSH) and os.path.exists(STOCK_KERNEL))
MB = 1 << 20

STUBS = {  # NAND tools on top of files; the stock scripts' only contact with the "hardware"
    'flash_erase': r'''import sys
dev, start, count = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
sz = __import__('os').path.getsize(dev)
n = sz if count == 0 else count * 131072
with open(dev, 'r+b') as f: f.seek(start); f.write(b'\xff' * (n - start))
open(dev + '.log', 'a').write('erase %d %d\n' % (start, count))''',
    'nandwrite': r'''import sys
a = sys.argv[1:]; off = 0; dev = None
i = 0
while i < len(a):
    if a[i] == '-s': off = int(a[i + 1]); i += 1
    elif a[i] in ('-m', '-p') or a[i].startswith('--input-size'): pass
    elif a[i] != '-': dev = a[i]
    i += 1
data = sys.stdin.buffer.read()
with open(dev, 'r+b') as f: f.seek(off); f.write(data)
open(dev + '.log', 'a').write('write %d %d\n' % (off, len(data)))''',
    'nanddump': r'''import sys
a = sys.argv[1:]; dev = [x for x in a if x.startswith('/')][0]
sys.stdout.buffer.write(open(dev, 'rb').read(256))''',
    'mtdinfo': r'''import sys, os
s = int(open(sys.argv[1] + '.size').read()) if os.path.exists(sys.argv[1] + '.size') else os.path.getsize(sys.argv[1])
print('Amount of eraseblocks:          %d (%d bytes, 128.0 KiB)' % (s // 131072, s))''',
}


def sha(p):
    return hashlib.sha256(open(p, 'rb').read()).hexdigest()


@unittest.skipUnless(ready, 'needs root, busybox, xorriso, squashfs-tools and the stock rootfs.squashfs')
class T(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.t = tempfile.mkdtemp()
        cls.out = os.path.join(cls.t, 'out')
        cls.player = PLAYER if os.path.exists(PLAYER) else os.path.join(cls.t, 'rs2player')
        if not os.path.exists(cls.player):
            open(cls.player, 'wb').write(b'\x7fELF-test')
        mkupt.build(STOCK_SQSH, cls.out, cls.player, STOCK_KERNEL, gauge=STOCK_GAUGE or None)
        cls.upt = os.path.join(cls.out, 'rs2ii.upt')
        cls.iso = os.path.join(cls.t, 'iso')
        subprocess.run(['xorriso', '-osirrox', 'on', '-indev', cls.upt, '-extract', '/', cls.iso],
                       check=True, capture_output=True)
        cls.trees = {}
        for name, img in (('stock', STOCK_SQSH), ('nand', os.path.join(cls.out, 'nand-rootfs.squashfs'))):
            d = os.path.join(cls.t, name)
            subprocess.run(['unsquashfs', '-q', '-n', '-d', d, img], check=True, capture_output=True)
            cls.trees[name] = d

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.t)

    # --- format
    @unittest.skipUnless(os.path.isdir(STOCK_OTA) and os.path.exists(STOCK_KERNEL), 'needs the stock ota_v0 + xImage')
    def test_chunker_reproduces_stock_ota_v0(self):
        d = tempfile.mkdtemp(dir=self.t)
        mkupt.ota_tree(d, [('kernel', 'xImage', STOCK_KERNEL), ('rootfs', 'rootfs.squashfs', STOCK_SQSH)])
        for f in os.listdir(STOCK_OTA):  # every stock file we have is reproduced byte for byte
            self.assertEqual(sha(os.path.join(d, 'ota_v0', f)), sha(os.path.join(STOCK_OTA, f)), f)
        self.assertEqual(len(os.listdir(os.path.join(d, 'ota_v0'))), 89)  # same count as the stock ota_v0

    @unittest.skipUnless(os.path.exists(ORIGINAL_UPT) and os.path.exists(STOCK_KERNEL) and shutil.which('isoinfo'),
                         'needs HiBy original rs2ii.upt, stock xImage, isoinfo')
    def test_rebuilds_hibys_original_upt(self):
        # stock images through our pipeline must give HiBy's file: same ids, names, bytes and on-disc layout
        import re
        d = tempfile.mkdtemp(dir=self.t)
        mkupt.ota_tree(d + '/tree', [('kernel', 'xImage', STOCK_KERNEL), ('rootfs', 'rootfs.squashfs', STOCK_SQSH)])
        mkupt.make_iso(d + '/tree', d + '/re.upt')
        self.assertEqual(mkupt.pvd(d + '/re.upt'), mkupt.pvd(ORIGINAL_UPT))
        self.assertEqual(os.path.getsize(d + '/re.upt'), os.path.getsize(ORIGINAL_UPT))
        def files(f):
            out = subprocess.run(['isoinfo', '-R', '-l', '-i', f], capture_output=True, text=True).stdout
            r = {}
            for l in out.splitlines():
                m = re.search(r'^(\S+).*\[\s*(\d+)\s+\d+\]\s+(\S+)\s*$', l)
                if m and m.group(3) not in ('.', '..'):
                    r[m.group(3)] = (m.group(1), int(m.group(2)))
            return r
        a, b = files(ORIGINAL_UPT), files(d + '/re.upt')
        self.assertEqual(sorted(a), sorted(b))                                               # names
        self.assertEqual({k: v[0] for k, v in a.items()}, {k: v[0] for k, v in b.items()})  # permissions
        moved = [k for k in a if a[k][1] != b[k][1]]
        self.assertLessEqual(len(moved), 2, moved)  # genisoimage breaks ties between equal 8.3 names arbitrarily
        x = open(ORIGINAL_UPT, 'rb').read(); y = open(d + '/re.upt', 'rb').read()
        for k in a:  # every file's bytes identical
            if a[k][0].startswith('-'):
                n = os.path.getsize(os.path.join(d, 'tree', '' if k == 'ota_config.in' else 'ota_v0', k))
                self.assertEqual(x[a[k][1] * 2048:a[k][1] * 2048 + n], y[b[k][1] * 2048:b[k][1] * 2048 + n], k)

    def test_iso_layout_and_rock_ridge_names(self):
        self.assertEqual(open(os.path.join(self.iso, 'ota_config.in')).read(), 'current_version=0\n')
        names = os.listdir(os.path.join(self.iso, 'ota_v0'))
        self.assertIn('ota_update.in', names)
        self.assertTrue(any(n.startswith('rootfs.squashfs.0000.') and len(n) == 53 for n in names))
        upd = open(os.path.join(self.iso, 'ota_v0/ota_update.in')).read()
        self.assertTrue(upd.index('img_type=kernel') < upd.index('img_type=rootfs'))  # stock's shape
        self.assertEqual(mkupt.pvd(self.upt)['magic'], 'CD001')
        self.assertEqual((mkupt.pvd(self.upt)['system'], mkupt.pvd(self.upt)['volume']), ('LINUX', 'CDROM'))
        if shutil.which('isoinfo'):  # Linux iso9660 always reads Rock Ridge; Joliet is a kernel option
            info = subprocess.run(['isoinfo', '-d', '-i', self.upt], capture_output=True, text=True).stdout
            self.assertIn('Rock Ridge signatures', info)
            self.assertIn('Joliet', info)

    # --- the stock OTA script, run for real
    def sim(self, rootfs_part=mkupt.MTD2, corrupt=None, iso=None):   # the real rootfs partition: 45 MiB
        s = tempfile.mkdtemp(dir=self.t)
        stub = os.path.join(s, 'stub'); os.mkdir(stub)
        for n, body in STUBS.items():
            p = os.path.join(stub, n); open(p, 'w').write('#!' + sys.executable + '\n' + body); os.chmod(p, 0o755)
        bb = os.path.join(s, 'bb'); os.mkdir(bb)
        sh = [BB, 'sh']
        if DEVICE_BB:  # the RS2 II's own busybox 1.31.1 (MIPS) under qemu-user, for every shell and applet
            root = self.trees['stock']
            run = f'{QEMU} -L {root} {root}/bin/busybox'
            devsh = os.path.join(s, 'devsh'); open(devsh, 'w').write(f'#!/bin/sh\nexec {run} sh "$@"\n')
            os.chmod(devsh, 0o755)
            apps = subprocess.run(run.split() + ['--list'], capture_output=True, text=True, check=True).stdout.split()
            for ap in apps:
                if ap in STUBS or ap == 'sh':
                    continue
                p = os.path.join(bb, ap); open(p, 'w').write(f'#!/bin/sh\nexec {run} {ap} "$@"\n'); os.chmod(p, 0o755)
            sh = [devsh]
        else:
            subprocess.run([BB, '--install', '-s', bb], check=True)
        ob = os.path.join(s, 'ota_bin')
        shutil.copytree(os.path.join(self.trees['stock'], 'etc/ota_bin'), ob)
        for f in os.listdir(ob):
            p = os.path.join(ob, f); t = open(p).read()
            if t.startswith('#!/bin/sh'):  # on the device /bin/sh is busybox; on a PC it may be dash
                t = '#!' + (sh[0] if DEVICE_BB else BB + ' sh') + t[len('#!/bin/sh'):]
            for a, b in (('/etc/ota_bin', ob), ('/etc/ota_info', s + '/ota_info'), ('/proc/mtd', s + '/proc_mtd'),
                         ('/dev/mtd', s + '/dev/mtd')):
                t = t.replace(a, b)
            open(p, 'w').write(t); os.chmod(p, 0o755)
        shutil.copy(os.path.join(self.trees['stock'], 'etc/ota_info'), s + '/ota_info')
        os.mkdir(s + '/dev')
        parts = [('uboot', 1 * MB), ('kernel', 6 * MB), ('rootfs', rootfs_part), ('kernel2', 6 * MB),
                 ('rootfs2', 48 * MB), ('ota', 1 * MB)]
        with open(s + '/proc_mtd', 'w') as f:
            f.write('dev:    size   erasesize  name\n')
            for i, (n, sz) in enumerate(parts):
                f.write(f'mtd{i}: {sz:08x} 00020000 "{n}"\n')
                with open(f'{s}/dev/mtd{i}', 'wb') as m:
                    m.write(os.urandom(sz) if n != 'ota' else b'%-256s' % b'ota:kernel2' + b'\xff' * (sz - 256))
        iso = iso or self.iso
        if corrupt:
            iso = tempfile.mkdtemp(dir=self.t); shutil.rmtree(iso); shutil.copytree(self.iso, iso)
            p = [os.path.join(iso, 'ota_v0', n) for n in os.listdir(iso + '/ota_v0') if n.startswith(f'rootfs.squashfs.{corrupt:04d}.')][0]
            with open(p, 'r+b') as f: f.seek(1000); b = f.read(1); f.seek(1000); f.write(bytes([b[0] ^ 1]))
        before = {i: sha(f'{s}/dev/mtd{i}') for i in range(len(parts))}
        env = dict(os.environ, PATH=f'{stub}:{bb}')
        p = subprocess.run([*sh, ob + '/local_ota_update.sh', iso], env=env, capture_output=True, text=True,
                           timeout=1800)
        return p, s, before

    def test_stock_ota_script_flashes_exactly_our_rootfs(self):
        p, s, before = self.sim()
        self.assertEqual(p.returncode, 0, p.stderr[-2000:])
        img = open(os.path.join(self.out, 'nand-rootfs.squashfs'), 'rb').read()
        mtd = open(s + '/dev/mtd2', 'rb').read()
        self.assertEqual(mtd[:len(img)], img)
        self.assertEqual(mtd[len(img):], b'\xff' * (len(mtd) - len(img)))
        self.assertEqual(open(s + '/dev/mtd5', 'rb').read(256), b'%-256s' % b'ota:kernel')  # boot main next
        k = open(STOCK_KERNEL, 'rb').read()
        self.assertEqual(open(s + '/dev/mtd1', 'rb').read()[:len(k)], k)                   # kernel = stock bytes
        for i in (0, 3, 4):  # uboot, recovery kernel + rootfs untouched
            self.assertEqual(sha(f'{s}/dev/mtd{i}'), before[i], f'mtd{i} changed')
        # what HiBy's recoveryd polls (strings @0x4207b8 / 0x420818): the kernel stage ends only on xImage.ok, then
        # the rootfs stage on rootfs.squashfs.ok, then "Upgrade success" + reboot. No xImage.ok = frozen updater.
        for f in ('xImage.ok', 'rootfs.squashfs.ok'):
            self.assertTrue(os.path.exists('/tmp/ota/' + f), f)

    def test_kernel_stanza_same_as_stock(self):
        upd = open(os.path.join(self.iso, 'ota_v0/ota_update.in')).read()
        stock = open(os.path.join(STOCK_OTA, 'ota_update.in')).read() if os.path.isdir(STOCK_OTA) else None
        if stock:  # kernel stanza byte-identical, same order, only the rootfs size/md5 differ
            self.assertEqual(upd.split('img_type=rootfs')[0], stock.split('img_type=rootfs')[0])
            self.assertEqual([l.split('=')[0] for l in upd.splitlines()], [l.split('=')[0] for l in stock.splitlines()])

    def test_partition_too_small_is_refused_before_erasing(self):
        p, s, before = self.sim(rootfs_part=32 * MB)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn('size', p.stderr)
        for i in range(6):
            self.assertEqual(sha(f'{s}/dev/mtd{i}'), before[i], f'mtd{i} changed')

    def test_corrupt_chunk_keeps_booting_recovery(self):
        p, s, before = self.sim(corrupt=5)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn('failed to check md5sum', p.stderr)
        self.assertEqual(open(s + '/dev/mtd5', 'rb').read(), open(s + '/dev/mtd5', 'rb').read())
        self.assertEqual(sha(s + '/dev/mtd5'), before[5])  # flag still ota:kernel2 -> recovery boots, retry works
        for i in (0, 3, 4):                                 # mtd1 got the stock kernel bytes before the bad chunk
            self.assertEqual(sha(f'{s}/dev/mtd{i}'), before[i])

    # --- what changed versus stock
    def tree(self, name):
        root, r = self.trees[name], {}
        for d, dirs, files in os.walk(root):
            for n in dirs + files:
                p = os.path.join(d, n); st = os.lstat(p); rel = os.path.relpath(p, root)
                kind = 'l' if os.path.islink(p) else 'd' if os.path.isdir(p) else 'f'
                body = os.readlink(p) if kind == 'l' else sha(p) if kind == 'f' else ''
                r[rel] = (kind, st.st_mode, st.st_uid, st.st_gid, body)
        return r

    def diff(self, name):
        a, b = self.tree('stock'), self.tree(name)
        return sorted(k for k in a.keys() | b.keys() if a.get(k) != b.get(k))

    def dead(self):
        stock = self.trees['stock']
        return sorted(os.path.relpath(os.path.join(d, n), stock) for g in mkupt.DEAD
                      for h in glob.glob(os.path.join(stock, g))
                      for d, ds, fs in [(os.path.dirname(h), [], [os.path.basename(h)])] + list(os.walk(h))
                      for n in fs + ds)

    def test_dead_hardware_removed_nothing_else_needs_it(self):
        nand = self.trees['nand']
        dead = self.dead()
        self.assertIn('usr/bin/bsa_server', dead)
        self.assertNotIn('usr/bin/hiby_player', dead)
        libs, needed = set(), {}
        for d, ds, fs in os.walk(nand):
            for n in fs:
                p = os.path.join(d, n)
                if d.startswith((nand + '/lib', nand + '/usr/lib')) and '.so' in n:
                    libs.add(n)
                if not os.path.islink(p) and open(p, 'rb').read(4) == b'\x7fELF':
                    out = subprocess.run(['readelf', '-d', p], capture_output=True, text=True).stdout
                    for so in re.findall(r'Shared library: \[(.*?)\]', out):
                        needed.setdefault(so, os.path.relpath(p, nand))
        self.assertEqual({so: who for so, who in needed.items() if so not in libs}, {})   # every NEEDED lib still there
        for d, ds, fs in os.walk(nand + '/usr/lib'):        # no symlink left pointing at a removed library
            for n in fs:
                p = os.path.join(d, n)
                self.assertFalse(os.path.islink(p) and not os.path.exists(p), p)
        for d, ds, fs in os.walk(nand + '/etc/init.d'):    # no init script starts what was removed
            for f in fs:
                s = open(os.path.join(d, f), errors='replace').read()
                for b in ('bsa_server', 'wpa_supplicant -', 'thttpd', 'bluetoothd'):
                    self.assertNotIn(b, s, f)

    def test_nand_rootfs_is_stock_plus_the_cfw(self):
        self.assertEqual(self.diff('nand'), sorted([
            'etc/init.d/rcS', 'etc/logo.jpeg', 'etc/logo1.jpeg', 'etc/logo2.jpeg', 'etc/sdboot', 'etc/sdboot/boot.sh',
            'etc/sdboot/cards', 'etc/sdboot/held', 'etc/sdboot/run-player', 'etc/sdboot/start', 'etc/sdboot/usbdac',
            'etc/sdboot/usbdrive', 'usr/bin/cardctl.sh', 'usr/bin/rs2player', 'usr/bin/usb_dev_mass_storage.sh',
            'usr/bin/usb_dev_mass_storage.sh.stock', 'usr/resource/fonts/rs2player-bold.font',
            'usr/resource/fonts/rs2player-font-license.txt', 'usr/resource/fonts/rs2player.font',
            'usr/share/rs2player', 'usr/share/rs2player/lang.tsv'] + self.dead()
            + (['module_driver/cw2015.sh'] if STOCK_GAUGE else [])))
        nand = self.trees['nand']
        # HiBy's firmware is all there: its player, init scripts, update scripts, kernel modules (stock boots as stock)
        for p in ('usr/bin/hiby_player', 'etc/init.d/S92_03_start_music_player', 'etc/ota_bin/local_ota_update.sh',
                  'usr/bin/bootmode.sh'):
            self.assertEqual(sha(os.path.join(nand, p)), sha(os.path.join(self.trees['stock'], p)), p)
        self.assertEqual(sha(nand + '/usr/bin/usb_dev_mass_storage.sh.stock'),
                         sha(self.trees['stock'] + '/usr/bin/usb_dev_mass_storage.sh'))
        # logo logic untouched: S11jpeg_display_shell still picks logo{,1,2}.jpeg by mtd5's theme; same BMP header
        for n in ('logo.jpeg', 'logo1.jpeg', 'logo2.jpeg'):
            new, old = (open(os.path.join(self.trees[k], 'etc', n), 'rb').read() for k in ('nand', 'stock'))
            self.assertEqual((len(new), new[:66]), (len(old), old[:66]), n)
            self.assertEqual(new, open(os.path.join(nand, 'etc/logo.jpeg'), 'rb').read())
        held = os.path.join(nand, 'etc/sdboot/held')
        b = open(held, 'rb').read()
        self.assertEqual((b[:4], b[18]), (b'\x7fELF', 8))                     # EM_MIPS
        self.assertNotIn(b'/lib/ld.so', b)                                      # static: no dependence on stock's glibc
        self.assertTrue(os.stat(held).st_mode & 0o111)
        old = open(os.path.join(self.trees['stock'], 'etc/init.d/rcS')).read().splitlines()
        new = open(os.path.join(nand, 'etc/init.d/rcS')).read().splitlines()
        self.assertEqual([l for l in new if l not in old],
                         ['    # CFW: once internal storage is up, start the CFW (unless stock is asked for this boot)',
                          '    case "$i" in', '\t*/S21mount_ubifs) /etc/sdboot/boot.sh && exit 0 ;;'])
        self.assertTrue(os.stat(os.path.join(nand, 'bin/busybox')).st_mode & 0o4000)  # setuid kept
        self.assertEqual(sha(nand + '/usr/bin/rs2player'), sha(self.player))
        self.assertEqual(sha(nand + '/usr/share/rs2player/lang.tsv'), sha(os.path.join(HERE, '../player/lang.tsv')))
        self.assertEqual(sha(nand + '/usr/resource/fonts/rs2player.font'),
                         sha(os.path.join(HERE, '../player/fonts/SourceCodePro-Regular.ttf')))
        self.assertEqual(sha(nand + '/usr/resource/fonts/rs2player-bold.font'),
                         sha(os.path.join(HERE, '../player/fonts/SourceCodePro-Semibold.ttf')))
        for f in ('default.otf', 'Korean.ttf', 'Thai.ttf'):    # rs2player's fallback chain: CJK / Hangul / Thai
            self.assertGreater(os.path.getsize(nand + '/usr/resource/fonts/' + f), 20000, f)
        # time zone picker: stock's CLDR zone names, and /etc/localtime -> /usr/data/localtime (where it sets the zone)
        self.assertGreater(os.path.getsize(nand + '/usr/resource/str/english/zones.txt'), 10000)
        self.assertEqual(os.readlink(nand + '/etc/localtime'), '/usr/data/localtime')
        start = open(nand + '/etc/sdboot/start').read()
        self.assertIn('S92*) continue', start)          # HiBy's player not started by the CFW
        self.assertLess(start.index('"$D/cards"'), start.index('"$D/run-player"'))   # cards before the player
        # USB DAC: stock's own gadget script, with the product values stock passes (from its config.json)
        prod = next(x for x in json.load(open(nand + '/usr/resource/config.json')) if x.get('type') == 'product')
        dac = open(nand + '/etc/sdboot/usbdac').read()
        self.assertIn(f'-v {prod["vid"]} -p {prod["dac_pid"]} -m "{prod["company"]}" -n "{prod["device"]}"', dac)
        self.assertTrue(os.access(nand + '/usr/bin/uac_device_config.sh', os.X_OK))

    @unittest.skipUnless(STOCK_GAUGE, 'needs STOCK_GAUGE: HiBy 1.3s cw2015.sh')
    def test_gauge_profile_is_the_other_stocks(self):
        """--gauge: cw2015.sh is this stock's, but for the 64-byte battery profile, which is the other stock's"""
        new, old, other = (open(p).read() for p in (self.trees['nand'] + '/module_driver/cw2015.sh',
                                                     self.trees['stock'] + '/module_driver/cw2015.sh', STOCK_GAUGE))
        prof = lambda t: mkupt.GAUGE.findall(t)
        self.assertEqual(prof(new), prof(other))
        self.assertNotEqual(prof(new), prof(old))
        self.assertEqual(mkupt.GAUGE.sub('', new), mkupt.GAUGE.sub('', old))
        st = lambda p: (os.stat(p).st_mode, os.stat(p).st_uid)
        self.assertEqual(st(self.trees['nand'] + '/module_driver/cw2015.sh'),
                         st(self.trees['stock'] + '/module_driver/cw2015.sh'))

    def test_nand_image_fits_the_rootfs_partition(self):
        size = os.path.getsize(os.path.join(self.out, 'nand-rootfs.squashfs'))
        self.assertLessEqual(size, mkupt.MTD2 - 8 * 128 * 1024, size)           # room for bad blocks

    def test_scripts_parse_under_busybox(self):
        for p in ('etc/init.d/rcS', 'etc/sdboot/boot.sh', 'etc/sdboot/start', 'etc/sdboot/run-player', 'etc/sdboot/cards',
                  'etc/sdboot/usbdac', 'etc/sdboot/usbdrive', 'usr/bin/cardctl.sh', 'usr/bin/usb_dev_mass_storage.sh',
                  'etc/init.d/S11jpeg_display_shell'):
            r = subprocess.run([BB, 'sh', '-n', os.path.join(self.trees['nand'], p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, p + r.stderr)


class Gauge(unittest.TestCase):                                # no root, no stock files: the string swap alone
    def test_profile_swap_refuses_a_changed_layout(self):
        a = 'insmod cw2015.ko i2c_bus_num=0 int_gpio=-1 fuel_gauge="%s"\n' % ','.join(['17'] * 64)
        b = 'insmod cw2015.ko x=1 fuel_gauge="%s"\n' % ','.join(['C2'] * 64)
        self.assertEqual(mkupt.gauge_profile(a, b), a.replace('17', 'C2'))
        for bad in ('', b.replace('C2,', '', 1), b + b):           # none, 63 bytes, two
            with self.assertRaises(AssertionError):
                mkupt.gauge_profile(a, bad)
        with self.assertRaises(AssertionError):
            mkupt.gauge_profile(a.replace('fuel_gauge', 'profile'), b)


if __name__ == '__main__':
    unittest.main()
