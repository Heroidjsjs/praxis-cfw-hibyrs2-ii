"""Tests for usbrec.sh: fake /sys, /proc, dmesg, uevent and ps; a thread plays a USB disk being plugged and pulled.
Shell and applets: the host's busybox, or the RS2 II's own busybox 1.31.1 under qemu-user (DEVICE_BB=1, needs the
stock rootfs tree in STOCK_TREE)."""
import os, shutil, subprocess, tempfile, threading, time, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REC = os.path.join(HERE, 'usbrec.sh')
BB = shutil.which('busybox')
QEMU = shutil.which('qemu-mipsel')
TREE = os.environ.get('STOCK_TREE', os.path.join(HERE, '../../nx'))
DEVICE_BB = bool(os.environ.get('DEVICE_BB')) and QEMU and os.path.exists(TREE + '/bin/busybox')

FAKE_UEVENT = r'''#!/bin/sh
# stands in for busybox uevent: each new line of $EV is one event ("K=V K=V ..."), run as the helper's environment
n=0
while :; do
    c=$(wc -l < "$EV" 2>/dev/null || echo 0)
    while [ "$n" -lt "$c" ]; do
        n=$((n + 1))
        line=$(sed -n "${n}p" "$EV")
        env -i PATH="$PATH" $line "$@"
    done
    usleep 50000
done
'''
FAKE_PS = r'''#!/bin/sh
# PID / TIME change on every call, the commands don't
echo "  PID USER       TIME  COMMAND"
echo "  1$$ root       0:0$(($$ % 10)) /usr/bin/rs2player"
[ -e "$PSX" ] && echo "  2$$ root       0:00 sys_server"
echo "  3$$ root       0:00 [kworker/0:1]"
'''


