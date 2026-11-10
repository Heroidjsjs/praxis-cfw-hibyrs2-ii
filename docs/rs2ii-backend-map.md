# HiBy RS2 II — settings → firmware backend map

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
| Volume 0–100, balance | ALSA `Left/Right Playback Volume` (NJU72315) | ✅ |
| DSD gain compensation 0–6 | ALSA `DSD Gain` | ✅ |
| Digital filter (11 Darwin .bin) | `echo <path> > /sys/devices/platform/jz-spi0.0/spi_master/spi0/spi0.0/filter_path` | ✅ |
| NOS | `…/spi0.0/osr_bypass` | ✅ |
| Digital out (S/PDIF / USB Audio) | USB host audio class + `ot_devices.json` `usb` port | 🔧 verify |
| Harmonic controller (2nd harmonic) | not named; candidates hm200 `coef_input`, `phase_input`, `reg_write`; state `/data/harmonic.json` | ❓ strace |
| Customized presets (26 IEMs) | `local_harmonic.json` = filter + harmonic + NOS + port/gain hint | 🔧 blocked on harmonic |
| PEQ (9 bands: LS/PK/HS, freq, gain, Q, pre-amp), graphic EQ (stock ≤48 kHz) | software DSP in hiby_player | 🔧 |
| MSEB | Reverse-engineered from stock `hiby_player` (module "MSEB", code 0x628300–0x62a2c0, descriptor 0x82c354, param table 0x82c3cc). 13 RBJ biquads (Q form; type 0 low shelf, 1 peak, 2 high shelf): temperature → 4 high shelves 33/231/1617/11319 Hz Q 0.4425 at −0.06 dB/step; bass ext low shelf 70 Hz Q 0.7289 ×0.25; bass texture peak 100 Hz Q 0.8571 ×0.2; thickness peak 200 Hz Q 0.6667 ×0.12; vocals peak 650 Hz Q 0.4041 ×0.125; female overtones peak 3 kHz Q 1.414 ×0.1; sibilance LF peak 5.8 kHz Q 0.9991 ×0.1; sibilance HF peak 9.2 kHz Q 0.9991 ×0.1; impulse response peak 7.5 kHz Q 0.4041 ×0.1; air high shelf 10 kHz Q 0.7289 ×0.25. Auto preamp: weighted 128-point response 20 Hz–20 kHz, 10-step bisection −100..100 dB, positive/negative excess ratio 0.2. Float32 path, int32 truncated out. Presets (Hiby seeds, Knight) not located. | ✅ `mseb.c`, bit-exact vs stock |
| MQA 8× | proprietary decoder | stock player only |
| DSD output mode | `ot_devices.json` maps analog to DoP | omit |
| Gapless, crossfade, ReplayGain, speed, A-B, play mode, resume | player logic | 🔧 |

FPGA bitstream: `/data/vendor/misc/hm200.aje` on userdata. **Never wipe /data.**

## Display / power / input
| Setting | Backend | Status |
|---|---|---|
| Brightness | `/sys/class/backlight/backlight_pwm0/brightness` | ✅ |
| Rotation 180° | g-sensor `input3/orientation_status`; `JZFB_ROTATE` | ✅ |
| Framebuffer | `/dev/fb0`, `/dev/sa_hgl_dma` | ✅ |
| LED | `sgm31324-leds/led_pattern` | ✅ |
| Battery, charging | `power_supply/battery/capacity`, `mp2731-charger` | ✅ |
| Charge protection / limit | `power_supply/usb/charge_control_limit_max`, `constant_charge_current_max` | ✅ path, semantics unverified |
| Idle / sleep shutdown, standby | `/sys/power/state` | ✅ |
| Buttons / knob with screen off | `keyboard_gpio` `disabled_keys` | ✅ |
| In-line remote | `sa_earpods_adc` | ✅ |
| Quick panel (stock pull-down) | items: backlight, gain, NOS, MSEB, line out, balance, gapless, crossfade, sleep + now-playing | 🔧 |
| Double-tap wake | manual lists it; firmware build hides it (`double_touch_wakeup:0`) | ⛔ |
| Car mode, UI themes, USB working mode, USB current limit | — | ⛔ |

