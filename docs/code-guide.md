# rs2player code guide

This guide explains what is inside the `rs2player` source code: each module, the data types it owns, the functions
other modules call, and how a tap, a setting or a shutdown travels through them. Use it when you need to change code
and want to know where things live and what they depend on.

Read [architecture.md](architecture.md) first. It covers the big picture (boot, threads, the audio chain, the firmware
image); this guide goes one level down, into the code.

It is written for developers who know C. Function and type names are given so you can search for them; line numbers
are not, because they move with every change.

## How to read this C code

C has no classes, but the code is organised the same way. Each module behaves like one class:

| Object-oriented idea | Here |
|---|---|
| Class | One `.c` file and its `.h` header, for example `engine.c` + `engine.h` |
| Public methods | The functions declared in the header, all with the module's prefix (`eng_`, `dec_`, `lib_`, `cover_`, `hw_`, `mseb_`) |
| Private fields | `static` variables at the top of the `.c` file |
| Private methods | `static` functions in the `.c` file |
| Instance type | A `typedef struct` in the header (`dec_t`, `lib_t`, `mseb_t`) when callers hold one; private structs stay in the `.c` file |
| Singleton | Most modules: one engine, one library, one cover worker. Their state is the module's `static` variables |

Only `rs2player.c` is different. It is the whole user interface (about 7,200 lines) and is split into sections, not
separate files (see [The user interface](#the-user-interface-rs2playerc)).

## The modules at a glance

```
                        rs2player.c  (UI, main thread)
         ┌──────────────┬──────┴──────┬──────────────┬───────────┐
         ▼              ▼             ▼              ▼           ▼
     engine.c       library.c      cover.c         hw.c       (LVGL)
   (engine thread, (scan thread)  (worker thread) (mixer, sysfs,
    USB DAC thread)      │              │          settings store)
         │               ▼              │
         ├────────► decode.c ◄──────────┘   tags, embedded pictures
         └────────► mseb.c                  tone tuner
```

| Module | Size | What it is | Owns |
|---|---|---|---|
| `rs2player.c` | ~7,200 lines | Everything on screen, input, settings pages, library browsing, test runner | the LVGL objects, the UI state |
| `engine.c` | ~900 | Playback and the USB DAC | the queue, the output, the audio chain |
| `decode.c` | ~930 | Every audio format turned into one shape | open decoders |
| `library.c` | ~700 | The music library from tags | the current library, the tag cache |
| `cover.c` | ~600 | Album art | the cover jobs and caches |
| `hw.c` | ~340 | Hardware and the settings files | mixer handle, Darwin filter list, settings in memory |
| `mseb.c` | ~120 | HiBy's MSEB tone tuner, bit-exact | (no global state; one `mseb_t` per user) |
| `icons.py` | ~430 (Python) | The PRAXIS icon set: the mockup's SVGs drawn into LVGL fonts at build time (`out/icons.c`, `icons.h`: `PX_*` strings, `PX_I_*` indices) | — |

Arrows only go downwards: lower modules never call `rs2player.c`. Results travel back up because the UI **polls**
them (see [Rules every module follows](#rules-every-module-follows)).

## Rules every module follows

These patterns repeat everywhere. Knowing them makes each module quicker to read.

- **One lock per module.** Each module with a thread has one `static pthread_mutex_t mu` guarding its shared
  variables. Comments say `/* guarded by mu */` next to them. No lock is held across modules.
- **Settings are handed over with a version number.** The UI calls a setter such as `eng_eq_set()`. The setter copies
  the values under the lock and increments a counter (`eq_ver`, `ms_ver`, `peq_ver`, `g_ver`, `out_ver`). The engine
  thread compares counters at the start of each audio block and rebuilds its filters only when one changed. So the
  audio thread never waits for the UI and never uses half-updated values.
- **Results come back by polling.** Background threads never touch LVGL. They leave a result, and the UI picks it up
  in its 200 ms timer: `eng_status_get()` for playback, `lib_poll()` for a finished scan, `cover_poll()` for album art.
- **Every hardware path goes through `hw_path()`.** It prefixes `$RS2_SYSROOT`, so the tests can point the whole
  program at a fake system tree. Use `hw_read()` / `hw_write()` / `hw_read_int()` for sysfs files.
- **Stock behaviour is cited.** A comment such as `stock @0x47c9c0` names the address in HiBy's player where the
  behaviour was traced. Where the CFW deliberately differs, the comment says so.
- **Running out of memory is survived.** Every allocation is checked; a failure keeps what exists and carries on
  (`test_out_of_memory_keeps_going` fails each allocation site in turn).
- **On-screen text is translated with `T()`.** Some LVGL calls are wrapped by macros that call `T()` themselves
  (`lv_msgbox_add_title`, `lv_msgbox_add_text`, `lv_msgbox_add_footer_button`, `label()`), so pass them plain English.
- **Layout.** 4-space indent, K&R braces, lines of at most 120 columns (`test_source_lines_fit`; `pinyin.h` is
  generated and exempt). A long call breaks after a comma, aligned under its first argument; a comment that doesn't
  fit beside its line goes above it.

## The audio engine (engine.c)

The engine plays a list of files, one after another, through the audio chain to an ALSA output. It runs on its own
thread so audio never waits for the screen.

### Public types (engine.h)

| Type | What it holds |
|---|---|
| `eng_status` | A snapshot for the UI: state (`ENG_STOP` / `ENG_PLAY` / `ENG_PAUSE`), queue position (`idx`, `n`), the track's path and tags, its format (`rate`, `bits`, `ch`, `dsd`), the output container (`out_bits`), whether DSD is converted to PCM (`d2p`), position and length in frames, and the last error |
| `peq_t` | The PEQ settings: on/off, pre-amp, and per band its type (`PEQ_LS` low shelf, `PEQ_PK` peak, `PEQ_HS` high shelf), frequency, gain and Q (gain and Q in tenths and hundredths, so they stay integers), and whether the band is on |
| `shuf_t` | A shuffle order: a permutation of the queue and the current position in it |
| `eng_uac_t` | USB DAC status: on, streaming, DoP detected, the host's rate and format, the last error |

Constants: play modes `ENG_ORDER`, `ENG_LOOP_ALL`, `ENG_REPEAT_ONE`, `ENG_SHUFFLE`; outputs `OUT_ANALOG`, `OUT_SPDIF`,
`OUT_USB`; `EQ_BANDS` and `PEQ_BANDS` (10 each); `D2P_RATE` (176.4 kHz, the rate DSD is converted to).

### Private types (engine.c)

| Type | What it is |
|---|---|
| `sink_t` | The output: an open tinyalsa `pcm` (or a `FILE` in tests), its rate and sample format, whether it carries DoP, an underrun count, and a conversion buffer for 16- or 24-bit containers |
| `bq_t` | One biquad filter's five coefficients |
| `eq_t` | A chain of up to 10 biquads with their state per channel and a pre-gain; used for both the graphic EQ and the PEQ |
| `d2p_t` | The DSD-to-PCM converter: a table-driven FIR filter and its history |
| Version counters | `eq_ver`, `ms_ver`, `peq_ver`, `g_ver`, `out_ver`: see [Rules](#rules-every-module-follows) |

### What callers do with it

| Group | Functions |
|---|---|
| Start | `eng_start(sink)`: starts the thread. `sink` is `NULL` for ALSA, or `"file:PATH"` (tests write raw audio to a file) |
| Queue | `eng_play_list_at(paths, n, idx, frame, paused)`: replace the queue and start at track `idx`, frame `frame` (resume) |
| Shuffle order | `eng_shuffle_get(&n, &ver)`: a copy of the order when it changed since `ver`; `eng_shuffle_set(o, n)`: a saved order back if it is an order of this queue (resume; `/data/rs2player.shuffle`, as stock 1.3's shuffle_order.bin) |
| Transport | `eng_toggle()`, `eng_next()`, `eng_prev()`, `eng_seek(fraction)` |
| Play behaviour | `eng_set_mode()`, `eng_gapless_set()`, `eng_fade_set()`, `eng_wrap_set()` (whether "loop all" wraps or stops, so the UI can continue with the next album or folder) |
| Sound | `eng_eq_set()`, `eng_peq_set()`, `eng_mseb_set()`, `eng_gain_set()` (balance, ReplayGain), `eng_dsd_set()`, `eng_dvol_set()` (digital volume, digital outputs only) |
| Output | `eng_set_output(OUT_*)` |
| Status | `eng_status_get(&s)` |
| USB DAC | `eng_uac_set(dev)` starts or stops the USB DAC thread; `eng_uac_get(&u)` |
| Tests | `eng_decode_file()` (`--decode`), `eng_mseb_file()` (`--mseb`), `eng_pick()` (the next-track rule, `--pick`) |

### The playback loop

`run()` is the engine thread. Each pass:

1. **Take the settings.** Under the lock, copy every setting whose version changed, and note a new queue or seek.
2. **Open the track** when the queue changed or the last one ended: `dec_open()`, then open or reuse the sink for
   its rate and format. A resume seeks before taking the lock, so card reads never block the UI.
3. **Read a block** of up to `DEC_CHUNK` (2048) frames with `dec_read()`.
4. **Process it**, in stock's order: DSD to PCM if chosen, MSEB, PEQ, graphic EQ (`eq_stage()` runs the last two, and
   the USB DAC thread uses the same function), then balance, ReplayGain, digital volume and fades. DoP passes
   untouched. When every stage is neutral the samples pass bit-perfect.
5. **Write it** to the sink. At a track end, `eng_pick()` chooses the next track by play mode; gapless off drains the
   output between tracks.
6. **Publish** the position and state into `eng_status` for the UI.

When paused or stopped, the thread sleeps on a condition variable (`wake`) instead of polling.

### The USB DAC thread

`uac_run()` reads the host computer's stream from HiBy's gadget device (`/dev/uac_sa`), detects DoP the way stock
does (`eng_uac_is_dop()`), runs the same PEQ and EQ, and writes to the analog output. While it runs, the library
player is held stopped.

## Decoders (decode.c)

The decoders turn every supported file into one shape: **stereo, 32-bit, left-justified frames**. Everything after
them handles only that shape.

### Public types (decode.h)

| Type | What it holds |
|---|---|
| `dec_t` | One open file: which decoder (`kind`), its private state (`h`), the format (`rate`, `ch`, `bits`, `dsd`), length in frames, tags (title, artist, album), ReplayGain values, embedded lyrics, and the CUE offsets when the file is one track of a CUE sheet |
| `cue_track` | One track of a CUE sheet or SACD ISO: its audio file, title, performer and start time |
| `dff_tag` | Tags read from a DFF file |

`kind` is one of:

| Kind | Formats | Library |
|---|---|---|
| `K_FLAC` | FLAC | dr_flac |
| `K_WAV` | WAV, AIFF | dr_wav |
| `K_MP3` | MP3 | dr_mp3 |
| `K_FF` | APE, AAC, ALAC, WMA, Ogg Vorbis, Opus, WavPack, TTA, MKA | FFmpeg (decoders only) |
| `K_DSF`, `K_DFF` | DSD files | own code, output as DoP |
| `K_ISO` | One track of an SACD ISO (plain DSD areas) | own code, output as DoP |

### Private types (decode.c)

`dr_t` (the dr_libs decoders), `ff_t` (an FFmpeg demuxer and decoder, with a frame buffer for sample-accurate
seeking), `dsd_t` (a DSF or DFF file being packed into DoP), `iso_t` and `sacd_area` / `sacd_toc` (an SACD ISO: its
table of contents, a track's sectors and time codes).

### The functions

- `dec_open(d, path)` chooses the decoder by file name. Two path forms name a track inside a file:
  `album.cue#3` is the third track of a CUE sheet; `disc.iso#3` is the third track of an SACD ISO.
- `dec_read(d, frames, out)` returns up to `frames` frames; 0 means the end.
- `dec_seek()`, `dec_close()`.
- `cue_read()` lists the tracks of a CUE sheet or an SACD ISO.
- `dec_dop_silence()` makes DSD silence in DoP, used at the end of a DSD stream so the DAC doesn't click.

DoP (DSD over PCM) carries DSD bits inside PCM frames with alternating marker bytes; the DAC unpacks them. The marker
sequence must continue across reads, which is why it is kept in one place (`dop_next()`).

## The music library (library.c)

The library groups the files on the cards into albums, artists, genres, album artists and formats, from their tags.
It scans the cards on a background thread and reads tags only for new or changed files.

### Public types (library.h)

| Type | What it holds |
|---|---|
| `lib_track` | One file (or one CUE / ISO track): its path and raw tags, size and modification time, track and disc numbers, the names shown (album, genre, format), and ids linking it to its album, artist, genre, album artist and format |
| `lib_album` | One album: name, artist, and the range of its tracks (`first`, `n`; tracks of an album are next to each other). `shared` marks a folder that holds more than one album |
| `lib_t` | A whole library: the tracks, the albums, and sorted name lists for artists, genres, album artists and formats, plus `song` (track ids in Songs order). All strings live in one memory pool, freed with the library |

`lib_t` is **immutable** once built. The UI holds one; a rescan builds a new one beside it, and `lib_poll()` swaps it
in on the main thread. So the UI never sees a half-built library and needs no lock to read it.

### Private types (library.c)

| Type | What it is |
|---|---|
| `pool`, `blk` | A string arena. Each name is stored once (`pstr()` interns it), so 20,000 tracks of one album artist cost one copy of that name |
| `vec` | A growing array of `lib_track` while a scan runs |
| `scan_t` | One scan's context: the tags already known (looked up by path), counters |

### The functions

| Function | Does |
|---|---|
| `lib_init(roots, cache)` | At start-up: load the tag cache for the cards present now, synchronously, so the library shows at once |
| `lib_scan_start(roots, cache)` | Start a background rescan; returns 0 if one is already running |
| `lib_scanned()` | Files seen by the running scan, or -1 when idle (for a progress line) |
| `lib_poll()` | On the main thread: adopt a finished scan. Returns 1 if the library changed |
| `lib_get()` | The current library; never `NULL` (an empty library when there is none) |
| `lib_collate()`, `lib_initial()` | The sort order and letter index: Chinese characters by their pinyin, among Latin names |
| `lib_cli()` | Tests: scan synchronously and print the library (`--libscan`) |

The tag cache is `/data/rs2lib.tsv`, one line per file: path, size, modification time, then the tags. A scan reuses
a cached line when size and modification time still match.

## Album art (cover.c)

Covers are decoded on a worker thread and handed to the UI as small RGB565 squares, the display's own pixel format.

- **Requests.** `cover_request(slot, src, is_dir, size, tag)` queues a job. `slot 0` is the Playing page; other slots
  are list rows. A newer job for the same slot replaces an older one still waiting, so scrolling never builds a
  backlog. `tag` comes back with the result so the caller knows which row it belongs to.
- **Results.** The UI collects finished jobs with `cover_poll()` (in `art_poll()`, on every pass of the main loop, so
  a cover goes up as soon as it is ready). The grid asks for the tiles in view top left first. A tile that scrolls
  away while its cover is still queued asks again when it comes back.
- **Where the picture comes from.** An audio file's embedded picture first, then `cover`, `folder` or `front` images
  in its folder. For a folder that holds several albums, a track shows only its own embedded picture.
- **Caches.** A 4 MB in-memory cache of recent thumbnails, then a disk cache of thumbnails: `<card>/.rs2art` on the
  card, or `/data/rs2art` when the card is read-only. Both have size limits and drop the least recently used. A
  read-only card's own `.rs2art` is still read; only the covers it lacks are made and kept in `/data/rs2art`.
- **Prefetch.** `cover_prefetch()` fills the disk cache for the album grid while nothing else is waiting.
- **Limits that keep the DAP alive** (56 MB of RAM): image files over 10 MB are skipped; images over 2.6 megapixels
  are decoded at a reduced scale; a **progressive** JPEG over 2.6 megapixels is skipped, because its decoder must hold
  the whole full-size image in memory. That last case crashed the player on 2026-11-18.
- **A worker the kernel ends.** The stock kernel once ended the worker thread (`rs2-cover`) with a BUG inside `stat()`
  and left the player running (2026-12-03). `cover_poll()` checks the worker is still there (`hw_thread_gone()` in
  `hw.c`); if not, the job it was on comes back as "no art" and a new worker takes the queue. The library scan
  (`rs2-scan`) is checked the same way in `lib_scanned()`, under the library lock (a scan that ends normally clears
  its id under that lock, so it never looks ended). The first time, the kernel log goes to
  `/usr/data/sdboot/kernel.log`. What the ended thread held stays held: the cover worker is joined (its stack comes
  back), a lost scan blocks rescans until a restart (`lib_scan_lost()`), and the folders it had open keep the card
  busy, so "Use as USB drive" says to restart (`hw_threads_lost()`).
- **A UI that stops.** `watch_start()` (rs2player.c) starts thread `rs2-watch`; the main loop stamps `ui_beat` on
  every pass. After 20 s without a pass, `hang_report()` writes `/usr/data/sdboot/hang.log` (every thread's state,
  wchan, syscall, kernel stack; the last key; the kernel log via `hw_klog()`) and the player exits 43 (run-player
  unmounts the cards and reboots). If the UI thread is in state D, the player uses `reboot(2)` instead. Quitting
  turns the watchdog off first, so slow steps on the way out are not taken for a hang.

## MSEB (mseb.c)

MSEB is HiBy's 10-slider tone tuner (temperature, bass, vocals, air...). The CFW rebuilt it from HiBy's player so the
output is bit-identical. `mseb_t` holds the slider values, the 13 biquad filters they turn into, and an automatic
pre-amp. `mseb_set()` recomputes the filters for new values or a new sample rate; `mseb_run()` processes a block in
place. It uses 32-bit floats on purpose, because that is what stock does. The build's `-ffp-contract=off` flag keeps
the arithmetic exact.

## Hardware and settings (hw.c)

`hw.c` is the only module that talks to the sound card's mixer and the Darwin DAC driver, and it also keeps the
settings.

- **Mixer.** `hw_enum_*` read and set list controls such as the output port (`CTL_PORT`) and gain (`CTL_GAIN`);
  `hw_vol_*` the volume; `hw_dop_set()` the DoP switch; `hw_board()` powers the analog board.
- **Darwin DAC.** `hw_filter_*` list and choose the digital filter (from stock's `filter.json`); `hw_nos_*` turn
  oversampling off. These are the only two Darwin settings the CFW writes, as stock does.
- **Display and battery.** `hw_backlight_*`, `hw_battery()`.
- **Settings.** `state_get(key, default)` / `state_set(key, value)` read and write `/data/rs2player.state`
  (`key=integer` per line). `conf_get()` reads `/data/rs2player.conf`, tuning values a user sets by hand. Both files
  are read once and kept in memory (the private `kvf_t`); a write goes to a temporary file and is renamed into place,
  so a power cut never leaves half a file.

## The user interface (rs2player.c)

`rs2player.c` builds every screen with LVGL and runs the main loop. Its sections start with banner comments
(`/* ---- ... ---- */`); search for these names to jump to one:

| Section (search for) | What it does |
|---|---|
| `display`, `input` | The framebuffer, keys and touch screen |
| `UI`, `surfaces` | Fonts (`font_chain`: Source Code Pro, stock's fonts, the icons, Montserrat; `px_glyph_dsc` centres an icon in its text line), the Nord colours, shared widget builders (`label()`, `box()`, `ask_box()`) |
| `Playing` | The Playing page (`build_now_playing`): cover and record (`np_art`), the lyrics box in its place (`np_lybox`), the album key / title / heart row, the two format lines (`np_fmt`, `np_fmt2`), shuffle / repeat keys |
| `language` | Loading translations (`lang_load()`), `T()` |
| `library`, `navigation`, `library list, virtual` | The Library page: sections, the back control, the virtual list |
| `library categories` | Albums, Artists, Genres, Songs, Album artists, Formats; the date sort |
| `Favorites and Most played` | Those two lists and their files |
| `TF2 / USB disk in / out` | Noticing cards and USB disks come and go; the card re-read (`card_misread_tick`: a misread or unread card gets a Reboot that cuts the card power, see `REREAD_MAX`) |
| `lyrics`, `Play through folders` | Lyrics; continuing into the next folder or album |
| `settings`, `MSEB presets`, `PEQ` | The Settings sections and their dialogs (Play and System are built on first open: `tab_build`) |
| `Firmware update`, `Time setting`, `LED indicators`, `USB charging`, `Screensaver` | One feature each, each traced from stock |
| `System > Display > Language / Playing screen` | `ui_rebuild()`: the screen rebuilt in place after a language or Playing-screen change; back on System, or on Playing when a Playing tab asked (`u` set) |
| `shortcut panel` | The pull-down panel |
| `hardware keys` | The knob, buttons and in-line remote |
| `headless script` | The test runner's commands (`tapt`, `expect`, `state`, ...) |
| `main` | Start-up and the main loop; `boot_mark` logs each start-up step's ms once, at the first frame |
| `USB mode: DAC`, `USB drive` | Switching the USB port |
| `UI audit` | The `audit` checks: touch targets, overlaps, text size, contrast |
| `shutdown trace` | The shutdown trace and the watchdog safety net |

### Types inside the UI

| Type | What it is |
|---|---|
| `navhdr_t` | A page header: a round back key, the level's name and a line under it (a count, the card, a path). `txt` keeps the name of the level above for the `hdr` test command |
| `vitem`, `vrow` | The virtual list. `vitem` is one row's data: an icon or a track number / initial (`num`), up to three lines of text, the folder for its cover, and flags (`fl`: Frost second line, initial avatar, the end mark `>` / play / playing). `vrow` is one of a fixed pool of row objects that are reused while scrolling, so 20,000 songs cost the same as 20. A list is drawn as one glass card (`vl_space`); Albums and Genres are grids of glass tiles (`vl_set` thumbs 2 / 3); a genre tile's two-tone icon is `vitem.glyph` / `gcol` (`genre_icon`), painted into the tile's canvas with its text. The album page puts its card (`head`) above the rows: `vl_top` |
| `plist` | A list of paths kept in a file (favourites, most played) |
| `dorder_t` | A cached date order for one list (see [Library sorting](#library-sorting)) |
| `tr_t` | One translated string |
| `ms_saved_t` | A saved MSEB preset |

### The main loop and its timers

`main()` handles the command-line tools first (`cli_tool()`), builds the interface (`build_ui()`), applies the saved
settings (`settings_apply()`), then loops. Each pass:

1. `keys_poll()`: read the knob and buttons.
2. `script_step()`: in headless test runs, the next script command.
3. `power_tick()`, `vol_dose_tick()`: power-key handling and the hearing-protection timer.
4. `lv_timer_handler()`: LVGL redraws what changed and runs the UI timers.
5. Sleep in `poll()` until the next timer or input: at most 20 ms with the screen on, up to 1 s with it off.

The main UI timer is `tick_ui()`, every 200 ms. It reads `eng_status_get()` and updates the Playing page, then runs
the periodic jobs: lyrics, play-through, the library (`lib_tick()`), play counts, the LED, cards (`cards_tick()`), the
USB drive (`ud_tick()`), covers (`art_poll()`, also on every main-loop pass) and the pull-down panel, whose tick also runs the sleep timer, idle
power-off, charging and the low-battery warnings (`sleep_tick()`, `charge_tick()`, `battery_tick()`).

## How things flow

### Tapping a song

1. The list row's click handler (`lib_cat_click()`) finds what was tapped.
2. A `lib_play*()` or `flat_play()` function collects the queue's file paths.
3. `play_queue()` remembers where the queue came from (for resume) and calls `eng_play_list_at()`.
4. The engine thread opens the file and starts playing.
5. Within 200 ms, `tick_ui()` sees the new track in `eng_status`, asks `cover.c` for its art and loads its lyrics.

### Changing a setting

1. A widget's callback calls `state_set()` (saved at once).
2. It calls the engine setter (for example `eng_eq_set()`), which bumps a version counter.
3. The engine picks the change up at its next audio block; no restart, no gap.

At start-up, `settings_apply()` sends every saved setting to the engine and hardware the same way.

### A library rescan

1. `cards_tick()` notices a card come or go (once a second), runs `/etc/sdboot/cards` to mount it, then calls
   `lib_scan_start()`.
2. The scan thread walks the cards, reuses cached tags, reads new ones, writes the tag cache, and builds a new `lib_t`.
3. `lib_tick()` calls `lib_poll()`, which swaps the new library in. The open list is rebuilt at its scroll position.

### The album page

An album's page lists its tracks (`album_rows()`). When they come from more than one folder, a header row goes before
each folder: the folder's name below the folders' common parent (`CD 1`, `Chapter 2`, `Night 1/Set A`) and its track
count. Header rows are stored in `cat_id` as negative numbers (`-(HDR + the folder's first track)`), so a tap maps a
row to its place in the queue with `album_track_at()`, which skips them. The library sorts an album's tracks by disc,
then folder in natural order (`cmp_natural()`), then track number, so the folders stay together.

### Library sorting

Albums, Artists, Genres and Songs can be sorted by date added (the file's modification time). The order is worked out
once per library and choice (`date_order()`, cached in a `dorder_t`) and reused until the next scan, so revisiting a
list or a track change costs nothing. A date order's fast-scroll strip shows years instead of letters.

### Power off and reboot

1. The dialog sets the exit code: 44 for power off, 43 for reboot.
2. The main loop ends, `resume_now()` saves the position, and `shutdown_trace_start()` starts the shutdown helper: a
   detached copy of the player (`--shutdown-trace`) that holds no files open. The player waits until it has let go
   of everything, at most 1 second, then exits.
3. `run-player` unmounts the cards and runs `reboot` or `poweroff`.
4. The helper writes each shutdown step to `/usr/data/sdboot/shutdown.log`. On Reboot (`RS2_CARD_CYCLE`), once rcK
   runs (run-player has unmounted and synced) and `/proc/mounts` holds no card, it cuts the shared card power (`card_power_off()`: GPIO PC27 low). The next boot then
   reads the cards as a power-on does; this is also how a misread card is re-read (`card_misread_tick()` asks for a
   Reboot). On a boot where a slot's controller had to be restarted (`mmc_rebound`), it also arms the hardware watchdog, because the stock SD driver can freeze the
   kernel's shutdown after that. If the kernel freezes, the watchdog resets the DAP; a Power off it rescued is
   finished at the next start (`poweroff_rescued()`).

## Testing hooks

The same program is the test subject. These modes and switches exist for tests and bring-up only.

### Command-line modes

| Mode | Does |
|---|---|
| `--headless WxH --script FILE --shots DIR --sink file:PATH` | Run the whole UI without a screen, driven by a script; audio goes to a file |
| `--decode IN OUT` | Decode a file to raw stereo 32-bit audio through the real decoder path |
| `--libscan ROOTS OUT.tsv` | Scan a folder and print the library |
| `--cover SRC SIZE OUT` | Load one cover |
| `--mseb VALUES RATE IN OUT` | Run MSEB alone over raw audio |
| `--pick MODE N I MANUAL` | Print the next-track rule's next 200 picks |
| `--tap X Y` | Inject a tap into the running player (on the DAP) |
| `--fbshot` | Save the framebuffer |
| `--shutdown-trace LOG MS [WATCHDOG FEED_MS]` | The shutdown helper itself |
| `--version` | Print the build |

### Environment switches

| Switch | Effect |
|---|---|
| `RS2_SYSROOT` | Prefix for every hardware and data path: the fake system tree |
| `RS2_MUSIC_ROOTS`, `RS2_CARD`, `RS2_BLOCK_DIR` | Where the cards are |
| `RS2_MIXER_CARD` | The mixer to open; `-1` for none |
| `RS2_PCM`, `RS2_SINK_RT` | The ALSA device; make the file sink run in real time |
| `RS2_SEEK`, `RS2_PEQ`, `RS2_GAIN`, `RS2_DSD` | `--decode` options: seek, PEQ bands, balance and ReplayGain, DSD to PCM |
| `RS2_ART_MAX`, `RS2_ART_RAM` | Cover cache limits |
| `RS2_FAIL_SITE`, `RS2_FAIL_NTH`, `RS2_FAIL_TRACE` | Out-of-memory tests (`rs2player-failalloc` build only) |
| `RS2_TRACE_MS`, `RS2_TRACE_DELAY_MS`, `RS2_TRACE_ONLY`, `RS2_WD_FEED_MS`, `RS2_RSR` | Shutdown trace and watchdog tests |
| `RS2_WATCH_MS`, `RS2_WATCH_STATE` | UI watchdog tests |
| `RS2_CARD_CYCLE` | Set by the player for the shutdown helper on Reboot: cut the card power |
| conf `sleep_minute_ms`, `unread_ms` (`/data/rs2player.conf`) | A short "minute" for the timers; the wait before a card that is in but not read is re-read (10 s) |
| `RS2_UAC_DEV`, `RS2_UDC_STATE`, `RS2_USBDAC_CMD`, `RS2_USBDRIVE_CMD`, `RS2_USBDRIVE_GADGET` | USB modes |
| `RS2_CARDS_CMD`, `RS2_BOOTMODE`, `RS2_DATE_CMD` | Replace the system commands the player runs |
| `RS2_FB`, `RS2_TOUCH`, `RS2_565`, `RS2_PERF_FRAMES`, `RS2_LANG_MISS` | Display, touch, frame timing, missing translations |

The script commands are listed where they are handled: search `rs2player.c` for `headless script`.

## Where to change what

| To change | Look at |
|---|---|
| A screen or a setting row | `rs2player.c`, the section named after it; settings are built in `build_output()`, `build_music_mode()`, `build_eq()`, `build_mseb()`, `build_play()`, `build_system()` |
| How a format decodes | `decode.c`, its `dec_open()` branch |
| The sound processing order | `engine.c`, `run()` and `eq_stage()` |
| How tracks are grouped into albums | `library.c`, `index_build()` and `cmp_track()` |
| How covers are found or cached | `cover.c`, `from_dir()`, `cache_dir()`, `load_cached()` |
| A mixer or sysfs write | `hw.c` |
| A saved setting's default | the `state_get()` call that reads it |
| What happens at boot or shutdown | `upt/boot.sh`, `upt/run-player`, and the `shutdown trace` section |

Every change needs a test in `player/test_player.py`, checked by breaking the new code on purpose; see
[architecture.md](architecture.md#how-the-code-is-tested) and [CLAUDE.md](../CLAUDE.md).
