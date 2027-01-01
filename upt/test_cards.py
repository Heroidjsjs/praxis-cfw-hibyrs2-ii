"""Two microSD slots, CFW side: which card becomes TF1 / TF2, hot-plug, USB disks, the USB guard, the start script.
A card's slot is its SD controller, as stock hiby_player decides it (/sys/class/block/mmcblkN -> md_ingenic,mmc.1 = TF1,
mmc.0 = TF2 on the RS2 II); the kernel's mmcblk number is probe order and says nothing (a lone card is mmcblk0).
Scenarios: TF1 only · TF2 only · TF1 + TF2 of different sizes (FAT32 64 MB + exFAT 160 MB) · TF1 + TF2 of the same
size (byte-identical clones: same size, serial, label, image) · each with either mmcblk numbering · TF2 in / out.
The CFW boots from internal flash; /etc/sdboot/cards mounts every card. Cards are real FAT32 / exFAT images read by
the real cardctl.sh under busybox ash; mount, umount, chroot, reboot are stubs (mount copies the card's fixture tree, picked by device). Every test checks no card image changed by a byte.

run: python3 -m unittest test_cards -v      needs: busybox, mkfs.vfat, mkfs.exfat
"""
import hashlib, os, shutil, subprocess, sys, tempfile, time, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
CARDS = os.path.join(HERE, 'sdboot-cards')
USBDAC = os.path.join(HERE, 'sdboot-usbdac')
USBDRIVE = os.path.join(HERE, 'sdboot-usbdrive')
START = os.path.join(HERE, 'sdboot-start-player')
GUARD = os.path.join(HERE, 'usb_storage_guard.sh')
CARDCTL = os.path.join(os.path.dirname(HERE), 'cardctl.sh')
BB = shutil.which('busybox')

MOUNT = r'''import os, shutil, sys
a = sys.argv[1:]; E = os.environ
open(E['STUB_LOG'], 'a').write('mount ' + ' '.join(a) + '\n')
t = a[a.index('-t') + 1] if '-t' in a else None
o = a[a.index('-o') + 1] if '-o' in a else ''
src, dst = a[-2], a[-1]
trees = dict(x.split('=', 1) for x in E['STUB_TREES'].split(';') if x)
if t in ('vfat', 'exfat'): shutil.copytree(trees[src], dst, dirs_exist_ok=True)
if t == 'squashfs': shutil.copytree(E['STUB_IMG'], dst, dirs_exist_ok=True)
def once(k):                                       # a one-shot fault: the next configfs mount only
    f = E.get(k); return bool(f) and os.path.exists(f) and not os.remove(f)
if t == 'configfs':                                # what the kernel shows in a fresh configfs
    if once('STUB_NO_CONFIGFS'): sys.exit(32)
    os.makedirs(dst + '/usb_gadget', exist_ok=True)
    if once('STUB_UDC_REFUSE'): os.makedirs(dst + '/usb_gadget/rs2drive/UDC')   # the UDC write fails
open(E['CARDCTL_MOUNTS'], 'a').write(f'{src} {dst} {t or "bind"} {o} 0 0\n')'''
UMOUNT = r'''import os, sys
E = os.environ; d = sys.argv[-1]
open(E['STUB_LOG'], 'a').write('umount ' + ' '.join(sys.argv[1:]) + '\n')
rows = open(E['CARDCTL_MOUNTS']).read().splitlines()
if not any(r.split()[1] == d for r in rows): sys.exit(32)
if d in E.get('STUB_BUSY', '').split(','): sys.exit(1)        # a file open on it
open(E['CARDCTL_MOUNTS'], 'w').write(''.join(r + '\n' for r in rows if r.split()[1] != d))
import shutil
for x in os.listdir(d):                            # the mount point is empty again, as after a real umount
    q = os.path.join(d, x); shutil.rmtree(q) if os.path.isdir(q) and not os.path.islink(q) else os.remove(q)'''
SIMPLE = {'chroot': 'echo "chroot $*" >> "$STUB_LOG"', 'reboot': 'echo reboot >> "$STUB_LOG"', 'sync': ':',
          'ms': 'echo "ms $*" >> "$STUB_LOG"', 'real': 'echo "real $*" >> "$STUB_LOG"'}


def sha(p):
    return hashlib.sha256(open(p, 'rb').read()).hexdigest()