class T(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp()
        t = self.t
        self.sys, self.proc, self.out = t + '/sys', t + '/proc', t + '/data/usbrec'
        self.port = self.sys + '/class/typec/port0'
        os.makedirs(self.port)
        self.w(self.port + '/port_type', 'dual'); self.w(self.port + '/data_role', '[device] host')
        self.w(self.port + '/power_role', '[sink] source')
        self.w(self.sys + '/devices/platform/jz-dwc2/dwc2/otg_id', '1')
        self.w(self.sys + '/class/udc/13500000.otg_new/state', 'configured')
        self.usbdev('usb1', '1d6b', '0002', 'DWC OTG Controller')
        self.w(self.sys + '/class/power_supply/usb/online', '1'); self.w(self.sys + '/class/power_supply/usb/type', 'USB')
        self.cfg = t + '/cfg'
        self.adbg = self.cfg + '/usb_gadget/adb_demo'
        self.w(self.adbg + '/UDC', '13500000.otg_new'); os.makedirs(self.adbg + '/configs/c.1/ffs.adb')
        self.w(self.adbg + '/configs/c.1/MaxPower', '120')
        os.makedirs(self.proc)
        self.w(self.proc + '/uptime', '100.00 50.00')
        self.w(self.proc + '/partitions', 'major minor  #blocks  name\n\n 179        0   31166976 mmcblk0\n'
                                          ' 179        1   31162880 mmcblk0p1\n')
        self.w(self.proc + '/mounts', '/dev/root / squashfs ro 0 0\n'
                                      '/dev/mmcblk0p1 /usr/data/mnt/sd_0 exfat rw 0 0\n')
        self.kmsg = t + '/kmsg'; self.w(self.kmsg, 'old line 1\nold line 2\n')
        self.ev = t + '/events'; self.w(self.ev, '')
        self.bin = t + '/bin'; os.makedirs(self.bin)
        self.w(self.bin + '/dmesg', f'#!/bin/sh\ncat {self.kmsg}\n', 0o755)
        self.w(self.bin + '/uevent', FAKE_UEVENT, 0o755)
        self.w(self.bin + '/ps', FAKE_PS, 0o755)
        self.app = t + '/app'; os.makedirs(self.app)
        if DEVICE_BB:
            run = f'{QEMU} -L {TREE} {TREE}/bin/busybox'
            apps = subprocess.run(run.split() + ['--list'], capture_output=True, text=True, check=True).stdout.split()
            for a in apps:
                if not os.path.exists(f'{self.bin}/{a}'):
                    self.w(f'{self.app}/{a}', f'#!/bin/sh\nexec {run} {a} "$@"\n', 0o755)
            self.sh = [self.app + '/sh']
        else:
            subprocess.run([BB, '--install', '-s', self.app], check=True)
            self.sh = [BB, 'sh']
        self.clock = 100.0
        self.stop_tick = threading.Event()
        self.ticker = threading.Thread(target=self.tick, daemon=True); self.ticker.start()

    def tearDown(self):
        self.stop_tick.set(); self.ticker.join()
        shutil.rmtree(self.t, ignore_errors=True)

    def tick(self):                      # /proc/uptime runs with the wall clock
        while not self.stop_tick.wait(0.05):
            self.clock += 0.05
            self.w(self.proc + '/uptime', f'{self.clock:.2f} 50.00')

    def w(self, p, s, mode=None):
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p + '.tmp', 'w') as f: f.write(s if s.endswith('\n') or not s else s + '\n')
        os.replace(p + '.tmp', p)
        if mode: os.chmod(p, mode)

    def usbdev(self, name, vid, pid, product):
        d = self.sys + '/bus/usb/devices/' + name
        self.w(d + '/idVendor', vid); self.w(d + '/idProduct', pid); self.w(d + '/product', product)
        self.w(d + '/speed', '480')

    def env(self, **kw):
        e = dict(PATH=f'{self.bin}:{self.app}', USBREC_OUT=self.out, USBREC_SYS=self.sys, USBREC_PROC=self.proc,
                 USBREC_CFG=self.cfg,
                 USBREC_STEP_US='100000', USBREC_LUNS='1', USBREC_FLAG=self.t + '/rs2cfw', EV=self.ev, PSX=self.t + '/psx')
        e.update(kw)
        return e

    def start(self, tag='stock1', secs='60', **kw):
        return subprocess.Popen([*self.sh, REC, tag, secs], env=self.env(**kw), stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)

    def log(self, tag='stock1'):
        with open(f'{self.out}/{tag}.log') as f: return f.read()

    def wait_for(self, text, tag='stock1', t=15):
        end = time.time() + t
        while time.time() < end:
            if os.path.exists(f'{self.out}/{tag}.log') and text in self.log(tag):
                return
            time.sleep(0.05)
        self.fail(f'{text!r} not in log:\n' + (self.log(tag) if os.path.exists(f'{self.out}/{tag}.log') else ''))

    def plug(self):
        """the computer goes, a USB disk comes: Type-C partner, host role, otg_id low, the disk enumerates,
        sda / sda1 appear, sys_server mounts it, the kernel logs it, uevents fire"""
        self.w(self.sys + '/class/udc/13500000.otg_new/state', 'not attached')
        self.w(self.sys + '/class/power_supply/usb/online', '0')
        os.makedirs(self.sys + '/class/typec/port0-partner', exist_ok=True)
        self.w(self.port + '/data_role', 'device [host]'); self.w(self.port + '/power_role', 'sink [source]')
        self.w(self.sys + '/devices/platform/jz-dwc2/dwc2/otg_id', '0')
        self.usbdev('1-1', '0781', '5591', 'Ultra USB 3.0')
        with open(self.proc + '/partitions', 'a') as f: f.write('   8        0   60088320 sda\n   8        1   60087296 sda1\n')
        with open(self.proc + '/mounts', 'a') as f: f.write('/dev/sda1 /data/mnt/udisk_0/disk_1 exfat rw 0 0\n')
        open(self.t + '/psx', 'w').close()
        with open(self.kmsg, 'a') as f: f.write('usb 1-1: new high-speed USB device number 2 using dwc2\n'
                                                'sd 0:0:0:0: [sda] 120176640 512-byte logical blocks\n')
        with open(self.ev, 'a') as f:
            f.write('ACTION=add SUBSYSTEM=usb DEVPATH=/devices/platform/jz-dwc2/dwc2/usb1/1-1 PRODUCT=781/5591/100\n'
                    'ACTION=add SUBSYSTEM=block DEVNAME=sda1 DEVTYPE=partition DEVPATH=/devices/x/block/sda/sda1 SEQNUM=9\n')

    def pull(self):
        shutil.rmtree(self.sys + '/class/typec/port0-partner')
        self.w(self.port + '/data_role', '[device] host'); self.w(self.port + '/power_role', '[sink] source')
        self.w(self.sys + '/devices/platform/jz-dwc2/dwc2/otg_id', '1')
        shutil.rmtree(self.sys + '/bus/usb/devices/1-1')
        p = open(self.proc + '/partitions').read().splitlines(True); self.w(self.proc + '/partitions', ''.join(
            l for l in p if 'sda' not in l))
        m = open(self.proc + '/mounts').read().splitlines(True); self.w(self.proc + '/mounts', ''.join(
            l for l in m if 'udisk' not in l))
        os.remove(self.t + '/psx')
        with open(self.kmsg, 'a') as f: f.write('usb 1-1: USB disconnect, device number 2\n')
        with open(self.ev, 'a') as f: f.write('ACTION=remove SUBSYSTEM=block DEVNAME=sda1 DEVTYPE=partition\n')

    def stop(self, p):
        open(self.out + '/stop', 'w').close()
        o, e = p.communicate(timeout=20)
        self.assertEqual(p.returncode, 0, e)

    # ---
    def test_plug_and_pull_recorded_in_order(self):
        p = self.start()
        self.wait_for('= otg_id=1')
        self.plug()
        self.wait_for('+ mount /dev/sda1 /data/mnt/udisk_0/disk_1 exfat rw')
        self.wait_for('u ACTION=add DEVNAME=sda1')
        time.sleep(0.4)
        self.pull()
        # every removal checked below, before the stop: one snapshot can straddle the pull (the block lines in it,
        # the Type-C / otg / usb ones in the next), and a stop seen in between ends the recording first
        for s in ('- block sda1', '- typec port0-partner present', '- otg_id=0', '- usb 1-1 0781:5591', '- proc sys_server',
                  'u ACTION=remove DEVNAME=sda1'):
            self.wait_for(s)
        self.stop(p)
        log = self.log()
        head = log.splitlines()[0]
        self.assertIn('usbrec stock1:', head); self.assertTrue(head.endswith('stock'), head)
        self.assertIn('# dwc2: otg_id', log)
        for line in ('= typec port0 port_type=dual', '= typec port0 data_role=[device] host', '= otg_id=1',
                     '= udc 13500000.otg_new=configured', '= usb usb1 1d6b:0002 DWC OTG Controller 480',
                     '= power usb online=1 type=USB', '= mount /dev/mmcblk0p1 /usr/data/mnt/sd_0 exfat rw',
                     '= proc /usr/bin/rs2player'):
            self.assertIn(line, log)
        plugged = ['+ typec port0-partner present', '+ typec port0 data_role=device [host]', '+ otg_id=0',
                   '+ udc 13500000.otg_new=not attached', '+ usb 1-1 0781:5591 Ultra USB 3.0 480', '+ block sda1',
                   '+ proc sys_server', 'k usb 1-1: new high-speed USB device number 2 using dwc2']
        pulled = ['- typec port0-partner present', '- otg_id=0', '- usb 1-1 0781:5591', '- block sda',
                  '- mount /dev/sda1', '- proc sys_server', 'k usb 1-1: USB disconnect']
        pos = lambda s: log.index(s)
        self.assertLess(max(map(pos, plugged)), min(map(pos, pulled)))
        self.assertNotIn('k old line', log)                    # only messages from after the start
        self.assertEqual(log.count('k sd 0:0:0:0'), 1)          # each message once
        self.assertNotIn('+ proc /usr/bin/rs2player', log)      # PID / TIME churn is not a change
        self.assertNotIn('kworker', log)
        self.assertIn('u ACTION=add DEVNAME=sda1 DEVPATH=/devices/x/block/sda/sda1 DEVTYPE=partition SUBSYSTEM=block',
                      log)
        self.assertNotIn('SEQNUM', log)
        lines = log.splitlines()
        self.assertTrue(lines[-1].startswith('# end (stop) at uptime'), lines[-1])
        self.assertIn('= otg_id=1', '\n'.join(lines[-30:]))   # closing snapshot
        self.assertEqual(sorted(os.listdir(self.out)), ['stock1.log'])   # no temp files, stop file gone

    def test_usb_drive_session_recorded(self):
        """the player as a USB drive: adb's gadget unbound, the drive gadget bound with the card as LUN 0, the card
        unmounted here; the computer ejects (LUN file empties); the cable goes; adb back, the card mounted again"""
        p = self.start('drive')
        self.wait_for('= gadget adb_demo udc=13500000.otg_new functions=ffs.adb', 'drive')
        dg = self.cfg + '/usb_gadget/rs2drive'
        m = open(self.proc + '/mounts').read()
        self.w(self.proc + '/mounts', ''.join(l + '\n' for l in m.splitlines() if 'sd_0' not in l))
        self.w(self.adbg + '/UDC', '')
        self.w(dg + '/functions/mass_storage.0/lun.0/file', '/dev/mmcblk0'); self.w(dg + '/functions/mass_storage.0/lun.0/ro', '0')
        os.makedirs(dg + '/configs/c.1'); os.symlink(dg + '/functions/mass_storage.0', dg + '/configs/c.1/mass_storage.0')
        self.w(dg + '/UDC', '13500000.otg_new')
        self.wait_for('+ lun rs2drive/mass_storage.0 file=/dev/mmcblk0 ro=0', 'drive')
        time.sleep(0.3)
        self.w(dg + '/functions/mass_storage.0/lun.0/file', '')                 # ejected on the computer
        self.wait_for('+ lun rs2drive/mass_storage.0 file= ro=0', 'drive')
        self.w(self.sys + '/class/udc/13500000.otg_new/state', 'not attached')  # cable out
        self.wait_for('+ udc 13500000.otg_new=not attached', 'drive')
        self.stop(p)
        log = self.log('drive')
        for s in ('- mount /dev/mmcblk0p1 /usr/data/mnt/sd_0', '- gadget adb_demo udc=13500000.otg_new',
                  '+ gadget adb_demo udc= functions=ffs.adb', '+ gadget rs2drive udc=13500000.otg_new functions=mass_storage.0'):
            self.assertIn(s, log)
        self.assertIn('= block mmcblk0p1 31162880', log)
        self.assertLess(log.index('file=/dev/mmcblk0 ro=0'), log.index('file= ro=0'))

    def test_cfw_flag_named_in_header(self):
        open(self.t + '/rs2cfw', 'w').close()
        p = self.start('cfw1', '1')
        p.communicate(timeout=20)
        self.assertTrue(self.log('cfw1').splitlines()[0].endswith('CFW'))

    def test_time_limit(self):
        t0 = time.time()
        p = self.start('t', '1')
        p.communicate(timeout=20)
        self.assertEqual(p.returncode, 0)
        self.assertLess(time.time() - t0, 8)
        self.assertIn('# end (time)', self.log('t'))

    def test_size_cap(self):
        p = self.start('big', '60', USBREC_MAX='4000')
        self.wait_for('= otg_id=1', 'big')
        with open(self.kmsg, 'a') as f:
            for i in range(400): f.write(f'flood {i} ' + 'x' * 40 + '\n')
        p.communicate(timeout=20)
        log = self.log('big')
        self.assertIn('# end (size)', log)
        self.assertLess(len(log), 4000 + 30000)                 # one poll's messages + the closing snapshot over

    def test_uevents_stop_at_the_cap(self):
        p = self.start('ucap', '60', USBREC_MAX='1500')
        self.wait_for('= otg_id=1', 'ucap')
        with open(self.ev, 'a') as f:
            for i in range(200): f.write(f'ACTION=change SUBSYSTEM=power_supply DEVNAME=x{i}\n')
        p.communicate(timeout=30)
        self.assertLess(self.log('ucap').count(' u ACTION=change'), 200)

    def test_dmesg_ring_wrap_takes_it_again(self):
        p = self.start('wrap')
        self.wait_for('= otg_id=1', 'wrap')
        self.w(self.kmsg, 'after wrap\n')                        # fewer lines than before: the ring went round
        self.wait_for('k after wrap', 'wrap')
        self.stop(p)

    def test_writes_only_in_its_folder(self):
        def tree():
            r = {}
            for base in (self.sys, self.proc):
                for d, _, fs in os.walk(base):
                    for f in fs:
                        if f != 'uptime': r[os.path.join(d, f)] = open(os.path.join(d, f)).read()
            return r
        before = tree()
        p = self.start('ro', '1')
        p.communicate(timeout=20)
        self.assertEqual(tree(), before)
        self.assertEqual(os.listdir(self.t + '/data'), ['usbrec'])

    def test_bad_tag_refused(self):
        for tag in ('', '../x', 'a b', 'x;rm'):
            p = subprocess.run([*self.sh, REC, tag], env=self.env(), capture_output=True, text=True)
            self.assertEqual(p.returncode, 64, tag)
        self.assertFalse(os.path.exists(self.out))

    def test_missing_sysfs_parts_are_skipped(self):
        shutil.rmtree(self.sys + '/class/typec'); shutil.rmtree(self.sys + '/class/power_supply')
        p = self.start('bare', '1')
        _, e = p.communicate(timeout=20)
        self.assertEqual(p.returncode, 0, e)
        log = self.log('bare')
        self.assertNotIn('typec', log.split('# typec:')[1].split('\n', 1)[1])
        self.assertIn('= otg_id=1', log)


if __name__ == '__main__':
    unittest.main()
