"""Tests for cardctl.sh on real filesystem images (mount/umount/USB gadget stubbed, everything else real).

Invariant checked in every test: the card image is byte-for-byte unchanged — cardctl only reads cards.
needs: mkfs.vfat (dosfstools), mkfs.exfat (exfatprogs), mcopy (mtools); optional mkfs.ntfs, fsck.fat, busybox
run:   python3 -m unittest test_cardctl -v
       CARDCTL_BUSYBOX=1 python3 -m unittest test_cardctl -v   # run cardctl under busybox ash + applets
"""
import hashlib, os, shutil, subprocess, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, 'cardctl.sh')
BUSYBOX = os.environ.get('CARDCTL_BUSYBOX') and shutil.which('busybox')
need = unittest.skipUnless(shutil.which('mkfs.vfat') and shutil.which('mkfs.exfat') and shutil.which('mcopy'),
                           'needs dosfstools, exfatprogs, mtools')

STUBS = {
    'mount': r'''echo "mount $*" >> "$STUB_LOG"
o=$4; d=$5; m=$6
case ",$o," in *",${STUB_REJECT:-@none@},"*) exit 32;; esac
echo "$d $m $2 $o 0 0" >> "$CARDCTL_MOUNTS"''',
    'ntfs-3g': r'''echo "ntfs-3g $*" >> "$STUB_LOG"
echo "$3 $4 fuseblk $2 0 0" >> "$CARDCTL_MOUNTS"''',
    'umount': r'''echo "umount $*" >> "$STUB_LOG"
[ "$1" = -l ] && shift
case " ${STUB_BUSY:-} " in *" $1 "*) exit 32;; esac
grep -v " $1 " "$CARDCTL_MOUNTS" > "$CARDCTL_MOUNTS.n"; mv "$CARDCTL_MOUNTS.n" "$CARDCTL_MOUNTS"''',
    'sync': 'echo sync >> "$STUB_LOG"',
    'blkid': 'exit 2',   # like the device's busybox blkid on an unlabelled card: detection must not depend on it
    'ms': 'echo "ms $*" >> "$STUB_LOG"',
}


def sha(p):
    return hashlib.sha256(open(p, 'rb').read()).hexdigest()


def patch(img, off, fn):
    with open(img, 'r+b') as f:
        f.seek(off); b = f.read(1)[0]; f.seek(off); f.write(bytes([fn(b)]))


def u16(img, off):
    with open(img, 'rb') as f:
        f.seek(off); b = f.read(2)
    return b[0] | b[1] << 8


