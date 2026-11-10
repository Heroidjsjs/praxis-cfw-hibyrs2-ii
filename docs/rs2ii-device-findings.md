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
- Font: `/data/rs2player.font` (title weight: `/data/rs2player-bold.font`), falling back to the stock default.otf. Ships Inter Display Regular/SemiBold (OFL). Not SF Pro: Apple's licence limits SF to Apple platforms.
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
| powersave_switch | Auto power-off when idle (nothing playing, no input): Never / 10 / 20 / 30 / 60 min, 30 s countdown with Cancel |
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
- Choice:
  - Body: Inter text cut (highest x-height, made for small sizes). Replaces Inter Display for body text, which is a display cut tuned for ≥ 20 pt.
  - Titles: Inter Display SemiBold.
- Fallback chain: Inter → stock `default.otf` (Source Han Sans: CJK, Kana) → `Korean.ttf` (Nanum) → `Thai.ttf` → Montserrat (LVGL symbols).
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
| lyric_size / lyric_color | `lrc_path` in the DB | sidecar `.lrc` (BOM, multi-stamp lines), else LYRICS / UNSYNCEDLYRICS / ID3 USLT; current line on Playing (record shrinks to 78 %); size Small…Extra large; colour Teal/White/Sky/Amber per theme |
| auto_scroll_playplane | — | "Open Playing when a track starts" switch |
| color (Light / Dark) | strings light_color / dark_color | Dark / Light palettes, live rebuild of the UI; both pass the audit |
| rotation 180° | `JZFB_ROTATE` refused by the fb ("fb not support rotation") | software flip in flush, touch and read-back |
| screensaver (album cover) | vg_screensavers_hiby | at the timeout: blurred cover + label for one more period, then screen off; any input dismisses |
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
