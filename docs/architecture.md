# How the RS2 II CFW is built

This document explains how the custom firmware (CFW) for the HiBy RS2 II works: how the player boots into it, what
the `rs2player` program does inside, how the firmware image is put together, and where each piece lives in this
repository. Read it before you change code you haven't touched yet.

It is written for developers who know C and Linux but not this project. For building and installing, see
[README.md](../README.md); for day-to-day working rules, see [CLAUDE.md](../CLAUDE.md).

## The idea in one paragraph

"Stock" below means HiBy's own firmware as it ships. The CFW does not replace HiBy's system. It keeps HiBy's kernel, drivers, FPGA firmware and init scripts exactly as
they are, and swaps one program: HiBy's player (`hiby_player`) is not started; `rs2player` runs instead. Everything
the CFW adds sits next to stock in the same internal flash, so stock can still be booted at any time. Settings and
libraries live on internal storage (`/data`); cards are only read, never written by the library.

```
internal flash
├── kernel (mtd1)         HiBy's, unchanged
├── rootfs (mtd2)         HiBy's rootfs, minus its Bluetooth / Wi-Fi software (the RS2 II has
│                         neither radio), plus:
│                           /etc/sdboot/*          boot hook, start script, supervisor, card + USB scripts
│                           /usr/bin/rs2player     the CFW player
│                           /usr/bin/cardctl.sh    card mount policy
│                           fonts, strings, boot logo
├── recovery (kernel2 / rootfs2)   HiBy's updater, never touched
└── /data (also /usr/data)         settings, tag cache, covers, logs, player updates
```

## Booting into the CFW

The CFW hooks into HiBy's normal start-up at one point, then decides between the CFW and stock for this boot.

1. **HiBy's `rcS` starts as usual.** Device nodes, kernel modules, the boot logo and `/data` come up (stock init
   scripts up to `S21`).
