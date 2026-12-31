#!/usr/bin/env python3
"""Build the RS2 II CFW firmware: the CFW in internal flash, next to HiBy's own.

usage (as root — unsquashfs must keep owners and setuid bits):
    mkupt.py <stock rootfs.squashfs> <outdir> --player <rs2player-mipsel> --kernel <stock xImage>
             [--like <original rs2ii.upt>] [--held <prebuilt held>] [--lang <lang.tsv>] [--gauge <cw2015.sh>]

outdir/rs2ii.upt     flash it like HiBy's updates (System > Firmware update, or the CFW's CFW update with rs2ii.upt
                     on TF1). Same shape as HiBy's: kernel stanza first (stock xImage, the bytes already in mtd1), then
                     the rootfs. The kernel is required: HiBy's recoveryd shows the kernel stage until
                     /tmp/ota/xImage.ok exists and only then the rootfs stage and the reboot; an update without a
                     kernel flashes fine but leaves recoveryd waiting forever (the "frozen updater").
                     NAND rootfs = stock (kernel modules, init scripts, hiby_player, its resources: all as they are)
                     + 4-line rcS hook -> /etc/sdboot/boot.sh: the CFW unless stock is asked for this boot
                     + /etc/sdboot/{boot.sh, held, start, run-player, cards, usbdac, usbdrive} + /usr/bin/cardctl.sh
                     + rs2player, its fonts (player/fonts -> /usr/resource/fonts/rs2player*.font) and strings
                       (player/lang.tsv -> /usr/share/rs2player/lang.tsv)
                     + the USB-storage guard (CFW only) + the PRAXIS boot logo in place of HiBy's /etc/logo{,1,2}.jpeg
                       (same BMP format, S11jpeg_display_shell unchanged).
                     + with --gauge: the fuel gauge's battery profile (cw2015.sh's fuel_gauge, 64 bytes) from
                       another stock's cw2015.sh (HiBy 1.3's; its cw2015.ko is 1.2's byte for byte).
                     Player updates without a flash: /usr/data/rs2player.override (run-player prefers it).
outdir/nand-rootfs.squashfs   the rootfs inside (diffing / tests).
--like               print ISO header fields of an original .upt next to ours, to compare before flashing.
--held               a prebuilt upt/held.c (the release kit's), instead of compiling it (mipsel-linux-gnu-gcc).
--lang               the strings file to install, instead of player/lang.tsv (the release kit builds its own).
--gauge              a stock module_driver/cw2015.sh whose battery profile replaces this stock's (only that string).

.upt format (from the stock /etc/ota_bin/local_ota_update.sh and HiBy's own rs2ii.upt): `genisoimage -r -J`
of a tree with ota_config.in and ota_v0/:
ota_update.in, ota_v0.ok, ota_md5_<img>.<md5>, and 512 KiB chunks <img>.<NNNN>.<prev> where <prev> is the
whole-image md5 for chunk 0 and the md5 of the previous chunk after that; line N of the md5 file = md5 of chunk N-1.
"""
import glob, hashlib, os, re, shutil, subprocess, sys, tempfile

import bootart

CHUNK = 512 * 1024
HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
MKSQ = ['-comp', 'lzo', '-b', '131072', '-noappend', '-no-xattrs', '-quiet', '-no-progress']  # stock: lzo, 128 KiB

RCS_HOOK = '''    esac

    # CFW: once internal storage is up, start the CFW (unless stock is asked for this boot)
    case "$i" in
\t*/S21mount_ubifs) /etc/sdboot/boot.sh && exit 0 ;;
    esac
done'''


GAUGE = re.compile(r'fuel_gauge="((?:[0-9A-Fa-f]{2},){63}[0-9A-Fa-f]{2})"')


def gauge_profile(stock, other):
    """stock's cw2015.sh with the 64-byte battery profile (insmod's fuel_gauge) taken from another stock's"""
    new = GAUGE.findall(other)
    assert len(new) == 1 and len(GAUGE.findall(stock)) == 1, 'cw2015.sh layout changed'
    return GAUGE.sub(lambda m: f'fuel_gauge="{new[0]}"', stock)


def md5(b):
    return hashlib.md5(b).hexdigest()


def write_chunks(img, name, outdir):
    """write <name> chunks + md5 list into outdir; returns the ota_update.in stanza fields"""
    data = open(img, 'rb').read()
    whole, prev, lines = md5(data), None, []
    for n, off in enumerate(range(0, len(data), CHUNK)):
        c = data[off:off + CHUNK]
        prev = whole if n == 0 else prev
        with open(os.path.join(outdir, f'{name}.{n:04d}.{prev}'), 'wb') as f:
            f.write(c)
        prev = md5(c)
        lines.append(prev)
    with open(os.path.join(outdir, f'ota_md5_{name}.{whole}'), 'w') as f:
        f.write(''.join(l + '\n' for l in lines))
    return len(data), whole


