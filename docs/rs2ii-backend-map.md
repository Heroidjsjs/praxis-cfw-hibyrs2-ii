# HiBy RS2 II — settings → firmware backend map

Revised 2026-11-10 (player tests 152). The backend tables are the reference; what the CFW does with each item and what is verified on the device is in `rs2ii-stock-vs-cfw.md`, the log in `rs2ii-device-findings.md`.

Sources: stock rootfs dump (Buildroot 2020.02.1, kernel 4.4.94, hiby_player 5.5 MB); official spec (guide.hiby.com …/hiby_rs2ii/spec) and user guide (…/hiby_rs2ii/guide).

Legend: ✅ kernel/sysfs/ALSA interface found · 🔧 userspace logic, reimplement (libs present) · ❓ mechanism not found, needs RE · ⛔ hidden on RS2 II (`set_functions.json` = 0) · ✖ no hardware

## Hardware facts (official spec)
- Ingenic X1600E, **64 MB LPDDR2 in-package**, firmware on SPI NAND. FPGA PH1P35MEG324 (Anlogic) = Darwin III R2R. PCM 384k/32, DSD256, MQA 8×.
- Outputs: 3.5 PO ↔ 3.5 LO, 4.4 BAL ↔ 4.4 LO (switched in settings). S/PDIF and USB Audio out **via USB-C**. No coax jack.
- Gain High / Medium / Low (PO 2 / 1 / 0.5 Vrms; BAL 4 / 2 / 1 Vrms).
- **No Bluetooth, no Wi-Fi.** BT/Wi-Fi stacks in the rootfs are shared HiBy platform code; ignore.
- Controls: power/volume knob (press = screen, turn = volume, long = power, >10 s = hard reset), Prev, Play/Pause, Next, Fn key; sample-rate LED.
- 3500 mAh. Dual microSD (2 TB each). Formats: DSF/DFF/ISO, WAV, APE, FLAC, WMA, AIFF, CUE, MP3, OGG, AAC, Opus (no ALAC listed).
- Userland (dump): MIPS32r2 LE, o32 hard-float, glibc 2.22, BusyBox (dd, od, awk, sed, blkid, fuser, mountpoint, chroot, pivot_root, losetup, md5sum; **no fsck.fat/fsck.exfat**), ntfs-3g, mkdosfs. **No Python/Lua, no libsqlite3** (SQLite 3.12.2 is statically inside hiby_player). rootfs.squashfs = 39.9 MB (lzo, 128 KiB blocks); partition size not in dump (`/proc/mtd`).
- Kernel (decompressed xImage): vfat, msdos, an out-of-tree `exfat` driver (`exfat_bdev_*` symbols), ntfs, fuse, iso9660, loop, squashfs.
- Init: BusyBox init, `/etc/inittab` → `/etc/init.d/rcS` runs S10mdev, S11*, S20urandom, S21mount_ubifs, S30dbus, S39_recovery, S40network, S43wifi, S50sys_server, S80_bt, S92_03_start_music_player. `/data` → `usr/data` (UBIFS `userdata`).

