# PRAXIS release kit

This kit makes PRAXIS, custom firmware for the HiBy RS2 II, from HiBy's own firmware file. It contains no HiBy files: the
parts of stock that PRAXIS uses (kernel, system, translations) are read from the copy you download.

You don't need this kit to install PRAXIS: each release also has the ready image, `rs2ii.upt`. The kit is for
making that image yourself, from HiBy's file.

## What you need
- HiBy's `rs2ii.upt` for the RS2 II, downloaded from HiBy.
- On a Mac or Windows: Docker (Docker Desktop, or OrbStack on a Mac). On Linux: Docker, or run as root with
  `python3`, `python3-pil`, `python3-numpy`, `squashfs-tools`, `xorriso` and `genisoimage` installed.

## Make the firmware
```sh
./make-image.sh ~/Downloads/rs2ii.upt
```
The first run builds a small container (a minute or two). The result is in `out/`:

| File | What to do with it |
|---|---|
| `out/rs2ii.upt` | First install, or a whole new version: copy it to the root of the card in TF1, then Settings > System > Firmware update. |
| `out/cfw/update/` | Player-only update for a DAP already running PRAXIS: copy the `cfw` folder to the card in TF1, then Settings > System > Device > Install CFW update from TF1. |

## Install (first time, from HiBy's firmware)
No adb and no tapping on the About page: HiBy's own updater does the install. You need a microSD card and a card
reader (on stock firmware the DAP does not show its card to a computer over USB).
1. Card in the reader, then:
   ```sh
   ./to-card.sh /Volumes/CARDNAME        # Mac; on Linux, where the card is mounted
   ```
   It copies `out/rs2ii.upt` to the card's root, reads it back from the card to check it, and ejects the card.
2. Card into TF1, TF2 empty. On the DAP: Settings > System > Firmware update.
3. The DAP flashes, restarts, and comes up in PRAXIS. The first start after a flash takes ~8 s longer (it checks
   that the flash landed).

Back to stock for one boot: Settings > System > Device > Stock firmware, or hold ⏮ while powering on.

## Licences
PRAXIS is GPL-3.0 (`LICENSE`). Third-party parts: `NOTICE.md`. The player links FFmpeg (LGPL); its source and the player's are at the version in `VERSION`.
HiBy's firmware belongs to HiBy. This project is not affiliated with HiBy.
