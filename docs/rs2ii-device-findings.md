# HiBy RS2 II — on-device findings

- **Why the DAP still booted stock:** sdboot log "card /dev/mmcblk0p1 not mounted (cardctl exit 3)". The 128 GB TF1 is FAT32 with OEM "MSDOS5.0", serial 0, no label; busybox `blkid` prints nothing for it → empty fstype → exit 3 → fallback. Fix: `cardctl.sh` detects FAT32/FAT16/exFAT/NTFS from the boot sector (0x55AA + `FAT32`/`FAT`/`EXFAT`/`NTFS` strings), blkid only as fallback. cardctl lives in NAND → **reflash needed**: `build/rs2ii.upt` (md5 6e5b1e9f415034b5997c729f45a0e113, also on TF1 root). Card image `cfw/rootfs.sqsh` md5 0b0bff517eaac3c231989a97e690c1c6.
- Stock adb: Settings → About, tap the title ~10× (test mode). Serial `ingenic_`. Stock `hiby_player.sh` reboots when hiby_player exits.
- fb: jzfb RGB565 (r11 g5 b0), 480×800, virtual 480×1600, line 960, displayed page yoffset 800; fb `read()` returns page 0 only (use mmap). rs2player renders native RGB565.
- Input: event0 md-gpio-keys (POWER 116, PREVIOUSSONG 165, FN 464), event1 jz adc keyboard (NEXTSONG 163, PLAYPAUSE 164), event2 sa-ring-keys (knob = KEY_RIGHT/KEY_LEFT), event3 earpods_adc, event4 sitronix_ts_i2c (MT, x 0..479 y 0..799, kernel defuzzes positions — injected taps must jump away first).
- ALSA: only pcmC0D0p + controlC0, no /proc/asound. Mixer controls are all INTEGER: DOP_EN, DSD Gain 0..3, Gain Mode 0..2 (Low/Medium/High), Left/Right Playback Volume 0..100, Output Port Switch 0..7 (1 3.5 LO, 2 3.5 PO, 3 4.4 BAL, 4 I2S/S/PDIF, 5 none, 7 4.4 BAL LO; from `ot_device_analog_switch_port`). Darwin `filter_path` is write-only. S32_LE refused by hw_params, S24_LE accepted.
- tinyalsa: `SNDRV_PCM_IOCTL_SYNC_PTR` → ENOTTY (struct size mismatch with kernel 4.4), so tinyalsa never auto-prepares → writes failed with EBADFD. rs2player now calls `pcm_prepare` itself. FLAC 44.1 plays, ~3–8 % CPU.
- Long list labels must be LV_LABEL_LONG_DOT (scrolling labels pinned the CPU at 100 %).
- Some TF1 folder names contain literal `?` on disk (kernel returns them), not a font issue.
- Card image md5 4baba19a716dc1eb25e8a994f240ae1c (booted and verified): tap fixes (transport on touch-down, indev 10 ms, quick taps latched), album art (`cover.c`: embedded via libavformat, else cover/folder/front/any image; JPEG via ffmpeg mjpeg lowres, PNG via stb_image ≤2.6 MP; folder thumbs cached in /data/rs2art), vinyl Playing page (label = cover at 60 % width, disc 76 %, tap to spin, 8° steps ≈25 fps, ~40 % CPU spinning), `run-player` honours /usr/data/rs2player.override.
- TF1 was mounted ro because of the FAT dirty flag; the image was swapped over adb with a temporary remount rw. Still needs Disk Utility First Aid (clears the flag, reclaims the old image's orphaned clusters).
- `device_commit_files` overwriting an existing path can lag/keep the old content: commit to a new file name and verify md5.
- Player build e16235dd installed as /usr/data/rs2player.override (internal storage, survives reboots, wins over the card image's /usr/bin/rs2player; delete it to fall back). Record spins at 12 s/turn in 2° steps (~15 fps, ~23 % CPU); volume bar removed from Playing (knob + status bar); Settings split into tabs Output / Music mode (Darwin filter, NOS) / EQ / MSEB / System. 23 tests incl. tab visibility and spin start/stop.
- POWER key toggles screen off (backlight 0) and the player ignores touches until it is pressed again.

## Shortcut pull-down panel (stock parity)
Stock: `usr/resource/layout/theme1/hiby_pull_down_menu.view`. It has a top bar, 84 px tiles at y=100, a brightness slider (`pull_down_menu_bklight_pb`) and a now-playing card (prev/play/next, play mode, favourite). Its functions are listed in `pull_menu_fun_img_path_0..10`: screen off, NOS, MSEB, output, gain, USB mode, balance, crossfade, gapless, digital filter, sleep. `set_functions.json` has `pull_menu_type: 1`. Strings live in `str/english/sys_set.ini` and `system_ui.ini` (UTF-16).
CFW (rs2player build 6c6c1f4f, at `/usr/data/rs2player.override`):
- Open: tap or drag down on the status bar. Close: swipe up or tap the handle. pnl needs LV_OBJ_FLAG_GESTURE_BUBBLE removed.
- Tiles: Screen off, Gain (L/M/H), NOS, MSEB, EQ, Output (opens Settings), Digital filter (opens Settings), Sleep timer (off/15/30/60/90).
- The brightness slider stays in sync with Settings.
- The now-playing card has a play mode (order / repeat all / repeat one / shuffle) saved as state `play_mode`. `eng_pick()` is in engine.c.
- Sleep timer expiry: pause, then a msgbox with Cancel, then `sync; poweroff` after `sleep_grace_ms` (30 s). Test conf: `sleep_minute_ms`, env `RS2_POWEROFF`.
- Not done:
  - crossfade: breaks bit-perfect and gapless playback;
  - gapless toggle: playback is always gapless;
  - USB mode: gadget ABI unknown;
  - balance;
  - favourites: no database;
  - drop down / pull up choice and tile selection.

## Glass theme, font, sleep fix (build f1f5eb2d)
- Palette: uxintace teal (#031716 #032F30 #0A7075 #0C969C #6BA3BE #274D60). Text is #D8E6E6, muted #8FAFB8; both are at least 7:1 on the background.
- Theme: `th_apply` is layered on the LVGL default theme (`lv_theme_set_parent` + `apply_cb`; needs `src/themes/lv_theme_private.h`).
  - buttons and dropdowns: glass (`st_glass`, a 72/255 sky→slate gradient with a 1 px white border at 34/255);
  - CHECKED or PRESSED: solid teal (`st_on`);
  - menus and msgboxes: opaque (`st_popup`).
- Blur: no live blur. Each backdrop is computed once:
  - pipeline: a 60x100 grid, 3x box blur, then bilinear upscale with Bayer dither to RGB565 (768 KB each);
  - default backdrop: teal gradient with light pools;
  - Playing page: the cover art at half saturation, mixed 72% toward the background;
  - shortcut panel: read the framebuffer on open, then blur and dim it.
- Font: `/data/rs2player.font` (title weight: `/data/rs2player-bold.font`), falling back to the stock default.otf. Ships Source Code Pro Regular / Semibold (OFL; Inter until 2026-12-30). Not SF Pro: Apple's licence limits SF to Apple platforms.
- `/data` → `/usr/data` (ubifs, 27 MB free).
- Sleep tile bug: the cycle used to be derived from floor(minutes left), so a second tap stayed on 15. It now uses an explicit step index `sleep_k`. The caption ("15 min") fits the tile; a "…"-truncated label can't be found by `tapt`.
- New tests: `test_sleep_tile_cycles` and `test_panel_tap_sweep`; 28 tests in total.

## Card image 0b9de6bd (installed 2026-11-02)
- Contents: player 22b638fb at `/usr/bin/rs2player`, plus Inter Display at `/usr/resource/fonts/rs2player[-bold].font` (license in `rs2player-font-license.txt`).
- Build: `mkupt.py <stock rootfs> <out> --player <rs2player-mipsel> --card-only`. mkupt copies `player/fonts`.
- Font lookup order: `/data/rs2player[-bold].font`, then the image font, then the stock default.otf.
- Install:
  1. 42 MB image: split to the Mac and reassembled there; md5 checked.
  2. Temporary `remount,rw` of the card (it was ro because of the dirty flag).
  3. Write the image and md5 as `.new`, `drop_caches`, verify the md5.
  4. `mv` both into place, then `adb reboot`.
- Removed `/usr/data/rs2player.override` and the `/usr/data` fonts. The card image is now the source of truth.
- Re-create the override only for quick dev pushes: it shadows the card's player until it's deleted.
- Tests: player 28 OK; upt + sdboot 27 OK.

## Stock switch + knob (image 00cfe6f0, player 72e32f88; 2026-11-03)
- Root cause of "can't go back to stock":
  - Stock's display driver (`/dev/sa_hgl_dma`, dmesg "sahd_open: malloc hgl memory error") needs an 8 MB physically contiguous DMA buffer (order 11) when hiby_player starts.
  - It fails if RAM is fragmented: after rs2player has run, or after sdboot md5-hashes the 42 MB image at boot (the `tries` fallback).
  - Result: hiby_player keeps running, but the screen stays on the HiBy logo or the last CFW frame.
  - drop_caches + compact_memory don't help (largest free block stays at 1 MB).
- Fix: "Stock firmware" (exit 42), crashes and a missing binary all go through run-player, which creates `cfw/disabled` on the card (remounting it rw if needed) and reboots.
  - sdboot checks `disabled` before reading the image, so stock boots clean. Verified on the device: no allocation failure, user confirmed stock UI works.
  - Back to CFW: delete `cfw/disabled`.
  - Only if the card can't be written: in-place `exec hiby_player.sh` as a last resort.
- In stock with USB connected, the card is exported as mass storage (`mass_storage.0/lun.0/file=/dev/mmcblk0`) while also mounted locally. Release it with `echo > .../lun.0/file` after the Mac ejects it.
- Why the card always reads dirty:
  - byte 65 (Linux state) is set by stock's unclean unmounts; macOS never clears it;
  - the FAT[1] clean bit is still 0 after macOS First Aid.
  - cardctl keeps the card ro; CFW writes use a temporary remount.
- Knob (KEY_POWER), same as stock:
  - short press: screen off/on;
  - held 2 s: "Power" dialog with Cancel / Reboot / Power off. It opens while held and wakes the screen.
- Settings > System: Power off / Reboot / Stock firmware, each with a confirm dialog. Power off runs `sync; poweroff` (stock uses poweroff too).
- Script commands: `keydown N` and `keyup N`.
- Tests: player 30, upt + sdboot 27.
  - New: `test_knob_short_press_screen_long_press_power_menu`, `test_power_off_button_asks_first`, `test_stock_firmware_button_exits_42`.
  - Supervisor rc → `cfw/disabled` + reboot.
  - `test_disabled_on_card` asserts md5sum is never run.

## Stock System / Play parity, text size, UI audit (image 5321833b, player c7adac68; 2026-11-03)

### Stock research (set_functions.json, RS2 II enabled items)
- sys_set: language, backlight_set, fn_key, color, font_size (Default / Middle / Big), dac_feedback, time_set, powersave_switch, sleep_switch, charge_protection, battery_percent, standby, line_control, led, lock_key, volkey_locked, pull_menu_type, screensaver, rotation, restore, upgrade, certificate, about.
- play_set: eq, peq, music_update, update_type, play_mode, output, dsd_output, dsd_gain, break_point (resume Off / Track / Position), gapless_play, timed_pause_playback, max_vol, digital_volume_max, default_vol (Memory / Fixed), fade, gain, replaygain_type (Off / Track / Album), balance, file_skip, album_skip, auto_scroll_playplane, lyric_size, lyric_color.

### Implemented in rs2player (Settings > Play / System)
| Stock item | rs2player |
|---|---|
| play_mode | Play mode dropdown, synced with the shortcut panel |
| break_point | Resume at power-on: Off / start of track / last position. `/data/rs2player.resume` (folder, track, frame), saved on pause, track change, every 30 s, exit, power-off. Restored paused. Card gone → library |
| default_vol | Power-on volume: last used / 10–50 (stock scale) |
| max_vol | Maximum volume 10–50 (stock's ceiling; knob and start-up clamp). Per output: level kept per output (3.5 mm / 4.4 mm / line out / S/PDIF / USB), as stock's setting 115 |
| balance | ±10 dB, PCM only |
| replaygain_type | Off / Track / Album (album falls back to track). Gain held under the tagged peak. FLAC (Vorbis comments, any case) and ffmpeg formats (APEv2 / ID3 / MP4 keys). Off and balance 0 = untouched samples (bit-perfect) |
| timed_pause_playback / sleep_switch | Sleep timer action: pause then power-off countdown, or pause only |
| gapless_play | always on (stated in the tab) |
| backlight_set / screensaver | Screen off after Never / 15 s … 10 min (default 1 min) |
| powersave_switch | Auto power-off when idle (nothing playing, no input): Never / 10 / 20 / 30 / 60 min, 30 s countdown with Cancel; held while a computer or a charger is on the cable (computer 2026-11-14; any charger 2026-11-28) |
| font_size | Text size Default / Middle / Big, live (fonts resized in place) |
| fn_key | Nothing / Play-pause / Screen on-off / Key lock (status bar shows LOCKED; only the knob press and Fn work) |
| lock_key / volkey_locked | Buttons with screen off; volume knob with screen off |
| line_control | Headphone remote buttons on/off (keys from the `earpods_adc` input device) |
| battery_percent | Battery % in the status bar |
| restore | Restore defaults: deletes rs2player state + resume, reboots; cards untouched |
| about | Version, free / total space per card, battery |
| language | 12 languages: stock's 13 less Thai (removed on request), language.ini order and names. `/usr/share/rs2player/lang.tsv` (170 strings): stock's own translation where its English matches, the rest ours (not reviewed by native speakers). Live rebuild; every screen audited at Big text in all 12 |
| album_skip | Play through albums: in order mode, an album's last track → the next album of the list it was opened from (all, the artist's, the genre's) |
| dac_feedback | USB DAC feedback switch (default on = kernel default): `f_uac_sa/dynamic_feedback`, written at USB DAC start and live while on |
| time_set (zone) | Time zone: region + city (zones.txt ∩ /usr/share/zoneinfo), `/usr/data/localtime` link as stock |

Second round (image b51b7d63, player 9609bda5): implemented from stock's own backends — see "Remaining stock items" below. Language, album_skip, dac_feedback and the time zone added in card image d9a04f44 (player 04a394a3; details in rs2ii-stock-parity.md). Not implemented:
- standby: removed after the device test (suspend to RAM does not bring the panel back);
- Thai UI language: removed on request (Thai.ttf stays in the font chain for Thai file names / tags);
- the hearing warning's 20 h re-arm (@0x488818).

### Fonts
- Screen: 3.55" 480x800 ≈ 263 ppi (Notebookcheck).
- OFL / free candidates measured (x-height / em, coverage):
  - Inter (text) 0.546, Latin / Cyrillic / Greek / Vietnamese, tabular figures;
  - Inter Display 0.516;
  - IBM Plex Sans 0.516, no tabular figures;
  - Roboto 0.528;
  - Noto Sans 0.536, 2 MB;
  - Atkinson Hyperlegible Next 0.496, no Cyrillic / Greek;
  - Lexend 0.525, no Cyrillic;
  - Source Sans 3 0.478.
- Choice (until 2026-12-30; since then Source Code Pro, the owner's Nord Glass design: see `nord-glass-design.md`):
  - Body: Inter text cut (highest x-height, made for small sizes). Replaces Inter Display for body text, which is a display cut tuned for ≥ 20 pt.
  - Titles: Inter Display SemiBold.
- Fallback chain: the UI font → stock `default.otf` (Source Han Sans: CJK, Kana) → `Korean.ttf` (Nanum) → `Thai.ttf` → the PRAXIS icons (`icons.py`, since round 10 of `nord-glass-design.md`) → Montserrat (LVGL symbols the set has no icon for).
- Text size px (body s / m, title l): Default 18 / 22 / 30, Middle 20 / 25 / 34, Big 23 / 28 / 38.

### Small-screen UI rules (enforced by the `audit` script command, tested at all three text sizes)
- Touch target ≥ 72 px = 7 mm at 263 ppi (≈ Apple 44 pt). Measured as the hit area LVGL uses: coords + ext_click_area, clipped by non-scrolling ancestors. Hit areas must not overlap. Dropdown options are one target tall.
- Text line ≥ 21 px (≈ 16 px type).
- Contrast: WCAG ≥ 4.5:1 against the rendered pixels around the label; 3:1 for large text and icons.
- Nothing off screen or clipped by a non-scrolling parent.
- Fixes it drove:
  - library rows, tabs (now a 2x3 grid), nav buttons, dialog buttons, panel controls all 72 px;
  - sliders: 10 px rails with 31 px ext hit area inside padded rows;
  - switch rows toggle on the whole row;
  - "on" gradient #3FB6BA→#0C969C (dark text 5.2:1);
  - C_MUTED #A7C4CB (was 4.15:1 on the lit backdrop);
  - dialog footers sized to content;
  - Montserrat 16 labels replaced;
  - dropdown lists capped to the screen width.
- Exempt: the 40 px status bar (screen-edge zone).

### Tests and tooling
- Player: 44 tests OK (2 skipped: APE / MAC). New: ReplayGain + balance (FLAC and ffmpeg tags, peak hold, saturation, playback path), resume (position / track start / off / card gone), max + power-on volume, screen timeout and screen-off keys, Fn actions + key lock, in-line remote toggle, idle power-off, sleep pause-only, restore defaults, About + battery %, play-mode sync, live text size, slider hit area, audit of every screen at all three sizes.
- Image: upt + sdboot 27 OK (checks Inter-Regular / InterDisplay-SemiBold in the image and the stock fallback fonts).
- Script commands added: `expect TEXT`, `expectno TEXT`, `audit`, `state KEY`, `rkey N`; `tapt` also matches a dropdown's selected text and taps the matching line of an open list.
- Test sink: `RS2_SINK_RT=1` paces the file sink in real time. `RS2_GAIN=bal,rg` applies gain in `--decode`.
- The /mnt/user-data/outputs rclone mount truncated an in-place rewrite of engine.c (size stuck at the old length). Edit in local scratch, then delete + copy + md5 compare.

## Remaining stock items (image b51b7d63, player 9609bda5; 2026-11-03)
Source for each: stock `hiby_player` strings, `str/english/*.ini` (UTF-16), `hl_json/hl_{sys,play}_set_a.json` (`_t` = switch, `<…_d` = dialog).
| Stock item | Stock mechanism found | rs2player |
|---|---|---|
| dsd_output (Native / DoP / PCM) | `dsdpcm_conv` class in hiby_player | DoP (default) or PCM: table FIR (Blackman sinc; DSD64 256 taps / 50 kHz, DSD128 512 / 50 kHz, DSD256 512 / 60 kHz), out 176.4 kHz, 20 kHz within 0.2 dB, aliases into 0–20 kHz ≥ 79 dB down (DSD64/128: 94 dB), full modulation = −6 dBFS. PCM path gets EQ/PEQ/balance/fades. Native: no analog backend found. Device, DSD128: the first version (352.8 kHz out, 64 KB per-byte tables) ran 0.46× real time; with 4-bit tables (8 KB, fits L1) and 176.4 kHz it decodes 2.0× real time at ~73 % CPU |
| dsd_gain 0–6 | ALSA `DSD Gain` (INTEGER 0..3 on this kernel, writable) | DoP: UI 0..6 scaled onto 0..3 (dB per step not measured); PCM: digital +N dB |
| fade ("Crossfade", switch) | "Set track fade" / "Set pause fade" (fades, not overlap) | fade-out 300 ms before pause, fade-in after resume / skip / seek; natural track changes stay gapless; never on DoP. Durations ours (not in the image) |
| digital_volume_max (switch) | — | S/PDIF + USB: on = full level, bit-perfect; off = knob as digital gain (0.6 dB per %) |
| peq | software DSP (9 bands LS/PK/HS, freq, gain, Q, pre-amp) | EQ tab: switch, band 1–9, type, freq (log 20 Hz–20 kHz), gain ±12 dB, Q 0.3–10, pre-amp −12..0; flat = bit-perfect |
| file_skip (switch) | — | queue end in order mode → next folder in browse order (depth-first, up through parents to the card root) |
| lyric_size / lyric_color | `lrc_path` in the DB | sidecar `.lrc` (BOM, multi-stamp lines), else LYRICS / UNSYNCEDLYRICS / ID3 USLT; current line on Playing (record shrinks to 78 %); size Small…Extra large; colour Orange/White/Grey/Amber per theme (stock: two RGB colours, playing / not played) |
| auto_scroll_playplane | — | "Open Playing when a track starts" switch |
| color (Light / Dark) | strings light_color / dark_color | Dark / Light palettes, live rebuild of the UI; both pass the audit |
| rotation 180° | `JZFB_ROTATE` refused by the fb ("fb not support rotation") | software flip in flush, touch and read-back |
| screensaver (album cover, dynamic cover) | vg_screensavers_hiby | at the timeout: the picture (the blurred cover, or the card's screensavers/ pictures, the next every 4 s) under a band with title, artist and time, for one more period, then screen off; any input dismisses (2027-01-01: Dynamic cover and the band) |
| clock / time_set | `date -s …`, `hwclock -w --utc`, `/etc/localtime` → `/usr/data/localtime` | status-bar clock Off / 24 h / 12 h; date + time rollers (each row 72 px) → `date -s` + `hwclock -w --utc`; time zone picker (see the System table) |
| standby (switch) | `/sys/power/state` (freeze standby mem), "the standby time has reached" | **Removed.** Device: `rtcwake -m mem` never woke; a knob wake left a blank blue-white panel and blue LED (LCD not re-initialised) and needed a hard reset. Stock's own standby hung the unit the same way. Screen off + auto power-off instead |
| led (switch) | `sgm31324-leds/led_pattern`: 11 register sets loaded by `module_driver/leds_sgm31324_add.sh`, numbered from 1; stock maps status 0→5, 1–4→1–4, 5→11, 6–10→6–10. No `leds/red` here | off = pattern 5 (all channels off, checked on the device); on = the pattern found at start, or 1 (stock idle, yellow) if it was 0 (never set) or 5 |
| charge_protection | `usb/charge_control_limit_max`, `constant_charge_current_max`, "hold at %d%%, limit=%d%%", "resume at" | Off / 80 % / 90 %: hold writes 0 to `constant_charge_current_max`, resume 5 % below restores it; original kept in state across restarts. Device: 0 → current_now 0, battery Discharging; restore resumes charging. `charge_control_limit_max` ignores 0 (reads back 2000), so it is left alone |
| pull_menu_function | pull_menu_fun_img_path_0..10 | Shortcut menu tile switches (8 tiles) |
| upgrade | stock flashes `.upt` via recovery | CFW-style: TF1/cfw/update/rootfs.sqsh + .md5 → md5 check → remount rw → replace card image → reboot. `.upt` stays with stock |
| certificate | `litegui/theme1/certificate/certificate.png` (480×800) | System > Certification shows it full screen; tap closes |
| volume lock / warning | config.json `volume` (lock 45 / 40, warn 35 / 30); setting 117 off when the time zone is outside the region (@0x42b0c0); dialog `volume_long_time_high` @0x53cfa0, 5 s | same rule and values (3.5 mm / 4.4 mm only); one-way off; OK = warn level + disarm, Cancel / countdown = unchanged. DAP (Asia/Tbilisi): lock off, as stock |
| SACD ISO | — | `x.iso#N`: 2-channel area (multichannel fallback), plain DSD → DoP, gapless, seek by time code; listed like a cue sheet. DST areas refused (no DST decoder) |

Tests: player 61 OK (2 skipped). New: DSD→PCM (rate, level, tone, gain, playback path, DoP unchanged; the table FIR equals the direct 1-bit FIR for DSD64/128/256 to 1e-6), PEQ (peak/shelves/pre-amp/flat bit-perfect, playback, UI writes band), fades (pause tail silent, resume ramps, off = hard cut), digital volume (S/PDIF scaled, max bit-perfect, analog untouched), play through folders (nested, ordered), lyrics (sidecar timing, embedded tag, Big text + XL lyrics fit), light theme + live switch, rotation pixel flip, screensaver timing, clock formats + set time, LED off (5) / on (found, or 1), charge hold on the current only / restart / resume, tiles, CFW update (none / bad md5 untouched / good installed), certification image, auto-open Playing; the audit covers both themes, five size/theme pairs, long tabs scrolled end to end, power and time dialogs. Image tests 27 OK.
Script: `status` prints the status bar. Test env: `RS2_DSD=gain`, `RS2_PEQ="pre;type,f,g10,q100;…"` (--decode), `RS2_DATE_CMD`, `RS2_CARD`, `RS2_REMOUNT`. State file now holds 256 keys.

Checked on the device (CFW, image b51b7d63):
- DSD128 DSF in PCM mode: "DSF DSD128 · PCM 176.4 kHz", position advances 40 s per 40 s wall clock, rs2player ~48 % CPU with the screen off (paused: ~0.6 %).
- LED switch: off → pattern 5, on → 1. Charge protection 90 % at 100 %: current_max 0, battery Discharging, usb current 0; Off → 780 restored, Full.
- Light theme and 180° rotation (display and touch inversion) work live; clock set earlier survives a reboot (RTC → hctosys).
- Not checked: lyrics display (no tagged track on the card), screensaver visuals, DSD Gain dB per step (needs a measurement), D2P at DSD256 (no file).
- Bring-up tools on the Mac (`tools/rs2kit`): `t.sh NAME 'x y'…` wakes the screen if dark and taps; `mkdrag.py` builds raw touch-drag event files; `adbq/k.sh DEV \NNN` injects a key (power = `\164` on event0, play/pause = `\244` on event1). Touches are ignored while the screen is off, so wake first.


## Library: Albums / Artists / Genres (image cb1cae89, player 97083055; 2026-11-03)
Stock (hiby_player strings, `layout/theme1/hiby_main_category.view`, `str/english/category.ini`):
- Categories: All, Files ("explorer"), Albums, Artists, Genres, Album Artist (+ Format label). `category_edit_icon.view`: the category screen is user-editable.
- SQLite: MEDIA_TABLE + ALBUM_TABLE / ARTIST_TABLE / ALBUM_ARTIST_TABLE / GENRE_TABLE (`PRIMARY KEY(name)` NOCASE), rebuilt every scan, listed by pinyin.
- Album tracks: `ORDER BY dis_id, ck_id`, numbered first, unnumbered by name, cue tracks after. Album opened from an artist: `album = ? AND artist = ?`; from a genre: `album = ? AND genre = ?`. Missing tags: strings `unknown_album`, `unknown_genre`.

rs2player:
- Library page sub-tabs Files / Albums / Artists / Genres (last one remembered). Albums: "Album · Artist", folder cover as thumbnail. Artists → their albums → tracks. Genres → albums with a track of that genre → those tracks (stock's album AND genre). Tapping a track queues that list from there. Resume restores an album queue (`@lib` entry in the resume file).
- Grouping: album = album tag (else the folder name). Key = album + folder ("CD1" / "Disc 2" subfolders count as their parent). Album artist can't be the key: on TF1 one album carried 11 different ALBUMARTIST values (per-track features). Stock keys by album name only, which merges every "Greatest Hits". Shown artist: the album's most frequent album artist (else artist). The Artists list is those. Order: disc, track, untagged last, path.
- Tags: libavformat headers only (no stream probing), covering FLAC / MP3 / M4A / APE / WV / Ogg / WMA / WAV / AIFF / DSF (ID3). DFF: no demuxer in our ffmpeg, so folder + file name. CUE: TITLE / PERFORMER / REM GENRE per track; the image file it points at is left out.
- Scan: at start and with Settings > Music mode > Rescan library. Runs in the background at nice 10. Cards are only read. Tag cache is `/data/rs2lib.tsv` (internal; written to a temp file then renamed); tags are reread only when size or mtime changes. A card that is out keeps its cached tags but leaves the library.
- Settings > Music mode > Library tabs: a switch per tab. One tab always stays on; a single tab hides the bar. Below them: track / album / artist / genre counts and Rescan.
- Device, TF1: 1745 tracks → 120 albums, 71 artists, 30 genres. First scan 40 s (1556 tag reads), cached rescan 5 s. Keyed by album artist instead, "Jazz Money" split into 11 albums.
- Lists capped at 3000 rows each.
- Not done: All songs / Album Artist / Format categories, A–Z jump, rescan on card insert, CJK pinyin sort (byte order).
- Tests: `test_library_scan`: grouping, disc / track order, compilation by album artist, case merge, disc subfolder, same name in another folder or by another artist, featured artists, untagged fallback, DSF ID3, cue tracks with the image excluded, card files unchanged, cache reuse, changed file re-read, card out / back in. `test_library_categories`: Albums / Artists / Genres navigation, queue order across discs, genre-filtered queue, resume. `test_library_tabs_setting`: hiding a tab, one-tab mode, last tab can't be turned off. `test_library_audit`: touch targets / contrast / clipping at Default and Big. The full suite also passes under AddressSanitizer (that run caught an argument-order heap overflow in the first build).
- Script: `libwait` waits for the scan; `tapt` / `expect` now match a whole label before a substring.

## Navigation after Apple's touch iPod (2026-11-03)
Reference: iPod nano 6th gen (touch screen + volume and Sleep/Wake keys, the closest Apple design to the RS2 II) and the HIG. Its user guide: swipe right = previous screen, hold = Home, drag down an index for a large letter, Music categories Playlists / Artists / Albums / Songs / Genres. HIG: hit region ≥ 44×44 pt and a press state on every control. Not taken: click wheel scrolling (the knob stays volume only), click sounds (no speaker), no file view (cards are drag-and-drop, so Files stays).
- Back control: a header in the library and in Settings: "‹ parent" plus title, hidden at the top level. The width is measured from the stored text (a dotted LVGL label holds the dots in its buffer). It is capped at 45 % and refit on a text-size change. Hold = top level. Replaces the ".." rows.
- Swipe right anywhere on Library / Settings = back one level. Own distance detector in the touch read, not LVGL's gesture (that needs >= 3 px per 10 ms read; a slow or stepped drag fell through to a click and played the row - found on the device). Sideways move > 40 px and > 2x vertical = swipe: `lv_indev_wait_release` (no click), released > 60 px right of the start = back. Drags starting on a slider / roller or with a dialog open are left alone. Verified on the device: stepped drag over an album track row goes back, nothing plays; a drag on an MSEB slider moves the slider; a drag on a Settings heading goes back.
- Letter index on long alphabetical lists (≥ 12 rows: folders, albums, artists, genres, songs). Shows the initials present (A–Z, else #), every n-th when they don't fit the height. Tapping or dragging scrolls that letter's first row to the top and shows a big letter until release. The rows end before the strip. It is laid out again on every visit (text size).
- Songs tab: every track by title, "Shuffle all" first (sets Shuffle, starts at a random song). A tapped song queues the list from there; resume restores it. Playback now also reads tags for WAV / AIFF / MP3 / DSF from the container header, so the Playing page shows the same title as the Songs list (it showed the file name).
- Settings: a drill-down list (Output, Music mode, EQ, MSEB, Play, System) instead of the 2×3 tab grid. A theme change rebuilds the UI and comes back into System.
- Slides: 160 ms ease-out sideways on going in / back. Script commands wait for them. The UI rebuild resets the counter (deleted objects' animations never complete).
- Audit additions: labels that must never be cut (library tabs, Settings rows, nav bar) are flagged "text cut off". The library tab bar wraps to a second row instead of truncating. The header row is 74 px with a 70 px back button so it never touches the list below; the audit caught a 1 px overlap.
- Tests (player): back control in files (names, top level, hold, no control at top), swipe back (on a row: back and nothing played, also slow (2 s) and on an album track row; at the top: nothing opens; vertical drags don't go back; a slider drag stays), letter index (letters, jump, big letter shown / hidden, short lists without, Default and Big), index re-layout after a text-size change, Songs + Shuffle all + resume, Settings drill-down (all sections, swipe, hold, Big text refit, theme rebuild), slides leave nothing shifted. Mutation-checked: the slider exclusion, the index re-layout, or the back-label refit each fails a test. Script commands: `back`, `backhold`, `hold TEXT` / `release`, `hdr`, `idx`, `idxbig`, `listtop`, `dragslider N`.

- Device test note: `--fbshot` reads the framebuffer, so a screenshot shows the UI even with the backlight off; touches are ignored while the screen is off. Wake first (`adbq/dr.sh` checks brightness, presses power, then plays a drag).

## Palettes, 56 px covers, fluid lists, 20 000 tracks (image 45094003, player 5628b091; 2026-11-03)
- Palettes (System > Theme colour): Graphite (dark) / Paper (light), after the reference hardware (K.O. II, dark audio units with one lit control): warm neutral greys, one signal orange (fills: play, progress, switches; orange text only for the current tab / selection and the format line), flat opaque surfaces, no backdrop under lists.
  - Eye-comfort rules, tested from the C table (`test_palette_comfort`): no #000 / #FFF; body text 7–15:1 (graphite 13.6, paper 12.7: AAA without black-on-white's 21:1 glare and halation); secondary, orange text and error ≥ 4.5:1 on every surface they sit on, the pressed grey included (graphite secondary raised A3A098 → AAA79F: 4.2 → 4.6:1 on a pressed row); text on the orange fill 6.0:1.
  - Graphite bg 1B1C1F, key 2A2C30, press 3A3C42, text E9E5DC, secondary AAA79F, orange FF6A2A (fill) / FF8A50 (text). Paper bg E4E2DD, key F0EEE9, press D3D0C9, text 1E1F21, secondary 57554F, orange FF6A2A / 9A3409.
- Row covers 40 → 56 px beside a title and a detail line (row 72 px). Test: `test_album_rows_56px_covers_text_and_press` (56×56 at x 12, text drawn, whole row greys on press).
- Lists are virtual (iOS table view): 16 pooled rows + a spacer for any length; a build is data only. Each row's two text lines are drawn once (bind / press) into an opaque canvas in the screen's format; labels stay as invisible stand-ins (taps, tests, audit). Glyph blending was 60 % of a scroll frame.
- Measured on the DAP (MIPS, headless RGB565 runs on the device, `adbq/hl.sh`):
  - Albums scroll frame: lv_list 32 ms → virtual list 25.6 → row canvases 12 ms avg (max 67 → 23); 20 000-song list 18–19 ms.
  - Album open slide 19–22 ms/frame, back 11–12, Settings section 10–14, tab switch one 18–21 ms frame, record spin 16 ms per redraw at 15/s (tap-to-spin only; nothing drawn off the Playing page).
  - Draw buffer H/8 vs H/2 vs H: no difference on the device; kept H/8.
  - Headless RS2_565 now copies rows like the device (frames representative; host 2.0 → 0.7 ms).
- 20 000 tracks: library strings in one arena per library, names interned; a rescan looks tags up in the shown library (two copies in memory, not three); Songs sorted with the library build (scan thread), not on tap; the scan stats each file once (fstatat), not twice.
  - DAP, 20 000 one-byte files in one folder on internal flash, tags from the cache: whole process peak 10 MB; 17 row objects for 20 001 rows; every initial reachable; Songs first open 218 → 92 ms; index jump 102 → 68 ms; Albums 123 ms; that one folder in Files 0.5 s warm / 4.2 s cold (ubifs: `ls -1` cold 9.0 s, warm 0.7 s); background rescan 26 → 16.5 s (cold flash I/O; `ls -l` alone 4.9 s). The library shows from the cache at once; the rescan runs below playback and the UI.
  - Host test `test_library_20000_tracks`: library in < 3 s, pools constant on every tab, scroll cost ≤ an 18-song list's, index, end of list reachable, memory delta < 12 MB on 64-bit (was 24 MB).
- Status line: at Big text "22:57  3.5 mm headphone · Medium  VOL 33  100%" was wider than the bar and lost its left end (clock) on the device. Now the output port, then the gain, drop out until it fits; clock, LOCKED, volume and battery stay; anything still too wide ends in "..." on the right. The label is in the audit's must-fit set. Verified on the DAP: "23:17  Medium  VOL 33  100%".
- Bugs found and fixed: letters the index strip couldn't draw were unreachable (Q was 800 rows from P) — the finger now maps over all initials and the large letter names it; `--cover` leaked its pixels; a fatal signal now logs pc / ra / address to the log.
- Device memory: 56 MB total, ~31 MB available with the player running (RSS 6.9 MB). Exec failures (SIGSEGV before main) seen only while 20 000 test files filled the kernel's inode cache (slab 17.7 MB) and test files filled /tmp — gone after cleanup.
- Tests: player 75 OK normal and ASAN (3 skipped); image 27 OK.
- Tools: `RS2_PERF_FRAMES=1` (each frame's ms + main-loop stalls > 30 ms), perf line `box=` (area redrawn), script commands `perf`, `mem`, `listinfo`, `listgo N`, `idxgeo`, `holdxy X Y`, `libwait` prints its time; `adbq/hl.sh` / `h20.sh` (headless on the DAP), `ms.sh`, `pi.sh`, `dr.sh`.

## Two TF slots, Eval logo, firmware chooser (NAND upt e1e592e9, card image 11f5ef32, player c9f308af; 2026-11-04)

### How stock handles TF1 / TF2 (reverse-engineered)
- hiby_player startup (fn @0x72e8c0): opens `/dev/sa-config` and reads the slot count with ioctl 0xffff00e2 and the board name with ioctl 0xffff00f0. If there are 2 slots and the board is "rs2ii" or "RS2II", it sets "slot reverse" (log: `block num:%d, slot reverse:%d`).
- Slot = SD controller, never the mmcblk number (fn @0x72e020): `readlink /sys/class/block/mmcblkN` is searched for `md_ingenic,mmc.0` / `mmc.1`. With reverse set, **mmc.1 → slot 0 = TF1 = /data/mnt/sd_0** and **mmc.0 → slot 1 = TF2 = /data/mnt/sd_1**.
  - Device node: `/dev/mmcblkNp1` if it exists, else `/dev/mmcblkN`.
  - Slot 0 exports through `mass_storage.0`, slot 1 through `mass_storage.1`.
  - Mounting goes through sys_server: `MOUNT:MOUNT:<dev> <dir>` → `mount -t vfat,exfat`, or ntfs-3g for NTFS. Hot-plug is uevent → `MMC:INSERT/REMOVE`.
- Kernel numbering is probe order. A lone card is always mmcblk0. With both cards, either card can be mmcblk0.
  - Seen on the device, two boots: TF1 = mmcblk1 and TF2 = mmcblk0; another boot, the reverse.
  - The old CFW used mmcblk0p1 as TF1, so with both cards in it mounted TF2 and fell back to stock: sdboot log `fallback to stock: no cfw/rootfs.sqsh on card`.
- **Firmware update with both cards: HiBy's recovery (kernel2/rootfs2) hung.** It most likely reads the upt from mmcblk0, which was TF2. Fix: flash with TF1 only. Power-off mid-update is safe: mtd5 stays `ota:kernel2`, so the recovery runs again.
- **TF2 misidentified at boot (kernel/hardware, before any rootfs).** On some boots mmc0 reads the 1 TB card as "SD032 30.6 MiB": CID `035344534430333280ffffffff00623f`, serial ffffffff, RCA d555 (TF1's). Good boots read "SN01T 954 GiB".
  - dmesg shows `md_ingenic,mmc.0: Shared power GPIO 91`. Bad reads come at ~1.70 s, good ones at ~1.89 s. A re-seat fixes it.
  - Restarting mmc.0 (platform unbind/bind) crashed the CFW: TF1 went too. So it is not used.

### CFW
- `cardctl.sh slot TF1|TF2` gives the device by controller, same mapping as stock (env CARDCTL_SYS/DEV/TF1_HOST/TF2_HOST).
  - sdboot finds TF1 by slot. A card alone in TF2 is never the boot card; stock mounts it at sd_1.
  - `/etc/sdboot/cards` brings sd_1 in line with slot TF2: mount, lazy detach when the card is out, remount when it comes back under a new number.
- Bug found on the device: `/etc/sdboot/start` ran `cards >> cfw/boot.log`. TF1 is read-only (dirty), and a failed redirect makes ash skip the command, so TF2 was never mounted at boot. Log lines are now written separately from the commands.
- rs2player hot-plug:
  - Once a second it compares the mmcblk entries of /sys/class/block (name plus inode, so a quick re-seat counts). On a change it runs `/etc/sdboot/cards`, then rescans the library and updates Files and About.
  - Verified on the device: TF2 mounted 0.6 s after the kernel saw it.
  - If TF2's controller has a device but sd_1 isn't in, Files shows "TF2 can't be read · Take the card out and put it back in" and About shows "TF2: can't be read" (seen on the device on a bad boot).
- Boot logo: "Eval" (Inter Display SemiBold, Graphite palette, one orange bar).
  - It replaces `/etc/logo{,1,2}.jpeg` in the NAND rootfs with stock's exact BMP format: 66-byte header, BI_BITFIELDS RGB565, bottom-up.
  - `S11jpeg_display_shell` is unchanged; it picks a logo by the mtd5 theme.
  - Generated by `upt/bootart.py`.
- Firmware chooser `/etc/sdboot/bootsel`, NAND:
  - Static C, 626 KB stripped, no toolkit. It draws prerendered RLE screens (36 KB each) to both fb pages, with a 4 s countdown bar.
  - Input: tap a button; knob turn or prev/next/vol switches the selection; knob press or play confirms.
  - sdboot runs it after the logo (it waits for cmd_jpeg_display) and before the image is read or md5'd, so stock still gets unfragmented RAM. Then it redraws the logo.
  - The default is the last choice (`/data/sdboot/choice`).
  - The CFW's "Stock firmware" button and player crashes now set a one-shot `/data/sdboot/next=stock`. Nothing is written to the card; cfw/disabled is still honoured.
  - Verified on the device: HiBy chosen → stock UI normal (no display-driver failure); Eval chosen → CFW.
- NAND rootfs is 307 KB larger than stock (mtd2 is 45 MB, the image 40.2 MB).
- Tests:
  - cardctl 18, upt + sdboot + cards + bootsel 62 (1 skipped), player 82 normal and ASAN.
  - New: slot mapping (both orders, single card in either slot, partitionless), sdboot TF1 by controller, TF2 alone is not a boot card, chooser (default, remembered, failure, one-shot, no image / disabled → no chooser, before md5), TF2 hot-plug in/out/renumbered, start with TF1 read-only.
  - Also: bootsel (timeout, taps, knob, confirm, out-of-button taps, fb pages, missing fb/art), logo format vs stock, player hot-plug + unreadable hint + quick re-seat.
  - Mutation-checked: ignoring the controller fails 14 tests; the old start redirect fails; names-only signature fails the re-seat test.

## Sleeve + coloured record, Albums grid (card image f4b53370, player b2ce013d; 2026-11-04)
- Playing: the cover is a square sleeve (60 % of the width, 288 px) and the record (94 % of the sleeve) sits behind it, its centre on the sleeve's right edge: half out, as a sleeve with its record pulled out. The cover is the record's centre label (36 % of the record, 97 px); tap spins the label only (disc, grooves, gloss and the sleeve's shadow are round or fixed). Lyrics shrink the whole picture to 200/256.
  - Record colour: the cover's most weighted vivid colour (3-bit bins weighted by saturation, sat ≥ 48), brightened to max channel ≥ 170; black (1C1C1E) when vivid pixels are under ~2 % of the cover or there is no cover. Shading (grooves, gloss, shadow) is computed once per size; a track only re-tints it (one pass, no trig).
  - Device: "'Round About Midnight" → orange record; screenshot checked.
- Backdrop contrast: the blurred cover backdrop is now bounded (WCAG-weighted brightness ≤ 58 on graphite, ≥ 223 on paper), so every text colour stays ≥ 4.5:1 over it; a white or (paper) dark part of a cover left the format line at 4.1:1 before (found by the audit). On paper the backdrop is only a faint tint.
- Library, Albums tab: a grid, two covers a row (tile = (list width − 3 × 12) / 2: 222 px, 196 px beside the letter index), album and artist under each cover; no-art tiles are a key-grey square. Same virtual list (16 pooled tiles, item i in row i / 2). An artist's / genre's album lists keep the 56 px rows. Device: 120 albums, real covers, index strip; screenshot checked.
- List right padding: removing the local pad fell back to the theme's 16 px, so rows stopped 16 px short of the edge; now 0.
- Cover cache (/data/rs2art) is bounded: 8 MB, least recently used first (a hit touches the file), trimmed to 3/4. `RS2_ART_MAX` overrides (tests). Device after browsing: 1.7 MB.
- Bug found by the full run: a theme / language rebuild touched the deleted record image (disc re-tint before the new image existed): crash. Fixed.
- Tests: new `test_playing_sleeve_and_coloured_record` (geometry, centre on the edge, red / grey / no cover, both themes with the audit, lyrics scale), `test_albums_tab_grid_two_covers_a_row` (two a row, widths, text under, press greys one tile, artist's albums keep 56 px rows), `test_cover_cache_is_bounded`; replaced the 56 px album-row test. Player 100 normal and ASAN (2 skipped), image/scripts 47 + cards 27, cardctl 18. Mutation-checked: colour threshold, saturation filter, record position, backdrop bound, lyrics scale, grid columns, Albums-only grid, list pad, canvas offset, cache eviction. Script: `npart`; `listinfo` prints cols / tile width / list geometry.

## 1 TB card alone in TF1; cover cache on the card + prefetch; image size cap (card image 64fbb43d, player 0df9d935; 2026-11-04)
- 1 TB card alone in TF1: read as SN01T 954 GiB (not the 30.6 MiB misread), mmc.1, exFAT rw. Library scanner on the device (`--libscan`, copies of the cache): 4636 files → 345 albums, 221 artists, 83 genres; incremental 8 s (0 tag reads), full 103 s (4473 reads); both outputs byte-identical, no stale TF2 paths.
- Cover decode cost on the device (`--cover DIR 196`, 60 folders): 19 s, ~0.32 s per cover, 0–2 s each. Unit: 56 MB RAM, ~32 MB available with the player.
- Cache moved: a folder under a music root caches its covers in `<root>/.rs2art` (cap 256 MB, ~3400 grid covers); `/data/rs2art` (8 MB) only for other folders or a card that isn't writable (`access(W_OK)`). Before: 8 MB on /data held ~109 grid covers (75 KB each), so a 345-album grid kept evicting and re-decoding. The scanner skips dot folders.
- Prefetch: opening the Albums grid queues every album's folder; the cover worker (nice 10) fills the cache when no visible tile waits. Device: 321 entries (24 "no art") in ~110 s after boot, same player process throughout; covers at the end of the list (index → W) already drawn 1 s after the jump.
- OOM found by the prefetch: card image 48b7e181 was killed at boot (`rs2player exited 137`, then stock). Cause: `[1983.05.28]Floating Space+1(2018 Reissue)/Folder.jpg`, 20.5 MB, 5680×5592 baseline JPEG: the file was held twice (read buffer + ffmpeg packet copy), peak +52 MB on the host build. Fix: ffmpeg gets the read buffer by reference (padded, `av_buffer_create` with a no-op free); image files and embedded pictures over 10 MB are skipped (the folder falls back to the first track's embedded art). Peaks after (host, above an idle 13.7 MB): that file +0, 6.8 MB 6000×6000 JPEG +6 MB (was +13), other 5–7 MB JPEGs +0–3 (were +4–10); worst left: 2.1 MP PNG via stb +13 MB.
- Not done: CMYK JPEG (RTJ4) and PNG over 2.6 MP (Android Apartment) show no art (decoder limits, unchanged).
- The earlier system hang during a separate-process cover benchmark is not explained by this file (the benchmark never reached it).
- Tests: `test_grid_covers_prefetched` (all 14 covers cached without scrolling; the scan ignores `.rs2art`), `test_cover_huge_image_file_skipped` (20 MB folder.jpg skipped → embedded art, RSS growth < 6 MB; 8 MB JPEG decoded, growth < 13 MB; fails on the old decoder), `test_cover_cache_is_bounded` now on the card cache. Player 102 OK (3 skipped).

## Gapless switch, 20 h volume reset, balance / fade / gapless tiles (2026-11-05)
Stock, from hiby_player (settings getter @0x42a340 / setter @0x42b280; player command handler @0x673f28, commands 514 + index):
- Setting 27 = gapless_play (field 564) -> player cmd 524 (engine field 36). On a natural end of stream the engine passes it on (@0x6757dc, event 1032): off -> the output drains and stops (state 2), the next track starts it again.
- Setting 50 = fade / "Crossfade" (field 964). On: cmd 529 track fade = 3000, cmd 530 = 3000, cmd 531 pause fade = 300 (@0x441920); off: all 0. Units not confirmed (the pause value equals the CFW's 300 ms). Gapless and crossfade exclude each other (setters @0x42ba64 / @0x42b860), the pull-down tiles (@0x555d20 / @0x555dc0) refresh both icons.
- 20 h (@0x488818, main tick): while setting 114 (warning armed) is 1 and config vol_warn_enable, sysinfo uptime adds up in RAM (fields 276 / 280); at 72000 s the counter resets and, if the volume (setting 17) is above the output's default_vol (@0x42c140: config default_vol by output index), set(116, -1) (@0x429980) puts every output's level back to default_vol. Not a warning re-arm (the earlier "re-arm" label was a guess).

CFW (card image 060aa549, player 3978ae94; built 2026-11-05, not yet on the DAP):
- Settings > Play "Gapless playback" (default on). Off: at a track's end a buffer's worth of silence (320 ms; DoP idle 0x69 words, markers continuing) pushes the last frames through, then the output stops and the next track restarts it.
- Fixes found on the way: a natural change into another rate / DoP-ness and the end of the queue closed the PCM with up to 320 ms of the track still queued (ALSA close drops it). Both now play the queue out first. Device check pending (the file sink has no queue).
- "out N-bit" on Playing only once the output is open (a resumed, paused track showed "out 0-bit").
- 20 h reset as stock, outputs with a default_vol only (headset 20, balance 15); uptime from CLOCK_BOOTTIME; `vol_dose_s` conf for tests.
- Crossfade and gapless stay independent: the CFW's fade (300 ms on pause / skip / seek) never touches natural track changes.
- Shortcut panel: tiles Balance (caption "L/R n dB" or Balance; opens Settings > Play), Crossfade, Gapless (switch, Settings switches follow). 11 tiles in all; the panel shows at most 8 (with 11 the now-playing card left the screen at Big text: the audit). Default set: gain, NOS, MSEB, EQ, sleep timer, balance, crossfade, gapless; screen off, output and digital filter selectable (they repeat the knob / open Settings). System > tiles: a 9th is refused ("Up to 8 tiles. Turn one off first.").
- Strings: 5 new + 3 for the tile limit; stock's own translations for Gapless playback / Crossfade / Balance / Shortcut menu, the rest in player/lang/mine.py.
- Tests: `test_gapless_off_stops_between_tracks` (exact bytes with 320 ms gaps, on = back to back, Settings switch), `test_gapless_off_dop_gap_is_dsd_silence` (markers alternate through the gap, 0x69 idle), `test_volume_back_to_default_after_20h_armed` (reset both outputs; not when disarmed, at default, line out, outside the lock region), `test_shortcut_tiles_balance_fade_gapless` (tiles + Settings sync, balance caption + Play page, Big-text audit, tile switches, 8-tile limit).
- Device (060aa549, 1 TB card in TF1): boots, player RSS 7.2 MB, ~32 MB available. Resumed paused track: format line without "out 0-bit". Panel: 8 default tiles; Gapless tile off / on matches the state file each tap. Not checked by ear yet: the 320 ms gap with gapless off, and track ends no longer cut before a rate change / at the queue end.

## DFF tags, pinyin sort, DSD gain as stock (card image a941742b, player 39dd412f; 2026-11-05)
- DFF tags (`dff_tags`, decode.c): a top-level `ID3 ` chunk (ID3v2.2 / 2.3 / 2.4; text encodings Latin-1, UTF-16 with BOM incl. surrogate pairs, UTF-16BE, UTF-8; TIT2 / TPE1 / TALB / TPE2 / TCON / TRCK / TPOS, v2.2 ids; first 1 MB of the chunk), else DSDIFF DIIN: DITI (title), DIAR (artist). Used by playback and by the library scan; `.dff` skips avformat (the probe took one for MP3). No unsynchronisation, no numeric "(17)" genres, no DFF cover art.
- Cache: the old build cached an untagged DFF with title = file name, so DFF entries with no artist and no album are read again on each scan (cost: a few seeks per untagged DFF). Found on the device: the first install (052d3b75) kept the cached file-name title; KORG AudioGate DFF (DIIN after the DSD data: DIAR "Freddie Mercury", DITI) shows its artist after the fix.
- Pinyin sort (`lib_collate`, library.c): each hanzi U+4E00–U+9FFF compares as its toneless pinyin + a space, ASCII case-folded, other bytes as they are; ties by strcasecmp (so uniq / bsearch are unchanged). Albums, Artists, Genres, Songs and Files lists; letter index key `lib_initial` (hanzi → pinyin initial). Table `pinyin.h` (20 924 hanzi, 408 syllables, 42 KB) generated by `pinyin_gen.py` from pypinyin 0.55.0 `pinyin_dict.json` (MIT): first reading only (曾 = ceng; Japanese kanji names get Mandarin readings, as stock's pinyin sort would). Kana, Hangul, accented Latin: byte order after z, index '#'.
- Device (TF1, 4636 files, 221 artists, 345 albums): 米津玄師 between Metallica and Mick Gordon (mi jin…), 滑らかなメロディー among the H albums. Incremental scan, 0 tag reads; RSS 7.0 MB, 32 MB available.
- DSD gain: stock @0x47aea0 writes "DSD Gain" = slider / 2 (0..3); kernel `dsd_gain_put` stores it and `codec_volume_set_locked` adds it to the volume index (cap 50) while `current_is_dsd` (set in hw_params when DOP_EN = 1 and rate ≥ 176.4 kHz). CFW now truncates like stock (was rounding); label "+N VOL" in DoP. ot_devices.json: AnalogDsdNative / Dop / D2p are all "dop", no DSD gain table.
- Boot note: on the first reboot the kernel read the 1 TB card in TF1 as "SD032 30.6 MiB" (RCA d555, the misread first seen on TF2) → `cardctl exit 3` → stock; stock failed to mount it too. Re-seat fixed it. So the misread is not slot-specific.
- Tests: `test_dff_tags` (v2.2 / 2.3 / 2.4, UTF-16 CJK + emoji, DIIN loses to ID3, DIIN only, untagged, scan fields, rescan reads only the untagged DFF, an old-build cache entry is read again), `test_dff_tags_hostile` (truncated tag, 256 MB size claim, oversized frame, odd UTF-16, unknown version, DITI over 255; audio always exact), `test_cjk_pinyin_sort` (artist and album order across Latin / hanzi / digits / Ü / kana, index letters, jumps), `test_dsd_gain_as_stock`. Player 110 OK (3 skipped), image 74, cardctl 18. Mutation-checked: the old cache rule fails `test_dff_tags`.

## CFW in internal flash, room reclaimed (NAND image 868aeded, upt cff5744f, player 62d967a8; 2026-11-05)
- The CFW now lives in mtd2 (45 MiB = 47 185 920 B) as stock's rootfs + a hook in rcS after S21mount_ubifs: `/etc/sdboot/boot.sh` starts the CFW unless `/usr/data/sdboot/next` = stock (one boot; System > Stock firmware, crashes) or ⏮ (KEY 165) is held at power-on (`held`, EVIOCGKEY). No card image, no chooser. Flash = HiBy's own recovery from TF1/rs2ii.upt.
- Kernel squashfs: lzo only (gzip, xz, lz4, zstd refused by loop mount on the device).
- Room: the image carried HiBy's generic X1600 Wi-Fi + Bluetooth stack; the RS2 II has no chip (no /sys/class/bluetooth entry, no rfkill, no wlan0; `bt_init` absent so S80_bt_init does nothing). `mkupt.DEAD` removes it: bsa_server, bluez tools + libexec/bluetooth, bluealsa (+ alsa / dbus conf), BT / Wi-Fi chip firmware, wpa_supplicant / wpa_cli, thttpd + the Wi-Fi transfer web page, libbluetooth / sbc / ldac / aptx / fdk-aac / libnl, strace, zoneinfo/right. Image 43 143 168 → 37 187 584 B (stock 39 936 000); free in mtd2 after an 8-block bad-block reserve: 2.9 → 8.5 MiB.
- Measured, not applied: lzo -b 1 MiB saves another ~0.4 MiB (not mount-tested; larger blocks cost random reads). HiBy's fonts (~15 MB) and UI resources stay (stock uses them).
- Also in this image: S43wifi (3 s wait for a wlan0 that never comes) skipped by the CFW start; player 62d967a8 (scan skips Android/data + obb: 6.0–6.8 s → 4.1 s; DSF read: DoP 13.1 → 6.4 % CPU, DSF→PCM 38.9 → 29.4 %).
- Device, after the flash: mtd2 first 37 187 584 B md5 = 868aeded, mtd5 `ota:kernel`, bsa_server gone, CFW started, TF1 mounted rw, load 0.41 at 23 s uptime. The recovery screen froze at the end as before; a forced restart booted the CFW (flash complete).
- Card misread ("SD032 30.6 MiB", serial ffffffff): only with the 1 TB card, in either slot; A/B on warm reboots: 1 in 9 (adb reboot), 1 in 6 (player stopped + cards unmounted first). Re-seat while running fixes it.
- Tests: image 53 (1 skipped) + cardctl 18. New `test_dead_hardware_removed_nothing_else_needs_it`: every NEEDED soname of every remaining ELF still present, no dangling lib symlink, no init script starts a removed daemon; the stock-diff test now expects exactly the DEAD set removed.

## Frozen updater: cause and fix (upt 85650c2c, NAND image f36b06bf; 2026-11-05)
- HiBy's recoveryd (rootfs2, fn @0x40614c) counts `ota_v0/xImage.00*` and `rootfs.squashfs.00*`, forces the kernel count to ≥ 1, then polls /tmp/ota: the kernel stage ends only when `xImage.ok` exists, then the rootfs stage on `rootfs.squashfs.ok`, then screen 5, `sleep 3; sync; sleep 3`, "Upgrade success, restarting system...", `reboot(RB_AUTOBOOT)` (@0x405c4c). Our upts had no kernel stanza, so `xImage.ok` never appeared: `local_ota_update.sh` flashed the rootfs and set mtd5 `ota:kernel`, but recoveryd waited at the kernel stage forever. Every "freeze" was after a complete flash.
- Fix: the upt always carries the stock kernel stanza (stock xImage aa595e9f = the bytes already in mtd1, checked on the device), as HiBy's own upt does. `mkupt.py --kernel` is required. Test: HiBy's script under the sim leaves both `/tmp/ota/xImage.ok` and `rootfs.squashfs.ok`; removing the kernel stanza fails it.
- Device: flashed from the CFW's Update; two stages, success screen, rebooted by itself into the CFW. mtd1 aa595e9f, mtd2 f36b06bf, mtd5 `ota:kernel`. (The rootfs md5 differs from 868aeded only by squashfs build timestamps.)

## USB drives (OTG): stock mechanism, recorder, prep (2026-11-06; not yet run on the device)
- Kernel: fusb302 Type-C driver as module `fusb302b_add.ko` (staging tcpm, DRP toggling, drives dwc2's ID through the `otg_id` GPIO), dwc2 host, usb-storage, exfat and ntfs built in. No stock init script touches OTG.
- Stock hiby_player @0x47cac0(mode): `echo 13500000.otg_new > .../android0/UDC`, then writes `/sys/class/typec/port0/port_type` = "sink" if mode = 1 else "dual". Called at settings apply (@0x42cf40, setting 108 = field 1836) and with 1 when the USB DAC mode is selected (@0x537df8, @0x535a68). Setting 108 = "USB working mode" (Device / Host); RS2 II set_functions.json hides it (`usb_working_mode: 0`), default 0 → stock runs "dual". Disks: `find /sys/devices/platform/jz-dwc2/dwc2/usb1 -name sd%c`, sys_server mounts at /data/mnt/udisk_<bus-1>/disk_<n>; Explorer root "OTG"; config.json `otg_scan_enable: 0` (library doesn't scan OTG by default); toasts "USB storage connected / removed".
- CFW: nothing writes port_type. Writing "dual" at start (and sink / dual around the USB DAC) was coded and then held back until the device shows the kernel default.
- `cardctl.sh usb`: partitions now listed in number order (sda2 before sda10), so disk_N follows the partition table; the 13th volume stays out (stock's 1..12).
- Player (fd46784a, on the Mac as build/rs2player-otg, for /usr/data/rs2player.override): Files open in a folder whose card / USB disk left now climbs to the nearest folder still there, or the storage list when the root left (it stayed in an empty, dead folder).
- Recorder (now `tools/rs2kit/usbrec.sh`, see below) (busybox ash, runs detached while the port is away): full snapshot at start / end; per poll (0.3 s) +/- changes of Type-C port (port_type, roles, partner), otg_id, UDC state, USB devices, power supply, sd* partitions, mounts under /mnt/, sys_server / ntfs-3g / players; new kernel messages; every uevent (busybox `uevent`). Stops on time, `stop` file, or 2 MB; writes only /usr/data/otg.
- Tests: otgrec 9 (host busybox and the device's busybox 1.31.1 under qemu; mutation-checked: dmesg baseline, ring wrap, PID/TIME churn, stop file); cards +3 (port_type at start / without a port; usbdac sink / dual / untouched on failure; replug takes its place; 12-volume cap in partition order — fails on the old cardctl); player +2 (pull while playing from the disk: output stops at the cut, the next track never plays, Files back at Storage; Files climbs to the USB root when one of two disks goes — both fail on the old player). 

## USB drive: the player as USB storage on a computer (2026-11-06; image built, not yet on the device)
- What the user wants by "OTG": stock "USB device mode: Storage" (setting 8). Stock: `usb_dev_mass_storage.sh` builds gadget `android0` with one mass_storage function per path (`lun.0/file` = path, removable), product "HiBy R1"; it never stops another gadget, and it exported TF1 while sd_0 stayed mounted (seen earlier: lun.0/file = /dev/mmcblk0).
- CFW `/etc/sdboot/usbdrive on|off` (image): per slot (cardctl slot), unmount (cardctl umount: sync, clean, never lazy; a busy card puts the others back, exit 4, nothing exported); state file /tmp/rs2usbdrive (while it exists `/etc/sdboot/cards` mounts nothing); adb's gadget stopped; own gadget `rs2drive` (0x32BB:0x0004, HiBy / RS2II, MaxPower 500), one LUN per card = the whole card (/dev/mmcblkN), removable, rw; bind the UDC (refused → everything back, exit 5). off: unbind, release the LUNs, mount each card still in its slot (cardctl checks: a card the computer left dirty mounts ro), adb back.
- Player (696aa7ed): a computer plugging in while the player runs (UDC `configured`) → "USB device mode" dialog: Not now / Storage. Never at start-up (computer already there), once per plug-in, not for 10 s after a session. Settings > System "Use as USB drive". Start: resume saved, engine queue emptied (file closed), waits for an idle scan, usbdrive on; busy → 2 more tries 1 s apart, then "%s is in use". Screen "USB connected": "TF1 + TF2 on the computer…", Disconnect (confirm "Disconnect USB?" unless ejected); host eject (every LUN file empty) → "USB cable may now be disconnected"; cable out (2 polls not configured) → off. After off: cards rescanned, queue back paused. Card hot-plug ignored while on; quitting runs off first. Strings: stock's for "USB device mode", "Storage", "USB connected", "USB cable may now be disconnected", "Disconnect USB?"; 10 ours in 11 languages (lang.tsv 194).
- Recorder `tools/rs2kit/usbrec.sh TAG [SECONDS]` (was otgrec.sh; output /usr/data/usbrec): adds USB gadgets (bound UDC, functions, each LUN's file / ro) and mmcblk partitions.
- Image cf2dbd55 (Mac build/rs2ii-nand-cfw-usbdrive.upt): usbdrive, cards guard, cardctl partition order, player 696aa7ed, stock kernel stanza. Not on the device yet; rs2ii-nand-cfw.upt (85650c2c) stays the stable one.
- Tests: cards 40 (+9 usbdrive: unmount before export and whole cards, off remounts + adb back, busy card restores, one partitionless card, no card, card pulled while on, card left dirty → ro, controller refuses, usage; mutation-checked: no unmount, no restore, no cards guard), image 24 (usbdrive installed, parses), player 122 (+7 USB drive: asked on plug-in never at start, full session with eject and cable out, disconnect-before-eject confirm, busy ×3, needs computer and card, cards left alone + off on quit, screens audited in all 12 languages at Big text; mutation-checked: asks at start, cards not suspended, no off on quit, playback not stopped, no retry, no eject detection), usbrec 10 (host and device busybox), cardctl 18.
- Stock run on the device (recorder log /usr/data/usbrec/stock1.log, 2026-11-06):
  - At boot hiby_player binds its storage gadget `android0` (two mass_storage functions, LUNs empty: "no medium") and the Mac configures it; ~29 s later, with test mode on, it swaps to adb's gadget `adb_demo` (enumerated again).
  - The RS2 II hides the USB mode setting (set_functions.json `usb_mode: 0`). Test-mode taps on the About page swap the gadget live: off → `android0` with LUN 0 = `/dev/mmcblk0` (the whole card) while sd_0 stays mounted rw on the player (both sides on one exFAT, confirmed); on → `adb_demo`.
  - After those live swaps the UDC stayed "powered" / "suspended": the Mac never enumerated the drive (Finder showed nothing) nor adb, until a reboot.
  - The test-mode toggle is a file: `/usr/data/disableadb` (created / removed by the taps). `/etc/init.d/adb/S440adb start` refuses while it exists, and the CFW uses that script: a stock session left it set and the CFW booted without adb. One more round of taps in stock + reboot brought adb back.
  - Type-C port_type is `[dual]` by kernel default (no OTG change needed).
- CFW changes from this (image f16bd360, Mac build/rs2ii-nand-cfw-usbdrive.upt, on TF1 as rs2ii.upt): `/etc/sdboot/start` removes `/usr/data/disableadb` before starting adb; `usbdrive on` cycles the UDC pull-up (`soft_connect` disconnect / connect) after binding so the host enumerates, and `off` does the same 3 s after adb is back. Tests: start drops the flag; the drive bind leaves soft_connect at "connect" (both mutation-checked).

## DAP reset on ⏮/⏭ after an adb player swap (2026-11-10, player bad34f8f)
- Seen once: right after `install-player.sh` + a manual `kill -9` / `setsid run-player` restart, a press of ⏮/⏭ reset
  the whole DAP (sdboot log: two "CFW starting" with no "rs2player exited" between them, so not a player exit).
- Not reproduced after a clean boot: same player, headphones in, playing, ⏮/⏭ fine (kmsg: hm200_stop / hm200_start).
- Cause inferred, not proven: the killed player left the analog board / PCM open and the new one streamed into it.
  `install-player.sh` now reboots after installing (as Settings > System > CFW update) instead of kill -9 + restart.

## USB DAC with another DAP as host: wrong Type-C role (player 4a1e6fc3, 2026-11-11; not installed)
- Owner: USB DAC gave no music from another DAP. DAP kmsg: `tcpm_set_roles pd header := Source, Host attached`, then
  the other DAP enumerated as a disk (`Manufacturer: shanling`, usb-storage). Both dual-role; the RS2 II took the host
  role. With the Mac: `Sink, Device` (the Mac is always the host). `port_type` default on the DAP: `[dual] source sink`.
- Stock @0x47cac0(mode) writes port_type "sink" for mode 1, called with 1 from the USB DAC page (@0x537df8). The CFW
  never wrote it (held back until the default was known). Now rs2player writes "sink" before the DAC gadget starts and
  "dual" before it stops. Test `test_usb_dac_pcm_bit_perfect_and_adb_back` (the role seen by the gadget script: on
  sink / off dual); 3 mutants killed (no write, never sink, sink stays). Player 183 OK (3 skipped).
- Open: the DAP's image script (`/etc/sdboot/usbdac` md5 80acc57d, older than the repo's) logged "can't create
  /sys/class/android_usb/f_uac_sa/dsd_native_enable | dynamic_feedback: nonexistent directory" at DAC start: the
  feedback node was not there at that moment. Not checked further (the DAC gadget takes adb away).

## Playing: Album button felt dead (player d5fc5d81, installed 2026-11-11)
- Owner: the Album button (right of ⏭) "isn't clickable" during card playback. Touch capture (raw event4): three taps
  all inside the button. The first did open the album; the second, 0.25 s later, landed on that album's row 08 and
  played it. Cause: ~0.45 s from tap to album page (Library tab: ~0.23 s), with no look on the bare button meanwhile.
  `np_album_cb` called `lib_tab_set(LT_ALBUMS)`, which built the whole Albums grid, then built the album over it.
- Fix: `lib_tab_go` sets the section without building; Back from the album builds the grid then (as before). DAP after:
  0.33 s first tap, 0.17 s again (tab 0.24 s). Test `test_playing_mode_and_album_buttons`: exactly one list build per
  tap (`listinfo ... builds=N`), Back still lands on Albums; mutant (grid built first) killed. Player 183 OK.

## USB DAC: stock traced end to end, CFW brought in line (player a7330f37, 2026-11-11; not installed)
Stock `hiby_player` 39454db2. Three traces: HID keys, the stream thread, the mode / page.
| Stock | Where | CFW now |
|---|---|---|
| Enter: page `vg_dac_hiby` (0x5357c0): port_type sink (0x47cac0(1)), av_close (local player stopped), usb_dac_init (gadget `uac_device_config.sh start`, /dev/uac_sa, IN thread 0x730d80) | 0x535a68, 0x43cce0, 0x477b80 | port sink (earlier today), library player paused, gadget via /etc/sdboot/usbdac |
| Transport keys on the DAC page → host: report_hid_key (0x47c9c0) writes the 16-bit usage LE to /dev/hidg0, then 00 00; play/pause 0xCD, next 0xB5, prev 0xB6, swapped by rotation (0x951384); the key is consumed. Volume keys fall through: the DAP's own volume (setting 17) | 0x5354e0, 0x535550 | **new**: same usages, swap with the 180° screen, keys consumed; O_NONBLOCK (stock blocking). Not followed: stock's code sends 0xB6 for KEY_NEXTSONG at its rotation 0 (its rotation baseline not traced); here next = next, as on the DAP |
| Stream: ioctl 0 (prepare, 100 ms idle poll), ioctl 1 {format, rate, bits}, 10 ms reads, read<0 → wait again | 0x730e94, 0x730fb4, 0x731144 | same (earlier) |
| DoP detect only at 176.4 / 352.8 kHz, first 66 words: zero word → keep state, other top byte → PCM, ≥ 32 of each marker → DoP | 0x731164–0x7312b8 | **new**: same rule (was: any rate, strict alternation, a zero word flipped to PCM and reopened the output) |
| Native DSD (format 2) byte-interleaved to the DSD pipeline, analog out as DoP; dsd_native_enable "on" from ot_devices analog DSDMode 1 at config | 0x7313cc, 0x731e80, 0x739eb4 | same result (straight to DoP) |
| DAC chain: PEQ + graphic EQ applied to PCM, live (0x733000–0x733300); "AAC Parser" element ≤ 96 kHz (ReplayGain off) else Bridge; no MSEB parameters routed to it | 0x732960, 0x47f7a4, 0x47f904 | **new**: user's PEQ and EQ on the host's PCM (off: bit-perfect). MSEB not applied (no evidence stock does) |
| DSD stream ends: 4 buffers of DSD silence (0x69) | 0x7314d8 | **new**: 40 ms DoP 0x69, markers continuing |
| Output stays open while the host idles | 0x7314c0 | differs: closed at stream end (reopened on the next) |
| Unplug (USB_REMOVE_MSG) closes the DAC page, no dialog | 0x48ba90, 0x45da20 | **new**: a host seen, then cable out → USB DAC off, adb back |
| Auto power-off and standby held while the page is up | 0x4895a0(0x17,1) | **new**: auto power-off held while USB DAC is on (no standby in the CFW) |
| "USB charging / USB does not charge" asked on entry (setting 95): host link + DAC + set → 10/100/0 | 0x55f960, 0x47c4c0 | **new**: switch "USB does not charge" (stock strings, 11 languages) |
| dac_feedback (setting 0x70): setter → 0x47cb40, an empty stub; dynamic_feedback never written | 0x47cb40 | removed 2026-11-13 (audit): a switch that did nothing, as stock |
| DAC page shows the rate (+ MQA); LED: rate class from 0x99fef4 | 0x5352c0, 0x48771c | status "USB DAC <rate>"; LED: the host's rate class. Not traced: whether stock's 0x99fef4 holds the DSD rate (LED 5) or the host's rate; left as it was |
| Not in the CFW: MQA (hidg0 report 0x47c8c0), the mic → host OUT thread (0x7318a0, no mic), WiFi / BT off on entry (dac_to_store), "Exit DAC mode?" dialog, back to Storage on exit | | |
- CFW safety, not stock: the DAC thread never opens the output with nothing plugged (the unpowered board resets the DAP; stock routes S/PDIF then); the host's audio is dropped until a jack is in.
- Tests: `test_usb_dac_transport_keys_go_to_the_host`, `test_usb_dac_dop_detect_as_stock`, `test_usb_dac_eq_and_peq_on_pcm_as_stock`, `test_usb_dac_nothing_plugged_never_streams_to_the_board`, `test_usb_dac_mode_as_stock`, DoP / native DSD tests now with the DSD tail. 13 mutants killed. Player 188 OK (3 skipped).

## Music mode: Darwin filter choice shown as the first one (player 9cc29f29, 2026-11-12; not installed)
- Owner: Music mode doesn't keep the chosen Darwin digital filter. The choice was saved (state `filter`) and written to
  the driver at every start, but the dropdown and the shortcut tile asked the driver: `hw_filter_current()` read
  `filter_path`, which is write-only on the DAP (a read fails; noted 2026-11 above). So after a start or a Settings
  rebuild they showed the first filter. Now hw.c keeps the filter it last wrote (the saved one, at start) and reports
  that; nothing else written to the Darwin driver changed (same path, same moments).
- Test `test_filter_choice_shown_after_restart` (own filter.json; `filter_path` as /dev/null = writes go, reads give
  nothing): pick, restart, the start writes it again, tile and Music mode show it. 2 mutants killed (the old read
  back, never remembered). Player 189 OK (3 skipped).
- 2026-11-18, player 4bf4f51a: a crash into stock at every boot. The kernel's OOM killer (exit 137) ~20 s after the
  start, once the library scan was done: the player sat at ~7 MB, then went to 38 MB anon in under a second
  (`Killed process ... anon-rss:38760kB`). Cause: a big progressive JPEG cover. ffmpeg's mjpegdec (and stb) keep
  every coefficient of the whole image for a progressive JPEG, ~2 bytes a pixel per component, whatever the lowres
  scale; cover.c's 2.6 MP cap only looked at the scaled size. Fix (player 82249c84): a progressive JPEG over 2.6 MP
  full size is not decoded (log: `cover: progressive WxH, too big to decode: skipped`; the folder gets its track's
  embedded art). Test: test_cover_big_progressive_jpeg (the old cover.c fails it).
- 2026-11-22: a power-off hung (player 82249c84). Boot log: `rs2player exited 44`, no `busy at shutdown`: the player and
  the card unmount were done, it stopped later (rcK, swapoff, umount -a -r or the kernel). That boot had the card misread
  and the player's unbind + bind of md_ingenic,mmc.1. Not reproduced: a captured power-off on another misread boot was
  clean (exFAT and UBIFS unmounted, off within ~1 s). The capture shows the stock driver doesn't unbind cleanly:
  `Trying to free already-free IRQ 101` / `44` (WARN in __free_irq), then `MSC failed to request PD00 msc1_clk!`,
  `msc1 gpio request failed`; the card still works. A link to the hang is inferred, not proven.
- Shutdown trace (player fea9f2c3): on power off / reboot a detached copy of the player writes each step to
  `/usr/data/sdboot/shutdown.log` (fsync per line; the one before: `.prev`). It holds no file open, writes nothing once
  rcK is over, except a swapoff / umount stuck 3 s (`stuck: ...`). After a hang: read it before the next shutdown
  rotates it twice. A quick last step and no `stuck:` line = past userspace (kernel power-off). Test: test_shutdown_trace.
- Trace regression, found on the DAP (fea9f2c3): `/usr/data/mnt/sd_0 busy at shutdown`, new with the trace. The forked
  copy holds the player's files until its close loop runs, and the scheduler ran it after run-player's unmount (inferred
  from its first line, stamped with rcK already running). Fix (player 8c977631): the player exits only once the copy has
  closed them (a close-on-exec pipe, at most 1 s; log `shutdown trace running` / `late`).
- Hang caught by the trace (player 8c977631, 2026-11-22 16:09:55, Reboot, misread boot): card unmounted (no `busy`, the
  regression is gone), rcK ran, last line `75.23 rcK`, no `stuck:` line. So no userspace step stalled: the hang is past
  it, in the kernel's shutdown / restart (inferred; no pstore, no kernel log survives). Shutdowns after an unbind + bind
  on 2026-11-22: 2 of 5 hung (12:50 boot, 16:08 boot); after boots without one: none reported. Misreads that day: all 4
  warm reboots, and one power-on 13 s after a power-off; the power-ons after a longer time read the card correctly. So
  rebooting to cure a misread would most likely misread again.
- Watchdog, stock kernel (ingenic_wdt, read from xImage; base 0x80010000): platform_driver @0x807ac4e0, no .shutdown (nothing
  stops it in device_shutdown); heartbeat param 15, nowayout 0; options 0x8180 (SETTIMEOUT, MAGICCLOSE, KEEPALIVEPING).
  On the DAP (2026-11-22, card read-only): arm + `V` = stopped, no reset; arm + close without `V` = reset ~6 s later, CFW
  boots normally, card clean. WDIOC_SETTIMEOUT: 5 accepted, 10..120 leave it at 5 (the effective limit). CPM RSR
  (0x10000008) reads 3 after a watchdog reset, 1 after a cold power-on (20 s off).
- Shutdown safety net (player c8bb0cb7): only on a boot that restarted the SD controller. The shutdown helper arms the
  watchdog once rcK runs (card unmounted), feeds it for at most 30 s, never writes `V`; when init ends it the kernel has
  ~5 s. A Power off also leaves `/usr/data/sdboot/poweroff.pending` (time); a next boot within 60 s with RSR bit 1 set
  powers off at once, any other boot just removes it. Not yet seen rescuing a real hang on the device. Test:
  test_shutdown_watchdog_safety_net (8 mutants killed).
- Battery (2026-11-28, player at 53 % on a wall adapter): power_supply = ac (online 1, Mains), usb (online 1),
  battery (cw201x gauge, status "Charging"), axp_battery (capacity 0, unused), fusb302-typec-source-power. No
  mp2731-charger: stock's charging reads (status, online) find nothing here. The gauge works from voltage: after a
  partial charge it read 46-47 % off the charger, 55-56 % 20 min after power-on (owner). That is the gauge's own value
  (CFW and stock show `battery/capacity` as read), the cell voltage settling after charging; not smoothed or corrected.
- Power off while charging (owner, 2026-11-28): Auto power-off fired on a wall adapter (only a computer held it).
  Player 8edeb5b5: any charger holds it, and stock's low-battery warnings are in (test_battery_low_warnings_and_charging_symbol,
  test_idle_power_off_never_on_external_power).
- Battery % path, traced (2026-11-29, owner: 62 % after unplugging at about 59 %): stock shows `battery/capacity` as
  read, clamped only above 100 (@0x72cea0; the supply is the type "Battery" one, "battery"; @0x4777a0 just adds the icon
  level). Nothing in stock or the CFW writes the gauge; its profile is loaded by stock's `module_driver/cw2015.sh`.
  The filtering is in the kernel driver `cw2015.ko` (symbols last_real_soc, reset_loop, charging_zero_loop,
  charging_time_loop, mark_no_charger_full, last_charger_high_soc), the same under both firmwares; that it holds only
  1 % swings and passes larger rises is inferred from CellWise's public driver, not read from this module. So the CFW
  shows the same number stock would. Not yet compared on the device (capacity and voltage_now over time, CFW vs stock).
- Charger values: stock's setter @0x47c020 reads each sysfs value back and rewrites a changed one; the CFW compared
  with what it last wrote. Player e52feb45 reads back (test_charge_values_written_back_as_stock). Not shown to be linked to the
  % rise; whether the kernel ever changes them on the device is not known.
  On the DAP (8edeb5b5, from a Mac): capacity 65 at 4.041 V, limit / current 500 / 500 as set. The MaxPower path
  (stock's and the CFW's, `usb_gadget/android0`) does not exist with the CFW's adb gadget (`adb_demo`), so that one
  write does nothing there; it only tells the host what the DAP may draw.
- Gauge log on the DAP (2026-11-29, 8edeb5b5, a line a minute): charging from the Mac 65 -> 68 % (4.046 -> 4.067 V);
  unplugged 10:50, on and idle for 57 min: 68 % on every line while the voltage went 4.003 -> 3.995 V. Back on the
  cable: 4.057 V. No rise off the charger in this run. Not covered: powered off and on again (the owner's first report,
  46-47 % -> 55-56 %).
- Gauge jumps after a power cycle (owner, 2026-12-30): charged to 72 %, powered off, 84 % at the next start. Third report
  of the same shape (46-47 -> 55-56, 59 -> 62): always up, always across a power-off; with no power cycle the % held
  (11-29 log). The driver is CellWise's `cw2015_fuel_gauge_V4.0.c` (strings in `cw2015.ko`; `cw_por`, `reset_loop`),
  the same in 1.2 and 1.3. Inferred, not shown: at boot the gauge's estimate restarts from the cell voltage, high right
  after a charge. Which reading is right is not known. Two steps (player e9db3b12, image 4e371994):
  - stock's battery log, with the mV and the charge state added: create an empty `battery_log.txt` at the top of TF1;
    a line at each start and at each % change shows what the gauge did across the power cycle.
  - HiBy 1.3's battery profile in the image (its `cw2015.sh` `fuel_gauge`, 53 of 64 bytes new). The first boot on it
    rewrites the chip's profile: one re-learn jump expected. Whether it ends the jumps is to be seen in the log.
- Kernel BUG kills a player thread (2026-12-03, player e52feb45, card ro:dirty since 2026-11-28). Boot log: 13:39:28
  boot, 13:39:53 boot again with no "rs2player exited" (a whole-system reset 25 s in; no kernel log of that boot
  survives), then the warm-reset misread ("/dev/mmcblk0: no supported filesystem"), the player's rebind, a full rescan.
  At 1855 s of the next boot: "Kernel bug detected" in putname <- filename_lookup <- vfs_fstatat <- fstatat64, in a
  thread of rs2player (pid 1115): a refcount check on the kernel's path name failed, so kernel memory was already bad
  (the exFAT driver is the likely writer: inferred, not shown). The kernel ended that thread only: it was the cover
  worker (the player's `started` = 1, 378 folders queued, `pf_i` 0, read from /proc/<pid>/mem with an unstripped copy
  of the same build; only the UI and engine threads left). So: no album covers and the Playing page kept the last
  album's art. The path it was on: `.../music_lib/2025 - Never-Know (Deluxe) [Lonely Cat – No Catalog] - [WEB]`; that
  folder lists fine afterwards. Player 169ed3cb: a worker the kernel ended is noticed (tgkill 0 -> ESRCH): the cover
  worker starts again (its job comes back as "no art"), a library scan ends (the shown library stays); the first time,
  the kernel log goes to /usr/data/sdboot/kernel.log. Threads named rs2-cover / rs2-scan. Test
  test_worker_ended_by_the_kernel_starts_again (failalloc.c: RS2_FAIL_PATH + RS2_FAIL_THREAD end one named thread at a
  stat / opendir). A thread ended so keeps what it held: its memory and its open files (folders on the card) stay
  until the player exits. So the dead worker is joined (its stack comes back); a dead scan allows no second scan until
  a restart (it would likely die at the same folder and leak again); while such a thread holds the card, "Use as USB
  drive" and "Rescan library" say "Card error: restart the DAP to rescan or share the cards." Tests
  test_worker_ended_again_and_again_frees_its_stack, test_usb_drive_card_held_by_an_ended_scan_says_restart. The
  kernel itself is stock: not changed. The card has been mounted read-only (dirty) on every boot
  since 2026-11-28.
- Cover loading measured (2026-12-04, player 169ed3cb, 378 albums, card mounted read-only). Card `.rs2art`: 577
  files, 379 of them grid size (196 px): the whole library. But a read-only card sent the cache to `/data/rs2art`
  (8 MB cap): 110 grid covers, so ~270 of 378 missed on every scroll, each decoded again and written to the flash.
  Reading a cached cover: <10 ms (card or flash). Decoding one at 196 px (`--cover`, ~30 ms of it process start):
  embedded / small JPEG 60-100 ms, 0.5-0.8 MB JPEG 150-240 ms, 2.8 MB JPEG 520 ms, 5-8 MB PNG 1350-1540 ms.
  Player 0d6a01fe: a read-only card's own `.rs2art` is read (same file names: folder path + folder mtime), only
  what it lacks goes to /data; finished covers are put up on every main-loop pass (they waited for the 200 ms tick);
  the grid asks for tiles top left first (it went by the 16 reused tile slots); a tile that scrolled away while its
  cover was queued asks again when it comes back (it stayed blank). Tests test_read_only_card_covers_read_from_its_own_cache,
  test_grid_covers_shown_without_waiting_for_the_tick, test_grid_covers_asked_top_left_first,
  test_grid_tile_scrolled_away_while_loading_gets_its_cover. Not done: PNGs of 1-2.6 MP through png_rows (same speed
  on the host, output pixels change), probe-first queue, Playing-art cache, ffmpeg without --enable-small (not
  measured; size budget).
- A knob press hung the CFW (2026-12-18 ~10:33, player 0d6a01fe): music playing, screen off, the press to wake left
  the screen dark; a hard reset. Boot log: `10:30:47 CFW starting`, then `10:33:33 CFW starting`, no `rs2player
  exited` between. Nothing else survived (player log in /tmp; no pstore, no last_kmsg; no kernel.log). Not
  reproduced: 60 injected knob presses at 0.2-2.5 s intervals (idle, nothing plugged, so no playback) all answered.
  The wake path is `FBIOBLANK` UNBLANK, a non-blocking touch drain, `lv_refr_now`, backlight; the cause is unknown.
  Same day, 2026-12-14 16:36 boot: no exit before the next boot either (unreported). Player 8859fcbc: a UI watchdog.
  When the main loop has not come round for 20 s, thread `rs2-watch` writes `/usr/data/sdboot/hang.log` (the old one
  to `.prev`): the UI thread's state, screen on / off, the last key and how long ago, each thread's state, comm,
  wchan, syscall (with user pc) and kernel stack, then the kernel log. It adds a line to the boot log and exits 43,
  so run-player unmounts the cards and reboots. If the UI thread is in state D, the process can't end, so it uses
  sync + reboot(2). If the whole kernel locks up, nothing runs, and a hard reset is still needed. Tests:
  test_ui_stall_logged_then_reboot, test_ui_stall_in_the_kernel_reboots_the_kernel,
  test_ui_watchdog_quiet_while_the_ui_runs, test_usb_drive_slow_to_give_cards_back_at_quit_is_no_hang.
- Installed 8859fcbc (2026-12-18 11:21). Three boots that day, the last two warm reboots:
  - 11:21 boot: TF1 never initialised (`mmc1: card never left busy state`, `error -145 whilst initialising SD card`, 3 times), no card.
  - 11:22 boot (adb reboot): misread (SD032 30.6 MiB, serial ffffffff), the player's unbind + bind of md_ingenic,mmc.1, the card mounted rw. About 2 min later, adb stopped answering (shell hung, then "offline", then the Mac saw no USB device; a replug didn't help). The UI worked normally and no hang.log was written.
  - 11:31 boot (knob menu Reboot, `exited 43`): misread, rebind (`Trying to free already-free IRQ 101` at 5.69 s), the card mounted rw. At 9.66 s, `Kernel bug detected` in putname <- filename_lookup <- vfs_fstatat <- fstatat64 in rs2-scan, the same BUG as 2026-12-03; the scan was lost and the library left empty. Kernel log: out/kernel-2026-12-18.log on the Mac.
  
  The boots after a rebind collected the trouble:
  - 11-22: 2 of 5 shutdowns hung (none without a rebind).
  - 12-03: the putname BUG followed a misread + rebind boot.
  - 12-18: adb lost, then the putname BUG.
  
  The stock driver's unbind frees IRQs twice and fails clk / gpio requests, so kernel memory left bad by it is the likely common cause (inferred, not proven). Not known: whether the 10:30 boot (card read right at boot) had a later misread before the knob hang; its player log is lost.
  Owner's decision (2026-12-18): keep the automatic rebind for now (the alternative was a "power off, wait, power on" message).
- How stock re-reads a card (2026-12-18), so the CFW can do the same:
  - Stock's player never re-reads one. It only maps a slot to its block device: @0x476dc0 readlinks
    `/sys/class/block/mmcblk%d` and matches `md_ingenic,mmc.0/1` (strings @0x7f062c / @0x7f0640); @0x72e020 does the
    same match. 11-03: stock didn't mount a misread card either.
  - Stock's driver (`/module_driver/soc_msc.ko`, version 20170222; parameters in `soc_msc.sh`) reads a card again only
    through `ingenic_mmc_detect_handler`, the card-detect GPIO interrupt (TF2 PB10, TF1 PB09): a re-seat.
  - Its sysfs attribute `present` (`ingenic_mmc_present_store`) takes `INSERT` / `REMOVE` and then calls
    `mmc_detect_change`, but only for `rm_method` value 1. The parser in `mmc_ingenic_probe` gives dontcare 0,
    nonremovable 1, removable 2, manual 3, and both slots are `removable`, so it answers "can't set present". For
    reading, `present` shows the driver's insert flag (Y for a card it saw go in).
  - Both slots share one power line, `shared_pwr_gpio=PC27`, active high. Read on the DAP: port C PIN 0x88540005, PAT1
    bit 27 = 0, PAT0 bit 27 = 1 (an output, high).
  - Cutting it by hand: `devmem 0x10010248 32 0x08000000` (PxPAT0C) during a Reboot, after run-player unmounted TF1.
    PAT0 went to 0x00000004 and the pin read 0; the reboot went on, and the next boot read the card right (SN01T 954 GiB).
- Card re-read (player 18153a41, fixed in b68b5304): the CFW now does what a power-on does.
  - On every Reboot (exit 43), the shutdown helper drives PC27 low once rcK runs and `/proc/mounts` holds no
    `/dev/mmcblk`. It never cuts while a card is mounted or when it can't read mounts, and never on Power off. The driver powers the slots
    again at probe.
  - A misread card (either slot, whether or not the other slot has a card), or one whose `present` is Y while no card
    comes up for 10 s, gets such a Reboot. The boot log gets `TFn misread ...: re-reading it (card power off,
    reboot), try N`. The count is kept in `/usr/data/sdboot/reread` and cleared by a boot that reads a card right.
  - After 2 tries in a row, the old controller restart (unbind + bind) is used. Not measured yet: the misread rate
    with the cut (before: 1 in 6-9 warm reboots).
  - Tests: test_card_misread_reread, test_card_in_but_not_read_reread,
    test_reboot_cuts_card_power_once_cards_unmounted.
  - On the DAP (18153a41, installed 2026-12-18 12:36; menu Reboot at 12:38): the trace shows `106.47 cards unmounted:
    card power off`, then `106.48 ... umount /usr/data/mnt/sd_0` still running. The kernel drops the mount from
    `/proc/mounts` before exFAT's umount has written the volume clean, so that cut was too early. The card came back rw
    (SN01T 954 GiB), so no harm seen. Player b68b5304 waits for rcK as well: run-player only `exec`s reboot after its
    unmount loop and `sync`.

- 2026-12-30, image 58214fc9 flashed: the DAP hung at start. Cause: `/usr/data/rs2player.override` from an earlier
  player install (145c0d23, round 1) still ran instead of the image's player, and that build lacks the
  no-kerning fix, so it stalled on the new Source Code Pro font (log stopped after "DSD Gain"; 26 s of CPU in the
  first minute). Removing the override and rebooting started the image's player (a93b19b9). Since image 25f3ede2 (after
  b8fea301), boot.sh removes the override on the first boot after a flash from Settings.

## Stock kernel, read on the device (2026-12-31, CFW player 834f0f74)
Checked against a third-party hardware summary (`hiby-rs2-ii-hardware-architecture.pdf`, the owner's copy).
- `Linux 4.4.94+ #117 PREEMPT`, Ingenic gcc 5.2.0 (r3.2.1), `machine ingenic,x1600_halley6_module_base`.
  `cmdline: mem=64M quiet root=/dev/mtdblock_bbt_ro2 squashfs ro`. MemTotal 56 864 kB.
- **One CPU for Linux**: `/sys/devices/system/cpu/possible` and `present` = `0`, one `processor` in cpuinfo (XBurst,
  BogoMIPS 1099). HiBy's spec page names the SoC "Ingenic X1600E" with "64 MB LPDDR2 (inside X1600E package)".
  Lumissil (now selling Ingenic's line) calls the X1600 / X1600E "dual-CPU": an XBurst1 (MIPS, 1 GHz, the one Linux
  runs on) plus an XBurst0 (MIPS, 240 MHz, a real-time control core); X1600 32 MB, X1600E 64 MB, X1600HN 128 MB DDR2
  (distributor listings and the Halley6 brief; the datasheet PDF did not load). On the DAP the XBurst0 shows up as
  `mcu@0x13420000` (`ingenic,x1600-mcu`, bound to `ingenic-mcu`, inside the PDMA block, `ingenic,tcsm_size` in its
  node) with 0 interrupts since boot: idle in HiBy's firmware (inferred from the counter).
- **CPU clock, measured**: 1104 MHz fixed (`rdhwr` cycle counter 552 M ticks/s x CCRes 2; a dependent-add loop gives
  1099 MIPS; `out/probe/mhz.c`). The device tree's `cpu@0 clock-frequency` says 800 MHz (stale). The device tree has
  `cpufreq-dt` (`ingenic,x1600-cpufreq`, status okay) with 9 steps, 1200 / 750 / 600 / 500 / 400 / 375 / 300 / 200
  MHz, every one at 900 000 uV: frequency scaling only, no voltage scaling. No driver binds to it (no cpufreq in
  HiBy's kernel). AES and hash engines (`13430000.aes`, `13470000.hash`), CAN x2 and the Ethernet MAC are in the device
  tree with no driver bound.
- **No cpufreq, devfreq or thermal** in sysfs: the CPU runs at one clock. No `/proc/swaps` (swap not built in), no
  zram, no `/proc/config.gz`. Suspend states: `freeze standby mem`.
- 65 modules in `/module_driver` (rootfs): sound card `x1600_hiby_rs2ii_sound_card`, `sa_sound_hm200`,
  `sa_hgl_dma`, `sau`, `volume_nju72315`, `axp2101` (PMU, as the PDF says), `cw2015` (fuel gauge), `ntc_sdnt1005x103_add`
  (NTC thermistor), `fusb302b_add`, `soc_msc`, `sitronix_touch`, `lcd_st7102`. All tagged GPL / GPL v2;
  `vermagic=4.4.94+ preempt mod_unload MIPS32_R2 32BIT`, no `__versions` section (no MODVERSIONS): a rebuilt kernel
  with the same vermagic would load them without any layout check.
- Block / VM defaults: card queue `cfq` (noop and deadline built in), read_ahead 128 kB, nr_requests 128;
  `min_free_kbytes` 943, swappiness 60, dirty 20 / 10 %, writeback 5 s; `sched_rt_runtime_us` 950000.
- Idle, screen off, paused, on USB (full), 10 s: CPU 99.8 % idle, yet load average 1.0: `kworker` in
  `auxwork_handler [keyboard_adc]` (HiBy's ADC key poll for Next / Play) sleeps uninterruptibly (state D), which
  counts as load; no CPU cost. Wake-ups: timer (ost) 52/s, I2C0 42/s (fusb302, sgm31324 LED, AXP2101, CW2015 on that
  bus; the player reads no battery or mixer with the screen off, so the I2C traffic is the drivers'), ADC 10/s.
  Battery current can't be read on USB (`axp_battery/current_now` fixed 200000, capacity 0: unused).
- Player threads: all SCHED_OTHER (main and watchdog nice 0, `rs2-cover` nice 10).
- Boot log: `nju72315_write_reg: [i2c-gpio3] addr 64 / 65 error -6` eight times at 4.1 s (the volume chip did not
  answer then; volume works afterwards). Recorded only: the volume logic is not the CFW's to change.
- **Measured 2026-12-31: stock's block / VM defaults stay.** Probe `out/probe/rdlat.c` (a 16 KB read of a 44 MB
  file on TF1 every 20 ms, page cache dropped first) while `--libscan` indexed all of TF1 (11 131 files, 123 s), card
  queue switched live (`out/probe/sched.sh`, logs `sched*.log`):

  | scheduler | p50 | p99 | p99.9 | max | over 50 ms | full scan |
  |---|---|---|---|---|---|---|
  | cfq (stock), 3 runs | 65 µs | 329–347 µs | 4.8–6.5 ms | 9.0–10.3 ms | 0 | 123.2–123.6 s |
  | deadline, 2 runs | 65–66 µs | 454–476 µs | 5.6–6.1 ms | 8.7–9.4 ms | 0 | 122.9–123.0 s |
  | noop, 2 runs (rescan only) | 49–50 µs | 1.19 ms | 7.6–8.1 ms | 12.4–12.8 ms | 0 | — |

  The player's ALSA buffer is 4 x 80 ms = 320 ms; the worst read was 13 ms. No scheduler is better than cfq, so the
  CFW changes nothing. Memory after two full scans with the player running: MemAvailable 28.9 MB, no allocation
  failure or OOM in the kernel log (the one OOM seen, 2026-11-18, was the player's own cover decode, fixed), so
  `min_free_kbytes` stays 943. Read-ahead (128 kB) not changed either: reads are already far inside the buffer.
  `/proc/vmstat` has no event counters on this kernel (allocstall / compaction not countable).

## Battery use while playing (2026-12-31, CFW player 834f0f74 as the override)
Logger `out/probe/batrun.sh` (one line a minute to `/usr/data/batrun.csv`: gauge %, mV, USB, CPU, interrupts, the
player's CPU), unplugged 12:36, screen off, headphones (output and volume not noted), replugged 14:02. The owner
did not pause: the whole run is playback (player log), so paused drain is **not measured**.

| segment | files | player CPU | interrupts | gauge | voltage |
|---|---|---|---|---|---|
| 12:47–13:48 | AIFF (PCM, no decode) | 8–10 % | ~435/s | 99 → 93: 6.8 min per % | 103 mV/h |
| 13:49–14:02 | FLAC 24/96 | 23 % | ~441/s | 93 → 91: 6.5 min per % | 102 mV/h |

- The gauge held 100 % for 32 min after unplugging (4381 → 4296 mV); from then on one % every 6–7 min, about
  9 %/h. Linear extrapolation gives ~11 h to empty (inferred: the gauge's bottom end is not linear). HiBy's figure is
  > 9.1 h on 3.5 mm, > 8.1 h balanced (spec page).
- 2.5 x the decode CPU (AIFF → 24/96 FLAC) moved neither rate: at this resolution the CPU is a small share of the
  draw; the analog side (DAC, FPGA, amp) sets it. CPU frequency scaling (no driver bound, see above) would save
  little during playback; not worth a kernel for.
- Interrupts: ~103/s paused (timer 54, I2C0 40, ADC 10), ~435/s playing; the rest is playback's (cumulative counts:
  `pdmad` DMA and the card's `mmc.1` lead; per-IRQ split while playing not taken).
- `/proc/stat` showed 0–1 % busy while the player's own counters showed 8–10 %: `/proc/<pid>/stat` time is scaled
  to the scheduler's exact run time, `/proc/stat` is sampled at the tick, and short wake-ups between ticks go unseen
  (inferred; NO_HZ is on, `nohz_mode` 2). Use the per-process figure.

## Battery use while idle (2026-12-31 19:08 → 2027-01-01 13:28, image 9397f471, player 1a5ae4ec)
Source: the player's own battery log (`battery_log.txt` on TF1, a line per % change; copy in
`out/probe/battery_log-2027-01-01.txt`). The DAP started at 19:08 (sdboot log) on battery (no "charging" on the
line) and stayed on overnight, screen off. Not playing, inferred: the drain is a tenth of playback's.

| | gauge | voltage |
|---|---|---|
| 19:08–00:37 | held 100 % (5.5 h) | 4394 → 4324 mV |
| 00:37–13:28 | 99 → 86 %: 1.0 % per hour, steady | 10.4 mV/h (playback: ~103 mV/h) |

- Whole run: 14 % in 18.3 h. Linear extrapolation: ~4–5 days from full to empty while idle (inferred; the gauge's
  low end is not linear).
- Idle is ~1/9 of playback's drain (9 %/h, above). What draws the 1 %/h was not measured.

## Start-up time (2026-12-31, player 1a5ae4ec, image 9397f471)

Measured on the DAP: process start times from `/proc/<pid>/stat`, the screen from `md5sum /dev/fb0` polled with the
uptime, and the player's own start trace (below). One TF1 card, 1 TB exFAT, 10 046 tracks; a normal reboot.

- **Before the player:** kernel to `/data` 2.6 s (plus ~1.5 s of bootloader before the kernel's clock starts); HiBy's
  dbus, sys_server and adb and the card mount (`sdboot-start-player`), 2.6 → 4.0 s. `sdboot-cards` has sys_server
  mount the cards, so these stay ahead of the player.
- **The first boot after a flash** adds 7.5 s: `boot.sh` hashes the 37 MB rootfs to see that the flash landed. Not
  changed.
- **The player, start to first frame** (the boot logo stays up until then): 2.64 s, of which:
  - the library index 1006 ms. Reading the cache is ~0.1 s (`--libscan` on a copy, measured); the rest was sorting.
  - Settings 518 ms, of which Play 301 and System 167.
  - opening Songs (the section it was left on) 369 ms; the Playing page (the record) 186; settings restored 132;
    fonts 106.
- **Changes:**
  - **The index compares each album's shared names once, not once per track.** Genre, format and album artist
    are pooled strings, so equal ones are one pointer:
    - runs of one pointer are added to the lists `uniq` sorts once;
    - a track's lookups reuse the track before's;
    - `cmp_track` skips the compare for an equal album name or folder key.
    
    Same result. A 1200-track test library: 54 562 → 20 212 string comparisons. On the DAP: 1006 → 615 ms.
  - **Settings > Play and System are built when first opened** (`tab_show` → `tab_build`). Their rows read the
    settings as they are built. Code that updates their widgets (play mode, gapless / crossfade, brightness, about,
    time zone) checks for NULL, and a rebuild (language) clears them. EQ, MSEB, Output and Music mode are built at
    start as before. The first open of each costs ~0.3 s once.
  - **On the DAP (1a5ae4ec): 2.64 → 2.10 s to the first frame.** Library 1006 → 617 ms; Settings 518 → 175 ms.
    "open" grew 367 → 592 ms: LVGL's first layout of the whole screen used to run while the Settings rows were
    measured, and now runs when the opening list is built. Net of that, the lazy sections save ~0.15 s.
- **The start trace:** `rs2player: start ms hw .. display .. fonts .. lang .. restore .. library .. lists .. playing ..
  browse .. settings .. panel .. open .. resume .. frame ..` in `/tmp/rs2player.log`, once per start.
- **Not changed (measured, kept):**
  - the Songs list's row pool (LVGL objects, ~0.2 s);
  - the record picture (0.19 s);
  - the Wi-Fi-less HiBy scripts;
  - the post-flash hash.
- **Tests:**
  - `test_start_trace`;
  - `test_library_index_compares_little` (`--libscan` prints `cmp=`);
  - `test_settings_built_on_first_open` (script `objs`).
  
  Mutants 2 + 8 + 6, all caught. A crashed player hangs its UI test until the runner's time limit instead of
  failing at once (seen with one mutant).

## Boot timeline (2027-01-01, image 9397f471, player a313163f; one boot)
Times since the kernel started: the kernel log (`dmesg`) and each process's start time (`/proc/<pid>/stat` field 22,
HZ 100). The bootloader's part (power-on to the kernel) leaves no timestamp and is not measured.

| from → to | what | time |
|---|---|---|
| 0 → 0.67 s | kernel: drivers built in, squashfs root mounted, `Freeing unused kernel memory` | 0.67 s |
| 0.67 → ~2.4 s | rcS: S10mdev (mdev at 0.89 s), S11 boot logo, S11 HiBy's 31 module scripts (driver probes 1.0–2.3 s: I2C, keys, PWM, LCD, card, touch) | ~1.7 s |
| ~2.4 → 2.5 s | S21mount_ubifs (ubi1 attached 2.47 s) | 0.1 s |
| 2.5 → 3.92 s | the CFW's `boot.sh`: dbus 2.99, sys_server 3.05, adbd 3.38, cards mounted 3.67–3.87, run-player 3.90 | 1.4 s |
| 3.92 → ~5.8 s | the player to its first frame (its own trace: 1.92 s) | 1.9 s |

- The kernel is 0.67 s of ~5.8 s: a rebuilt kernel could not save much here. The module scripts (~1.7 s, inferred from
  the probe messages) are HiBy's drivers for the FPGA, volume chip and the rest: left as stock has them.
- What the CFW owns is `boot.sh` (1.4 s) and the player (1.9 s); the player was cut from 2.64 s (see Start-up time).

**`boot.sh` to the player, 2.53 → 3.90 s** (same boot; UBIFS mounted at 2.53 s; steps timed live afterwards with
`/proc/uptime`, 10 ms resolution):

| from → to | what | time |
|---|---|---|
| 2.53 → 2.99 | boot.sh: flash note, `next`, **`held 165` 0.15 s** (measured, 3 runs), the log; S30dbus: `dbus-uuidgen` 0.03 s, then dbus-daemon until it forks (not split) | 0.46 s |
| 2.99 → 3.05 | S30 done, S39 recovery, S40 network | 0.06 s |
| 3.05 → 3.34 | S50 sys_server (background), S80 (no `bt_init` on the RS2 II: an echo), `adbon`: USB storage guard + adb gadget set-up (no waits in the scripts) | 0.29 s |
| 3.34 → 3.67 | `cards`: `cardctl slot` 0.02 s, the boot-sector reads (6 x `dd \| od`: 0.08 s), shells; up to the mount call | 0.33 s |
| 3.67 → 3.87 | the exFAT mount itself (kernel, 1 TB card) | 0.20 s |
| 3.87 → 3.90 | run-player, the player | 0.03 s |

- `held` opens every input device, and each open + close costs ~26 ms (10 runs a device: 0.29 s; with no device
  0.03 s), the same on all five (inferred: evdev's release waits for an RCU grace period, HZ 100). Only
  `md-gpio-keys` (event0) has KEY_PREVIOUSSONG in its key map (`capabilities/key`: word 5 = 0x20); the headphone
  remote (event3) has it too but is skipped by name. Opening only the devices whose map has the key: ~0.1 s less.
- Not split yet: dbus-daemon's own start, `adbon`, the shell work in `cards`. boot.sh's log has whole seconds only.

**After the change (image d4d518ae, held 53c91bcc: sysfs first; the boot log's new "boot times" line).** The first
boot after the flash is no measure (the rootfs check: `boot.sh 3.26 held 10.23`). The next, ordinary boot:

| step | ends at | takes |
|---|---|---|
| boot.sh start (UBIFS mounted 2.60) | 2.60 | |
| flash note, `next`, log, `held 165` | 2.71 | 0.11 s (held alone was 0.15 s before) |
| S30dbus | 2.82 | 0.11 s |
| S39 recovery, S40 network, S50 sys_server, S80 bt | 2.90 | 0.08 s |
| `adbon` (USB storage guard, adb gadget) | 3.16 | 0.26 s |
| `cards`: checks 3.16 → 3.50, the exFAT mount 3.50 → 3.70 | 3.72 | 0.56 s |
| run-player | 3.73 | |

boot.sh to the player: 1.13 s (1.37 s the boot before the change; one boot each, so part of the 0.24 s may be
variation: the ~0.1 s from `held` is the measured part). The player's own start: 1.87 s; first frame ~5.6 s.
What is left that the CFW owns: `adbon` 0.26 s and the card checks before the mount 0.34 s.


## First install without adb (2026-12-31, kit for player 1a5ae4ec)

- The About-page taps (stock test mode) are not needed to install: stock's Settings > System > Firmware update flashes
  TF1's `rs2ii.upt` by itself (hiby_player: `%s/sd_0/%s.upt` @0x7ec864, `/usr/bin/bootmode.sh Recovery` @0x7f1644).
  The taps only matter to get the file onto the card over USB: stock's storage gadget has no medium until test mode is
  toggled, and the toggled gadget stayed stuck until a reboot (stock run 2026-11-06, above). So: a card reader.
- `release/to-card.sh CARD [IMAGE]` (in the kit): refuses anything but a mounted card's root, copies through
  `rs2ii.upt.part` (a failed copy keeps the old image), removes the Mac's `._rs2ii.upt`, reads the copy back
  (Mac: after an unmount / mount, so from the card, not the cache), ejects. Checked on this Mac with an exFAT disk
  image: 9397f471 read back, ejected.
- Found on the way: 7 scripts relied on `#!/bin/sh -e`, which `sh script` ignores (the tests, CLAUDE.md and README
  run them that way). A failed step went on: make-image.sh printed "done" for a damaged firmware file. Each now has
  `set -e` in its body.
- Tests: `test_kit.Card` (5), `Kit.test_stops_at_a_damaged_file`, `Kit.test_card_tool_in_the_kit`; 8 mutants, all
  caught.