## Audio / Darwin
| Setting | Backend | Status |
|---|---|---|
| Output port (PO / BAL / LO) | ALSA `Output Port Switch`; jack `/sys/class/switch/headset/state`; priorities `ot_devices.json` (headset, balance, lineout, balance_lineout, spdif, usb) | ✅ |
| Gain L/M/H | ALSA `Gain Mode` (NJU72315; tables LDB/MDB/HDB) | ✅ |
| Volume 0–50, balance | ALSA `Left/Right Playback Volume` (NJU72315). Stock: index 0..50 (knob ±1 @0x44d760, max @0x42a860) through `ot_devices.json` VOLUMES (@0x73b300, identity) = the mixer value, so the control's 0..100 range is never driven above 50. The CFW keeps the same scale and ceiling: Darwin III / R2R behaviour above 50 is unknown | ✅ |
| DSD gain compensation 0–6 | ALSA `DSD Gain` | ✅ |
| Digital filter (11 Darwin .bin) | `echo <path> > /sys/devices/platform/jz-spi0.0/spi_master/spi0/spi0.0/filter_path` | ✅ |
| NOS | `…/spi0.0/osr_bypass` | ✅ |
| Digital out (S/PDIF / USB Audio) | USB host audio class + `ot_devices.json` `usb` port | ✅ CFW: `OUT_SPDIF` card 0 dev 1 (≤ 192 kHz), `OUT_USB` card 3 |
| Harmonic controller (2nd harmonic) | none: the hm200 driver exposes only `filter_path` / `osr_bypass` (+ firmware nodes nobody writes); no stock binary reads `harmonic_level`, `/data/harmonic.json` has no code reference (`rs2ii-stock-parity.md`) | ✖ dead code on the RS2 II |
| Customized presets (26 IEMs) | `local_harmonic.json` = filter + harmonic + NOS + port/gain hint | ✖ no stock binary reads the file; filter + NOS exist in the CFW |
| PEQ (10 bands: LS/PK/HS, freq, gain, Q, own on / off, pre-amp; presets /data/peq/*.peq, AutoEQ import), graphic EQ (10 bands, 8 styles, PCM ≤ 48 kHz, −3 dB headroom) | software DSP in hiby_player: MSEB → PEQ → graphic EQ | ✅ `engine.c` / `rs2player.c`, as stock since 2026-11-13 |
| MSEB | Reverse-engineered from stock `hiby_player` (module "MSEB", code 0x628300–0x62a2c0, descriptor 0x82c354, param table 0x82c3cc). 13 RBJ biquads (Q form; type 0 low shelf, 1 peak, 2 high shelf): temperature → 4 high shelves 33/231/1617/11319 Hz Q 0.4425 at −0.06 dB/step; bass ext low shelf 70 Hz Q 0.7289 ×0.25; bass texture peak 100 Hz Q 0.8571 ×0.2; thickness peak 200 Hz Q 0.6667 ×0.12; vocals peak 650 Hz Q 0.4041 ×0.125; female overtones peak 3 kHz Q 1.414 ×0.1; sibilance LF peak 5.8 kHz Q 0.9991 ×0.1; sibilance HF peak 9.2 kHz Q 0.9991 ×0.1; impulse response peak 7.5 kHz Q 0.4041 ×0.1; air high shelf 10 kHz Q 0.7289 ×0.25. Auto preamp: weighted 128-point response 20 Hz–20 kHz, 10-step bisection −100..100 dB, positive/negative excess ratio 0.2. Float32 path, int32 truncated out. Presets: list @0x55c140, click @0x55c300; Hiby seeds = `sa_mseb_defaul_value`[1] @0x7f2a10 (read on the device from stock's `hiby_player`: `ms_seeds_load`), "knight" only in unused layout text. | ✅ `mseb.c`, bit-exact vs stock |
| MQA 8× | proprietary decoder | stock player only |
| DSD output mode | `ot_devices.json` maps analog to DoP | ✅ CFW: DoP / PCM (own FIR) |
| Gapless, crossfade, ReplayGain, play mode, resume | player logic | ✅ `engine.c` |
| Speed, A-B | player logic | not in the CFW |

FPGA bitstream: `/data/vendor/misc/hm200.aje` on userdata. **Never wipe /data.**

## Display / power / input
| Setting | Backend | Status |
|---|---|---|
| Brightness | `/sys/class/backlight/backlight_pwm0/brightness` | ✅ |
| Rotation 180° | g-sensor `input3/orientation_status`; `JZFB_ROTATE` | ✅ |
| Framebuffer | `/dev/fb0`, `/dev/sa_hgl_dma` | ✅ |
| LED | `sgm31324-leds/led_pattern` | ✅ |
| Battery, charging | `power_supply/battery/capacity`; charge state from the UDC state + `usb/online` (+ `ac/online`, a wall adapter); charging from `battery/status` ("Charging"). No `mp2731-charger` on the RS2 II (power_supply: ac, axp_battery, battery, fusb302-typec-source-power, usb) | ✅ |
| Charge protection / limit | `power_supply/usb/charge_control_limit_max`, `constant_charge_current_max` | ✅ setter @0x47c020, profile @0x47c460, thermal @0x47ce40 (`rs2ii-stock-parity.md`) |
| Idle / sleep shutdown | player logic; power off = rs2player exit 44 → `run-player` unmounts the cards, `poweroff` | ✅ |
| Standby | `/sys/power/state` (suspend to RAM) | removed from the CFW: the unit does not come back |
| Buttons / knob with screen off | `keyboard_gpio` `disabled_keys` | ✅ |
| In-line remote | `/sys/devices/platform/earpods_adc/earpods_adc/earpods_adc_sw` ("on" / "off"), keys on event3 | ✅ |
| Quick panel (stock pull-down) | items: backlight, gain, NOS, MSEB, line out, balance, gapless, crossfade, sleep + now-playing | ✅ 11 tiles, up to 8 shown; stock's builder skips `usb_mode` on every model (@0x4e8fe0, `rs2ii-phase-c.md`) |
| Double-tap wake | manual lists it; firmware build hides it (`double_touch_wakeup:0`) | ⛔ |
| Car mode, UI themes, USB working mode, USB current limit | — | ⛔ |

## USB
| Setting | Backend | Status |
|---|---|---|
| Storage | configfs `mass_storage.0`; `/usr/bin/usb_dev_mass_storage.sh start|stop /dev/mmcblkNp1 …` (does **not** check whether the device is mounted) | ✅ — CFW goes through `cardctl.sh export` / USB-storage guard |
| USB DAC (Audio), native DSD | `/dev/uac_sa`; `f_uac_sa/dsd_native_enable` (kernel default). DAC feedback: stock's setter is an empty stub (@0x47cb40), not in the CFW (2026-11-13) | ✅ |
| adb (CFW only) | `adbon` (= `usb_dev_mass_storage.sh stop /dev/mmcblk0` + `S440adb start`) | ✅ |
| OTG storage | `dwc2/otg_id`, `typec/port0/port_type` | ✅ |

## Music library / microSD update
Stock (from hiby_player strings):
- Card events `MMC:INSERT/REMOVE` handled inside hiby_player; mounts `/dev/mmcblk%dp1` at `/data/mnt/sd_0`, `/data/mnt/sd_1` (option `utf8`). USB OTG via mdev → `/etc/mass_storage_inserting.sh` (`mount -rw -o sync`) → `/data/mnt/udisk_N`; removal = `sync; umount -l`.
- Stock writes to the card: `.temp/` DBs, `.hiby/*/cache` covers, `list_cover/`, `battery_log.txt`, `temperature_log.txt`.
- DB `/data/usrlocal_media.db`, or `/data/mnt/sd_0/.temp/usrlocal_media.db` with "store database on microSD"; also `image_cache.db`, `most_played.db`.
- MEDIA_TABLE schema (full, from strings): id, path NOCASE, name, album, artist, genre, year, dis_id, ck_id, has_child_file, begin_time, end_time, cue_id, character, size, sample_rate, bit_rate, bit, channel, format, quality, album_pic_path, lrc_path, track_gain, track_peak, ctime, mtime, pinyin_charater, album_artist; PK (id, path, cue_id).
- **Every scan is a full rebuild**: walk all cards into staging `MEDIA2_TABLE`/`MEDIA3_TABLE` (`synchronous=OFF, journal_mode=OFF`), then `DELETE FROM MEDIA_TABLE` + `INSERT … SELECT … ORDER BY pinyin_charater`; ALBUM2/ARTIST2/GENRE2/FORMAT2 rebuilt and swapped with `ALTER TABLE … RENAME`. Library blocked meanwhile; a power cut mid-scan with journal off can corrupt the DB. RS2II-only watchdog: "finalization timeout at %d tracks; requesting clean library exit".
- Already stored per row: path, size, ctime, mtime; per folder in `MANAGER_TABLE`: count, music_count, dir_count.
- Modes: Auto / Manual (manual = long-press Music on Home).

CFW (`player/library.c`, in rs2player; no SQLite):
- Flat tag cache `/data/rs2lib.tsv` (header `rs2lib 1`; path, size, mtime, track, disc, title, artist, album, album artist, genre), never on a card; the in-memory index (albums, artists, genres, album artists, formats, songs) is rebuilt after each scan.
- The scan walks the cards read-only in the background and reads tags only for new or changed files (size + mtime); the UI adopts the result on the main thread (`lib_poll`). On the device: `rs2player --libscan <root> <cache copy>`.
- Favourites `/data/rs2fav.tsv`, play counts `/data/rs2played.tsv`, saved MSEB presets `/data/rs2mseb.tsv`; covers `<card>/.rs2art`, else `/data/rs2art`.
- Sort: hanzi by toneless pinyin (`lib_collate`, `pinyin.h`).
- Not built: the SQLite scanner prototype (`libscan.c` / `libscan.py`, move detection by basename + size + mtime) stays in the RE folder `~/Desktop/rs2ii/tools/`, outside this repository; its design steps "quick check per card", "folder skip by mtime" and "offline rows" are not in `library.c`.

## microSD / USB-disk safety (`cardctl.sh`, busybox ash)
- Never formats; never runs a repairing fsck. Read-only checks only: FAT Linux state flag (FAT16 byte 37 / FAT32 byte 65), Windows FAT[1] clean-shutdown and hard-error bits, exFAT VolumeFlags (byte 106: dirty, media failure), plus `fsck.fat -n` / `fsck.exfat -n` if present (not in stock rootfs).
- Unknown / missing filesystem → not mounted (exit 3). Dirty / media errors / fsck errors → mounted **ro** with reason. NTFS → always ro (ntfs-3g).
- Options: vfat `noatime,utf8,shortname=mixed,tz=UTC,errors=remount-ro,flush`; exfat `noatime,iocharset=utf8`; unknown option → retry `rw|ro,noatime` keeping the mode.
- No double mounts. Umount = `sync` + clean umount, refuses when busy (never lazy); `gone` = lazy detach after physical removal.
- USB storage export unmounts first; if any card is busy, already-unmounted cards are remounted and nothing is exported. Unexport re-checks the card.
- `test_cardctl.py`: 18 tests on real FAT16/FAT32/exFAT/NTFS/zero/random images (mount/umount/gadget stubbed); image byte-identical afterwards; also under busybox ash. Mutation-checked.
- Not covered: real kernel mount on the device, the out-of-tree exfat driver, power loss during writes by other components.
- The CFW has no "Store database on microSD" (tag cache internal only) and no "Format microSD": nothing in it writes card structure. It does write `<card>/.rs2art` (cover cache) on a card mounted rw.

## Image and boot (`upt/`, output `out/upt/rs2ii.upt`)
- Since 2026-11-05 the CFW lives in internal flash (mtd2, 45 MiB); the boot-from-microSD image (`cfw/rootfs.sqsh`, chooser, 3-tries counter) is gone.
- `mkupt.py`: stock rootfs + rcS hook after S21mount_ubifs → `/etc/sdboot/boot.sh`, + `/etc/sdboot/{boot.sh, held, start, run-player, cards, usbdac, usbdrive}`, `/usr/bin/cardctl.sh`, `/usr/bin/rs2player`, fonts, `usr/share/rs2player/lang.tsv`, USB-storage guard; the dead Wi-Fi / Bluetooth stack removed (`DEAD`). squashfs lzo only (the kernel refuses the others).
- .upt shape = HiBy's: `genisoimage -r -J`, kernel stanza first (stock xImage bytes, required: without it recoveryd waits for `xImage.ok` forever), then rootfs; chunks `<img>.<NNNN>.<prev>`.
- `boot.sh`: CFW unless `/usr/data/sdboot/next` = stock (one boot) or ⏮ (KEY 165) is held at power-on (`held`); checks a pending flash note (`sdboot/flash`: rootfs md5 + size, 3 tries, then `flash.failed`).
- `run-player`: `/usr/data/rs2player.override` wins over `/usr/bin/rs2player`; exit 43 reboot, 44 power off (cards unmounted first); anything else (42 "Stock firmware", crash, missing binary) → `next=stock` and a reboot. HiBy's player can't be started in place (its display driver needs 8 MB contiguous at start).
- Tests: `test_upt.py` 11, `test_boot.py` 14, `test_cards.py` 41, `test_bootart.py` 1.

## rs2player (`player/`, binary `player/out/rs2player-mipsel`)
- LVGL 9.2.2 (fbdev to `/dev/fb0` RGB565 with pan, evdev touch + keys), tinyalsa, dr_libs, minimal static ffmpeg (decoders only, `ffbuild.sh`).
- Output: stereo, tries S32_LE, S24_LE, S16_LE in that order (the device refuses S32_LE and takes S24_LE); DoP has no S16 fallback. Devices: analog (card 0 dev 0) / S/PDIF (card 0 dev 1, ≤ 192 kHz) / USB audio (card 3). Analog board powered only while playing (`hw_board`).
- DSD: DSF / DFF / SACD ISO → DoP (bit-exact) or PCM at 176.4 kHz (own FIR); DST refused, as stock.
- DSP, PCM only, never DoP: MSEB (`mseb.c`, bit-exact vs stock under qemu, `mseb_ref/`; ≤ 96 kHz), graphic EQ 10 bands 31 Hz–16 kHz (PCM ≤ 48 kHz), PEQ 10 bands LS / PK / HS + pre-amp, balance, ReplayGain, fades; everything neutral = bit-perfect.
- USB DAC: `/dev/uac_sa` (ioctl 0 = stream state; native DSD format 2 → DoP), `f_uac_sa/dynamic_feedback`; see `rs2ii-phase-c.md`.
- State `/data/rs2player.state`, calibration `/data/rs2player.conf` (parsed once, written via tmp + rename).
- Tests: `test_player.py` 152 (headless UI, simulated framebuffer / touch / keys / audio sink).
- Feature status and what is unverified on the device: `rs2ii-stock-vs-cfw.md`.

## Boot, recovery, return to stock
NAND layout (from scripts): `kernel` + `rootfs` = main OS · `kernel2` + `rootfs2` = **recovery OS** (not in dump) · `ota` = `/dev/mtd5` boot flag · userdata UBIFS (`/usr/data`, `/data`).
- Boot flag: first 256 B of mtd5 = `ota:kernel` (main) or `ota:kernel2` (recovery). `/usr/bin/bootmode.sh [Recovery]` writes it. Second flag area at mtd5+0x20000 (cleared by hiby_player).
- Stock TF update: hiby_player → `bootmode.sh Recovery` → reboot → recovery reads `/sd_0/rs2ii.upt` → writes **kernel/rootfs only** → flag back to `ota:kernel`.
- Manual: forced upgrade mode with power off = hold **Prev + Power** (section 2) or **Play/Pause + Power** (section 9; the manual contradicts itself).
- `network_main_os_update_recovery.sh` can rewrite the recovery slot (network path; no Wi-Fi on RS2 II).

CFW rules:
1. Flash only `kernel`/`rootfs` via the stock `.upt` path. Never touch `kernel2`/`rootfs2`, mtd5 0x20000, or `/data/vendor`.
2. Keep `hiby_player` in the CFW rootfs: stock runs for one boot (Settings > System > Stock firmware, ⏮ held at power-on, or after an rs2player crash).
3. Return to stock = put HiBy's `rs2ii.upt` on TF1 → System upgrade, or button combo.
4. Before first flash: over adb dump `/proc/mtd` and `nanddump` every partition (esp. kernel2, rootfs2, mtd5) to TF.
5. A crashed or missing rs2player → the next boot is stock (`run-player`); the boot after that is the CFW again.
6. All card mounting / USB export through `cardctl.sh`; tag cache internal only.

## Open on the device
- 3.5 mm jack switch value; stock's action on unplug.
- USB DAC with a host that sends native DSD; in-line remote keys with the switch on; an OTG drive.
- Recovery (rootfs2) returning without writing with a 1 TB exFAT card: cause unproven.
- exfat driver: whether it accepts `noatime,iocharset=utf8` or the retry path is what mounts.