## USB
| Setting | Backend | Status |
|---|---|---|
| Storage | configfs `mass_storage.0`; `/usr/bin/usb_dev_mass_storage.sh start|stop /dev/mmcblkNp1 …` (does **not** check whether the device is mounted) | ✅ — CFW goes through `cardctl.sh export` / USB-storage guard |
| USB DAC (Audio), DAC feedback, native DSD | `/dev/uac_sa`; `f_uac_sa/{dynamic_feedback,dsd_native_enable}` | ✅ |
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

CFW incremental scanner — code in the RE folder `tools/`:
- `libscan.c` + `build.sh` → `libscan-mipsel`: static MIPS32r2 o32 hard-float, SQLite 3.47.2 built in, 1.5 MB. CLI `libscan <card_root> <db> [card]` → JSON counts; exit 2 = card not mounted (rows untouched), 3 = DB on the scanned card.
- Card safety: nothing under the card root opened for write; directories opened `O_NOATIME`; DB / WAL / temp files refused if inside the card (realpath, symlinks resolved). Diff + write in one `BEGIN IMMEDIATE` transaction; waits for concurrent writers (5 s busy timeout).
- Moves: key = ASCII-lowercased basename + size + mtime (case-only renames on FAT = move). Twins pair in path order (may swap stats).
- `libscan.py`: reference, same rules and CLI. `test_libscan.py`: 19 tests incl. strace audit, DB-on-card refusal, concurrent writer, case rename, random-churn equivalence with full rebuild. Mutation-checked. Passing: Python, C on x86-64 and aarch64, MIPS under qemu-user. Not yet run on the RS2 II.
- Implemented: steps 3–5 below (tags stubbed). Not yet: 1, 2 (folder skip), 6, 7.

Design:
1. Quick check per card: volume UUID + free blocks + root-dir mtime unchanged → done in <1 s.
2. Folder walk: `stat` only. Folders with same mtime + entry count are skipped.
3. Diff vs DB: added / removed / changed (size or mtime).
4. Moves → `UPDATE path`, keeps favourites and play counts.
5. Tags read only for new/changed rows, in background, WAL + `synchronous=NORMAL`, commit every ~200 rows.
6. Aggregates updated only for affected keys; sort via indexes instead of the pinyin-ordered copy.
7. Card removed → rows marked offline, not deleted; same card back → quick check only.
8. Fallbacks: "Check every file" toggle and "Full rescan" button.
Open: card UUID source, CUE/ISO multi-track files, pinyin sort column for CJK.

## microSD / USB-disk safety (`tools/cardctl.sh`, busybox ash)
- Never formats; never runs a repairing fsck. Read-only checks only: FAT Linux state flag (FAT16 byte 37 / FAT32 byte 65), Windows FAT[1] clean-shutdown and hard-error bits, exFAT VolumeFlags (byte 106: dirty, media failure), plus `fsck.fat -n` / `fsck.exfat -n` if present (not in stock rootfs).
- Unknown / missing filesystem → not mounted (exit 3). Dirty / media errors / fsck errors → mounted **ro** with reason. NTFS → always ro (ntfs-3g).
- Options: vfat `noatime,utf8,shortname=mixed,tz=UTC,errors=remount-ro,flush`; exfat `noatime,iocharset=utf8`; unknown option → retry `rw|ro,noatime` keeping the mode.
- No double mounts. Umount = `sync` + clean umount, refuses when busy (never lazy); `gone` = lazy detach after physical removal.
- USB storage export unmounts first; if any card is busy, already-unmounted cards are remounted and nothing is exported. Unexport re-checks the card.
- `test_cardctl.py`: 14 tests on real FAT16/FAT32/exFAT/NTFS/zero/random images (mount/umount/gadget stubbed); image byte-identical afterwards; also under busybox ash. Mutation-checked.
- Not covered: real kernel mount on the device, the out-of-tree exfat driver, power loss during writes by other components.
- Design: System screen has no "Store database on microSD" (DB internal only); "Format microSD" is the only path that writes card structure — explicit, confirmed twice.

