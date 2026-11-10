# rs2ii-cfw

Custom firmware for the HiBy RS2 II: a new player and interface (`rs2player`, LVGL) that runs in place of HiBy's
player on the stock system. HiBy's kernel, drivers, FPGA firmware and the volume knob are left exactly as they are.
Stock stays installed and bootable: Settings > System > Stock firmware (one boot), or hold ⏮ while powering on.

This repository contains no HiBy files. Everything taken from the stock firmware is read, at build time, from your
own copy of HiBy's `rs2ii.upt`:

| From your stock firmware | Used for |
|---|---|
| kernel `xImage` and rootfs | the image: stock rootfs + the CFW, flashed with HiBy's own updater |
| `usr/bin/hiby_player` | the MSEB "Hiby seeds" preset (`tools/stockdata.py` → `player/stock_data.h`) |
| `usr/resource/str/<lang>/*.ini` | stock's translations of strings the CFW shares with stock (`player/lang/mklang.py`: the `@` lines in `own.tsv`) |

## Build

```sh
./build.sh path/to/rs2ii.upt        # HiBy's firmware file, as downloaded
```

Output: `out/upt/rs2ii.upt` (the CFW image) and `player/out/rs2player-mipsel` (the player alone).
Needs Linux with python3, git, a C compiler, `gcc-mipsel-linux-gnu`, xorriso, squashfs-tools, genisoimage, make,
and FFmpeg's build dependencies. Building the image runs `unsquashfs` as root (owners and setuid bits).

On a Mac (or anywhere with Docker): `./dev.sh ./build.sh path/to/rs2ii.upt` runs the same in a Linux container
(`Dockerfile`); `./dev.sh ./test.sh` runs every test suite.

## Install

- Whole image: put `rs2ii.upt` in the root of the card in TF1, then Settings > System > Firmware update (from stock:
  HiBy's own Firmware update). HiBy's updater writes it and the player restarts.
- Player only, no flash: `rs2player` and `rs2player.md5` into `cfw/update` on TF1, then Settings > System > CFW update.

Flashing is at your own risk. To go back, flash HiBy's original `rs2ii.upt` the same way.

## Tests

```sh
./test.sh                           # ORIGINAL_UPT=path/to/rs2ii.upt ./test.sh also compares the image format
```

Player tests run the real player headless (framebuffer, touch, keys and audio sink simulated). Tests that compare
with stock behaviour use `out/stock` from `./build.sh` and skip without it.

## Layout

| Path | |
|---|---|
| `player/` | rs2player: UI, engine, decoders, MSEB, library, covers, hardware; `test_player.py` |
| `player/lang/` | translation tools; `own.tsv` = our translations, `@` = filled from stock at build |
| `player/mseb_ref/` | test harness that runs stock's own MSEB code from your `hiby_player` under qemu (bit-exact check) |
| `upt/` | image builder (`mkupt.py`), boot hook (`boot.sh`: CFW or stock), supervisor, card / USB scripts, tests |
| `cardctl.sh` | card checks and mounts (never formats, never runs a repairing fsck) |
| `usb/` | USB gadget recorder used to study stock's USB modes |
| `tools/` | `unupt.py` (images out of a HiBy .upt), `stockdata.py` |

Comments cite addresses in HiBy's player where behaviour was matched to stock; they describe, they don't copy.

## Licences

Third-party code and fonts: see `NOTICE.md`. HiBy's firmware is HiBy's; this project is not affiliated with HiBy.
