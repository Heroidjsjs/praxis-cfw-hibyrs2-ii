# RS2 II: USB drive mode on the device (2026-11-06)
Follow-up to "USB drive" in rs2ii-device-findings.md. Stable image now: NAND d0d6091b, upt da996880 (Mac build/rs2ii-nand-cfw.upt; the -usbdrive copy and 85650c2c are gone), player 696aa7ed, src/rs2-src.tgz 80047d8f.

## First flash attempt of f16bd360 (unexplained)
- Flash tapped → black screen, no adb; forced restart → old image (mtd2 f36b06bf), mtd5 `ota:kernel`. sdboot log: no `rs2player exited 43` for that session, so the player died before handing over; recovery never ran. Cause unknown.
- The same image flashed fine on the next try (exit 43 → CFW up in 36 s), and da996880 too (47 s).
- Flash watch (`/usr/data/fw.sh`, 0.5 s samples, synced): `bootmode.sh Recovery` runs, mtd5 → `ota:kernel2`, rs2player gone within ~1 s of the tap. The long frozen frame the user sees is after that: sync + reboot into recovery. Normal.

## Bug 1: "Couldn't start the USB drive" (exit 5)
- Stock `/etc/init.d/adb/S440adb stop` ends with `umount /sys/kernel/config`; `start` refuses while configfs is mounted ("usb configfs already mounted"). usbdrive stopped adb, then tried to build its gadget in an unmounted configfs → refused → cards and adb restored.
- Fix (sdboot-usbdrive 5fed38df): after `adb stop`, mount configfs if it is not mounted; `mkdir $G` without -p (exit 5 "no configfs gadget" if it fails); off / refusal path = `teardown`: unbind, rmdir the gadget (S440adb's order), umount configfs, then `adb start`.
- Tests: the adb fake now behaves as S440adb (stop unmounts configfs, start refuses while mounted); new test: configfs mount fails → everything back. Mutation-checked: no configfs mount fails 7 tests, no configfs umount fails 2. cards 41, image 65 (1 skipped), cardctl 18.

## Bug 2: adb gone after Disconnect (recorder only)
- During the first session's off, usbrec's read of `mass_storage.0/lun.0/file` raced the teardown: kernel oops in `fsg_lun_opts_file_show` (BadVA fffffffc, process `tr`). Afterwards "soft-connect without a gadget driver": adb's gadget never bound. Most likely configfs stayed busy and S440adb start refused (inferred, not verified).
- The player reads LUN files only while the drive is on (state 2) and sets "stopping" before running off: not exposed.
- Fix: usbrec.sh (6b45064c) reads LUN files only with `USBREC_LUNS=1`.

## Verified with a Mac (installed image, no override)
- Settings > System > Use as USB drive → "USB connected", TF1 in Finder; file copied and present after.
- Eject in Finder → "USB cable may now be disconnected"; Disconnect → TF1 mounted rw, adb back 1.2 s after off; no oops.
- Cable pulled without eject or Disconnect → drive off, adb back; replug → "USB device mode" question (armed).
- Pulled without eject → exFAT VolumeFlags 0x0002 (dirty) → TF1 mounted ro (as designed). Storage again + clean Finder eject + Disconnect → flags 0x0000, rw. Finder took noticeably longer to show the dirty card (most likely macOS checking it first; not confirmed).
- Not checked: TF2, two cards at once, a busy card on the device.