def stanza(kind, name, size, digest):
    return f'img_type={kind}\nimg_name={name}\nimg_size={size}\nimg_md5={digest}\n\n'


def ota_tree(top, images):
    """images: [(img_type, img_name, path)] -> top/ota_config.in + top/ota_v0/*"""
    v0 = os.path.join(top, 'ota_v0')
    os.makedirs(v0)
    open(os.path.join(top, 'ota_config.in'), 'w').write('current_version=0\n')
    open(os.path.join(v0, 'ota_v0.ok'), 'w').write('\n')
    upd = 'ota_version=0\n\n'
    for kind, name, path in images:
        upd += stanza(kind, name, *write_chunks(path, name, v0))
    open(os.path.join(v0, 'ota_update.in'), 'w').write(upd)


def make_iso(tree, out):
    # exactly how HiBy builds theirs: genisoimage -r -J, default ids (system LINUX, volume CDROM)
    run('genisoimage', '-quiet', '-r', '-J', '-o', out, tree)


def install(src, dst, mode=0o755):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copyfile(src, dst)
    os.chmod(dst, mode)
    os.chown(dst, 0, 0)


def run(*a):
    subprocess.run(a, check=True)


# HiBy's generic X1600 rootfs carries a Wi-Fi + Bluetooth stack; the RS2 II has neither chip (no hci, no rfkill,
# no wlan0, bt_init absent, so S80_bt_init does nothing). Removed to make room; stock boots the same without them.
DEAD = ('usr/bin/bsa_server', 'usr/bin/bt_enable_bsa.sh', 'usr/bin/bluealsa*', 'usr/bin/bluemoon', 'usr/bin/bluetoothctl',
        'usr/bin/bt-*', 'usr/bin/btattach', 'usr/bin/btmon', 'usr/bin/hci*', 'usr/libexec/bluetooth',
        'lib/firmware/bt_bcm', 'lib/firmware/wifi_bcm', 'usr/sbin/wpa_cli', 'usr/sbin/wpa_supplicant',
        'usr/bin/thttpd', 'etc/thttpd.conf', 'usr/share/web',                 # Wi-Fi file transfer page
        'usr/lib/alsa-lib/libasound_module_*bluealsa*', 'etc/alsa/conf.d/20-bluealsa.conf',
        'etc/dbus-1/system.d/bluealsa.conf', 'usr/lib/libbluetooth*', 'usr/lib/libsbc*', 'usr/lib/libldac*',
        'usr/lib/libopenaptx*', 'usr/lib/libfdk-aac*', 'usr/lib/libnl-*',   # BT codecs (bluealsa), netlink (wpa)
        'usr/bin/strace', 'usr/share/zoneinfo/right')                         # debug tool; leap-second zones (unused)


def strip_dead(root):
    for g in DEAD:
        hits = glob.glob(os.path.join(root, g))
        assert hits, f'stock layout changed: no {g}'
        for h in hits:
            shutil.rmtree(h) if os.path.isdir(h) and not os.path.islink(h) else os.remove(h)


MTD2 = 0x2d00000                                                      # rootfs partition (/proc/mtd): 45 MiB


