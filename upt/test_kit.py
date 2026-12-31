"""Tests for the release kit (tools/mkkit.sh + release/make-image.sh): the image a user makes with it from HiBy's
rs2ii.upt has the same rootfs as the developer build (mkupt.py with the compiled held and player/lang.tsv), and the
kit carries no file of HiBy's. Run as root, with mipsel-linux-gnu-gcc, the built player and stock/rs2ii.upt
(ORIGINAL_UPT=path to use another copy)."""
import hashlib, os, shutil, subprocess, sys, tarfile, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import mkupt  # noqa: E402

UPT = os.environ.get('ORIGINAL_UPT') or os.path.join(ROOT, 'stock', 'rs2ii.upt')
PLAYER = os.path.join(ROOT, 'player', 'out', 'rs2player-mipsel')
LANG = os.path.join(ROOT, 'player', 'lang.tsv')
ready = (os.geteuid() == 0 and all(map(shutil.which, ('mipsel-linux-gnu-gcc', 'unsquashfs', 'xorriso', 'genisoimage')))
         and all(map(os.path.exists, (UPT, PLAYER, LANG))))
def md5(p):
    with open(p, 'rb') as f: return hashlib.md5(f.read()).hexdigest()


def tree(sqsh, d):
    """{path: (mode, uid, gid, md5 or link target)} of a squashfs"""
    subprocess.run(['unsquashfs', '-q', '-n', '-d', d, sqsh], check=True, stdout=subprocess.DEVNULL)
    out = {}
    for base, dirs, files in os.walk(d):
        for n in dirs + files:
            p = os.path.join(base, n); st = os.lstat(p)
            what = (os.readlink(p) if os.path.islink(p) else md5(p) if os.path.isfile(p) else '')
            out[os.path.relpath(p, d)] = (st.st_mode, st.st_uid, st.st_gid, what)
    return out


@unittest.skipUnless(ready, 'needs root, mipsel-linux-gnu-gcc, squashfs-tools, xorriso, genisoimage, the built '
                            'player, player/lang.tsv and stock/rs2ii.upt')