@need
class T(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        t = self.t = self._t.name
        stub = os.path.join(t, 'stub'); os.mkdir(stub)
        for name, body in STUBS.items():
            p = os.path.join(stub, name)
            open(p, 'w').write('#!/bin/sh\n' + body + '\n'); os.chmod(p, 0o755)
        path = stub
        if BUSYBOX:  # busybox applets shadow coreutils, like on the device
            bb = os.path.join(t, 'bb'); os.mkdir(bb)
            for a in ('dd', 'od', 'awk', 'sed', 'tr', 'mkdir', 'grep', 'mv', 'cat'):
                os.symlink(BUSYBOX, os.path.join(bb, a))
            path += ':' + bb
        self.log, self.mounts = os.path.join(t, 'log'), os.path.join(t, 'mounts')
        open(self.mounts, 'w').close()
        self.env = dict(os.environ, PATH=path + ':' + os.environ['PATH'], STUB_LOG=self.log,
                        CARDCTL_MOUNTS=self.mounts, CARDCTL_MS=os.path.join(stub, 'ms'))
        self.images = []

    def tearDown(self):
        for img, h in self.images:
            self.assertEqual(sha(img), h, f'{img} was modified')  # the invariant
        self._t.cleanup()

    def img(self, kind, size_mb=64, populate=True):
        p = os.path.join(self.t, f'{kind}{len(self.images)}.img')
        with open(p, 'wb') as f:
            f.truncate(size_mb << 20)
        if kind == 'fat32':
            subprocess.run(['mkfs.vfat', '-F', '32', p], check=True, capture_output=True)
        elif kind == 'fat16':
            subprocess.run(['mkfs.vfat', '-F', '16', p], check=True, capture_output=True)
        elif kind == 'exfat':
            subprocess.run(['mkfs.exfat', p], check=True, capture_output=True)
        elif kind == 'ntfs':
            subprocess.run(['mkfs.ntfs', '-F', '-Q', p], check=True, capture_output=True)
        elif kind == 'garbage':
            with open(p, 'wb') as f:
                f.write(os.urandom(size_mb << 20))
        if populate and kind.startswith('fat'):
            song = os.path.join(self.t, 'song.flac'); open(song, 'wb').write(os.urandom(50000))
            subprocess.run(['mmd', '-i', p, '::Music'], check=True, capture_output=True)
            subprocess.run(['mcopy', '-i', p, song, '::Music/song.flac'], check=True, capture_output=True)
        return p

    def seal(self, img):  # record the image hash after test setup; tearDown checks it is unchanged
        self.images.append((img, sha(img)))
        return img

    def run_cc(self, *args, **env):
        sh = [BUSYBOX, 'sh'] if BUSYBOX else ['sh']
        p = subprocess.run([*sh, SCRIPT, *args], capture_output=True, text=True, env=dict(self.env, **env))
        return p.returncode, p.stdout.strip(), p.stderr

    def calls(self):
        return open(self.log).read().splitlines() if os.path.exists(self.log) else []

    def mnt(self, name='sd_0'):
        return os.path.join(self.t, name)

    # --- mount policy
    def test_clean_fat32_mounts_rw_noatime_utc(self):
        img = self.seal(self.img('fat32'))
        rc, out, _ = self.run_cc('mount', img, self.mnt())
        self.assertEqual((rc, out), (0, 'rw'))
        (m,) = [c for c in self.calls() if c.startswith('mount')]
        for o in ('rw', 'noatime', 'tz=UTC', 'utf8', 'flush'):
            self.assertIn(o, m.split()[4].split(','))

    def test_fat32_without_label_or_serial_mounts(self):  # macOS-formatted card on the RS2 II: cardctl exit 3 before
        img = os.path.join(self.t, 'mac.img')
        with open(img, 'wb') as f:
            f.truncate(64 << 20)
        subprocess.run(['mkfs.vfat', '-F', '32', '-i', '00000000', img], check=True, capture_output=True)
        with open(img, 'r+b') as f:                       # as on the user's card: OEM "MSDOS5.0", serial 0, no label
            f.seek(3); f.write(b'MSDOS5.0')
        self.seal(img)
        self.assertEqual(self.run_cc('mount', img, self.mnt())[:2], (0, 'rw'))
        (m,) = [c for c in self.calls() if c.startswith('mount')]
        self.assertIn('-t vfat', m)

    def test_clean_fat16(self):
        img = self.seal(self.img('fat16', 32))
        self.assertEqual(self.run_cc('mount', img, self.mnt())[:2], (0, 'rw'))

    def test_linux_dirty_flag_mounts_ro(self):
        for kind, off in (('fat32', 65), ('fat16', 37)):
            img = self.img(kind, 64 if kind == 'fat32' else 32)
            patch(img, off, lambda b: b | 1)
            self.seal(img)
            rc, out, _ = self.run_cc('mount', img, self.mnt(kind))
            self.assertEqual((rc, out), (0, 'ro:dirty'), kind)

    def test_windows_dirty_and_media_error_bits_mount_ro(self):
        for bit, why in ((0x08, 'dirty'), (0x04, 'media-errors')):
            img = self.img('fat32')
            fat = u16(img, 14) * u16(img, 11)
            patch(img, fat + 7, lambda b: b & ~bit)
            self.seal(img)
            self.assertEqual(self.run_cc('mount', img, self.mnt(why))[:2], (0, 'ro:' + why))
        img = self.img('fat16', 32)
        patch(img, u16(img, 14) * u16(img, 11) + 3, lambda b: b & ~0x80)
        self.seal(img)
        self.assertEqual(self.run_cc('mount', img, self.mnt('f16'))[:2], (0, 'ro:dirty'))

    @unittest.skipUnless(shutil.which('fsck.fat'), 'needs fsck.fat')
    def test_fsck_errors_mount_ro(self):
        img = self.img('fat32')
        fat = u16(img, 14) * u16(img, 11)
        patch(img, fat + 4 * 3, lambda b: 0xF7)  # bad-cluster/garbage entry in the chain of the copied file
        patch(img, fat + 4 * 3 + 3, lambda b: 0x0F)
        self.seal(img)
        self.assertEqual(self.run_cc('mount', img, self.mnt())[:2], (0, 'ro:fsck-errors'))

    def test_exfat_clean_and_dirty(self):
        img = self.seal(self.img('exfat'))
        rc, out, _ = self.run_cc('mount', img, self.mnt('a'))
        self.assertEqual((rc, out), (0, 'rw'))
        self.assertIn('iocharset=utf8', self.calls()[-1])
        for bit, why in ((2, 'dirty'), (4, 'media-errors')):
            img = self.img('exfat')
            patch(img, 106, lambda b: b | bit)
            self.seal(img)
            self.assertEqual(self.run_cc('mount', img, self.mnt(why))[:2], (0, 'ro:' + why))

    @unittest.skipUnless(shutil.which('mkfs.ntfs'), 'needs mkfs.ntfs')
    def test_ntfs_always_ro(self):
        img = self.seal(self.img('ntfs'))
        rc, out, _ = self.run_cc('mount', img, self.mnt())
        self.assertEqual((rc, out), (0, 'ro:ntfs'))
        self.assertTrue(self.calls()[-1].startswith('ntfs-3g -o ro,noatime'))

    def test_no_or_unknown_filesystem_is_never_mounted(self):
        for kind in ('zero', 'garbage'):
            img = self.seal(self.img(kind, 8, populate=False))
            rc, _, err = self.run_cc('mount', img, self.mnt(kind))
            self.assertEqual(rc, 3, kind)
            self.assertIn('not formatting', err)
        self.assertEqual([c for c in self.calls() if c.startswith('mount')], [])

    def test_unknown_mount_option_falls_back_keeping_mode(self):
        img = self.img('fat32'); patch(img, 65, lambda b: b | 1); self.seal(img)
        rc, out, _ = self.run_cc('mount', img, self.mnt(), STUB_REJECT='flush')
        self.assertEqual((rc, out), (0, 'ro:dirty'))
        m = [c for c in self.calls() if c.startswith('mount')]
        self.assertEqual(len(m), 2)
        self.assertEqual(m[1].split()[4], 'ro,noatime')  # fallback still read-only

    def test_never_double_mounted(self):
        img = self.seal(self.img('fat32'))
        self.assertEqual(self.run_cc('mount', img, self.mnt())[0], 0)
        self.assertEqual(self.run_cc('mount', img, self.mnt('other'))[0], 6)
        img2 = self.seal(self.img('fat32'))
        self.assertEqual(self.run_cc('mount', img2, self.mnt())[0], 6)  # mountpoint taken
        self.assertEqual(len([c for c in self.calls() if c.startswith('mount')]), 1)

    # --- unmount / USB export
    def test_umount_busy_is_refused_not_lazy(self):
        img = self.seal(self.img('fat32'))
        self.run_cc('mount', img, self.mnt())
        rc, _, _ = self.run_cc('umount', self.mnt(), STUB_BUSY=self.mnt())
        self.assertEqual(rc, 4)
        self.assertNotIn('umount -l', ' '.join(self.calls()))
        self.assertEqual(self.run_cc('umount', self.mnt())[0], 0)
        self.assertIn('sync', self.calls())

    def test_export_unmounts_first(self):
        img = self.seal(self.img('fat32'))
        self.run_cc('mount', img, self.mnt())
        self.assertEqual(self.run_cc('export', img)[0], 0)
        c = self.calls()
        self.assertLess(c.index(f'umount {self.mnt()}'), c.index(f'ms start {img}'))
        self.assertEqual(open(self.mounts).read().strip(), '')

    def test_export_busy_restores_and_never_exports(self):
        a, b = self.seal(self.img('fat32')), self.seal(self.img('fat32'))
        self.run_cc('mount', a, self.mnt('sd_0')); self.run_cc('mount', b, self.mnt('sd_1'))
        rc, _, _ = self.run_cc('export', a, b, STUB_BUSY=self.mnt('sd_1'))
        self.assertEqual(rc, 4)
        self.assertFalse(any(c.startswith('ms ') for c in self.calls()))
        mounted = open(self.mounts).read()
        self.assertIn(a, mounted); self.assertIn(b, mounted)  # first card was remounted

    def test_unexport_rechecks_card(self):  # the PC may have left the card dirty
        img = self.img('fat32')
        self.run_cc('export', img)
        patch(img, 65, lambda b: b | 1)
        self.seal(img)
        rc, out, _ = self.run_cc('unexport', img, self.mnt())
        self.assertEqual((rc, out), (0, 'ro:dirty'))
        c = self.calls()
        self.assertLess(c.index(f'ms stop {img}'), max(i for i, x in enumerate(c) if x.startswith('mount')))


    # --- slots: stock maps a card to TF1/TF2 by its SD controller, never by the kernel's mmcblk number
    def sysfs(self, cards, parts=True):
        """cards: {'mmcblk0': 'md_ingenic,mmc.0', ...} -> fake /sys/class/block and /dev"""
        sysblk, dev = os.path.join(self.t, 'sysblk'), os.path.join(self.t, 'dev')
        shutil.rmtree(sysblk, ignore_errors=True); shutil.rmtree(dev, ignore_errors=True)
        os.makedirs(sysblk); os.makedirs(dev)
        for n, host in cards.items():
            k = n[-1]
            base = f'../../devices/platform/ahb2/13450000.msc/{host}/mmc_host/mmc{k}/mmc{k}:aaaa/block/{n}'
            os.symlink(base, os.path.join(sysblk, n))
            open(os.path.join(dev, n), 'w').close()
            if parts:
                os.symlink(base + f'/{n}p1', os.path.join(sysblk, n + 'p1'))
                open(os.path.join(dev, n + 'p1'), 'w').close()
        os.symlink('../../devices/virtual/block/loop0', os.path.join(sysblk, 'loop0'))
        os.symlink('../../devices/platform/jz-nand/mtdblock5', os.path.join(sysblk, 'mtdblock5'))
        return dict(CARDCTL_SYS=sysblk, CARDCTL_DEV=dev)

    def slot(self, env, which):
        rc, out, _ = self.run_cc('slot', which, **env)
        return (rc, out.replace(env['CARDCTL_DEV'] + '/', ''))

    def test_slot_both_cards_by_controller(self):
        for cards in ({'mmcblk0': 'md_ingenic,mmc.0', 'mmcblk1': 'md_ingenic,mmc.1'},
                      {'mmcblk0': 'md_ingenic,mmc.1', 'mmcblk1': 'md_ingenic,mmc.0'}):   # either probe order
            env = self.sysfs(cards)
            tf1 = [n for n, h in cards.items() if h.endswith('mmc.1')][0]
            tf2 = [n for n, h in cards.items() if h.endswith('mmc.0')][0]
            self.assertEqual(self.slot(env, 'TF1'), (0, tf1 + 'p1'))   # RS2 II: slot reversed, mmc.1 is TF1
            self.assertEqual(self.slot(env, 'TF2'), (0, tf2 + 'p1'))

    def test_slot_single_card_is_named_mmcblk0_in_either_slot(self):
        env = self.sysfs({'mmcblk0': 'md_ingenic,mmc.0'})            # only TF2 in
        self.assertEqual(self.slot(env, 'TF1'), (3, ''))
        self.assertEqual(self.slot(env, 'TF2'), (0, 'mmcblk0p1'))
        env = self.sysfs({'mmcblk0': 'md_ingenic,mmc.1'})            # only TF1 in
        self.assertEqual(self.slot(env, 'TF1'), (0, 'mmcblk0p1'))
        self.assertEqual(self.slot(env, 'TF2'), (3, ''))
        env = self.sysfs({})                                         # none
        self.assertEqual((self.slot(env, 'TF1')[0], self.slot(env, 'TF2')[0]), (3, 3))

    def test_slot_whole_disk_without_partition_table(self):
        env = self.sysfs({'mmcblk0': 'md_ingenic,mmc.1', 'mmcblk1': 'md_ingenic,mmc.0'}, parts=False)
        self.assertEqual(self.slot(env, 'TF1'), (0, 'mmcblk0'))
        self.assertEqual(self.slot(env, 'TF2'), (0, 'mmcblk1'))
        self.assertEqual(self.run_cc('slot', 'TF3', **env)[0], 64)


if __name__ == '__main__':
    unittest.main()