## Boot from microSD (`tools/upt/`, output in `build/`)
- `build/rs2ii-hiby-format.upt` (md5 c8814b93fbc02a9efe44f5106369389f) — **flashed, works**. Same shape as HiBy's own `rs2ii.upt`: `genisoimage -r -J` (system LINUX, volume CDROM), kernel stanza first (stock xImage bytes) then rootfs. The earlier rootfs-only xorriso build froze in the updater. `mkupt.py --kernel <xImage>`; `--like <rs2ii.upt>` compares ISO headers. Chunks `<img>.<NNNN>.<prev>`, md5 list line N = md5 of chunk N-1; reproduces all stock ota_v0 files byte-for-byte.
- SD image `build/card/cfw/rootfs.sqsh` (md5 bb3cafb160ccbd39fc083d2d38add7f9, `mkupt.py … --player rs2player-mipsel --card-only`) = stock + `/usr/bin/rs2player` + `/etc/sdboot/{start,ok,run-player}` (start runs init scripts except S0*/S1*/S20/S21/S92, adb on, run-player in background, ok after 60 s) + USB-storage guard + cardctl. New card images need no reflash. Previous stock+adb image: md5 984f1eccca3f52b17dcdeb6dc143bf99.
- `run-player`: rs2player exit 43 → `sync; reboot`; any other exit (42 = "Stock HiBy player", crash, missing binary) → `exec hiby_player.sh`. Log `/tmp/rs2player.log`.
- Tests: `test_upt.py` (12, incl. rebuilding HiBy's original .upt and card-with-player; stock OTA scripts under busybox against simulated mtd partitions — exact bytes flashed, other partitions untouched, too-small refused before erase, corrupt chunk keeps the recovery flag; tree diff vs stock = only the hook; `sh -n`), `test_sdboot.py` (15, incl. run-player exit codes). Mutation-checked. Need root and a busybox without SH_STANDALONE (Ubuntu 22.04's 1.30 skips).
- Unverified: recovery OS code (not in dump) — whether it checks anything beyond the ISO contents (volume id etc.); compare with the original HiBy `.upt` via `mkupt.py … --like`. Not run on hardware.
- Limits: TF1 can't be exported over USB while booted from it; pulling TF1 while running = crash, next boot falls back to stock.