class Kit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.t = tempfile.mkdtemp()
        r = subprocess.run(['sh', os.path.join(ROOT, 'tools', 'mkkit.sh')], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        name = f'rs2ii-cfw-kit-{md5(PLAYER)[:8]}'
        cls.tgz = os.path.join(ROOT, 'out', 'kit', name + '.tar.gz')
        with tarfile.open(cls.tgz) as z: z.extractall(cls.t, filter='tar')
        cls.kit = os.path.join(cls.t, name)
        cls.out = os.path.join(cls.t, 'made')
        cls.r = subprocess.run(['sh', os.path.join(cls.kit, 'make-image.sh'), UPT, cls.out], capture_output=True, text=True)
        cls.stock = os.path.join(cls.t, 'stock')
        subprocess.run([sys.executable, os.path.join(ROOT, 'tools', 'unupt.py'), UPT, cls.stock], check=True,
                       stdout=subprocess.DEVNULL)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.t, ignore_errors=True)

    def test_image_as_the_developer_build(self):
        self.assertEqual(self.r.returncode, 0, self.r.stderr)
        dev = os.path.join(self.t, 'dev')
        mkupt.build(os.path.join(self.stock, 'rootfs.squashfs'), dev, PLAYER, os.path.join(self.stock, 'xImage'))
        sq = os.path.join(self.t, 'made.squashfs')
        subprocess.run([sys.executable, os.path.join(ROOT, 'tools', 'unupt.py'), os.path.join(self.out, 'rs2ii.upt'),
                        os.path.join(self.t, 'made-imgs')], check=True, stdout=subprocess.DEVNULL)
        shutil.copyfile(os.path.join(self.t, 'made-imgs', 'rootfs.squashfs'), sq)
        a = tree(sq, os.path.join(self.t, 'ta'))
        b = tree(os.path.join(dev, 'nand-rootfs.squashfs'), os.path.join(self.t, 'tb'))
        self.assertEqual(sorted(set(a) ^ set(b)), [])
        self.assertEqual({k: (a[k], b[k]) for k in a if a[k] != b[k]}, {})      # same files, owners, modes, bytes
        self.assertEqual(md5(os.path.join(self.t, 'made-imgs', 'xImage')), md5(os.path.join(self.stock, 'xImage')))

    def test_player_update_folder(self):
        u = os.path.join(self.out, 'cfw', 'update')
        with open(os.path.join(u, 'rs2player.md5')) as f: self.assertEqual(f.read().strip(), md5(PLAYER))
        self.assertEqual(md5(os.path.join(u, 'rs2player')), md5(PLAYER))
        self.assertEqual(md5(os.path.join(u, 'lang.tsv')), md5(LANG))         # stock's translations, from the file

    def test_no_hiby_file_in_the_kit(self):
        stock = os.path.join(self.t, 'stock-root')
        hiby = {v[3] for v in tree(os.path.join(self.stock, 'rootfs.squashfs'), stock).values() if v[3]}
        hiby |= {md5(os.path.join(self.stock, 'xImage'))}
        with tarfile.open(self.tgz) as z:
            names = [m.name for m in z.getmembers() if m.isfile()]
            sums = {m.name: hashlib.md5(z.extractfile(m).read()).hexdigest() for m in z.getmembers() if m.isfile()}
        self.assertEqual([n for n in names if sums[n] in hiby], [])
        self.assertEqual([n for n in names if n.endswith('lang.tsv') or n.endswith('.upt')], [])

    def test_refuses_a_missing_file(self):
        r = subprocess.run(['sh', os.path.join(self.kit, 'make-image.sh'), os.path.join(self.t, 'nope.upt')],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 66)
        self.assertIn('no such file', r.stderr)

    def test_stops_at_a_damaged_file(self):
        # run as "sh make-image.sh": the shebang's -e does not apply, the script's own set -e must
        bad = os.path.join(self.t, 'bad.upt'); out = os.path.join(self.t, 'bad-out')
        with open(bad, 'wb') as f: f.write(os.urandom(4096))
        r = subprocess.run(['sh', os.path.join(self.kit, 'make-image.sh'), bad, out], capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn('done:', r.stdout)
        self.assertFalse(os.path.exists(os.path.join(out, 'rs2ii.upt')))

    def test_card_tool_in_the_kit(self):
        self.assertTrue(os.access(os.path.join(self.kit, 'to-card.sh'), os.X_OK))
        self.assertIn('GNU GENERAL PUBLIC LICENSE', open(os.path.join(self.kit, 'LICENSE')).read())


CARD_SH = os.path.join(ROOT, 'release', 'to-card.sh')
SHM = '/dev/shm'                                    # a mount point in Docker: stands in for the card's root


@unittest.skipUnless(os.path.ismount(SHM) and os.access(SHM, os.W_OK), 'needs a writable /dev/shm mount')
class Card(unittest.TestCase):
    """to-card.sh: the image onto the card's root through a .part name, read back, ejected"""
    def setUp(self):
        self.t = tempfile.mkdtemp()
        self.img = os.path.join(self.t, 'made.upt')
        with open(self.img, 'wb') as f: f.write(os.urandom(300000))
        self.card = tempfile.mkdtemp(dir=SHM)
        self.bound = subprocess.run(['mount', '--bind', self.card, self.card], capture_output=True).returncode == 0
        if not self.bound: os.rmdir(self.card); self.card = SHM
        self.on_card = os.path.join(self.card, 'rs2ii.upt')
        if os.path.exists(self.on_card): os.remove(self.on_card)
        self.stubs = os.path.join(self.t, 'bin'); os.mkdir(self.stubs)

    def tearDown(self):
        if self.bound: subprocess.run(['umount', self.card])
        for n in ('rs2ii.upt', 'rs2ii.upt.part', '._rs2ii.upt'):
            if os.path.exists(os.path.join(self.card, n)): os.remove(os.path.join(self.card, n))
        if self.card != SHM: os.rmdir(self.card)
        shutil.rmtree(self.t)

    def stub(self, name, body):
        p = os.path.join(self.stubs, name)
        with open(p, 'w') as f: f.write('#!/bin/sh\n' + body + '\n')
        os.chmod(p, 0o755)

    def run_card(self, *a, card=None):
        env = dict(os.environ, PATH=self.stubs + ':' + os.environ['PATH'])
        return subprocess.run(['sh', CARD_SH, card or self.card, *a], capture_output=True, text=True, env=env)

    def test_card_gets_the_image_checked(self):
        with open(self.on_card, 'w') as f: f.write('an older image')
        with open(os.path.join(self.card, '._rs2ii.upt'), 'w') as f: f.write('Mac metadata')   # macOS writes one
        r = self.run_card(self.img)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(md5(self.on_card), md5(self.img))
        self.assertIn('checked (' + md5(self.img) + ')', r.stdout)
        self.assertEqual(sorted(os.listdir(self.card)), ['rs2ii.upt'])     # no .part left

    def test_card_refuses_what_is_not_a_card_root(self):
        sub = os.path.join(self.card, 'sub'); os.mkdir(sub)
        try:
            for where in (sub, self.t):                  # a folder on the card; a folder on the computer's disk
                r = self.run_card(self.img, card=where)
                self.assertEqual(r.returncode, 73, r.stderr)
                self.assertIn('not a mounted card', r.stderr)
                self.assertFalse(os.path.exists(os.path.join(where, 'rs2ii.upt')))
        finally:
            os.rmdir(sub)
        r = self.run_card(os.path.join(self.t, 'nope.upt'))
        self.assertEqual(r.returncode, 66)

    def test_card_failed_copy_keeps_the_old_image(self):
        with open(self.on_card, 'w') as f: f.write('an older image')
        self.stub('cat', 'head -c 1000 "$1"; exit 1')    # the card fills up / is pulled mid-copy
        r = self.run_card(self.img)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(open(self.on_card, 'rb').read(), b'an older image')
        self.assertEqual(sorted(os.listdir(self.card)), ['rs2ii.upt'])

    def test_card_bad_read_back_is_an_error(self):
        n = os.path.join(self.t, 'n')
        self.stub('md5sum', f'if [ -e {n} ]; then echo 00 "$1"; else touch {n}; exec /usr/bin/md5sum "$@"; fi')
        r = self.run_card(self.img)
        self.assertEqual(r.returncode, 74)
        self.assertIn('differs', r.stderr)
        self.assertNotIn('ejected', r.stdout)

    def test_card_mac_reads_back_after_a_remount_then_ejects(self):
        log = os.path.join(self.t, 'log')
        self.stub('diskutil', f'echo "$*" >> {log}')
        r = self.run_card(self.img)
        self.assertEqual(r.returncode, 0, r.stderr)
        dev = subprocess.run(['df', '-P', self.card], capture_output=True, text=True).stdout.split('\n')[1].split()[0]
        self.assertEqual(open(log).read().split('\n')[:3], [f'unmount {self.card}', f'mount {dev}', f'eject {self.card}'])
        self.assertIn('card ejected', r.stdout)


if __name__ == '__main__':
    unittest.main()
