"""unupt.py RS2II.UPT OUTDIR : the images inside a HiBy RS2 II firmware file (as HiBy publishes it), checked.
OUTDIR/xImage, OUTDIR/rootfs.squashfs: each joined from its 512 KiB chunks (ota_v0/<img>.<NNNN>.<md5>) and checked
against ota_update.in's size and md5. Needs xorriso (the .upt is an ISO 9660 image)."""
import glob, hashlib, os, re, shutil, subprocess, sys, tempfile


def main(upt, out):
    os.makedirs(out, exist_ok=True)
    with tempfile.TemporaryDirectory() as t:
        subprocess.run(['xorriso', '-osirrox', 'on', '-indev', upt, '-extract', '/', t],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        cfg = open(os.path.join(t, 'ota_v0', 'ota_update.in')).read()
        imgs = re.findall(r'img_name=(\S+)\s+img_size=(\d+)\s+img_md5=([0-9a-f]{32})', cfg)
        if not imgs: raise SystemExit('no images in ota_update.in: not an RS2 II .upt?')
        for name, size, want in imgs:
            parts = [p for p in glob.glob(os.path.join(t, 'ota_v0', glob.escape(name) + '.*'))
                     if re.fullmatch(re.escape(name) + r'\.\d{4}\.[0-9a-f]{32}', os.path.basename(p))]
            parts.sort(key=lambda p: int(os.path.basename(p)[len(name) + 1:len(name) + 5]))
            dst = os.path.join(out, name)
            with open(dst, 'wb') as o:
                for p in parts: shutil.copyfileobj(open(p, 'rb'), o)
            got = hashlib.md5(open(dst, 'rb').read()).hexdigest()
            if os.path.getsize(dst) != int(size) or got != want:
                raise SystemExit(f'{name}: {os.path.getsize(dst)} bytes md5 {got}, want {size} {want}')
            print(f'{dst}  {size} bytes  md5 {got}  ({len(parts)} chunks)')


if __name__ == '__main__':
    if len(sys.argv) != 3: raise SystemExit(__doc__)
    main(*sys.argv[1:])