2. **`/etc/sdboot/boot.sh` decides.** The image adds a four-line hook to `rcS` that runs it. It boots stock for one
   boot when:
   - `/data/sdboot/next` says `stock` (the CFW's "Stock firmware" button, or the player crashed), or
   - the ⏮ button is held at power-on, or
   - the CFW's start script is missing.

   Otherwise it runs the CFW and `rcS` stops there. The next boot is the CFW again.
3. **`/etc/sdboot/start` brings up the rest.** It runs HiBy's remaining init scripts except its player (`S92`) and a
   Wi-Fi script the RS2 II doesn't need, turns adb on, mounts the cards (`/etc/sdboot/cards`), then starts the
   supervisor.
4. **`/etc/sdboot/run-player` supervises `rs2player`.** It starts `/usr/data/rs2player.override` if present (a
   player installed without flashing), else `/usr/bin/rs2player`. When the player exits, the exit code decides what
   happens next:

   | Exit code | Meaning | What `run-player` does |
   |---|---|---|
   | 43 | Reboot | unmount the cards cleanly, reboot |
   | 44 | Power off | unmount the cards cleanly, power off |
   | anything else (42 "Stock firmware", a crash) | leave the CFW | save the last 60 log lines, set `next=stock`, reboot into stock |

Logs: the boot log is `/data/sdboot/log`; the player's own log is `/tmp/rs2player.log` (lost on reboot).

## rs2player: the player program

`rs2player` is one C program built on [LVGL 9.2.2](https://lvgl.io) for the interface, tinyalsa for audio and
FFmpeg (decoders only) for formats dr_libs doesn't cover. It is linked statically, so it needs nothing from HiBy's
userland at run time.

### Modules

Each `.c` file in `player/` has one job. The header (`.h`) next to it is its interface.

| File | Job |
|---|---|
| `rs2player.c` | the interface and everything the user sees: pages, settings, library browsing, keys, touch, display, the headless script runner, the UI audit |
| `engine.c` | playback: queue, play modes, gapless, fades, the audio processing chain, output to ALSA; the USB DAC stream |
| `decode.c` | every format to one shape: stereo 32-bit frames. FLAC / WAV / AIFF / MP3 via dr_libs; APE, AAC, ALAC, WMA, Ogg, Opus, WavPack, TTA via FFmpeg; DSF / DFF / SACD ISO as DoP; CUE sheets |
| `library.c` | the music library: scans the cards, reads tags of new or changed files only, keeps a tag cache, builds Albums / Artists / Genres |
| `cover.c` | album art: embedded picture or folder image, decoded and scaled on a worker thread, cached as small RGB565 files |
| `mseb.c` | MSEB, HiBy's 10-slider tone tuner, rebuilt bit-exact from stock |
| `hw.c` | the hardware: ALSA mixer (gain, output port, volume), Darwin DAC sysfs (filter, NOS), backlight, battery, and the settings store |

`rs2player.c` is large (about 6,800 lines). It is split into sections by banner comments such as
`/* ---- USB charging, as stock ... */`; search for the feature name to find its section.

### Threads

The interface runs on one thread; anything slow runs beside it. Shared state is guarded by a mutex in the module
that owns it, and results come back to the main thread through polled getters (`eng_status_get`, `lib_poll`, the
cover results).

| Thread | Started by | Does |
|---|---|---|
| main | `main()` | LVGL, input, settings, every UI change |
| engine | `eng_start` (`engine.c`) | decode → process → write to ALSA, one track after another |
| USB DAC | `eng_uac_set` (`engine.c`) | reads the host's stream from `/dev/uac_sa` and plays it; only while USB DAC is on |
| library scan | `library.c` | walks the cards and reads tags in the background |
| cover worker | `cover.c` | decodes and scales album art |
| shutdown helper | `shutdown_trace_start` (`rs2player.c`) | on power off / reboot only: a separate process that logs the shutdown steps, on Reboot cuts the card power once the cards are unmounted (the card re-read), and after a controller restart arms the watchdog |

### The main loop

`main()` ends in a loop that, on each pass, reads keys, runs the test script step (headless only), checks power and
volume timers, then calls `lv_timer_handler()`, which redraws what changed and runs the UI timers. Between passes it
sleeps in `poll()` until the next timer or an input event: at most 20 ms with the screen on, up to 1 s with it off.
A 200 ms UI timer (`tick_ui`) pulls the engine's status into the Playing page.

### From file to headphones

The engine thread runs this chain for each block of audio:

1. **Decode** to stereo 32-bit frames (`decode.c`). DSD stays DSD, packed as DoP (DSD over PCM: DSD bits carried in
   PCM frames with marker bytes, which the DAC unpacks).
2. **DSD to PCM**, only if the user chose it.
3. **MSEB**, on PCM up to 96 kHz (stock's limit).
4. **PEQ**, then **graphic EQ** (stock's order), on PCM only. The graphic EQ works only up to 48 kHz and lowers the
   level by its largest boost plus 3 dB, as stock. DoP passes untouched.
5. **Balance, ReplayGain, digital volume** (digital outputs only) and **fades**. When all are neutral the samples
   pass bit-perfect.
6. **Output** through tinyalsa to one of three outputs:

   | Output | ALSA device | Limit |
   |---|---|---|
   | Analog (headphone, balanced, line out) | card 0, device 0 | 768 kHz |
   | S/PDIF over USB-C | card 0, device 1 | 192 kHz |
   | USB audio (external DAC) | card 3 | — |

Volume on the analog output is the hardware volume chip (index 0–50, as stock), not a digital gain. The analog
board is powered only while something plays and for 30 s after; with nothing plugged into either jack nothing is
streamed to it, because streaming to the unpowered board resets the DAP.

### Talking to the hardware

Hardware settings (sysfs files and mixer controls) go through `hw.c`; only the framebuffer, keys and touch screen
are opened in `rs2player.c`. Every path goes through `hw_path()`, which prefixes `$RS2_SYSROOT`; the tests point it
at a fake system tree. What the CFW writes:

- ALSA mixer controls: gain, output port, left/right volume, `DOP_EN`, `DSD Gain`.
- The Darwin DAC driver: `filter_path` (digital filter; write-only on the DAP) and `osr_bypass` (NOS, "no
  oversampling").
- Backlight brightness, the sample-rate LED pattern, charging limits, the Type-C port role.

It never writes the FPGA firmware nodes. Darwin, R2R and FPGA behaviour stays exactly as stock has it.

### What the player stores

Everything is on internal storage, never on a card, except cover thumbnails for a card (kept on that card).

| File | Holds |
|---|---|
| `/data/rs2player.state` | settings, `key=integer` per line; written on every change |
| `/data/rs2player.conf` | rarely changed tuning knobs (`touch_swap_xy`, `knob_invert`, ...); read only |
| `/data/rs2player.resume` | the queue and position to resume |
| `/data/rs2lib.tsv` | the tag cache (one line per file) |
| `/data/rs2fav.tsv`, `/data/rs2played.tsv` | favourites and play counts |
| `/data/rs2mseb.tsv` | saved MSEB presets |
| `/data/peq/<name>.peq` | saved PEQ presets, in stock's own JSON format |
| `<card>/.rs2art`, else `/data/rs2art` | cover thumbnails |

### USB modes

The USB-C port can be in one of three modes. The player switches modes through small scripts, so the risky steps
(stopping adb, unmounting cards) live in one place and are tested on their own.

| Mode | Script | What it does |
|---|---|---|
| adb (default) | — | the developer link |
| USB DAC | `/etc/sdboot/usbdac` | HiBy's audio gadget instead of adb; the port is set to "sink"; the transport keys go to the host as media keys |
| USB drive | `/etc/sdboot/usbdrive` | unmounts the cards and exports them to a computer as USB storage, then mounts them again |

## Cards and USB disks

`cardctl.sh` is the single entry point for mounting. Its rules exist so the CFW can never damage a card:

- It never formats and never runs a repairing `fsck`; it runs only read-only checks.
- A card that is dirty, has media errors or fails `fsck -n` is mounted read-only, with the reason.
- NTFS is always read-only.
- A device is never mounted twice, and never exported over USB while mounted.

`/etc/sdboot/cards` keeps slot TF1 at `/data/mnt/sd_0`, TF2 at `/data/mnt/sd_1` and USB disks under
`/data/mnt/udisk_0`, at boot and whenever the player sees a card come or go.

## The firmware image

`./build.sh stock/rs2ii.upt` turns your own copy of HiBy's firmware into a CFW image. Nothing from HiBy is stored in
this repository; it is read from that file at build time.

1. **Unpack stock** (`tools/unupt.py`): kernel and rootfs into `out/stock`, checked by md5.
2. **Take stock's translations** of strings the CFW shares (`player/lang/mklang.py` → `player/lang.tsv`). The MSEB
   "Hiby seeds" preset is not built in: the player reads it on the device from stock's own `/usr/bin/hiby_player`
   (`ms_seeds_load`), so the built player holds nothing of HiBy's.
3. **Fetch and build** the third-party libraries and `rs2player`, for the PC (tests) and for the DAP
   (`player/fetch.sh`, `player/build.sh`).
4. **Build the image** (`upt/mkupt.py`): stock rootfs + the CFW files + the `rcS` hook, minus the Bluetooth / Wi-Fi
   software, packed in HiBy's own `.upt` format with the stock kernel, so HiBy's updater can flash it.

The result is `out/upt/rs2ii.upt`. A player-only update needs no flash: `tools/install-player.sh` puts it at
`/usr/data/rs2player.override` and reboots. The first boot after a flash from the CFW's Settings removes that
override (and its `rs2player.lang.tsv`), so the image's own player runs.

A release ships the kit instead of an image (`tools/mkkit.sh`: the prebuilt player, a prebuilt `held`, the image
scripts, fonts, `own.tsv`). Its `make-image.sh` runs steps 1, 2 and 4 on the user's own `rs2ii.upt`, in Docker when
the machine isn't Linux, and also writes `cfw/update/` for a player-only update. `upt/test_kit.py` checks that the
kit's image has the same rootfs as step 4's and that no file in the kit matches one of stock's.

## Project structure

```
rs2ii-cfw/
├── build.sh, test.sh, dev.sh     build everything, test everything, run either in the Linux container
├── Dockerfile                    the build container (Ubuntu 24.04)
├── cardctl.sh, test_cardctl.py   card mount policy and its tests
├── player/                       rs2player
│   ├── *.c, *.h                  the modules above
│   ├── test_player.py            the player's tests (about 200)
│   ├── run_tests.py              runs them in parallel, longest first
│   ├── lang/                     translations: own.tsv (ours) + the build that fills stock's
│   ├── fonts/                    Source Code Pro (UI and the boot logo)
│   ├── mseb_ref/                 runs stock's MSEB under qemu to prove ours is bit-identical
│   ├── fetch.sh, build.sh, ffbuild.sh   third-party sources and the build
│   └── out/                      build output (rs2player-host for tests, rs2player-mipsel for the DAP)
├── upt/                          the image: mkupt.py, boot.sh, run-player, sdboot-* scripts, boot logo, their tests
├── usb/                          usbrec.sh: records what the USB port does, to study stock
├── tools/                        unpack stock, release kit, compare two builds, install the player, screenshots
├── docs/                         this file and the reverse-engineering notes
├── stock/                        your HiBy firmware file (not in git)
└── out/                          build output: out/stock, out/upt/rs2ii.upt
```

## How the code is tested

The player is tested on a PC without the device. `rs2player --headless 480x800 --script FILE` runs the real
program against a fake system tree (`RS2_SYSROOT`): it draws into memory, takes taps and key presses from the script,
writes audio to a file instead of ALSA, and saves screenshots on request. A test in `test_player.py` builds a fake
card and system files, runs a script such as:

```
tapt Settings
wait 300
tapt Music mode
expect Filt C
```

and then checks the output: the audio bytes, the hardware files the player wrote, the saved settings, or pixels in
a screenshot. `audit` checks every visible screen for touch-target size, overlapping objects, text size and contrast.

Two rules keep the tests honest:

- **Mutation check.** Every change is tested by breaking the new code on purpose; the test must then fail.
- **Green before the device.** The full player suite (`python3 player/run_tests.py`, about 3 minutes) passes before
  anything is installed on the DAP.

Image and boot scripts have their own tests in `upt/`, run against the stock rootfs.

## Rules that shape the design

Some choices above only make sense with these rules in mind:

- **Stock stays intact.** Kernel, drivers, FPGA firmware and HiBy's recovery partitions are never changed, so stock
  remains one button away.
- **Darwin, R2R and FPGA are stock's.** Their behaviour is not documented; the CFW only writes the two settings
  stock writes (`filter_path`, `osr_bypass`) and keeps the volume scale (0–50) as stock has it.
- **Match stock, then improve.** Features are traced in HiBy's player first; code comments cite the stock address
  (for example `@0x47c9c0`). Where the CFW deliberately differs, the comment says so.
- **No HiBy files in the repository.** Anything from stock is read from your own firmware file at build time.

## Where to read next

| To learn about | Read |
|---|---|
| the code: each module's types and functions, how a tap or a setting flows through them | [code-guide.md](code-guide.md) |
| each stock feature and whether the CFW has it | [rs2ii-stock-vs-cfw.md](rs2ii-stock-vs-cfw.md) |
| which setting writes which kernel file | [rs2ii-backend-map.md](rs2ii-backend-map.md) |
| what was found on the device, with build ids | [rs2ii-device-findings.md](rs2ii-device-findings.md) |
| the library and favourites, the cover cache | [rs2ii-library-favourites.md](rs2ii-library-favourites.md), [rs2ii-cover-cache.md](rs2ii-cover-cache.md) |
| the USB drive mode on the device | [rs2ii-usb-drive-on-device.md](rs2ii-usb-drive-on-device.md) |