def build(stock_sqsh, out, player, kernel, held_bin=None, lang=None, gauge=None):
    if os.geteuid() != 0:
        sys.exit('run as root (unsquashfs must keep owners and setuid bits)')
    os.makedirs(out, exist_ok=True)
    w = tempfile.mkdtemp(prefix='mkupt-')  # not in out: needs symlinks, setuid and root-owned files
    try:
        stock = os.path.join(w, 'stock')
        run('unsquashfs', '-q', '-n', '-d', stock, stock_sqsh)

        nand = os.path.join(w, 'nand')
        run('cp', '-a', stock, nand)
        rcs = os.path.join(nand, 'etc/init.d/rcS')
        t = open(rcs).read()
        assert t.count('    esac\ndone') == 1, 'stock rcS layout changed'
        open(rcs, 'w').write(t.replace('    esac\ndone', RCS_HOOK))
        strip_dead(nand)
        art = os.path.join(w, 'art')
        bootart.write(art)
        for n in ('logo.jpeg', 'logo1.jpeg', 'logo2.jpeg'):            # every theme's logo: S11 picks one by mtd5
            assert os.path.getsize(os.path.join(nand, 'etc', n)) == 768066, 'stock logo format changed'
            install(os.path.join(art, 'logo.bmp'), os.path.join(nand, 'etc', n), 0o644)
        held = os.path.join(nand, 'etc/sdboot/held')
        os.makedirs(os.path.dirname(held), exist_ok=True)
        if held_bin: shutil.copyfile(held_bin, held)
        else: run(os.environ.get('BOOTSEL_CC', 'mipsel-linux-gnu-gcc'), '-O2', '-Wall', '-march=mips32r2', '-static', '-s',
                  '-o', held, os.path.join(HERE, 'held.c'))
        os.chmod(held, 0o755); os.chown(held, 0, 0)
        for src, dst in (('boot.sh', 'boot.sh'), ('sdboot-start-player', 'start'), ('run-player', 'run-player'),
                         ('sdboot-cards', 'cards'), ('sdboot-usbdac', 'usbdac'),
                         ('sdboot-usbdrive', 'usbdrive')):
            install(os.path.join(HERE, src), os.path.join(nand, 'etc/sdboot', dst))
        install(os.path.join(TOOLS, 'cardctl.sh'), os.path.join(nand, 'usr/bin/cardctl.sh'))
        install(player, os.path.join(nand, 'usr/bin/rs2player'))
        fonts = os.path.join(TOOLS, 'player', 'fonts')            # UI font: Source Code Pro (SIL OFL; Nord Glass)
        for src, dst in (('SourceCodePro-Regular.ttf', 'rs2player.font'), ('SourceCodePro-Semibold.ttf', 'rs2player-bold.font'),
                         ('OFL-SourceCodePro.txt', 'rs2player-font-license.txt')):
            install(os.path.join(fonts, src), os.path.join(nand, 'usr/resource/fonts', dst), 0o644)
        install(lang or os.path.join(TOOLS, 'player', 'lang.tsv'), os.path.join(nand, 'usr/share/rs2player/lang.tsv'), 0o644)
        ms = os.path.join(nand, 'usr/bin/usb_dev_mass_storage.sh')
        os.rename(ms, ms + '.stock')
        install(os.path.join(HERE, 'usb_storage_guard.sh'), ms)
        if gauge:                                                 # in place: mode and owner stay stock's
            cw = os.path.join(nand, 'module_driver/cw2015.sh')
            t = gauge_profile(open(cw).read(), open(gauge).read())
            open(cw, 'w').write(t)

        nand_img = os.path.join(w, 'rootfs.squashfs')
        run('mksquashfs', nand, nand_img, *MKSQ)
        size = os.path.getsize(nand_img)
        assert size <= MTD2 - 8 * 128 * 1024, f'NAND rootfs {size} B: no room left for bad blocks in mtd2'
        iso = os.path.join(w, 'iso')
        ota_tree(iso, [('kernel', 'xImage', kernel), ('rootfs', 'rootfs.squashfs', nand_img)])
        upt = os.path.join(out, 'rs2ii.upt')
        make_iso(iso, upt)
        shutil.copyfile(nand_img, os.path.join(out, 'nand-rootfs.squashfs'))  # for diffing / tests
        print(f'{upt}: NAND rootfs {size} B (stock {os.path.getsize(stock_sqsh)} B, mtd2 {MTD2} B)')
    finally:
        shutil.rmtree(w)


def pvd(path):
    with open(path, 'rb') as f:
        f.seek(16 * 2048)
        b = f.read(2048)
    s = lambda a, z: b[a:z].decode('ascii', 'replace').strip()
    return dict(magic=s(1, 6), system=s(8, 40), volume=s(40, 72), publisher=s(318, 446),
                preparer=s(446, 574), application=s(574, 702))


if __name__ == '__main__':
    a = sys.argv[1:]
    opt = {}
    for k in ('--like', '--kernel', '--player', '--held', '--lang', '--gauge'):
        if k in a:
            i = a.index(k); opt[k] = a[i + 1]; del a[i:i + 2]
    like = opt.get('--like')
    if len(a) != 2 or not opt.get('--player') or not opt.get('--kernel'):
        sys.exit(__doc__)
    build(*a, player=opt['--player'], kernel=opt['--kernel'], held_bin=opt.get('--held'), lang=opt.get('--lang'),
          gauge=opt.get('--gauge'))
    if like:
        ours, theirs = pvd(os.path.join(a[1], 'rs2ii.upt')), pvd(like)
        for k in ours:
            print(f'{k:12} ours={ours[k]!r:40} original={theirs[k]!r}' + ('' if ours[k] == theirs[k] else '   <-- differs'))
