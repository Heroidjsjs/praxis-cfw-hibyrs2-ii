"""Tests for the CFW in internal flash: boot.sh (rcS hook: CFW or stock for this boot), held (power-on key),
run-player (supervisor: clean reboot / power off, stock once on a crash), the USB-storage guard.
Stubs record calls; busybox ash runs the scripts as on the device.
run: python3 -m unittest test_boot -v      needs: busybox, cc
"""
import os, shutil, subprocess, sys, tempfile, time, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
BOOT, RUN, GUARD = (os.path.join(HERE, n) for n in ('boot.sh', 'run-player', 'usb_storage_guard.sh'))
BB = shutil.which('busybox')
CC = shutil.which('cc') or shutil.which('gcc')


@unittest.skipUnless(BB, 'needs busybox')
class T(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory(); t = self.t = self._t.name
        self.stub = stub = os.path.join(t, 'stub'); os.mkdir(stub)
        self.log, self.state, self.mounts = t + '/log', t + '/data/sdboot', t + '/mounts'
        open(self.mounts, 'w').close()
        bb = os.path.join(t, 'bb'); os.mkdir(bb)
        subprocess.run([BB, '--install', '-s', bb], check=True)
        for n in ('reboot', 'poweroff', 'sync'):
            os.remove(os.path.join(bb, n))
            self.script(n, f'echo {n} >> "$STUB_LOG"' if n != 'sync' else ':')
        self.script('start', 'echo "start $*" >> "$STUB_LOG"')
        self.script('cardctl', 'echo "cardctl $*" >> "$STUB_LOG"; [ "$2" != "$BUSY" ]')
        self.script('stock', 'echo stock >> "$STUB_LOG"')
        self.env = dict(os.environ, PATH=f'{stub}:{bb}', STUB_LOG=self.log, SDBOOT_STATE=self.state,
                        SDBOOT_START=stub + '/start', SDBOOT_HELD=stub + '/held', CARDCTL_MOUNTS=self.mounts,
                        CARDS_CARDCTL=stub + '/cardctl', CARDS_MNT='/usr/data/mnt', STOCK_PLAYER=stub + '/stock',
                        RS2PLAYER_LOG=t + '/pl.log', RS2PLAYER_OVERRIDE=t + '/no-override', CFW_FLAG=t + '/rs2cfw')

    def tearDown(self):
        self._t.cleanup()

    def script(self, name, body):
        p = os.path.join(self.stub, name); open(p, 'w').write('#!/bin/sh\n' + body + '\n'); os.chmod(p, 0o755)
        return p

    def calls(self):
        c = open(self.log).read().splitlines() if os.path.exists(self.log) else []
        if os.path.exists(self.log): os.remove(self.log)
        return c

    def boot(self, **env):
        p = subprocess.run([BB, 'sh', BOOT], env=dict(self.env, **env), capture_output=True, text=True, timeout=30)
        return p.returncode, self.calls(), open(self.state + '/log').read()

    # --- boot.sh
    def test_cfw_by_default(self):
        rc, calls, log = self.boot()
        self.assertEqual((rc, calls), (0, ['start ']))
        self.assertIn('CFW starting', log)

    def test_boot_times_handed_to_start(self):
        """boot.sh stamps its start and the key check (seconds since the kernel started, /proc/uptime's first
        field); start gets them in BOOT_T and writes the line"""
        up = self.t + '/uptime'; open(up, 'w').write('2.54 2.40\n')
        self.script('held', f'echo "3.01 2.80" > {up}; exit 1')               # the check took a while
        self.script('start', 'echo "start $BOOT_T|$SDBOOT_UPTIME" >> "$STUB_LOG"')
        self.assertEqual(self.boot(SDBOOT_UPTIME=up)[:2], (0, [f'start boot.sh 2.54 held 3.01|{up}']))
        self.script('start', 'echo "start $BOOT_T" >> "$STUB_LOG"')
        self.assertEqual(self.boot(SDBOOT_UPTIME=self.t + '/none')[1], ['start boot.sh ? held ?'])   # unreadable

    def test_stock_once_when_asked(self):
        os.makedirs(self.state); open(self.state + '/next', 'w').write('stock\n')
        rc, calls, log = self.boot()
        self.assertEqual((rc, calls), (1, []))                                # rcS goes on: S30..S92, hiby_player
        self.assertIn('stock: chosen in the CFW', log)
        self.assertFalse(os.path.exists(self.state + '/next'))                # one boot only
        self.assertEqual(self.boot()[:2], (0, ['start ']))

    def test_stock_boot_runs_the_left_script_once(self):
        os.makedirs(self.state); sh = self.state + '/stock.sh'
        open(sh, 'w').write('echo "ran $$" >> ' + self.t + '/ran\n')
        self.assertEqual(self.boot()[:2], (0, ['start ']))                    # a CFW boot leaves it alone
        self.assertTrue(os.path.exists(sh)); self.assertFalse(os.path.exists(self.t + '/ran'))
        open(self.state + '/next', 'w').write('stock\n')
        rc, calls, log = self.boot()
        for _ in range(50):
            if os.path.exists(self.t + '/ran'): break
            time.sleep(0.05)
        self.assertEqual(rc, 1)
        self.assertEqual(len(open(self.t + '/ran').read().splitlines()), 1)
        self.assertFalse(os.path.exists(sh))                                  # once
        self.assertIn('running stock.sh', log)
        open(self.state + '/next', 'w').write('stock\n')
        self.boot(); time.sleep(0.3)
        self.assertEqual(len(open(self.t + '/ran').read().splitlines()), 1)

    def test_held_key_boots_stock(self):
        self.script('held', 'echo "held $*" >> "$STUB_LOG"; exit 0')
        rc, calls, log = self.boot()
        self.assertEqual((rc, calls), (1, ['held 165']))                     # KEY_PREVIOUSSONG
        self.assertIn('previous-track button held', log)
        self.script('held', 'echo "held $*" >> "$STUB_LOG"; exit 1')
        self.assertEqual(self.boot()[:2], (0, ['held 165', 'start ']))

    def test_no_start_script_boots_stock(self):
        rc, calls, log = self.boot(SDBOOT_START=self.t + '/none')
        self.assertEqual(rc, 1)
        self.assertIn('stock: no', log)

    def test_flash_checked_and_retried(self):
        """HiBy's updater can return without writing: the note from rs2player (rootfs md5, size, try) is checked
        against mtd2 at the next boot; not written -> back to the updater (3 tries in all), then flash.failed"""
        import hashlib, time
        mtd = self.t + '/mtd2'
        img = os.urandom(5000)
        open(mtd, 'wb').write(img + os.urandom(3000))                    # partition longer than the image
        self.script('bootmode', 'echo "bootmode $*" >> "$STUB_LOG"')
        env = dict(SDBOOT_MTD2=mtd, SDBOOT_BOOTMODE=self.stub + '/bootmode')
        note = self.state + '/flash'
        os.makedirs(self.state, exist_ok=True)
        want = hashlib.md5(img).hexdigest()
        ov = self.t + '/data/rs2player.override'                        # a player update from before the flash
        env['RS2PLAYER_OVERRIDE'] = ov
        for f in (ov, self.t + '/data/rs2player.lang.tsv'): open(f, 'w').write('old')
        rc, calls, log = self.boot(**env)
        self.assertTrue(os.path.exists(ov))                              # no flash: it stays
        open(note, 'w').write(f'{want} 5000 1\n')
        rc, calls, log = self.boot(**env)
        self.assertEqual((rc, calls), (0, ['start ']))                       # written: the CFW starts
        self.assertIn(f'flash applied (rootfs {want})', log)
        self.assertFalse(os.path.exists(note))
        self.assertEqual([os.path.exists(f) for f in (ov, self.t + '/data/rs2player.lang.tsv')], [False, False])
        self.assertIn("the earlier player update removed, the image's player runs", log)   # it, not the image's, ran
        other = hashlib.md5(b'new image').hexdigest()
        open(note, 'w').write(f'{other} 5000 1\n')
        rc, calls, log = self.boot(**env)
        self.assertEqual((rc, calls), (0, ['bootmode Recovery', 'reboot']))   # not written: the updater again
        self.assertIn('back to the updater, try 2/3', log)
        self.assertEqual(open(note).read().split(), [other, '5000', '2'])
        self.assertEqual(self.boot(**env)[1], ['bootmode Recovery', 'reboot'])
        self.assertEqual(open(note).read().split()[2], '3')
        rc, calls, log = self.boot(**env)
        self.assertEqual(calls, ['start '])                                  # 3 tries: give up, the player says so
        self.assertIn('flash not applied after 3 tries', log)
        self.assertFalse(os.path.exists(note))
        self.assertEqual(open(self.state + '/flash.failed').read().strip(), other)
        open(note, 'w').write(f'{other} 5000 1\n')
        old = time.time() - 20 * 60
        os.utime(note, (old, old))
        rc, calls, log = self.boot(**env)
        self.assertEqual(calls, ['start '])                                  # stale note: never re-flashes later
        self.assertIn('stale or unreadable note dropped', log)
        open(note, 'w').write('garbage\n')
        self.assertEqual(self.boot(**env)[1], ['start '])
        self.assertFalse(os.path.exists(note))
        self.script('bootmode', 'echo "bootmode $*" >> "$STUB_LOG"; exit 1')
        open(note, 'w').write(f'{other} 5000 1\n')
        rc, calls, log = self.boot(**env)
        self.assertEqual(calls, ['bootmode Recovery', 'start '])             # flag not set: just boot
        self.assertIn("couldn't set the updater flag", log)
        self.assertFalse(os.path.exists(note))

    def test_log_is_capped(self):
        os.makedirs(self.state); open(self.state + '/log', 'w').write('x' * 70000)
        self.boot()
        self.assertLessEqual(os.path.getsize(self.state + '/log'), 32768 + 100)

    # --- run-player
    def player(self, rc):
        return self.script(f'p{rc}', f'exit {rc}')

    def run_player(self, **env):
        os.makedirs(self.state, exist_ok=True)
        nxt = self.state + '/next'
        if os.path.exists(nxt): os.remove(nxt)
        subprocess.run([BB, 'sh', RUN], env=dict(self.env, **env), timeout=20)
        return self.calls(), open(nxt).read().strip() if os.path.exists(nxt) else None

    def test_reboot_and_power_off_unmount_the_cards_first(self):
        open(self.mounts, 'w').write('/dev/mmcblk0p1 /usr/data/mnt/sd_0 exfat rw 0 0\n'
                                     '/dev/mmcblk1p1 /usr/data/mnt/sd_1 vfat rw 0 0\n'
                                     '/dev/sda1 /usr/data/mnt/udisk_0/disk_1 vfat rw 0 0\n'
                                     'ubi1:user_data /usr/data ubifs rw 0 0\n')
        um = ['cardctl umount /usr/data/mnt/udisk_0/disk_1', 'cardctl umount /usr/data/mnt/sd_1',
              'cardctl umount /usr/data/mnt/sd_0']
        self.assertEqual(self.run_player(RS2PLAYER=self.player(43)), (um + ['reboot'], None))
        self.assertEqual(self.run_player(RS2PLAYER=self.player(44)), (um + ['poweroff'], None))
        self.assertEqual(self.run_player(RS2PLAYER=self.player(44), BUSY='/usr/data/mnt/sd_0'), (um + ['poweroff'], None))
        self.assertIn('/usr/data/mnt/sd_0 busy at shutdown', open(self.state + '/log').read())

    def test_crash_or_stock_button_boots_stock_once(self):
        for rc in (42, 0, 139):                                               # "Stock firmware", quit, crash
            self.assertEqual(self.run_player(RS2PLAYER=self.player(rc)), (['reboot'], 'stock'), rc)
        self.assertEqual(self.run_player(RS2PLAYER=self.t + '/missing'), (['reboot'], 'stock'))
        self.assertIn('exited 139', open(self.state + '/log').read())
        open(self.t + '/pl.log', 'a').write('rs2player: something went wrong\n')
        self.run_player(RS2PLAYER=self.player(139))
        self.assertIn('something went wrong', open(self.state + '/player.log').read())   # why, kept internal
        self.assertEqual(self.run_player(RS2PLAYER=self.player(42), SDBOOT_STATE=self.t + '/nonexistent/x'),
                         (['stock'], None))                                   # state not writable: in place

    def test_override_on_internal_storage_wins(self):
        env = {k: v for k, v in self.env.items() if k != 'RS2PLAYER'}
        env['RS2PLAYER_OVERRIDE'] = self.player(43)
        os.makedirs(self.state)
        subprocess.run([BB, 'sh', RUN], env=env, timeout=20)
        self.assertEqual(self.calls(), ['reboot'])

    # --- USB storage guard
    def test_usb_guard(self):
        real = self.script('real', 'echo "real $*" >> "$STUB_LOG"')
        open(self.mounts, 'w').write('/dev/mmcblk0p1 /usr/data/mnt/sd_0 vfat rw 0 0\n')
        env = dict(self.env, USB_STORAGE_REAL=real)
        g = lambda *a: subprocess.run([BB, 'sh', GUARD, *a], env=env, capture_output=True).returncode
        self.assertEqual(g('start', '/dev/mmcblk0'), 0)                       # stock booted: stock's own way
        open(self.t + '/rs2cfw', 'w').close()                                 # the CFW runs
        self.assertEqual(g('start', '/dev/mmcblk0'), 1)
        self.assertEqual(g('start', '/dev/mmcblk1p1'), 0)
        self.assertEqual(g('stop', '/dev/mmcblk0'), 0)
        self.assertEqual(self.calls(), ['real start /dev/mmcblk0', 'real start /dev/mmcblk1p1', 'real stop /dev/mmcblk0'])

    def test_scripts_parse(self):
        for n in ('boot.sh', 'run-player', 'sdboot-start-player', 'sdboot-cards', 'sdboot-usbdac', 'usb_storage_guard.sh'):
            r = subprocess.run([BB, 'sh', '-n', os.path.join(HERE, n)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, n + r.stderr)


@unittest.skipUnless(CC, 'needs a C compiler')
class Held(unittest.TestCase):
    """the real key-state read needs evdev; here: no devices, non-input files, usage (device check: held on the DAP)"""
    @classmethod
    def setUpClass(cls):
        cls.t = tempfile.mkdtemp()
        cls.bin = cls.t + '/held'
        subprocess.run([CC, '-O2', '-Wall', '-Werror', '-o', cls.bin, os.path.join(HERE, 'held.c')], check=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.t)

    def held(self, *a):
        return subprocess.run([self.bin, *a], capture_output=True).returncode

    def test_no_input_devices_is_not_held(self):
        self.assertEqual(self.held('--input', self.t + '/none', '165'), 1)
        d = self.t + '/in'; os.makedirs(d, exist_ok=True)
        open(d + '/event0', 'wb').write(b'\0' * 64)                           # not an evdev: ioctl fails
        self.assertEqual(self.held('--input', d, '165'), 1)

    def test_usage(self):
        self.assertEqual(self.held(), 64)
        self.assertEqual(self.held('--input', self.t), 64)
        self.assertEqual(self.held('--input', self.t, '--sys', self.t, '-v'), 64)

    def test_opens_only_devices_that_have_the_key(self):
        """each open + close of an input device costs ~26 ms at boot: sysfs first (name, key map in words of the
        kernel's long, most significant first); no sysfs entry or an unreadable map: opened, as before"""
        import struct
        bits = struct.calcsize('l') * 8
        def caps(*keys):                                                     # as /sys/.../capabilities/key prints
            w = [0] * (max(keys) // bits + 1)
            for k in keys: w[k // bits] |= 1 << (k % bits)
            return ' '.join(f'{x:x}' for x in reversed(w)) + '\n'
        inp, sys_ = self.t + '/k_in', self.t + '/k_sys'
        devs = {'event0': ('md-gpio-keys', caps(116, 165, 272)),           # the DAP's buttons: has previous-track
                'event1': ('jz adc keyboard', caps(163, 164)),               # next, play: not opened
                'event2': ('earpods_adc', caps(163, 164, 165)),              # the headphone remote: never
                'event3': None,                                              # no sysfs entry: opened
                'event4': ('sitronix_ts_i2c', ''),                           # empty map: opened
                'event5': ('blank', ' \n')}                                  # a map with no words: opened
        for n, v in devs.items():
            os.makedirs(inp, exist_ok=True); open(f'{inp}/{n}', 'wb').write(b'\0')
            if v:
                os.makedirs(f'{sys_}/{n}/device/capabilities', exist_ok=True)
                open(f'{sys_}/{n}/device/name', 'w').write(v[0] + '\n')
                open(f'{sys_}/{n}/device/capabilities/key', 'w').write(v[1])
        p = subprocess.run([self.bin, '--input', inp, '--sys', sys_, '-v', '165'], capture_output=True, text=True)
        self.assertEqual(p.returncode, 1)                                    # no real evdev: not held
        self.assertEqual(sorted(p.stderr.split('\n')[:-1]),
                         ['open event0', 'open event3', 'open event4', 'open event5', 'skip event1', 'skip event2'])
        p = subprocess.run([self.bin, '--input', inp, '--sys', sys_, '-v', '164', '165'], capture_output=True, text=True)
        self.assertIn('open event1', p.stderr)                               # any of the keys will do
        p = subprocess.run([self.bin, '--input', inp, '--sys', sys_, '-v', '999'], capture_output=True, text=True)
        self.assertIn('skip event0', p.stderr)                               # past the map's end: not there


if __name__ == '__main__':
    unittest.main()
