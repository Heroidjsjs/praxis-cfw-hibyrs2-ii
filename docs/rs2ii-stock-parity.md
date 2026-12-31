# HiBy RS2 II — stock parity: charging, USB drives, USB DAC, volume (2026-11-04)

Card image fe8ff63d (player e8b8e37c), installed and booted; NAND upt e1e592e9 unchanged. Images in between: f3d96d78 (thermal), fc6946de (charge profile), 6e5b0dbc (USB drives + USB DAC).
### Verified identical to stock (spec page check)
- Kernel, all modules, FPGA driver `sa_sound_hm200.ko` and its loader (NAND S11 → `module_driver/sa_sound_hm200.sh`) are stock. The FPGA (Anlogic PH1P35MEG324) has its own flash; neither stock nor the CFW writes `firmware_load` / `force_upgrade` / `erase_flash`. Both write only `filter_path` and `osr_bypass`. The driver exposes nothing else (no harmonic / HDR attribute).
### Charging (hiby_player power loop @0x488228)
- One setter @0x47c020(max_power, limit_max, current_max) writes the gadget's `configs/c.1/MaxPower`, `usb/charge_control_limit_max`, `usb/constant_charge_current_max`, only what changed. A hold flag (@0x47c120) forces 10/100/0.
- Profile @0x47c460: UDC `/sys/class/udc/13500000.otg_new/state` CONFIGURED/CONNECTED (a computer) → 500/500/500; else `usb/online` (charger) → 2000/0/2000; else 10/100/0. Settings 8 (USB mode, default 1 = storage) and 95 (no charging in USB DAC mode, default 0) only matter in DAC mode.
- Thermal (@0x47ce40: `axp_battery/temp` / 10, 25 °C if unreadable): ≥ 50 °C off (state 2, UI event 385); 40–49 °C 1000/1000/1000 when the current is above 1000; under 50 from off → capped; under 40 → profile.
- CFW (rs2player `charge_tick`): the same, plus charge protection (80/90 %) as off. Cable/UDC polled every 1 s, temperature every 10 s. Device: Mac → 500/500/500 (was 780 untouched), log "battery 41 C: charging capped" then normal at 39 °C. The CFW's gadget is `adb_demo`, so the `android0` MaxPower write does nothing (as stock in test mode).
### USB drives (OTG)
- Stock @0x72dec0: `find /sys/devices/platform/jz-dwc2/dwc2/usb1 -name "sd%c"`, every volume at `/data/mnt/udisk_<bus-1>/disk_<n>`, n = first free of 1..12; sys_server mounts vfat/exfat (ntfs-3g). Kernel has usb-storage and Type-C role switching (tcpm / fusb302, otg_id).
- CFW: `cardctl.sh usb` lists sd* volumes under `jz-dwc2` (partitions, else the disk); `/etc/sdboot/cards` mounts them at udisk_0/disk_N (first free, mounted ones keep their place), lazy-detaches and rmdirs gone ones; rs2player's hot-plug signature now includes sd disks. Not yet tried with a real drive.
### USB DAC
- Stock `system_if_usb_select_device` @0x477c60: `uac_device_config.sh -v <vid> -p <dac_pid> -m "<company>" -n "<device>" start` with config.json's 0x32BB / 0x0004 / HiBy / RS2II (keys mapped @0x42e920). `usb_dac_init` @0x731f60: waits up to 5 s for `/dev/uac_sa`, stream thread @0x730d80: ioctl 0 = status (> 0 streaming, polled 100 ms), ioctl 1 = {format, rate, bits} (format 2 = native DSD), read() = stereo 32-bit frames, buffer rate*8/100 rounded to 8 (10 ms). DoP detected from 0x05/0xFA top bytes; native DSD (`f_uac_sa/dsd_native_enable` on/off) converted for its output layer.
- CFW: Settings > System > "USB DAC (adb off while on)" → `/etc/sdboot/usbdac on` (S440adb stop, stock script start, dsd_native off) and the engine plays /dev/uac_sa to the analog out (DoP → DOP_EN, PCM untouched); the library player is held. Off / restart → adb back (never persisted). Assumption: frames are always 32-bit (from stock's buffer size); not yet tried with a host.
### Harmonic Controller / Customized Presets (Joint tuning)
- `usr/resource/local_harmonic.json`: 26 earphone presets (digital_filter, harmonic_level 0–234, nos_enable, bass_boost_enable). No stock binary reads `harmonic_level` or that file; `/data/harmonic.json` (from `otaserver.hiby.com/app/earphoneSet/getEarphoneSet`) has no code reference. On the RS2 II it is dead code; filter + NOS already exist in the CFW.
### Volume (stock scale kept)
- Stock knob (@0x476760 sa-ring-keys → events 48/49 → @0x44d760): ±1 a click on 0..max, max @0x42a860 = 50 (or a per-port value when setting 117 = 1 — not traced). The index goes straight into ot_devices.json VOLUMES (@0x73b300 `Values[gain*101 + vol]`, identity 0..100) → mixer value = index. Stock never drives `Left/Right Playback Volume` above 50.
- CFW was 0..100 (mixer up to 100, twice stock's ceiling). Now capped at 50 (VOL_MAX), ±1 a click, Maximum volume slider 10–50, power-on 10–50, digital volume for S/PDIF/USB scaled ×2. Device check: CFW VOL 35 → mixer 35.
- Device after install: VOL 35 → mixer 35, charging 500/500/500 from the Mac.
- Tests: charge profile/protection/thermal 3, USB 7 + hot-plug 1, USB DAC switch 4 + engine 3, volume 2 (stock table identity checked from STOCK_RES). Player 90, image/scripts 73, cardctl 18, normal and ASAN.

## Remaining stock items, second pass (2026-11-04)
Reference: stock `set_functions.json` (RS2 II enabled items), `config.json`, `hiby_player` disassembly. Settings getter @0x42a340 / setter @0x42b280 (jump tables 0x7e4db0 / 0x7e5010).

### Volume: region lock, hearing warning, per-output level
- config.json `volume`: vol_warn_enable 1, lock_vol headset 45 / balance 40, warn_vol 35 / 30, default_vol 20 / 15. Output index @0x476f40: headset 0, lineout 1, balance 2, spdif 3, usb 4.
- Setting 117 (field 1896, default 1 @0x42c458) = region lock. While on: max = lock_vol (@0x42a860), the volume is clamped to it (@0x42bba0), and setting 114 (warning armed) = 117 at boot (@0x42cc90).
- Setting 125 (time zone) → @0x42b0c0: lock region = `Europe/` except Moscow, Samara, Saratov, Ulyanovsk, Astrakhan, Volgograd, Kirov, Kaliningrad; or Asia/Shanghai, Urumqi, Macau, Hong_Kong, Taipei. A zone outside → set(117, 0); nothing sets it back. Settings older than 20200826 → "disable vol warn" (114 = 117 = 0).
- Knob / keys (@0x44d760, @0x44d860) call @0x53cfa0 before applying: armed and new level > warn_vol → dialog `volume_long_time_high` ("Extended exposure to high volume can lead to hearing damage.", exception.ini) with a 5 s countdown (@0x53ce40). OK (@0x53cce0): 114 = 0, volume = warn_vol. Cancel (@0x53cc20) or the countdown: unchanged. Checked on the way down too.
- Setting 115 (output index, @0x42b438): saves the volume into the old output's slot and loads the new one's (on an output change @0x45f880).
- The DAP's stock zone is Asia/Tbilisi (`/usr/data/localtime` → `/usr/share/zoneinfo/Asia/Tbilisi`), so stock and CFW have no lock there.
- CFW: the same rules (lock 45 on 3.5 mm, 40 on 4.4 mm; no lock / warning on line out, S/PDIF, USB, which have no config entry); zone read from `/usr/data/localtime`; the lock off is one way (state `vol_lock`). Not reproduced: the 20 h dose re-arm (@0x488818).

### Time zone (stock Time setting)
- Stock keeps the zone as `/usr/data/localtime` → `/usr/share/zoneinfo/<zone>` (`/etc/localtime` links there). Names from `str/english/zones.txt` (CLDR).
- CFW: System > "Time zone: …" → region + city dropdowns (zones present in /usr/share/zoneinfo), sets the link, applies the region rule.

### Play through albums (album_skip)
- CFW: in order mode, an album's last track → the next album of the list it was opened from (all albums, the artist's, or the genre's). The list context is kept in the queue / resume string.

### USB DAC feedback (dac_feedback)
- Kernel f_uac_sa `dynamic_feedback` store (@0x8036dce8): kstrtoul base 10, != 0 → on; default 1. No stock writer found by string reference; the CFW option defaults to on (the kernel default). `/etc/sdboot/usbdac on 1|0` writes it at start; a change while on goes to the node.
- "No charging in DAC mode" (dac_charge_disable) is 0 in the RS2 II set_functions.json: not a stock RS2 II option.

### Language
- Stock's 13 languages less Thai (removed on request; language.ini order and names). Thai.ttf stays in the font chain for Thai file names / tags. `/usr/share/rs2player/lang.tsv` (170 strings): stock's own translation where its English matches (≈500 lines), the rest translated for the CFW (player/lang/mine.py; not reviewed by native speakers). Built by player/lang/mklang.py from own.tsv (ours) and stock's str/<lang>/*.ini (the earlier extract / stock / lang / mine scripts were removed 2026-11-13).
- Layout: setting titles wrap, library tabs pack into rows (LVGL flex never wraps grow items), nav words drop the icon when too long. Audited at Big text in all 12.

### SACD ISO
- Layout from sacd-ripper libsacd (scarletbook.h / scarletbook_read.c): Master TOC sector 510, 2-channel area TOC (TWOCHTOC), SACDTRL1 / SACDTRL2 / SACDTTxt, audio sector header (dst bit 0, frame infos bits 2–4, packets bits 5–7). Earlier recollection of the header bit order was wrong; checked against the source.
- CFW: `x.iso#N` = track N of the 2-channel area (multichannel only without one), plain DSD → DoP (DSD64, 176.4 kHz), frames by time code, gapless; ISO listed like a cue sheet (Files and library, ISO 8859-1 text). DST-compressed areas refused (no DST decoder in the CFW's ffmpeg; no DST test data available here).

### Build and checks
- Card image d9a04f44 (player 04a394a3, lang.tsv 170 strings, 12 languages). Installed: booted from microSD, player md5 and /usr/share/rs2player/lang.tsv confirmed on the DAP.
- Tests: player 98 (normal and ASAN, 2 skipped without the qemu MSEB reference), image/scripts 47 + cards 27, cardctl 18. Mutation checks killed on the ISO header bits, time-code filter, seek backoff, DST refusal, ISO listing (player and library), region rule, warn threshold / disarm / lock value, per-output save, album context, live DAC feedback write, translation lookup, tab row packing, time-zone link.
- Found by the full run: a use-after-free on a theme / language rebuild (text_size_apply refitted the deleted tab buttons and nav labels; spun forever). Fixed in ui_rebuild; the language and theme tests cover it.
