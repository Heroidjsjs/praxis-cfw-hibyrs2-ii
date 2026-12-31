# HiBy RS2 II — Phase C: shortcut menu and native DSD over USB (2026-11-08)

Player f3b0a3f6 (lang cf52137f), not installed. sdboot-usbdac dfb2b773 (needs the next image flash).

### Shortcut menu type (setting 111)
- Stock `pull_menu_type` (field 1848, default 0 = Drop down, 1 = Pull up; list handler @0x4eb040, gesture @0x44c004 reads it with fields 572/576 = top / bottom menu). Strings `pull_down` / `pull_up` in sys_set.ini.
- CFW: System > "Shortcut menu" Drop down / Pull up (state `pull_menu`). Pull up: swipe up on the nav bar opens the panel from the bottom (handle at the top, content at the thumb), swipe down closes; the status-bar pull-down is off. A tap on the status bar opens it either way (a tap = under 30 px of movement).
- LVGL detail: a gesture goes to the first ancestor without GESTURE_BUBBLE; the nav bar clears it. The nav bar is a screen-edge zone (USER_1) like the top bar.
- Tests: open/close per mode, the other edge does nothing, the setting stores 1; 6 mutations killed.

### USB mode tile: not in stock
- Function list for RS2 / RS2II (@0x4eb4d4): off_bklight, nos, MSEB, output, gain, usb_mode, balance, fade, gapless_play, digital_filter, sleep_switch. But the panel builder @0x4e8fe0 skips any entry where @0x4e8f00 (strcmp "usb_mode") matches, on every model, and the saved-list loader @0x4eab70 replaces it. Nothing to build.

### Native DSD from a USB host
- Kernel f_uac_sa: `dsd_native_enable` store @0x8036cf34 ("on" → 1, else 0) into a global at 0x807a3cfc, default 1. Read at bind (@0x8036d804: picks the descriptor set) and at set_alt (@0x8036e3b0: alt limit 4 vs 3). The node exists only while a uac_sa function instance exists (created by `mkdir functions/uac_sa.a`); gadget max rate "32k~384khz".
- Stock writes it from ot_devices "analog" DSDMode (1 → "on", @0x731e80 via @0x739eb4); AnalogDsdNative "dop".
- Stock stream thread, format 2 (@0x731050 → @0x731458 "dsd native enable"): bit rate = rate × 32; per frame bytes L b0..b3, R b4..b7 in time order, interleaved per byte (@0x7313cc) for its output layer, which sends DoP to the analog DAC.
- Old CFW script wrote "off" after `start` (after bind): native descriptors with alt 4 refused. Now the script leaves the kernel default (on).
- CFW engine: format 2 → DoP at 2 × host rate, two DoP frames per host frame (L = 0x05|b0|b1, then 0xFA|b2|b3; same for R). Frames per read are even, so markers alternate across reads with no carried state. DSD64/128/256 = DoP 176.4/352.8/705.6 kHz. Status "USB DAC DSD64".
- Tests: native stream bit-exact vs a Python reference, open log `176400 dop`; script leaves the node alone. 6 + 2 mutations killed. Not tried with a host (the Mac sends DoP only).

### Checks
- Player 138 tests OK (2 skipped), cards 41 OK.

## Fix: card mounted late after a boot misread (player 71b40ecc, installed 2026-11-08)
- Seen on the DAP: TF1 misread at boot (SD032 30.6 MiB), so sdboot couldn't mount it; the player started at 3.8 s, re-identified the card at 5.1 s, and it mounted at 6.6 s.
- Bug 1: the rescan after the card came back used only the library on screen (empty: the card was out at start) as known tags, so it re-read every file's tags. Now `scan()` also takes the cache's entries for any present root the on-screen library has no tracks under.
- Bug 2: resume found no album (card out) and gave up. Now a failed resume is retried after each completed scan, while nothing is queued.
- Test `test_card_mounted_late_keeps_its_tags_and_resumes` (cached tags kept, saved track plays after the card arrives); 3 mutations killed. Player 139 tests OK.

