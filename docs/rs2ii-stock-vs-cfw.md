# RS2 II: stock vs CFW (Eval), 2026-11-09
Stock side from reverse-engineering (hiby_player disassembly, set_functions.json, config.json, ot_devices.json, str/*.ini, layout/*.dlg, kernel modules, recoveryd) and stock-vs-CFW runtime snapshots on the device. CFW = player 73bb770b, image b483923e (2026-11-10). ✓ done · ◐ partial · ✗ not done · = untouched (stock's own).

Stock 1.3 (2026-12-18): what it adds or changes, and the CFW's status for each: `rs2ii-stock-1.3.md`.

## Platform
| Item | Stock | CFW | |
|---|---|---|---|
| Kernel, modules, FPGA driver + its firmware | stock | same binaries; FPGA firmware never written (only `filter_path` / `osr_bypass`, as stock) | = |
| Boot | NAND rootfs | same NAND rootfs + hook after S21: CFW starts unless stock is asked for (System > Stock firmware = one boot, or ⏮ held at power-on); PRAXIS logo | ✓ |
| Wi-Fi / Bluetooth | generic X1600 stack shipped, no chip on the RS2 II | stack removed from the image (stock too; it never ran) | ✓ |
| TF1 / TF2 | slot by SD controller (mmc.1 = TF1, mmc.0 = TF2) | same mapping, hot-plug, unreadable-card hint | ✓ |
| Firmware update | .upt via recovery. recoveryd (rootfs2) waits ~11 s for the card's uevent, then 11 × (mount /tmp/mnt/sd0, sd1, udisk0..9 + rs2ii.upt) 1 s apart; otherwise `bootmode.sh Normal` + reboot, no log | same recovery and .upt shape, from Settings with TF1/rs2ii.upt; player-only update from TF1/cfw/update. 1 TB exFAT card: recovery returned without writing 3 times in 5 (file intact each time; cause unproven). Since af661209: before handing over the player writes /usr/data/sdboot/flash = rootfs md5 + size from the .upt's ota_update.in, try 1; boot.sh checks mtd2 at the next boot, not written → updater again (3 tries), then flash.failed → the player says so; a note > 15 min old or unreadable is dropped | ✓ |

## Audio
| Item | Stock | CFW | |
|---|---|---|---|
| Outputs | 3.5 PO / 3.5 LO / 4.4 BAL / 4.4 LO / S/PDIF / USB | same ports + USB audio to an external DAC | ✓ |
| Output selection | from the jack switches (`/sys/class/switch/{balance,headset}/state`), priority balance > balance_lineout > headset > lineout > spdif; PO vs LO = per-jack toggle | same priority from the same switches, PO/LO = last pick per jack, switch "Output follows the plugged jack" (default on); nothing plugged = no port (stock: S/PDIF at volume 0, board stays powered); unplug while playing pauses. Unverified on the DAP: 3.5 switch value, stock's unplug action | ◐ |
| Analog board power | the port write powers bldo1 3.3 V / bldo2 1.8 V / dldo2 0.95 V (FPGA, DAC, NJU72315, amps); "none" (5) while idle; port written to play; 30 s after pause / stop → none (`CloseDelay: 30`, seen on the device: pause 872.8 s → `hm200_power_ctrl:disable` 903.4 s) | same (since 2026-11-07; before, the port was set from boot = board always powered = the "warms in 10 min" heat) | ✓ |
| Gain L / M / H | ALSA Gain Mode = NJU72315 attenuation table only (6 dB apart, e.g. vol 28: −56 / −50 / −44 dB); no regulator / GPIO | same | ✓ |
| Digital filter, NOS | Darwin `filter_path`, `osr_bypass` | same writes | ✓ |
| MSEB | hiby_player DSP | reimplemented, checked against stock's binary | ✓ |
| MSEB settings | tune_set.dlg: Presets, Fine-tuning / Middling / Excessive, Save, Load; user presets in HB/data/mseb_list. Presets traced: list `vg_listview_mseb_preset` has two rows, hiby_seeds and off (filled @0x55c140); click @0x55c300: hiby_seeds → setting 66 = 1 and `sa_mseb_defaul_value`[1] {1,9,7,5,5,7,−6,10,7,−1} (@0x7f2a10, via 0x47b5e0, its only caller); off → 66 = 0 and the user's own values back (setting 65). Rows [0] and [2] {3,7,5,5,2,−1,2,3,2,4} are never loaded; "knight" is only in unused layout text | same: Hiby seeds / OFF, OFF restores the user's values, moving a slider or loading a saved preset = OFF; stock strings (mseb.ini, 12 languages); saved presets /data/rs2mseb.tsv (name + 10 values), overwrite / remove asked; a wider preset widens the range. Knight removed (2026-11-07) | ✓ |
| EQ / PEQ | graphic EQ 10 bands 31 Hz–16 kHz, styles Custom / Pop / Blues / Classic / Jazz / Rock / Dance / Metal / Voice, only PCM ≤ 48 kHz, −3 dB headroom; PEQ 10 bands, gain ±9 dB, Q 0.2–20, pre-amp −9…+2 dB, each band on / off (default off), presets /data/peq/*.peq (JSON) + AutoEQ import; chain MSEB → PEQ → GEQ | same since 2026-11-13 (owner's go-ahead to change the protected PEQ logic). Differences: frequency slider logarithmic; AutoEQ files also from <card>/peq (CFW addition); presets listed from /data/peq (stock also keeps /data/peq_list); the selected preset name (setting 137) not shown; graphic EQ gain range ±12 dB kept (stock's not traced); a per-band offset from setting 24 (0x42a8e0) not traced, not applied | ✓ |
| DSD output | list PCM / DoP / Native (default PCM); on the analog outs all three play DoP (ot_devices) | Native / DoP / PCM, default DoP (same sound by default); PCM is a real conversion (CFW extra) | ◐ |
| DSD gain | slider 0–6 → ALSA "DSD Gain" = slider / 2 (0..3) | same mapping, label "+N VOL" in DoP | ✓ |
| Volume scale | 0–50 index = mixer value | same, never above 50 | ✓ |
| Region volume lock / hearing warning | lock 45 / 40, warn 35 / 30, EU + China zones; 20 h reset | same | ✓ |
| Volume per output | setting 115 slots | same (also on jack changes) | ✓ |
| Max / power-on volume | max_vol 0–50; power-on: Memory / Fixed (0 … cap, default 30, cap 20 PO / 15 BAL with the warning) | max 10–50; power-on Last used / 10 … 50. Volume is protected: not changed | ◐ |
| Digital volume max (S/PDIF, USB) | switch | same | ✓ |
| Balance, ReplayGain | balance −10…+10 on the hardware volume (favoured channel raised, also in DoP); ReplayGain Off / Track / Album, gain only | balance in software, 1 dB per step cut on the other channel, not in DoP; ReplayGain same options, plus album → track fallback and a peak limiter (CFW extras) | ◐ |
| Crossfade | setting 50 → cmd 529 track fade 3000, 530 seek fade 3000, 531 pause fade 300 (@0x441920; handler @0x673f28, track setup @0x6746f4, gain loop @0x675978): linear gain; each track fades in over its first 3 s and out over its last 3 s when it lasts ≥ 6 s and is not 1-bit; no overlap of tracks; fade in after a seek; pause 300 ms out / in; excludes gapless | same (2026-11-07); DoP untouched; tests: envelope at 0 / 1.5 / 4 / 6.5 / 8 s, 5 s track untouched, off untouched; seek fade untested (no seek in the test script) | ✓ |
| Gapless | switch, default off; on turns crossfade off and the reverse | same, default off (2026-11-13; was on) | ✓ |

## Playback
| Item | Stock | CFW | |
|---|---|---|---|
| Play mode | setting 26: Play playlist / Loop track / Shuffle / Loop list; Playing button cycles order → loop list → loop track → shuffle (@0x517e70, table @0x814534); shuffle = a play order without repeats, reshuffled when all played, Previous steps back through it; a track that fails goes on as Next, 3 failures stop | same four, same cycle (the shortcut panel's tile); Playing has two keys instead, shuffle on / off and repeat off / all / one (the owner's mockup, round 6); shuffle and failures as stock (2026-11-13); the shuffle order survives a restart, as stock 1.3 (`/data/rs2player.shuffle`, player 9f868220); a one-track list in shuffle stops (stock repeats it). Manual Next / Previous at the list ends in order mode: stock wraps or plays through (inferred, to confirm) | ◐ |
| Resume (break_point) | Off / Track / Position, default Off | same options, default Off (2026-11-13; was Position) | ✓ |
| Play through folders / albums | file_skip / album_skip; asked at the list end in Play playlist and Loop list (@0x439700 → @0x436a00 / @0x4370c0) | both, in In order and Repeat all (2026-11-10); no next one in Repeat all → the list wraps (stock's case @0x439d1c not decoded) | ✓ |
| Sleep timer | timed pause: 5–120 min (default 5), pauses only; sleep shutdown is a separate setting | tile Off / 15 / 30 / 60 / 90; "Pause only" default (2026-11-13), "Pause, then power off" kept as an option (CFW extra) | ◐ |
| Lyrics | lrc_path, size, colour; hidden until the upper half of Playing is tapped (overlay on the cover) | .lrc + embedded tags, size, colour; off by default, Settings › Play › Lyrics turns them on (the record tap stays spin) | ✓ |
| Open Playing on track start | auto_scroll_playplane, default off | switch, default off (2026-11-13; was on) | ✓ |
| Formats | FLAC / WAV / APE / DSF / DFF / CUE / SACD ISO…; no DST decoder: the SACD demuxer flags DST areas (is_dst @0x68b96c) and the DFF demuxer CMPR "DST " (@0x65989c) as codec 0xd570, and its only DSD decoder ("DSD Converter", @0x63a198) takes plain DSD (0xd5d0) only | same set via ffmpeg + own DSD; DST refused, as stock (a bit-exact DST decoder was written and dropped: ~80 % CPU at DSD64 stereo on the device) | ✓ |
| Music update (update_type) | Manual (default) / Auto; "Update database" in play settings | rescan button under System; always rescans when a card comes in (as Auto) | ◐ |
| Lyrics size / colour | Small … Extra large; two RGB colours (playing / not played) | four sizes (Extra large its own size since 2026-11-13); one colour from four presets | ◐ |
| Output PO / LO | LO reset to PO at every boot; LO forces Gain Mode 2 and full volume | LO kept per jack, gain and volume as the user set them. Volume protected: not changed | ◐ |

## Library
| Item | Stock | CFW | |
|---|---|---|---|
| Scan | full SQLite rebuild every scan | incremental, tag cache, background | ✓ |
| Categories | All, Files, Albums, Artists, Genres, Album Artist (ALBUM_ARTIST_TABLE: empty tags left out; tracks by disc, track, title), Format (FORMAT_TABLE: extension in capitals) | Files, Albums, Artists, Genres, Songs, Album Artist, Format (Format off by default); Library opens on a list of sections styled as Settings (drill-down, "‹ Library" back) | ✓ |
| Sort | pinyin | hanzi by toneless pinyin among the Latin names, letter index by pinyin initial | ✓ |
| Album page: folders | album tracks by disc and track (its SQL: `ORDER BY ... dis_id, ... ck_id`), no folder names shown (inferred from the SQL; not seen on a screen) | CFW addition (player 3c37e4ef): an album from several folders (CD1 / CD2, Chapter 1 / 2, an album tag across folders) shows a header per folder (its name below their common parent, its track count; a tap plays the folder), the folders one after another in natural order (CD1 / CD2 without disc tags used to interleave by track number); one folder: as before | ✓ |
| Sort order (date added) | strings only: order_by.ini "Sort order": Alphabetical / Date added (ascending) / (descending), no RS2 II layout shows them; MTIME_TABLE / CTIME_TABLE built by mtime / ctime; its Chinese words say "song modification time". German, Korean, Russian, Ukrainian (and Thai) swap ascending / descending | CFW addition (player 54db75cf; d5a1395e: the date order worked out once per scan and choice, a year index): a header button on Albums, Artists, Genres, Songs opens "Sort order" (stock's words, those four corrected); date = file mtime, a group's = its newest track's, ties A-Z; kept per list; Songs play as shown; a date order's fast-scroll strip is by year ("24", the overlay "2024"; stock has no index for dates) | ✓ |
| Albums | ALBUM_TABLE PRIMARY KEY(album), NOCASE: one row per tag; tracks by folder, disc, track | same: one album per tag (any folder, case, artist); an untagged album is its folder | ✓ |
| Album art | per track album_pic_path / embedded | a folder of one album: its image, else the first track's embedded picture; a folder holding several albums: each album's first track's own embedded picture only, never the folder image or another album's; Playing follows the same rule (2026-11-10) | ✓ |
| Album art cache | — | RAM LRU 4 MB + disk cache /data/rs2art (bounded) | ✓ |
| Favourites, most played | COLLECT_TABLE (by rowid), heart on Playing, "Added to My Favorites" / "Remove from My Favorites?"; most_played by frequency: a play counts once past half the track and ≥ 10 s (@0x437da0), not when started from the Most played list (@0x43d588) | same rule: ♡ / ♥ on Playing's title row, rows Favorites / Most played at the top of Songs, hold a Favorites row to remove; /data/rs2fav.tsv, /data/rs2played.tsv. Stock's own entries not imported | ✓ |

## System
| Item | Stock | CFW | |
|---|---|---|---|
| Language | 13 | 12 (Thai removed on request); non-stock strings ours | ◐ |
| Theme colour | Light / Dark | none: Nord only, the owner's design (deliberate, 2026-12-30) | ✗ by choice |
| Text size, rotation | 3 sizes, 180° | same (rotation in software) | ✓ |
| Screen off / screensaver | backlight_set; screensaver (setting 74, list @0x4e7e20) Off / Album cover / Dynamic cover. `hiby_screensavers.view`: the picture full screen, a band (black, alpha 0x50) over the lower 320 px with title, artist, time HH:MM (AM / PM images when 12 h), 500 ms timer (@0x5611bc). Dynamic cover: up to 50 files from `a:\screensavers\*` then `b:\screensavers\*` (@0x560fcc), the next every 8 ticks = 4 s (@0x5608fc), only with 2 or more; chosen with no `a:\screensavers\`: made, help shown 3 s (@0x4e80b4) | all three, same band and 4 s step; Album cover blurred with the record on it; jpg / png sorted by name (stock: directory order, its file types not traced); the folder made only on a mounted TF1 (2027-01-01) | ✓ (differs) |
| Fn key, key lock, knob / buttons with screen off, remote buttons | yes; 1.3 adds a 2 s "Key lock enabled / disabled" toast and reads FN as a level (EVIOCGKEY 464) | same, without 1.3's toast; FN toggles per press (to check on the device: is FN a latching switch?). In-line remote (sys_set line_control): stock writes "on" / "off" to earpods_adc/earpods_adc_sw at start and on change (@0x47bb00, callers @0x42cc64 / @0x42b980), default off (@0x42c324); the CFW does the same. On the device the first write releases aldo4 (3.3 V), which an untouched driver keeps on; remote keys with the switch on not yet tried | ✓ |
| Date, time, time zone | date / hwclock, /usr/data/localtime | same | ✓ |
| Auto power-off, battery % | yes | same, except none while a computer or a charger is on the cable (owner's rule: computer player 6c6f8518, any charger 8edeb5b5: no countdown, one already up is cancelled; the sleep timer still runs) | ✓ |
| Low battery | @0x4877c0 every 5 s, off power: "Low power / Please recharge battery" (3 s, event 0x101 → @0x45db20) once on entering 15..11, 10..6, 5..1 %; 0 % → "Battery exhausted" 5 s, then power off (0x102 → @0x45dba0 → 0x44e880) | same (stock strings); the exhausted countdown keeps Cancel and asks again while at 0 % | ✓ |
| Battery log | @0x4877c0 → 0x487914: with `battery_log.txt` on TF1 at mount (@0x45de58), "date time N%" appended when the % changes, every 5 s check, on power or not | same, only to an existing file; adds the mV and "charging", and a line at each start (player e9db3b12) | ✓ (differs) |
| Charging indicator | topbar charge image from `mp2731-charger/status`, a node the RS2 II doesn't have (inferred: never shown) | charge symbol before the % from `battery/status` "Charging" | ✓ (differs) |
| LED indicator | @0x487520, every 10th loop pass, written on change (@0x477260): switch off → off (pattern 5); playing → by format: ≤ 48 kHz 2, ≤ 192 kHz 3, < 2822400 Hz 4, DSD (1-bit) or ≥ 2822400 Hz 11, MQA / Studio / OFS 8 / 9 / 10; paused / stopped 1; USB DAC page → the host's rate class; charging (mp2731-charger "Charging", capacity < 100) → 6, whatever the switch; screen state not used | same (2026-11-09), checked once a second; no MQA (no MQA decoder). The RS2 II has no mp2731-charger (power_supply: ac, axp_battery, battery, fusb302-typec-source-power, usb), so pattern 6 never shows, on stock or CFW | ✓ |
| Charge protection, charging profile, thermal cap | 80 / 90 %; 500 / 2000 / 10; cap ≥ 40 °C, off ≥ 50 °C | same, except: a computer whose link idles (UDC suspended) stays 500 until the cable goes (stock took it for a charger, 2000) | ✓ |
| Temperature handling | none beyond charging (board NTC only logged with a debug flag; no cpufreq in the kernel) | same | = |
| Standby | suspend to RAM (hangs the unit) | removed | ✗ |
| Shortcut pull-down | 11 functions | 11 tiles, up to 8 shown; no USB mode tile | ◐ |
| USB mode (mass storage to a computer) | gadget swap via About-page test mode | Settings > System > Use as USB drive, or the question on plug-in; verified with a Mac | ✓ |
| USB DAC | uac_device_config.sh + /dev/uac_sa; port_type sink; HID transport keys to the host; DoP detect at 176.4/352.8 kHz; PEQ + EQ on PCM; DSD silence at the end; exits on unplug; no auto power-off; "USB does not charge" (rs2ii-device-findings.md, 2026-11-11) | same, except MQA, mic OUT, WiFi/BT, exit dialog; output closed between streams; LED for DSD from the host not traced; with another DAP as host: not yet tried | ◐ |
| USB drives (OTG) | udisk_N mounts | same layout; not tried with a drive | ◐ |
| adb / USB gadget | always a gadget bound: adbon (adb) or adboff (= mass storage) @0x47b960; the bound gadget is what lets the UDC see a computer (charge profile) | adb always on (kept: without a gadget a computer reads as a charger) | ✓ |
| Restore, About, certificate | yes | same | ✓ |

## Heat investigation (2026-11-06/07)
- CFW CPU while playing FLAC + MSEB ≈ stock's (rs2player 10.4 vs hiby_player 9.6 ticks/s); fixed CPU clock; display blanked as stock.
- Idle diff (regulator_summary, clk_summary): stock idle = hifi-board regulators off; CFW = on. Port value 1/2/3/4/7 → on, 0/5/6 → off (tested on stock).
- After the fix: user reports warmth at ~40 min vs stock 40–50 min.

## Optimization pass (2026-11-07)
- Settings files (rs2player.state / .conf) parsed once and kept in memory; writes go through (tmp + rename), unchanged values no longer rewrite the file. Measured on the host: 970 opens of those files in 5 s idle → 5. Restore defaults clears the cache and the file.
- Dead code removed: eng_play_list, peq_response (no callers); two unused language rows.
- Test coverage (gcov, host build, 130 tests): rs2player.c 94 %, engine.c 86 %, decode.c 97 %, cover.c 98 %, library.c 99.5 %, mseb.c 99 %, hw.c 69 % (mixer-only paths). Untested before and now covered: Playing's prev / play-pause / next, the seek bar, the 3 s fade-in after a seek (Crossfade), EQ / PEQ / MSEB switches, an EQ band slider, MSEB range change clamping the sliders. Still device-only: framebuffer / touch / key input, mixer enums (port, gain, filter dropdowns).
- On the device (player 7406b8d1, playing AIFF with MSEB, screen off): rs2player 8 ticks/s, main thread ~13 wakeups/s, engine ~15/s (80 ms periods); aldo4 off, hifi board regulators on only while playing; battery 29.8 °C at the start, 33.7 °C after ~40 min, charging held at 500 mA from the Mac.
