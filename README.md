<p align="center">
  <img src="docs/screenshots/praxis-logo.png" width="160" alt="PRAXIS logo">
</p>

# PRAXIS

Custom firmware (CFW) for the **HiBy RS2 II** digital audio player.

PRAXIS replaces HiBy's music player app with a new one and keeps everything underneath as HiBy made it: the kernel,
the drivers, the Darwin FPGA firmware and the volume knob. HiBy's own firmware stays on the player, so you can start
it whenever you want.

[Install](#how-to-install) · [Update](#update-praxis) · [Troubleshooting](#if-the-player-hangs-or-you-want-stock-back)
· [FAQ](#faq) · [Latest release](../../releases/latest)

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
- **Every format stock plays**, including DSD and CUE sheets ([list](#faq)), in 12 languages.

This project is not made by or affiliated with HiBy.

## Stock vs PRAXIS

| | HiBy stock firmware | PRAXIS |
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

You need a microSD card and a card reader. On stock firmware the player doesn't show its card to a computer, so the
file goes onto the card from the computer directly. No adb, and no tapping ten times on the About page.

1. Download `rs2ii.upt` and `SHA256SUMS` from the [latest release](../../releases/latest).
2. Check the download. The two values must match:
   ```sh
   shasum -a 256 rs2ii.upt        # Mac; Linux: sha256sum rs2ii.upt; Windows: certutil -hashfile rs2ii.upt SHA256
   cat SHA256SUMS
   ```
3. Copy `rs2ii.upt` to the top of the card (not into a folder). If the card already has an `rs2ii.upt`, replace it.
4. Put the card in the player's **TF1** slot. Leave **TF2 empty**: with a card in TF2, HiBy's updater can hang.
5. On the player: **Settings > System > Firmware update**.

The player flashes the firmware and restarts into PRAXIS. The first start after a flash takes about 8 seconds
longer, while it checks that the flash went through.

PRAXIS is built on HiBy's firmware 1.2. Installing it on a player that runs HiBy's 1.3 hasn't been tried yet.

**Building the image yourself** from HiBy's own firmware file: the release also has a kit,
`rs2ii-cfw-kit-<version>.tar.gz`; its [README](release/README.md) says how.

### Update PRAXIS

1. Download and check the new `rs2ii.upt`, as in steps 1 and 2 above.
2. Copy it to the top of the card in TF1, replacing the old one. Leave TF2 empty, as for the first install.
3. In PRAXIS: **Settings > System > Device > Install CFW update from TF1**, then **Flash**. HiBy's updater writes
   the image, and the player restarts into the new PRAXIS.

## If the player hangs, or you want stock back

| Problem | What to do |
|---|---|
| The screen froze | Wait 20 seconds: PRAXIS notices and restarts the player by itself. |
| It still doesn't respond | Hold the volume knob down for more than 10 seconds (hard reset). |
| PRAXIS keeps failing to start | Hold **⏮** (previous track) while powering on. The player starts HiBy's stock firmware, once. |
| You want stock for one start | In PRAXIS: **Settings > System > Device > Stock firmware**. The next start is PRAXIS again. |
| The PRAXIS player app crashed | Nothing to do: the player restarts into HiBy's stock firmware, once. The start after that is PRAXIS again. |
| The power went off while flashing | Power on again: HiBy's updater starts over. |
| You want to remove PRAXIS | Start stock (hold ⏮ while powering on), put HiBy's original `rs2ii.upt` on the card in TF1, then **Settings > System > Firmware update**. |

## FAQ

**Q: Does it work with two microSD cards?**\
A: Yes. PRAXIS reads both slots, TF1 and TF2, and the library covers both cards. You can swap cards while the player
is on. Cards can be exFAT or FAT32; NTFS cards are read-only. Only while installing or updating PRAXIS must TF2 be
empty.

**Q: Which audio formats does it play?**\
A: FLAC, WAV, AIFF, APE, ALAC, WavPack, MP3, AAC, Ogg, Opus, WMA, DSD (DSF, DFF, SACD ISO) and CUE sheets. Like
stock, it doesn't play DST-compressed DSD.

**Q: Will installing erase my music?**\
A: No. Flashing writes only the player's system, not the cards, and PRAXIS never formats a card.

**Q: Can I go back to HiBy's firmware?**\
A: Yes, for one start or for good: see [If the player hangs, or you want stock back](#if-the-player-hangs-or-you-want-stock-back).

**Q: Does it have Wi-Fi, Bluetooth or streaming?**\
A: No. The RS2 II has no Wi-Fi or Bluetooth hardware, with stock firmware or with PRAXIS.

**Q: Can I use the player as a USB DAC, or as a USB drive for my computer?**\
A: Both, in **Settings > System > Hardware**: the **USB DAC** switch, and **Use as USB drive**. When you plug in a
computer, PRAXIS also asks whether to share the cards as a USB drive.

**Q: Does it read playlist files (.m3u)?**\
A: Not yet. You can use Favourites and Most played, and play any folder or album.

**Q: How long does the battery last?**\
A: In our tests, with the screen off: about 9 % an hour while playing (roughly 11 hours from full; HiBy gives more
than 9 hours for stock), and about 1 % an hour while not playing (left on overnight, it went from 100 % to 86 %).

**Q: Does it work on other HiBy players?**\
A: No, only on the RS2 II. Don't flash it on any other player.

## License

PRAXIS's own code is licensed under the [GNU General Public License v3.0](LICENSE).

It uses LVGL, FFmpeg, tinyalsa and other open-source parts under their own licences, listed in
[NOTICE.md](NOTICE.md). FFmpeg is LGPL: if you share a built player or image, NOTICE.md says what you must include.

The firmware image in each release also contains HiBy's kernel and system, taken unchanged from HiBy's firmware.
Those parts belong to HiBy and are not covered by this project's licence. This repository itself contains no HiBy
files.

## For developers

Building from source, the tests, and the code: [docs/development.md](docs/development.md).

## How it was made

Most of the code, the reverse-engineering of HiBy's firmware and the tests were written by Claude, Anthropic's AI,
working under the project owner's direction. The owner set the rules (for example: never touch the FPGA firmware,
the volume knob or HiBy's backup system), designed the interface and the logo, decided what went in, and tested every
build on a real RS2 II. Each claim about HiBy's firmware in [docs/](docs/) cites where it comes from in HiBy's files, or
is marked as inferred.