## DAP bugs: Playing cover, one-track album repeating, Playing buttons (player bad34f8f, upt 479c9ded, 2026-11-10; not installed)
- **Cover of the previous album.** Playing asked cover.c for the track's embedded picture, else its folder's image. In a folder holding several albums, an album without art got the folder image, i.e. another album's cover. Playing now uses the album grid's rule (album_art_src): such an album shows only its own embedded picture, else a plain record. Test `test_playing_cover_never_another_albums`.
- **Play through albums looped.** The finished album was looked up by name + artist; two albums with the same name and artist (a tag, and an untagged folder of that name) sit next to each other, so after the second the "next" album was itself, forever. Now it is the last track's album. Test `test_play_through_albums_same_name_twice`.
- **Stock next-track logic** (`hiby_player` 39454db2): play mode = setting 26 (0 Play playlist, 1 Loop track, 2 Shuffle, 3 Loop list; list @0x4fdb04), copied to the player state at 0x93de98+0x24 by message 10 (@0x439fe0, store @0x43a174). The Playing button (@0x517e70) steps it through the table @0x814534 = {3, 2, 0, 1}: Play playlist → Loop list → Loop track → Shuffle, the CFW's order. Next track @0x439700 (n = state+0x2c, current = +0x34): Loop track, automatic → the same track; at the list end in Play playlist **and** Loop list it first asks @0x436a00 (an "album" list + setting 59) and @0x4370c0 (a folder list that isn't a:\record + setting 34) for a next album / folder; only when neither takes it does Loop list wrap and Play playlist stop. 59 = album_skip, 34 = file_skip (confirmed 2026-11-13 from the play-settings item table @0x91eb58). What stock does when the switch is on but no album / folder follows (@0x439d1c) is not decoded; the CFW wraps the current list.
- **One-track album repeating** (owner's report: Repeat all, "stay with stock"): the CFW applied Play through albums / folders only in In order, so in Repeat all a one-track album replayed. Now both modes, as stock; in Repeat all the engine stops at the list end while a play-through switch applies to the queue (`eng_wrap_set`, set when the queue starts) and the UI starts the next album / folder, or the same list again when there is none. Without the switches Repeat all still wraps a one-track list onto itself, as stock does. Tests `test_one_track_album_repeat_all_goes_on`, `test_play_through_albums` and `test_play_through_folders` (Repeat all cases).
- **Playing buttons** (stock `hiby_playing_plane.view`: play mode at x 30 left of prev, ⋯ "more" at x 420 whose menu has "Album" = check_album): a play mode button left of ⏮ (tap = next mode; Repeat one shows ↻1; the toast was removed 2026-11-11) and an Album button right of ⏭ that opens the playing track's album in Library (back → Albums). Deliberate difference: the album is one tap, not stock's ⋯ menu (List, Add to playlist, EQ, Album, Info, Remove). Test `test_playing_mode_and_album_buttons`.
- Mutation checks: 10 mutants (cover rule, album identity, Repeat-all play-through, engine stop, album wrap, folder wrap, start-up mode icon, album id, mode step) all killed. Full run: player 156 OK (2 skipped), cardctl 18, image 67 OK (2 skipped), usbrec 10.

## Playing: bare mode / Album buttons, retro cassette (player 9db6b781, 2026-11-11; not installed)
- Owner's requests: no text popping up on the play mode button, no background on the two new buttons (still
  touchable), the cassette redrawn after a retro tape mockup the owner supplied.
- **Mode button:** a tap changes the mode and the icon only (↻, ↻1, shuffle, ›); the toast with the mode's name is
  gone. The Settings panel's mode tile is unchanged.