## rs2player (`tools/player/`, binary `build/rs2player-mipsel`, 3.6 MB static)
- LVGL 9.2.2 (fbdev flush to `/dev/fb0` with pan, evdev touch + keys), tinyalsa 2.0.0, dr_libs (FLAC, WAV, AIFF, MP3), ffmpeg n7.1.1 minimal static build, decoders only (`ffbuild.sh`: APE, AAC/M4A, ALAC, WMA 1/2/Pro/Lossless, Ogg Vorbis, Opus, WavPack, TTA, MKA).
- DSD: DSF (LSB/MSB-first) and DFF → DoP, 24-bit words in S32 (or S24) with 0x05/0xFA markers continuing across tracks; DoP rate = DSD rate / 16 (DSD64 176.4 k … DSD256 705.6 k, inside the analog rates in `ot_devices.json`). DST-compressed DFF refused. No S16 fallback for DoP.
- CUE: `x.cue#N`; FILE resolved case-insensitively and by basename with any playable extension; INDEX 01 (INDEX 00 fallback); files referenced by a cue are hidden in the folder list; cue opens as a track list; tracks of one file play gapless.
- Output: S32_LE stereo bit-perfect for integer sources (fallback S24_LE, S16_LE). Device selection Analog (card 0 dev 0) / S/PDIF over USB-C (card 0 dev 1, max 192 kHz, no resampler: higher rates are refused and skipped) / USB audio (card 3). PCM kept open across same rate + same DoP-ness + same device (gapless).
- MSEB (`mseb.c`): the stock algorithm (see Audio table), bit-for-bit identical output to HiBy's own code run under qemu (`mseb_ref/msebref` loads the stock `hiby_player` at its link addresses; needs `-mfp32` — an FPXX harness runs FR=1 and breaks the stock double compares). PCM ≤ 96 kHz only, never DoP, before the EQ. All sliders 0 = bypass (stock still round-trips through float). UI: switch, range ±20/±40/±100, 10 sliders.
- EQ: 10 peaking biquads (31 Hz–16 kHz, ±12 dB, Q 1.41, preamp = −max boost), double precision, off by default; all-flat = untouched; never applied to DoP. CPU cost at 384 kHz unmeasured on the X1600E.
- UI: Playing / Library (TF1, TF2, USB; folders, cue sheets, files) / Settings (audio device, analog output port, gain, Darwin filter, NOS, EQ, brightness, Stock HiBy player, Reboot). Fonts: stock `default.otf` via tiny_ttf, Montserrat fallback. LVGL log off.
- Keys: VOLUMEUP/DOWN, play/pause, next/prev, POWER = screen off; REL axis = knob. Volume capped 30 % on first run. State `/data/rs2player.state` (64 keys); calibration `/data/rs2player.conf` (`touch_swap_xy`, `touch_inv_x`, `touch_inv_y`).
- `test_player.py` (20; + MSEB bit-exact vs stock at 44.1/96 kHz for 6 slider sets, MSEB in playback with 192 kHz bypass): bit-perfect FLAC/WAV/AIFF/32-bit 384 k WAV/APE/ALAC/WavPack/TTA; AAC/Opus/Vorbis/WMA/MP3 level + length; DSF+DFF exact DoP; DST refused; CUE tracks (FLAC and WavPack) concatenate to the whole file; UI browse/gapless/rate change, cue browse + gapless, S/PDIF 192 k limit, EQ −12 dB band, flat EQ bit-perfect, DoP bypass, settings persistence, stock exit 42. Pass on x86-64 and MIPS under qemu. Needs `MAC` (Monkey's Audio, built from fernandotcl/monkeys-audio) for the APE test.
- Not in rs2player (stock player via Settings): MQA (proprietary), MSEB presets, Darwin harmonic control (mechanism unknown), DSD ISO / DST, USB DAC input mode (`/dev/uac_sa` ioctl ABI unknown; stock: `uac_device_config.sh` configfs gadget + `/dev/uac_sa` prepare/get-info ioctls + read).
- Unverified on hardware: fb pixel format/pan, touch axes, key codes, mixer control strings, S32 at every rate, DoP detection by the Darwin FPGA, card 0 dev 1 / card 3 behaviour, volume ranges.

## Boot, recovery, return to stock
NAND layout (from scripts): `kernel` + `rootfs` = main OS · `kernel2` + `rootfs2` = **recovery OS** (not in dump) · `ota` = `/dev/mtd5` boot flag · userdata UBIFS (`/usr/data`, `/data`).
- Boot flag: first 256 B of mtd5 = `ota:kernel` (main) or `ota:kernel2` (recovery). `/usr/bin/bootmode.sh [Recovery]` writes it. Second flag area at mtd5+0x20000 (cleared by hiby_player).
- Stock TF update: hiby_player → `bootmode.sh Recovery` → reboot → recovery reads `/sd_0/rs2ii.upt` → writes **kernel/rootfs only** → flag back to `ota:kernel`.
- Manual: forced upgrade mode with power off = hold **Prev + Power** (section 2) or **Play/Pause + Power** (section 9; the manual contradicts itself).
- `network_main_os_update_recovery.sh` can rewrite the recovery slot (network path; no Wi-Fi on RS2 II).

CFW rules:
1. Flash only `kernel`/`rootfs` via the stock `.upt` path. Never touch `kernel2`/`rootfs2`, mtd5 0x20000, or `/data/vendor`.
2. Keep `hiby_player` in the CFW rootfs → boot menu switches to stock player without reboot.
3. Return to stock = put HiBy's `rs2ii.upt` on TF1 → System upgrade, or button combo.
4. Before first flash: over adb dump `/proc/mtd` and `nanddump` every partition (esp. kernel2, rootfs2, mtd5) to TF.
5. Failed-boot counter: done in sdboot (3 tries → stock).
6. All card mounting / USB export through `cardctl.sh`; DB internal only.

## Next RE steps
- Harmonic: `adbon`; `strace -f -e trace=open,write,ioctl -p $(pidof hiby_player)` while moving the slider.
- MSEB: same strace while moving one MSEB slider.
- Confirm which button combo enters recovery; dump recovery to see its `.upt` checks.
- Library: first on-device run of `libscan-mipsel` against a real card (timing on X1600E).
- Cards: on device, confirm the exfat driver accepts `noatime,iocharset=utf8`; consider shipping static `fsck.fat`/`fsck.exfat` (-n only).