@unittest.skipUnless(BB and shutil.which('mkfs.vfat') and shutil.which('mkfs.exfat'), 'needs busybox, mkfs.vfat, mkfs.exfat')
class T(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory(); t = self.t = self._t.name
        stub = os.path.join(t, 'stub'); os.mkdir(stub)
        for n, body in (('mount', MOUNT), ('umount', UMOUNT)):
            p = os.path.join(stub, n); open(p, 'w').write('#!' + sys.executable + '\n' + body); os.chmod(p, 0o755)
        for n, body in SIMPLE.items():
            p = os.path.join(stub, n); open(p, 'w').write('#!/bin/sh\n' + body + '\n'); os.chmod(p, 0o755)
        bb = os.path.join(t, 'bb'); os.mkdir(bb)
        subprocess.run([BB, '--install', '-s', bb], check=True)
        for n in ('mount', 'umount', 'chroot', 'reboot', 'sync'):
            os.remove(os.path.join(bb, n))
        cc = os.path.join(stub, 'cardctl'); open(cc, 'w').write(f'#!{BB} sh\nexec {BB} sh {CARDCTL} "$@"\n')
        os.chmod(cc, 0o755)
        self.dev = os.path.join(t, 'dev'); os.mkdir(self.dev)
        self.sys = os.path.join(t, 'sysblk'); os.mkdir(self.sys)
        self.tf1, self.tf2 = t + '/data/mnt/sd_0', t + '/data/mnt/sd_1'
        self.root, self.state = t + '/sdroot', t + '/data/sdboot'
        self.log, self.mounts = t + '/log', t + '/mounts'
        open(self.mounts, 'w').close()
        self.imgtree = t + '/imgtree'; os.makedirs(self.imgtree + '/etc/sdboot')
        open(self.imgtree + '/etc/sdboot/start', 'w').write('#!/bin/sh\n'); os.chmod(self.imgtree + '/etc/sdboot/start', 0o755)
        self.trees, self.cards = {}, []
        self.env = dict(os.environ, PATH=f'{stub}:{bb}', STUB_LOG=self.log, STUB_IMG=self.imgtree,
                        CARDCTL_MOUNTS=self.mounts, CARDCTL_MS=stub + '/ms', USB_STORAGE_REAL=stub + '/real',
                        CARDCTL_SYS=self.sys, CARDCTL_DEV=self.dev, SDBOOT_STATE=self.state, CARDS_CARDCTL=cc, CARDS_TF1=self.tf1, CARDS_TF2=self.tf2,
                        CFW_FLAG=t + '/rs2cfw', USBDRIVE_STATE=t + '/rs2usbdrive',
                        CARDS_UDISK=t + '/data/mnt/udisk_0')
        self.udisk = t + '/data/mnt/udisk_0'
        r = subprocess.run([BB, 'sh', '-c', 'command -v mount'], env=self.env, capture_output=True, text=True)
        if r.stdout.strip() != stub + '/mount':
            self._t.cleanup()
            self.skipTest('this busybox runs built-in applets before PATH; stubs cannot intercept mount')

    def tearDown(self):
        for p, h in self.cards:
            self.assertEqual(sha(p), h, f'{p}: card image modified')
        self._t.cleanup()

    # --- fixtures
    def card(self, disk, slot, kind='fat32', mb=64, image=None, music='Album', part=True):
        """a card in a slot ('TF1'/'TF2') named /dev/<disk> by the kernel: sysfs link through the slot's controller,
        the filesystem image at dev/<disk>p1 (dev/<disk> with part=False); its files in a fixture tree"""
        self.insert(disk, slot)
        p = os.path.join(self.dev, disk + ('p1' if part else ''))
        with open(p, 'wb') as f: f.truncate(mb << 20)
        cmd = ['mkfs.vfat', '-F', '32', '-i', '1234ABCD', '-n', 'MUSIC', p] if kind == 'fat32' else ['mkfs.exfat', p]
        subprocess.run(cmd, check=True, capture_output=True)
        tree = os.path.join(self.t, 'tree-' + os.path.basename(p)); os.makedirs(tree + '/' + music)
        open(tree + f'/{music}/01.flac', 'wb').write(b'fLaC' + os.path.basename(p).encode())
        if image is not None:
            os.makedirs(tree + '/cfw')
            open(tree + '/cfw/rootfs.sqsh', 'wb').write(image)
            open(tree + '/cfw/rootfs.sqsh.md5', 'w').write(f'{hashlib.md5(image).hexdigest()}  rootfs.sqsh\n')
        self.trees[p] = tree
        return p

    def insert(self, disk, slot):
        host = {'TF1': 'md_ingenic,mmc.1', 'TF2': 'md_ingenic,mmc.0'}[slot]
        os.symlink(f'../../devices/platform/ahb2/13450000.msc/{host}/mmc_host/mmc{disk[-1]}/mmc{disk[-1]}:e624/block/{disk}',
                   os.path.join(self.sys, disk))

    def pull(self, disk):                          # card out: sysfs and device nodes go away
        os.remove(os.path.join(self.sys, disk))
        for n in (disk, disk + 'p1'):
            if os.path.exists(os.path.join(self.dev, n)):
                os.rename(os.path.join(self.dev, n), os.path.join(self.t, 'pulled-' + n))

    def clone(self, src, disk, slot):              # byte-identical card: same size, serial, label, files
        self.insert(disk, slot)
        p = os.path.join(self.dev, disk + 'p1')
        shutil.copyfile(src, p)
        self.trees[p] = self.trees[src]
        return p

    def seal(self):
        self.cards = [(p, sha(p)) for p in self.trees]
        self.env['STUB_TREES'] = ';'.join(f'{k}={v}' for k, v in self.trees.items())

    # --- runs
    def boot(self):
        """the CFW's boot-time card step (start runs /etc/sdboot/cards): TF1, TF2, USB disks"""
        return self.cards_step()

    def cards_step(self):
        self.seal()
        q = subprocess.run([BB, 'sh', CARDS], env=self.env, capture_output=True, text=True, timeout=60)
        return q.returncode, q.stdout + q.stderr

    def at(self, mnt):                             # device mounted at mnt, '' if none
        rows = [r.split() for r in open(self.mounts).read().splitlines()]
        return next((r[0] for r in rows if r[1] == mnt), '')

    def opts(self, mnt):
        rows = [r.split() for r in open(self.mounts).read().splitlines()]
        return next((r[2], r[3].split(',')) for r in rows if r[1] == mnt)

    def calls(self):
        return open(self.log).read().splitlines() if os.path.exists(self.log) else []

    def card_mounts(self):                         # every card device mounted, with how often
        rows = [r.split() for r in open(self.mounts).read().splitlines()]
        devs = [r[0] for r in rows if r[2] in ('vfat', 'exfat')]
        return {d: devs.count(d) for d in devs}

    def usb_disk(self, disk, parts=(('fat32', 64),), host='jz-dwc2/dwc2/usb1/1-1/1-1:1.0/host0/target0:0:0/0:0:0:0'):
        """a USB disk (OTG) the kernel calls /dev/<disk>: sysfs under the OTG controller's host bus, one entry per
        partition (sdX1...), each with a filesystem image (kind None: no filesystem); parts=() -> no partition table"""
        base = f'../../devices/platform/{host}/block/{disk}'
        os.symlink(base, os.path.join(self.sys, disk))
        vols = []
        for i, (kind, mb) in enumerate(parts or ((None, 0),), 1):
            n = disk + (str(i) if parts else '')
            if parts: os.symlink(f'{base}/{n}', os.path.join(self.sys, n))
            p = os.path.join(self.dev, n)
            kind, mb = (kind, mb) if parts else ('fat32', 64)
            with open(p, 'wb') as f: f.truncate((mb or 8) << 20)
            if kind:
                cmd = ['mkfs.vfat', '-F', '32', '-n', 'USB', p] if kind == 'fat32' else ['mkfs.exfat', p]
                subprocess.run(cmd, check=True, capture_output=True)
            tree = os.path.join(self.t, 'tree-' + n); os.makedirs(tree + '/Music')
            open(tree + '/Music/' + n + '.flac', 'wb').write(b'fLaC')
            self.trees[p] = tree
            vols.append(p)
        return vols

    def usb_pull(self, disk):
        for n in os.listdir(self.sys):
            if n.startswith(disk): os.remove(os.path.join(self.sys, n))
        for n in os.listdir(self.dev):
            if n.startswith(disk): os.rename(os.path.join(self.dev, n), os.path.join(self.t, 'pulled-' + n))
        self.trees = {k: v for k, v in self.trees.items() if os.path.exists(k)}; self.cards = []

    def udisks(self):                              # {disk_N: device} mounted under udisk_0
        rows = [r.split() for r in open(self.mounts).read().splitlines()]
        return {r[1][len(self.udisk) + 1:]: r[0] for r in rows if r[1].startswith(self.udisk + '/')}

    def udisk_dirs(self):
        return sorted(os.listdir(self.udisk)) if os.path.isdir(self.udisk) else []

    # --- USB disks (OTG), as stock: /data/mnt/udisk_0/disk_N, N the first free 1..12
    def test_usb_disk_partitions_each_mounted(self):
        tf1 = self.card('mmcblk0', 'TF1')
        a1, a2 = self.usb_disk('sda', (('fat32', 64), ('exfat', 96)))
        rc, out = self.boot()
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.udisks(), {'disk_1': a1, 'disk_2': a2}, out)
        self.assertEqual(self.opts(self.udisk + '/disk_2')[0], 'exfat')
        self.assertEqual(self.at(self.tf1), tf1)
        self.assertIn(f'USB {a1} at {self.udisk}/disk_1 (rw)', out)
        rc, out = self.cards_step()                                          # run again: nothing mounted twice
        self.assertEqual(self.card_mounts(), {tf1: 1, a1: 1, a2: 1})

    def test_usb_disk_without_partition_table(self):
        self.card('mmcblk0', 'TF1')
        (a,) = self.usb_disk('sda', ())
        self.assertEqual(self.boot()[0], 0)
        self.assertEqual(self.udisks(), {'disk_1': a})
        self.assertTrue(a.endswith('/sda'))

    def test_usb_disk_pulled_is_detached_and_its_folders_go(self):
        self.card('mmcblk0', 'TF1')
        self.usb_disk('sda', (('fat32', 64), ('fat32', 64)))
        self.assertEqual(self.boot()[0], 0)
        self.usb_pull('sda')
        rc, out = self.cards_step()
        self.assertEqual(self.udisks(), {}, out)
        self.assertIn(f'umount -l {self.udisk}/disk_1', self.calls())        # the disk is gone: lazy, no flush
        self.assertEqual(self.udisk_dirs(), [])                               # Files/library see no USB root
        self.assertIn('out', out)

    def test_usb_second_disk_takes_the_first_free_place(self):
        self.card('mmcblk0', 'TF1')
        (a,) = self.usb_disk('sda')
        self.assertEqual(self.boot()[0], 0)
        (b,) = self.usb_disk('sdb')
        self.cards_step()
        self.assertEqual(self.udisks(), {'disk_1': a, 'disk_2': b})
        self.usb_pull('sda')
        self.cards_step()
        self.assertEqual(self.udisks(), {'disk_2': b})                        # sdb keeps its place
        (c,) = self.usb_disk('sdc', (('exfat', 96),))
        self.cards_step()
        self.assertEqual(self.udisks(), {'disk_1': c, 'disk_2': b})

    def test_usb_disk_back_after_a_pull_takes_its_place_again(self):
        (a,) = self.usb_disk('sda')
        self.cards_step()
        self.usb_pull('sda')
        self.cards_step()
        (b,) = self.usb_disk('sdb')                                          # same disk, the kernel's next name
        out = self.cards_step()
        self.assertEqual(self.udisks(), {'disk_1': b}, out)
        self.assertEqual(self.udisk_dirs(), ['disk_1'])

    def test_usb_twelve_volumes_at_most(self):
        vols = self.usb_disk('sda', tuple(('fat32', 40) for _ in range(13)))
        out = self.cards_step()
        self.assertEqual(sorted(self.udisks(), key=lambda k: int(k[5:])), [f'disk_{k}' for k in range(1, 13)], out)
        self.assertEqual([self.udisks()[f'disk_{k}'] for k in range(1, 13)], vols[:12])   # in partition order
        self.assertNotIn(vols[12], self.udisks().values())                   # the 13th stays out, as stock's 1..12
        self.assertEqual(len(self.udisk_dirs()), 12)

    def test_usb_volume_without_filesystem_leaves_nothing(self):
        self.card('mmcblk0', 'TF1')
        a1, a2, a3 = self.usb_disk('sda', ((None, 8), ('fat32', 64), (None, 8)))
        rc, out = self.boot()
        self.assertEqual(self.udisks(), {'disk_1': a2}, out)
        self.assertIn(f'USB {a1} not mounted (cardctl exit 3)', out)
        self.assertIn(f'USB {a3} not mounted (cardctl exit 3)', out)
        self.assertEqual(self.udisk_dirs(), ['disk_1'])                       # no empty mount point left behind

    def test_sd_disk_not_on_the_otg_bus_is_ignored(self):
        self.card('mmcblk0', 'TF1')
        self.usb_disk('sda', host='ahb0/other/host1/target1:0:0/1:0:0:0')
        rc, out = self.boot()
        self.assertEqual(self.udisks(), {}, out)
        self.assertEqual(self.udisk_dirs(), [])

    def test_usb_and_tf2_together(self):
        tf1 = self.card('mmcblk0', 'TF1')
        tf2 = self.card('mmcblk1', 'TF2', 'exfat', 96)
        (a,) = self.usb_disk('sda')
        self.assertEqual(self.boot()[0], 0)
        self.assertEqual(self.card_mounts(), {tf1: 1, tf2: 1, a: 1})
        self.usb_pull('sda')
        self.cards_step()
        self.assertEqual((self.at(self.tf2), self.udisks()), (tf2, {}))       # TF2 untouched by the USB change

    # --- USB DAC mode switch: stock gadget scripts (stubs log the calls)
    def usbdac(self, arg, uac_rc=0, *more):
        for n, rc in (('adb', 0), ('uac', uac_rc)):
            p = f'{self.t}/{n}'; open(p, 'w').write(f'#!/bin/sh\necho "{n} $*" >> "$STUB_LOG"\nexit {rc}\n'); os.chmod(p, 0o755)
        native, self.fb = self.t + '/dsd_native_enable', self.t + '/dynamic_feedback'
        for f in (native, self.fb):
            if os.path.exists(f): os.remove(f)
        r = subprocess.run([BB, 'sh', USBDAC, arg, *more], env=dict(self.env, USBDAC_ADB=self.t + '/adb', USBDAC_UAC=self.t + '/uac',
                           USBDAC_NATIVE=native, USBDAC_FEEDBACK=self.fb), capture_output=True, text=True, timeout=30)
        return r.returncode, self.calls(), open(native).read() if os.path.exists(native) else None

    def test_usbdac_on_swaps_adb_for_the_stock_uac_gadget(self):
        rc, calls, native = self.usbdac('on')
        self.assertEqual(rc, 0)
        self.assertEqual(calls, ['adb stop', 'uac -v 0x32BB -p 0x0004 -m HiBy -n RS2II start'])
        self.assertIsNone(native)                                             # native DSD: kernel default (on), as stock
        self.assertFalse(os.path.exists(self.fb))                             # feedback: never written, as stock

    def test_usbdac_off_brings_adb_back(self):
        rc, calls, _ = self.usbdac('off')
        self.assertEqual((rc, calls), (0, ['uac -v 0x32BB -p 0x0004 -m HiBy -n RS2II stop', 'adb start']))

    def test_usbdac_failed_start_restores_adb(self):
        rc, calls, native = self.usbdac('on', uac_rc=1)
        self.assertEqual(rc, 1)
        self.assertEqual(calls[-1], 'adb start')
        self.assertIsNone(native)
        self.assertFalse(os.path.exists(self.fb))

    def test_usbdac_usage(self):
        self.assertEqual(self.usbdac('x')[0], 64)

    # --- USB drive (stock "USB device mode: Storage"): cards unmounted, then the whole card to the computer
    # Fake stock /etc/init.d/adb/S440adb, as on the device: stop unbinds adb_demo and unmounts configfs; start refuses
    # while configfs is mounted, else mounts it and makes adb_demo.
    ADB = """#!/bin/sh
case $1 in
stop)  echo "adb stop" >> "$STUB_LOG"; [ -d "$CFS/usb_gadget/adb_demo" ] || exit 1
       rm -rf "$CFS/usb_gadget/adb_demo"; umount "$CFS" ;;
start) [ -d "$CFS/usb_gadget" ] && { echo "adb start refused: configfs mounted" >> "$STUB_LOG"; exit 1; }
       echo "adb start" >> "$STUB_LOG"; mount -t configfs none "$CFS"; mkdir "$CFS/usb_gadget/adb_demo" ;;
esac
"""

    def usbdrive(self, arg, busy='', udc_ok=True, configfs=True):
        self.cfs, udcs = self.t + '/config', self.t + '/udc'
        self.g = self.cfs + '/usb_gadget/rs2drive'
        os.makedirs(udcs + '/13500000.otg_new', exist_ok=True)
        self.sc = udcs + '/13500000.otg_new/soft_connect'
        open(self.sc, 'w').write('x\n')
        if not os.path.isdir(self.cfs):                # booted: adb running, configfs mounted
            os.makedirs(self.cfs + '/usb_gadget/adb_demo')
            open(self.mounts, 'a').write(f'none {self.cfs} configfs rw 0 0\n')
        p = f'{self.t}/adb'; open(p, 'w').write(self.ADB); os.chmod(p, 0o755)
        self.seal()
        e = dict(self.env, USBDRIVE_ADB=p, USBDRIVE_CARDCTL=self.env['CARDS_CARDCTL'], USBDRIVE_CONFIGFS=self.cfs,
                 USBDRIVE_UDC_DIR=udcs, STUB_BUSY=busy, CFS=self.cfs)
        for k, on in (('STUB_UDC_REFUSE', not udc_ok), ('STUB_NO_CONFIGFS', not configfs)):
            e[k] = f'{self.t}/{k}'
            if on: open(e[k], 'w').close()
        r = subprocess.run([BB, 'sh', USBDRIVE, arg], env=e, capture_output=True, text=True, timeout=60)
        return r.returncode, r.stdout + r.stderr

    def configfs(self):                               # mounted?
        return any(r.split()[1:3] == [self.cfs, 'configfs'] for r in open(self.mounts).read().splitlines())

    def adb_back(self):                               # adb came back: started, not refused, its gadget there
        c = [x for x in self.calls() if x.startswith('adb')]
        return c[-1] == 'adb start' and 'adb start refused: configfs mounted' not in c and \
            os.path.isdir(self.cfs + '/usb_gadget/adb_demo') and not os.path.exists(self.g)

    def luns(self):                                   # {mass_storage.N: backing file} linked into the config
        c = self.g + '/configs/c.1'
        return {n: open(f'{self.g}/functions/{n}/lun.0/file').read().strip()
                for n in (sorted(os.listdir(c)) if os.path.isdir(c) else []) if n.startswith('mass_storage.')}

    def udc(self):
        p = self.g + '/UDC'
        return open(p).read().strip() if os.path.isfile(p) else None

    def whole(self, disk):                            # the card's whole-disk node (/dev/mmcblkN)
        p = os.path.join(self.dev, disk); open(p, 'w').close(); return p

    def test_usbdrive_two_cards_unmounted_then_whole_cards_exported(self):
        tf1 = self.card('mmcblk1', 'TF1'); tf2 = self.card('mmcblk0', 'TF2', 'exfat', 96)
        d1, d2 = self.whole('mmcblk1'), self.whole('mmcblk0')
        self.boot(); open(self.log, 'w').close()
        rc, out = self.usbdrive('on')
        self.assertEqual(rc, 0, out)
        self.assertEqual((self.at(self.tf1), self.at(self.tf2)), ('', ''))       # nothing mounted here any more
        c = self.calls()
        self.assertEqual([x for x in c if x.startswith(('umount', 'adb', 'mount -t configfs'))],
                         [f'umount {self.tf1}', f'umount {self.tf2}', 'adb stop', f'umount {self.cfs}',
                          f'mount -t configfs none {self.cfs}'])   # cards out before adb; configfs back after
        self.assertTrue(self.configfs())
        self.assertEqual(self.luns(), {'mass_storage.0': d1, 'mass_storage.1': d2})  # TF1 first, whole cards
        self.assertEqual(self.udc(), '13500000.otg_new')
        self.assertEqual(open(self.sc).read(), 'connect\n')                    # pull-up cycled: the host enumerates
        f0 = self.g + '/functions/mass_storage.0/lun.0/'
        self.assertEqual((open(f0 + 'removable').read(), open(f0 + 'ro').read()), ('1\n', '0\n'))
        self.assertEqual(open(self.g + '/idVendor').read(), '0x32BB\n')
        self.assertIn(f'TF1 {d1} on the computer', out)
        rc, out = self.cards_step()                                            # hot-plug / boot step: hands off
        self.assertIn('nothing mounted', out)
        self.assertEqual((self.at(self.tf1), self.at(self.tf2)), ('', ''))
        self.assertEqual(self.usbdrive('on')[0], 6)                            # already on

    def test_usbdrive_off_mounts_the_cards_back_and_adb_returns(self):
        tf1 = self.card('mmcblk0', 'TF1'); tf2 = self.card('mmcblk1', 'TF2')
        self.whole('mmcblk0'); self.whole('mmcblk1')
        self.boot()
        self.assertEqual(self.usbdrive('on')[0], 0)
        open(self.log, 'w').close()
        rc, out = self.usbdrive('off')
        self.assertEqual(rc, 0, out)
        self.assertEqual((self.at(self.tf1), self.at(self.tf2)), (tf1, tf2))     # each back in its slot's place
        self.assertTrue(self.adb_back(), self.calls())                          # gadget gone, configfs was unmounted
        self.assertFalse(os.path.exists(self.t + '/rs2usbdrive'))
        self.assertIn(f'TF1 {tf1} at {self.tf1} (rw)', out)
        self.assertEqual(self.usbdrive('off'), (0, 'usbdrive: not on\n'))     # twice: nothing

    def test_usbdrive_busy_card_puts_the_others_back_exports_nothing(self):
        tf1 = self.card('mmcblk0', 'TF1'); tf2 = self.card('mmcblk1', 'TF2')
        self.boot(); open(self.log, 'w').close()
        rc, out = self.usbdrive('on', busy=self.tf2)
        self.assertEqual(rc, 4, out)
        self.assertEqual((self.at(self.tf1), self.at(self.tf2)), (tf1, tf2))     # TF1 mounted again, TF2 never left
        self.assertNotIn('adb stop', self.calls())                             # adb untouched
        self.assertEqual((self.udc(), self.luns()), (None, {}))
        self.assertTrue(self.configfs())                                       # adb untouched, configfs too
        self.assertFalse(os.path.exists(self.t + '/rs2usbdrive'))

    def test_usbdrive_one_card_partitionless(self):
        tf2 = self.card('mmcblk0', 'TF2', part=False)                         # whole-disk filesystem, TF2 only
        self.boot()
        rc, out = self.usbdrive('on')
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.luns(), {'mass_storage.0': tf2})
        self.assertEqual(self.usbdrive('off')[0], 0)
        self.assertEqual(self.at(self.tf2), tf2)

    def test_usbdrive_no_card(self):
        rc, out = self.usbdrive('on')
        self.assertEqual(rc, 3)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.udc(), None)

    def test_usbdrive_card_pulled_while_on(self):
        tf1 = self.card('mmcblk0', 'TF1'); tf2 = self.card('mmcblk1', 'TF2')
        self.boot()
        self.assertEqual(self.usbdrive('on')[0], 0)
        self.pull('mmcblk1'); self.trees.pop(tf2); self.cards = [c for c in self.cards if c[0] != tf2]
        rc, out = self.usbdrive('off')
        self.assertEqual(rc, 0, out)
        self.assertEqual((self.at(self.tf1), self.at(self.tf2)), (tf1, ''))
        self.assertIn('TF2 out', out)

    def test_usbdrive_card_left_dirty_by_the_computer_mounts_read_only(self):
        tf1 = self.card('mmcblk0', 'TF1')
        self.boot()
        self.assertEqual(self.usbdrive('on')[0], 0)
        with open(tf1, 'r+b') as f:                                            # the computer's FAT32 state flag
            f.seek(65); b = f.read(1)[0]; f.seek(65); f.write(bytes([b | 1]))
        rc, out = self.usbdrive('off')                                         # (usbdrive re-seals the images)
        self.assertEqual(self.opts(self.tf1)[1][0], 'ro', out)
        self.assertIn('ro:dirty', out)

    def test_usbdrive_controller_refuses_everything_back(self):
        tf1 = self.card('mmcblk0', 'TF1')
        self.boot(); open(self.log, 'w').close()
        rc, out = self.usbdrive('on', udc_ok=False)
        self.assertEqual(rc, 5, out)
        self.assertEqual(self.at(self.tf1), tf1)
        self.assertTrue(self.adb_back(), self.calls())
        self.assertFalse(os.path.exists(self.t + '/rs2usbdrive'))

    def test_usbdrive_no_configfs_everything_back(self):
        # seen on the device: adb stop unmounted configfs and nothing remounted it; here the mount itself fails
        tf1 = self.card('mmcblk0', 'TF1')
        self.boot(); open(self.log, 'w').close()
        rc, out = self.usbdrive('on', configfs=False)
        self.assertEqual(rc, 5, out)
        self.assertIn('no configfs gadget', out)
        self.assertEqual(self.at(self.tf1), tf1)
        self.assertTrue(self.adb_back(), self.calls())
        self.assertFalse(os.path.exists(self.t + '/rs2usbdrive'))

    def test_usbdrive_usage(self):
        self.assertEqual(self.usbdrive('x')[0], 64)

    # --- TF1 only
    def test_tf1_only_boots_and_no_tf2(self):
        for disk in ('mmcblk0', 'mmcblk1'):                                   # any number the kernel gives it
            self.setUp_again() if disk == 'mmcblk1' else None
            tf1 = self.card(disk, 'TF1')
            rc, out = self.boot()
            self.assertEqual(rc, 0, out)
            self.assertEqual(self.at(self.tf1), tf1)
            self.assertEqual(self.at(self.tf2), '')                          # nothing to mount, nothing invented
            self.assertIn('no card in TF2', out)

    def setUp_again(self):
        self.tearDown(); self.setUp()

    def test_tf1_misread_at_power_on_then_reseated(self):
        # the kernel's power-on misread ("SD032 30.6 MiB", no partition table): not mounted, the CFW runs on;
        # a re-seat brings the real card and the next step (rs2player runs it on the block-device change) mounts it
        self.insert('mmcblk0', 'TF1')
        blank = os.path.join(self.dev, 'mmcblk0'); open(blank, 'wb').write(b'\xff' * (1 << 20))
        self.trees[blank] = self.t
        rc, out = self.boot()
        self.assertEqual((rc, self.at(self.tf1)), (0, ''), out)
        self.assertIn('TF1 ' + blank + ' not mounted (cardctl exit 3)', out)
        os.remove(os.path.join(self.sys, 'mmcblk0')); del self.trees[blank]; self.cards = []
        os.rename(blank, self.t + '/pulled-blank')
        tf1 = self.card('mmcblk0', 'TF1', 'exfat', 96)
        rc, out = self.cards_step()
        self.assertEqual(self.at(self.tf1), tf1, out)

    def test_tf1_pulled_is_detached(self):
        self.card('mmcblk0', 'TF1')
        self.assertEqual(self.boot()[0], 0)
        self.pull('mmcblk0')
        self.trees = {k: v for k, v in self.trees.items() if os.path.exists(k)}; self.cards = []
        rc, out = self.cards_step()
        self.assertEqual(self.at(self.tf1), '')
        self.assertIn(f'umount -l {self.tf1}', self.calls())

    # --- TF2 only
    def test_tf2_only_stays_tf2(self):
        for disk in ('mmcblk0', 'mmcblk1'):                                   # a lone card is mmcblk0: still TF2
            self.setUp_again() if disk == 'mmcblk1' else None
            tf2 = self.card(disk, 'TF2', kind='exfat', mb=160)
            rc, out = self.boot()
            self.assertEqual(rc, 0, out)
            self.assertEqual((self.at(self.tf1), self.at(self.tf2)), ('', tf2))
            self.assertIn('no card in TF1', out)

    # --- TF1 + TF2, different sizes
    def test_different_sizes_either_numbering(self):
        for n1, n2 in (('mmcblk0', 'mmcblk1'), ('mmcblk1', 'mmcblk0')):
            self.setUp_again() if n1 == 'mmcblk1' else None
            tf1 = self.card(n1, 'TF1', 'fat32', 64)
            tf2 = self.card(n2, 'TF2', 'exfat', 160)
            rc, out = self.boot()
            self.assertEqual(rc, 0, out)
            self.assertEqual((self.at(self.tf1), self.at(self.tf2)), (tf1, tf2), n1)
            t1, o1 = self.opts(self.tf1); t2, o2 = self.opts(self.tf2)
            self.assertEqual((t1, t2), ('vfat', 'exfat'))
            self.assertIn('tz=UTC', o1); self.assertIn('iocharset=utf8', o2)
            self.assertIn('rw', o1); self.assertIn('rw', o2); self.assertIn('noatime', o2)
            self.assertEqual(self.card_mounts(), {tf1: 1, tf2: 1})
            self.assertIn(f'TF2 {tf2}', out)

    def test_dirty_tf2_is_read_only_tf1_stays_rw(self):
        self.card('mmcblk0', 'TF1', 'fat32', 64)
        tf2 = self.card('mmcblk1', 'TF2', 'fat32', 128)
        with open(tf2, 'r+b') as f: f.seek(65); b = f.read(1)[0]; f.seek(65); f.write(bytes([b | 1]))   # FAT dirty
        rc, out = self.boot()
        self.assertEqual(rc, 0, out)
        self.assertIn('rw', self.opts(self.tf1)[1])
        self.assertIn('ro', self.opts(self.tf2)[1])
        self.assertIn('ro:dirty', out)

    def test_tf2_without_filesystem_is_not_mounted_boot_goes_on(self):
        self.card('mmcblk0', 'TF1')
        self.insert('mmcblk1', 'TF2')
        p = os.path.join(self.dev, 'mmcblk1'); open(p, 'wb').write(b'\0' * (8 << 20))   # blank, no partition
        self.trees[p] = self.t
        rc, out = self.boot()
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.at(self.tf2), '')
        self.assertIn('not mounted (cardctl exit 3)', out)

    def test_tf2_whole_disk_without_partition_table(self):   # FAT straight on the device, no MBR
        self.card('mmcblk0', 'TF1')
        tf2 = self.card('mmcblk1', 'TF2', 'exfat', 96, part=False)
        rc, out = self.boot()
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.at(self.tf2), tf2)

    # --- TF1 + TF2, same size (clones)
    def test_same_size_clones_by_slot_either_numbering(self):
        for n1, n2 in (('mmcblk0', 'mmcblk1'), ('mmcblk1', 'mmcblk0')):
            self.setUp_again() if n1 == 'mmcblk1' else None
            tf1 = self.card(n1, 'TF1', 'fat32', 64)
            tf2 = self.clone(tf1, n2, 'TF2')                                  # same size, serial, label, image
            rc, out = self.boot()
            self.assertEqual(rc, 0, out)
            self.assertEqual((self.at(self.tf1), self.at(self.tf2)), (tf1, tf2), n1)   # by slot, not by number
            self.assertEqual(self.card_mounts(), {tf1: 1, tf2: 1})           # neither refused as "already mounted"

    def test_tf2_step_twice_mounts_once(self):
        tf1 = self.card('mmcblk0', 'TF1')
        tf2 = self.card('mmcblk1', 'TF2', 'exfat', 96)
        self.assertEqual(self.boot()[0], 0)
        rc, out = self.cards_step()
        self.assertEqual(rc, 0)
        self.assertIn('already at', out)
        self.assertEqual(self.card_mounts(), {tf1: 1, tf2: 1})

    # --- TF2 hot-plug (rs2player runs the step when mmc block devices change)
    def test_tf2_inserted_after_boot(self):
        tf1 = self.card('mmcblk0', 'TF1')
        self.assertEqual(self.boot()[0], 0)
        self.assertEqual(self.at(self.tf2), '')
        tf2 = self.card('mmcblk1', 'TF2', 'exfat', 96)
        rc, out = self.cards_step()
        self.assertEqual((rc, self.at(self.tf2)), (0, tf2), out)
        self.assertEqual(self.card_mounts(), {tf1: 1, tf2: 1})

    def test_tf2_pulled_is_detached_and_tf1_untouched(self):
        tf1 = self.card('mmcblk0', 'TF1')
        self.card('mmcblk1', 'TF2', 'exfat', 96)
        self.assertEqual(self.boot()[0], 0)
        self.pull('mmcblk1')
        self.trees = {k: v for k, v in self.trees.items() if os.path.exists(k)}; self.cards = []
        rc, out = self.cards_step()
        self.assertEqual(rc, 0)
        self.assertEqual(self.at(self.tf2), '')
        self.assertIn(f'umount -l {self.tf2}', self.calls())                  # card is gone: lazy, never a flush
        self.assertEqual(self.at(self.tf1), tf1)
        self.assertIn('out', out)

    def test_tf2_reinserted_under_another_number(self):
        tf1 = self.card('mmcblk0', 'TF1')
        self.card('mmcblk1', 'TF2', 'exfat', 96)
        self.assertEqual(self.boot()[0], 0)
        self.pull('mmcblk1')                                                  # out and back in before the step ran
        self.trees = {k: v for k, v in self.trees.items() if os.path.exists(k)}; self.cards = []
        new = self.card('mmcblk2', 'TF2', 'fat32', 64, music='Other')
        rc, out = self.cards_step()
        self.assertEqual(self.at(self.tf2), new, out)
        self.assertEqual(self.card_mounts(), {tf1: 1, new: 1})

    # --- /etc/sdboot/start: init scripts but HiBy's player, the cards, then the player; logs internal only
    def test_start(self):
        tf1 = self.card('mmcblk0', 'TF1')
        tf2 = self.card('mmcblk1', 'TF2', 'exfat', 96)
        self.seal()
        d, initd = self.t + '/etcsdboot', self.t + '/initd'
        os.makedirs(d); os.makedirs(initd)
        shutil.copy(CARDS, d + '/cards'); os.chmod(d + '/cards', 0o755)
        open(f'{d}/run-player', 'w').write('#!/bin/sh\necho run-player >> "$STUB_LOG"\n'); os.chmod(f'{d}/run-player', 0o755)
        up = self.t + '/uptime'; open(up, 'w').write('2.60 2.50\n')
        ends = {'S30dbus': '2.99', 'S50sys_server': '3.05'}                  # each script moves the clock on
        for n in ('S10mdev', 'S21mount_ubifs', 'S30dbus', 'S43wifi_bcm_init_config', 'S50sys_server', 'S92_03_start_music_player'):
            tick = f'echo "{ends[n]} 1" > {up}\n' if n in ends else ''
            open(f'{initd}/{n}', 'w').write(f'#!/bin/sh\necho "{n} $1" >> "$STUB_LOG"\n{tick}'); os.chmod(f'{initd}/{n}', 0o755)
        os.makedirs(self.state)
        flag = self.t + '/disableadb'; open(flag, 'w').close()                # stock's test-mode toggle left it
        subprocess.run([BB, 'sh', START], env=dict(self.env, SDBOOT_DIR=d, SDBOOT_INITD=initd, SDBOOT_ADBON=self.t + '/none',
                                                   SDBOOT_DISABLEADB=flag, SDBOOT_UPTIME=up, BOOT_T='boot.sh 2.54 held 2.58'),
                       timeout=60, check=True)
        for _ in range(50):                                                    # run-player goes to the background
            if 'run-player' in self.calls(): break
            time.sleep(0.1)
        c = self.calls()
        self.assertEqual([x for x in c if x.startswith('S')], ['S30dbus start', 'S50sys_server start'])   # no S43, S92
        self.assertEqual((self.at(self.tf1), self.at(self.tf2)), (tf1, tf2))
        self.assertIn('run-player', c)
        self.assertTrue(os.path.exists(self.t + '/rs2cfw'))                    # the USB guard is armed
        self.assertIn(f'TF1 {tf1} at {self.tf1}', open(self.state + '/log').read())   # logged on internal storage
        self.assertFalse(os.path.exists(flag))                                # adb starts whatever stock set
        self.assertIn('boot times (s since the kernel started): boot.sh 2.54 held 2.58 S30dbus 2.99 S50sys_server 3.05 '
                      'adb 3.05 cards 3.05\n', open(self.state + '/log').read())   # one line: each step's end

    # --- USB storage with both cards
    def guard(self, *a):
        return subprocess.run([BB, 'sh', GUARD, *a], env=self.env, capture_output=True, text=True).returncode

    def cardctl(self, *a):
        return subprocess.run([BB, 'sh', CARDCTL, *a], env=self.env, capture_output=True, text=True).returncode

    def test_usb_guard_two_cards(self):
        open(self.t + '/rs2cfw', 'w').close()                                 # the CFW runs
        tf1 = self.card('mmcblk0', 'TF1', 'fat32', 64)
        tf2 = self.card('mmcblk1', 'TF2', 'exfat', 160)
        self.assertEqual(self.boot()[0], 0)
        disk1, disk2 = tf1[:-2], tf2[:-2]                                     # .../mmcblk0, .../mmcblk1
        self.assertEqual(self.guard('start', disk1), 1)                       # mounted: never to the PC
        self.assertEqual(self.guard('start', disk2), 1)                       # TF2 is mounted now: not either
        self.assertEqual(self.cardctl('export', tf2), 0)                      # cardctl unmounts TF2 first, then exports
        self.assertEqual(self.at(self.tf2), '')
        self.assertEqual(self.at(self.tf1), tf1)                              # TF1 untouched
        self.assertIn(f'ms start {tf2}', self.calls())
        self.assertEqual(self.guard('start', disk2), 0)
        self.assertIn(f'real start {disk2}', self.calls())
        self.assertEqual(self.cardctl('unexport', tf2, self.tf2), 0)          # back from the PC: re-checked, remounted
        self.assertEqual(self.at(self.tf2), tf2)

    def test_usb_guard_clones_refuses_only_the_mounted_one(self):
        open(self.t + '/rs2cfw', 'w').close()
        tf1 = self.card('mmcblk0', 'TF1', 'fat32', 64)
        tf2 = self.clone(tf1, 'mmcblk1', 'TF2')
        self.assertEqual(self.boot()[0], 0)
        self.assertEqual(self.cardctl('export', tf2), 0)
        self.assertEqual(self.guard('start', tf2[:-2]), 0)                     # TF2 (unmounted) goes
        self.assertEqual(self.guard('start', tf1[:-2]), 1)                     # its identical twin TF1 doesn't
        self.assertEqual(self.at(self.tf1), tf1)

    def test_usb_guard_passes_through_in_stock(self):
        tf1 = self.card('mmcblk0', 'TF1', 'fat32', 64)
        self.assertEqual(self.boot()[0], 0)
        self.assertEqual(self.guard('start', tf1[:-2]), 0)                     # stock booted: stock's script decides
        self.assertIn(f'real start {tf1[:-2]}', self.calls())


if __name__ == '__main__':
    unittest.main()