- **Bare buttons:** mode and Album draw only their glyph (`bare()`: no fill, shadow or border, released or pressed);
  the whole 72 px circle still takes a touch. ⏮ ▶ ⏭ keep their glass. New script command `btn TEXT` (the button's box).
- **Cassette** (System > Playing screen = Cassette): gridded shell (pink on Light, smoke on Dark), cream label with
  cut top corners, a teal stripe and a teal band, a smooth pill frame with two toothed hubs and a tape window between
  them. Text (owner: "definitely off" in the first version, where the artist sat on the frame): the album alone in the
  cream above the frame, large, centred, at least 10 design units clear of it (fits at Big text too); the artist in
  ink in the teal band under the frame, right of the cover square, as the mockup's band text. The tape packs show only
  in the window, so only the window is redrawn as they move (smaller than before). Original drawing in the mockup's
  style; none of its text, logos or barcode.
- Tests: `test_playing_mode_and_album_buttons_bare` (page shows through the bare edge where ⏮/⏭ show glass, a tap
  there works, no mode text), `test_playing_mode_and_album_buttons` (no toast), cassette tests updated (cover square,
  band, label, frame; album / artist via `cass`; album clear above the frame, artist inside the band, normal and Big
  text). Mutants killed: mode / Album not bare, bare not clickable, toast back, no cover, no band, no frame, no
  artist, whole box redrawn, artist in the cream, album on the frame. Full run: 157 OK (3 skipped).
- Flaky test fixed: `test_screen_off_draws_nothing_and_wakes_current` failed in 3 of 4 full runs, two ways. (1) A
  fixed wait for "0:01" on screen; now the script waits on the engine (`waitpos MS`, at most 5 s) and `engstate`
  prints the time shown, so the wake is checked against the engine's own position. (2) One "sleep" sample (the time
  to the next LVGL timer) can land just before the 200 ms tick (43 ms seen); now 7 samples in the dark, the longest
  must exceed 100 ms, as `test_cassette_is_still` does. Mutants killed: stale time on wake, a 30 ms timer in the
  dark. Full run after: 157 OK (3 skipped).

## Tests in parallel: ~31 min → ~3.5 min (2026-11-11)
- Before: `test.sh` ran every suite one after another: player 157 tests ~28 min (one process, mostly waiting on
  scripted real-time waits), then cardctl 17 s, image tests ~2 min, usb 19 s.
- `player/run_tests.py [-j N] [TEST ...]`: a pool of worker processes (default one per CPU), each sets the class up
  once in its own `/tmp/tmpXXXXXXXX` (same length as before: tests tap card paths by name, a longer one is cut short on
  screen) and takes tests longest first from the last run's times (`player/out/test-times.tsv`). `python3 -m unittest`
  still runs any single test. `RS2_BIN` points the tests at a frozen copy of the player while it's being rebuilt.
