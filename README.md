# RS2 II CFW

Custom firmware for the **HiBy RS2 II** digital audio player.

It replaces HiBy's music player app with a new one, and keeps everything underneath as HiBy made it: the kernel, the
drivers, the Darwin FPGA firmware and the volume knob. HiBy's own firmware stays on the player, so you can start it
whenever you want.

<p align="center">
  <img src="docs/screenshots/playing.png" width="250" alt="Now playing">
  <img src="docs/screenshots/albums.png" width="250" alt="Albums">
  <img src="docs/screenshots/eq.png" width="250" alt="Equalizer">
</p>

## What it is

- **A new player and interface** for the RS2 II: Playing, Library and Settings, in one dark theme (Nord).
- **Sound that matches stock.** The same outputs, gain, volume scale, Darwin digital filters and NOS. MSEB gives
  bit-identical output to HiBy's. With every effect off, playback is bit-perfect.
- **A faster library.** The scan reads only what changed and runs in the background; stock rebuilds everything on
  every scan.
- **Safe to try.** HiBy's firmware stays on the player. Hold ⏮ while powering on and the player starts it
  instead.

It plays FLAC, WAV, AIFF, APE, ALAC, WavPack, MP3, AAC, Ogg, Opus, WMA, DSF / DFF / SACD ISO and CUE sheets, in 12
languages.

This project is not made by or affiliated with HiBy.

## Stock vs CFW

| | HiBy stock firmware | CFW |
|---|---|---|
| Music player app | HiBy's | new (`rs2player`) |
| Kernel, drivers, FPGA firmware | HiBy's | the same, untouched |
| Sound: outputs, gain, digital filters, NOS, volume scale | HiBy's | the same |
| MSEB | yes | yes, bit-identical output |
| Equalizer: 10-band EQ with styles, PEQ with presets and AutoEQ import | yes | the same |
| Library scan | rebuilds the whole library every time | reads only what changed, in the background |
| Library views | Files, Albums, Artists, Genres, Album Artist, Format | the same, plus Songs |
| Play modes | in order, repeat list, repeat one, shuffle | the same; shuffle and repeat as two buttons |
| DSD over the analog outputs | DoP | DoP (default), Native, or conversion to PCM |
| Sleep timer | pauses | pauses, or pauses and then powers off |
| Themes | light and dark | one dark theme (Nord) |
| Languages | 13 | 12 (no Thai) |
| Standby (suspend) | yes, but it can hang the player | removed |
| Player as a USB drive for a computer | only through a hidden test mode | Settings > System, or a question when you plug in a computer |
| USB DAC mode | yes | yes; not yet tried with another player as the host |

Every feature compared in detail: [docs/rs2ii-stock-vs-cfw.md](docs/rs2ii-stock-vs-cfw.md).

## How to install

> **At your own risk.** Flashing firmware can go wrong. Keep HiBy's original firmware file: flashing it the same way
> puts stock back.

You need:
- **HiBy's firmware file** for the RS2 II, `rs2ii.upt`, downloaded from HiBy. The CFW is built from it: the release
  contains no HiBy files.
- **A microSD card and a card reader.** On stock firmware the player doesn't show its card to a computer, so the file
  goes onto the card from the computer directly.
- **A computer with [Docker](https://www.docker.com/)** (Docker Desktop, or OrbStack on a Mac). On Linux you can
  build without Docker; see the kit's [README](release/README.md). The scripts are for macOS and Linux; on
  Windows, use WSL (not tested).

No adb, and no tapping ten times on the About page.

1. Download `rs2ii-cfw-kit-<version>.tar.gz` from [Releases](../../releases) and unpack it.
2. Make the firmware from HiBy's file:
   ```sh
   ./make-image.sh ~/Downloads/rs2ii.upt
   ```
   The first run takes a few minutes. The result is `out/rs2ii.upt`.
3. Put the card in the card reader, then copy the firmware to it:
   ```sh
   ./to-card.sh /Volumes/CARDNAME
   ```
   On a Mac the card is at `/Volumes/<its name>`. The script copies the file, checks the copy, and ejects the card.
   (You can also copy `out/rs2ii.upt` to the root of the card yourself.)
4. Put the card in the player's **TF1** slot. Leave **TF2 empty**: with a card in TF2, HiBy's updater can hang.
5. On the player: **Settings > System > Firmware update**.

The player flashes the firmware and restarts into the CFW. The first start after a flash takes about 8 seconds
longer, while it checks that the flash went through.

**Updating later** works the same way: put the new `rs2ii.upt` on the card in TF1, then in the CFW, **Settings >
System > Device > Install CFW update from TF1**.

## If the player hangs, or you want stock back

| Problem | What to do |
|---|---|
| The screen froze | Wait 20 seconds: the CFW notices and restarts the player by itself. |
| It still doesn't respond | Hold the volume knob down for more than 10 seconds (hard reset). |
| The CFW keeps failing to start | Hold **⏮** (previous track) while powering on. The player starts HiBy's stock firmware, once. |
| You want stock for one start | In the CFW: **Settings > System > Device > Stock firmware**. The next start is the CFW again. |
| The CFW's player app crashed | Nothing to do: the player restarts into HiBy's stock firmware, once. The start after that is the CFW again. |
| The power went off while flashing | Power on again: HiBy's updater starts over. |
| You want to remove the CFW | Start stock (hold ⏮ while powering on), put HiBy's original `rs2ii.upt` on the card in TF1, then **Settings > System > Firmware update**. |

## License

The CFW's own code is licensed under the [GNU General Public License v3.0](LICENSE).

It uses LVGL, FFmpeg, tinyalsa and other open-source parts under their own licences, listed in
[NOTICE.md](NOTICE.md). FFmpeg is LGPL: if you share a built player or image, NOTICE.md says what you must include.

HiBy's firmware belongs to HiBy and is not part of this project. The CFW is made from your own copy of it.

## For developers

Building from source, the tests, and the code: [docs/development.md](docs/development.md).
