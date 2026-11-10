# RS2 II: stock vs CFW (Eval), 2026-11-09
Stock side from reverse-engineering (hiby_player disassembly, set_functions.json, config.json, ot_devices.json, str/*.ini, layout/*.dlg, kernel modules, recoveryd) and stock-vs-CFW runtime snapshots on the device. CFW = player 73bb770b, image b483923e (2026-11-10). ✓ done · ◐ partial · ✗ not done · = untouched (stock's own).

## Platform
| Item | Stock | CFW | |
|---|---|---|---|
| Kernel, modules, FPGA driver + its firmware | stock | same binaries; FPGA firmware never written (only `filter_path` / `osr_bypass`, as stock) | = |
| Boot | NAND rootfs | same NAND rootfs + hook after S21: CFW starts unless stock is asked for (System > Stock firmware = one boot, or ⏮ held at power-on); Eval logo | ✓ |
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
| EQ / PEQ | 9-band software PEQ | 9 bands LS/PK/HS, pre-amp; flat = bit-perfect | ✓ |
| DSD output | Native / DoP / PCM; analog "native" is DoP too | DoP / PCM (own FIR) | ✓ |
| DSD gain | slider 0–6 → ALSA "DSD Gain" = slider / 2 (0..3) | same mapping, label "+N VOL" in DoP | ✓ |
| Volume scale | 0–50 index = mixer value | same, never above 50 | ✓ |
| Region volume lock / hearing warning | lock 45 / 40, warn 35 / 30, EU + China zones; 20 h reset | same | ✓ |
| Volume per output | setting 115 slots | same (also on jack changes) | ✓ |
| Max / power-on volume | max_vol, default_vol | 10–50 each | ✓ |
| Digital volume max (S/PDIF, USB) | switch | same | ✓ |
| Balance, ReplayGain | ±, Off / Track / Album | same; off = bit-perfect | ✓ |
| Crossfade | setting 50 → cmd 529 track fade 3000, 530 seek fade 3000, 531 pause fade 300 (@0x441920; handler @0x673f28, track setup @0x6746f4, gain loop @0x675978): linear gain; each track fades in over its first 3 s and out over its last 3 s when it lasts ≥ 6 s and is not 1-bit; no overlap of tracks; fade in after a seek; pause 300 ms out / in; excludes gapless | same (2026-11-07); DoP untouched; tests: envelope at 0 / 1.5 / 4 / 6.5 / 8 s, 5 s track untouched, off untouched; seek fade untested (no seek in the test script) | ✓ |
| Gapless | switch; on turns crossfade off and the reverse | same | ✓ |

## Playback
| Item | Stock | CFW | |
|---|---|---|---|
| Play mode | order / repeat / shuffle | same, synced with the shortcut panel | ✓ |
| Resume (break_point) | Off / Track / Position | same | ✓ |
| Play through folders / albums | file_skip / album_skip | both | ✓ |
| Sleep timer | timed_pause / sleep_switch | pause, then power-off countdown or pause only | ✓ |
| Lyrics | lrc_path, size, colour; hidden until the upper half of Playing is tapped (overlay on the cover) | .lrc + embedded tags, size, colour; off by default, Settings › Play › Lyrics turns them on (the record tap stays spin) | ✓ |
| Open Playing on track start | auto_scroll_playplane | switch | ✓ |
| Formats | FLAC / WAV / APE / DSF / DFF / CUE / SACD ISO…; no DST decoder: the SACD demuxer flags DST areas (is_dst @0x68b96c) and the DFF demuxer CMPR "DST " (@0x65989c) as codec 0xd570, and its only DSD decoder ("DSD Converter", @0x63a198) takes plain DSD (0xd5d0) only | same set via ffmpeg + own DSD; DST refused, as stock (a bit-exact DST decoder was written and dropped: ~80 % CPU at DSD64 stereo on the device) | ✓ |

## Library
| Item | Stock | CFW | |
|---|---|---|---|
| Scan | full SQLite rebuild every scan | incremental, tag cache, background | ✓ |
| Categories | All, Files, Albums, Artists, Genres, Album Artist (ALBUM_ARTIST_TABLE: empty tags left out; tracks by disc, track, title), Format (FORMAT_TABLE: extension in capitals) | Files, Albums, Artists, Genres, Songs, Album Artist, Format (Format off by default); Library opens on a list of sections styled as Settings (drill-down, "‹ Library" back) | ✓ |
| Sort | pinyin | hanzi by toneless pinyin among the Latin names, letter index by pinyin initial | ✓ |
| Albums | ALBUM_TABLE PRIMARY KEY(album), NOCASE: one row per tag; tracks by folder, disc, track | same: one album per tag (any folder, case, artist); an untagged album is its folder | ✓ |
| Album art | per track album_pic_path / embedded | a folder of one album: its image, else the first track's embedded picture; a folder holding several albums: each album's first track's own embedded picture only, never the folder image or another album's | ✓ |
| Album art cache | — | RAM LRU 4 MB + disk cache /data/rs2art (bounded) | ✓ |
| Favourites, most played | COLLECT_TABLE (by rowid), heart on Playing, "Added to My Favorites" / "Remove from My Favorites?"; most_played by frequency: a play counts once past half the track and ≥ 10 s (@0x437da0), not when started from the Most played list (@0x43d588) | same rule: ♡ / ♥ on Playing's title row, rows Favorites / Most played at the top of Songs, hold a Favorites row to remove; /data/rs2fav.tsv, /data/rs2played.tsv. Stock's own entries not imported | ✓ |

## System
| Item | Stock | CFW | |
|---|---|---|---|
| Language | 13 | 12 (Thai removed on request); non-stock strings ours | ◐ |
| Theme colour, text size, rotation | Light / Dark, 3 sizes, 180° | same (rotation in software) | ✓ |
| Screen off / screensaver | backlight_set, cover screensaver | same | ✓ |
| Fn key, key lock, knob / buttons with screen off, remote buttons | yes | same. In-line remote (sys_set line_control): stock writes "on" / "off" to earpods_adc/earpods_adc_sw at start and on change (@0x47bb00, callers @0x42cc64 / @0x42b980), default off (@0x42c324); the CFW does the same. On the device the first write releases aldo4 (3.3 V), which an untouched driver keeps on; remote keys with the switch on not yet tried | ✓ |
| Date, time, time zone | date / hwclock, /usr/data/localtime | same | ✓ |
| Auto power-off, battery % | yes | same | ✓ |
| LED indicator | @0x487520, every 10th loop pass, written on change (@0x477260): switch off → off (pattern 5); playing → by format: ≤ 48 kHz 2, ≤ 192 kHz 3, < 2822400 Hz 4, DSD (1-bit) or ≥ 2822400 Hz 11, MQA / Studio / OFS 8 / 9 / 10; paused / stopped 1; USB DAC page → the host's rate class; charging (mp2731-charger "Charging", capacity < 100) → 6, whatever the switch; screen state not used | same (2026-11-09), checked once a second; no MQA (no MQA decoder). The RS2 II has no mp2731-charger (power_supply: ac, axp_battery, battery, fusb302-typec-source-power, usb), so pattern 6 never shows, on stock or CFW | ✓ |
| Charge protection, charging profile, thermal cap | 80 / 90 %; 500 / 2000 / 10; cap ≥ 40 °C, off ≥ 50 °C | same, except: a computer whose link idles (UDC suspended) stays 500 until the cable goes (stock took it for a charger, 2000) | ✓ |
| Temperature handling | none beyond charging (board NTC only logged with a debug flag; no cpufreq in the kernel) | same | = |
| Standby | suspend to RAM (hangs the unit) | removed | ✗ |
| Shortcut pull-down | 11 functions | 11 tiles, up to 8 shown; no USB mode tile | ◐ |
| USB mode (mass storage to a computer) | gadget swap via About-page test mode | Settings > System > Use as USB drive, or the question on plug-in; verified with a Mac | ✓ |
| USB DAC | uac_device_config.sh + /dev/uac_sa | same backend; not tried with a host | ◐ |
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