- Long sweeps split into one test per case (generated at the end of `test_player.py`, `LANG_COL`): the UI audit per
  theme / text size (5; it alone was 208 s, the whole parallel run's critical path), the Big-text audit per language
  (11, out of `test_language`), the USB drive screen per language (12). Same checks; checked that each generated test
  runs its own case (German broken: only the German tests fail; one audit case broken: only it fails).
- `test.sh`: player suite through `run_tests.py`; the image tests run beside it (their log in `out/test-upt.log`,
  shown on failure).
- Flaky test fixed on the way: usb `test_plug_and_pull_recorded_in_order` stopped the recorder as soon as the block
  removal showed, but one snapshot can straddle the simulated unplug (block lines in it, Type-C / otg / usb in the
  next), so the stop could land first. It now waits for every removal it checks; mutant (recorder drops Type-C
  removals) killed. The earlier screen-off timing fix (`waitpos`, 7 dark samples) is what lets the timing tests run
  under parallel load.
- After: player 183 tests in ~176 s on 10 workers (sum of test times ~1730 s; the longest single test 50 s); whole
  `./dev.sh ./test.sh` 213 s and 214 s, green twice in a row (player host build 87ecb5b3, with the USB DAC session's
  changes).

## Audit and test speed (2026-12-31; player 2d9c5128, image c1c187e4)
A read-only audit of the C sources and the tests, then the safe items applied. Behaviour unchanged: the same 226
checks (now 235 tests, the long ones split), 5 mutants on the refactored spots all killed (`out/mut7.py`).
- No dead code: every static function, variable and script command is used (all 49 commands by a test).
- C: LVGL's `lv_obj_update_flag` / `lv_obj_set_state` for 11 hand-written hide / check toggles; `wbox()` (a box the
  parent's width) at 30 sites; three duplicate forward declarations and two double `T()` calls removed.
- Tests: one `RT` constant for `RS2_SINK_RT` (37 copies, 11 local); the two out-of-memory tests and the contrast sweep
  split into generated tests per part (they were the critical path: 138 s, 76 s, 66 s).
- Speed: the tests mostly sleep in real-time `wait` steps (the 5 slowest: 139 s wall, 49 s CPU), so `run_tests.py`
  runs 3 workers per CPU. Player suite 259 s -> 96 s, green (30 workers: ~2.4 CPUs busy). `player/build.sh` builds
  the PC and MIPS players at once: 48 s -> 25 s.
- Left: a `settle` command (wait for animations instead of fixed `wait 300`, ~775 sites) and merged runs in the
  slowest tests; wall time is now the tests' total wait / 30, so these would only trim it. Volume, MSEB / PEQ and music
  mode tests not touched (the owner's rules).

## Over-engineering audit applied (player 2026-11-13; not installed)
`/ponytail-audit` over player/, upt/, cardctl.sh, tools/, usb/ (Darwin / FPGA, volume knob, music mode, MSEB / PEQ left
out). Applied:
- Deleted the first translation pipeline (player/lang/{audit,extract,lang,mine,stock}.py, 338 lines): the build uses
  only mklang.py + own.tsv; the 24 strings of mine.py are in own.tsv (2 in their current, longer wording).
- Removed "USB DAC feedback": stock's setter is an empty stub (@0x47cb40), the node is absent on the DAP; switch,
  node writes, the script's second argument, its translation row and two tests gone.
- One `spawn()` for the three helper-script forks (cards, USB DAC, USB drive); one line reader (`hw_read_abs`, which
  `hw_read` uses) in place of `ud_line`.
- `eng_gain_for`, `eng_dvol_gain`, `eng_uac_is_dop`, `dec_rg_tag` static; unused `lib_bar`, `lib_tabb` gone.
- Tests: `SYSP` / `DAC_ON` constants, `lang_table()`, redundant inline imports gone.
- `fn_key` fallback (older CFW builds' Fn setting) removed after checking the DAP: its state has no fn_ entry, so
  the default (Key lock) applies either way. Checked against stock (hiby_player 39454db2): Fn press @0x460cc0 reads
  setting 0x90 (field 0xad4, getter case @0x42a3b8): 0 toggles key lock (setting 6) + toast, 1 screen on / off,
  2 flips rotation (setting 0x56, message 0x153), other values nothing; default 0 (defaults @0x42c510); a stored 3
  is reset to 0 at load (@0x42c8bc-0x42c8d8). The CFW's fn_mode: same three actions, default 0, out of range -> 0. Kept: PIL imported inline (only the drawing tests need it).
- Player c2ea0017: 188 OK (3 skipped).
- Mutants: spawn never runs the script, spawn drops the argument: both killed. All suites green: player 188 (2 skipped
  with test.sh's stock env), cards 18, USB recorder 10, image tests.

## Music handling vs stock: audit and fixes (2026-11-13; not installed)
Three traces of hiby_player 39454db2 (play settings, output / signal, EQ / PEQ / MSEB), item by item against the CFW.
Fixed (play logic, not a protected area), each test mutation-checked (9 mutants killed); player 191 OK (3 skipped):
- Defaults as stock (@0x42c200): gapless off (@0x42c27c), resume off (@0x42c270), open Playing off (@0x42c490), sleep
  timer pauses only (@0x45f750). Saved settings keep their values. Test `test_play_defaults_as_stock`; the harness
  gives other tests the old values (`TEST_DEFAULTS`), which their behaviour was written against.
- Shuffle as stock (@0x439854 / 0x439a10, 0x439420): a play order without repeats, a new one when all played (not
  starting with the track just played), Previous back through it. A one-track list still stops (deliberate).
  Tests `test_play_mode_picks`, `test_shuffle_previous_retraces_the_order` (script command `nowpath`).
- A track that can't be decoded goes on as Next (the play mode decides), 3 in a row stop (@0x4380f8-0x438218).
  Test `test_undecodable_tracks_as_stock`.
- Lyrics "Extra large" has its own size (36 / 40 / 44 px); it was Large. Script command `lyricpx`.
- Confirmed: album_skip = 59, file_skip = 34. MSEB matches stock throughout.
Not changed (protected areas or new features; the owner decides): see rs2ii-stock-vs-cfw.md rows marked ◐ for EQ /
PEQ, balance, DSD output, volume, output PO / LO, music update mode, lyric colours, sleep timer minutes.

## EQ / PEQ as stock (player c8ee9e28, 2026-11-13; not installed)
Owner's request ("EQ / PEQ as stock"), an explicit go-ahead to change the PEQ logic the hard rules otherwise protect.
MSEB untouched. Stock hiby_player 39454db2:
- Graphic EQ: bypassed above 48 kHz (@0x4810c4, UI @0x50a838); pre-gain −(largest boost) − 3 dB (@0x4808b4, 3.0
  @0x7e8b60): on and flat is −3 dB, no longer bit-perfect. Styles (names @0x810dc0, gains @0x812d70, read from the
  binary): Custom, Pop, Blues, Classic, Jazz, Rock, Dance, Metal, Voice; row = list item inferred. Moving a band in a
  style: Custom from the style's values; Custom keeps the user's own bands.
- PEQ: 10 bands (@0x501c78), defaults type 0 (low shelf), 31 Hz … 16 kHz (@0x8125e0), 0 dB, Q 0.20, off; gain ±9 dB,
  Q 0.2–20, pre-amp −9…+2 dB; each band its own on / off (@0x504a00). Presets /data/peq/<name>.peq, stock's JSON
  (writer @0x501900: bands[filter, freq, gain, on, q], pre_amp), save / overwrite / load / remove with the MSEB preset
  dialogs; AutoEQ / Equalizer APO import ("Preamp: %f dB", "Filter %*d: %3s %3s Fc %f Hz Gain %f dB Q %f", LSC / PK /
  HSC, @0x5025e4-0x502a8c) of .txt files from /data/peq (stock, @0x55a41c) and <card>/peq (CFW addition), kept as a
  preset named after the file. Values outside stock's ranges are held at them.
- Chain MSEB → PEQ → graphic EQ (@0x47f0f8), as the USB DAC path already was.
- Owner's DAP had no PEQ bands set (eq0=-3, eq / peq off): nothing to migrate.
- Translations: Equalizer style and the style names from stock (eq.ini); Band on, Save / Load PEQ preset, Import
  AutoEQ, Couldn't load. ours (not reviewed by native speakers).
- Tests: test_eq_as_stock_headroom_48k_and_dop_bypassed, test_eq_styles_as_stock, test_peq (10 bands, band switch,
  stock defaults), test_peq_presets_and_autoeq_as_stock, test_dsp_order_as_stock, test_usb_dac_eq_and_peq_on_pcm_as_stock.
  13 mutants killed. Player 194 OK (3 skipped); one run before had test_files_climbs_out_of_a_folder_that_went fail
  once under load (passed 3/3 alone and in the next full run).
