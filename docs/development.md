# Development

Building the CFW from source, the tests, and how the repository is laid out. For installing it, see the [README](../README.md).

## Making a release

Each release on GitHub has three files: the ready image, its checksum, and the kit (no HiBy files) for people who
make the image themselves.

```sh
./dev.sh ./build.sh stock/rs2ii.upt stock/rs2ii-1.3.upt    # out/upt/rs2ii.upt
./dev.sh ./test.sh                                         # every suite green first
./dev.sh sh tools/mkkit.sh                                 # out/kit/rs2ii-cfw-kit-<id>.tar.gz
K=$(ls -t out/kit/rs2ii-cfw-kit-*.tar.gz | head -1)              # the kit just made (older ones stay in out/kit)
rm -rf out/release && mkdir out/release && cp out/upt/rs2ii.upt "$K" out/release/
(cd out/release && shasum -a 256 * > SHA256SUMS)
gh release create vX.Y.Z out/release/* --title "PRAXIS X.Y.Z" --notes "..."
```

## Make the firmware from a release

Each release has a kit, `rs2ii-cfw-kit-<id>.tar.gz`, with no HiBy files in it: unpack it and run
`./make-image.sh ~/Downloads/rs2ii.upt` on HiBy's own file. What it needs and what it makes: the kit's README
([release/README.md](../release/README.md)).

Making a kit for a release: `./dev.sh sh tools/mkkit.sh` after building, which writes
`out/kit/rs2ii-cfw-kit-<player md5>.tar.gz`. The image tests check that it carries no file of HiBy's and that its
image has exactly the rootfs of `./build.sh`'s.

## Build from source

You need HiBy's `rs2ii.upt` for the RS2 II, as downloaded from HiBy.

On Linux:

```sh
./build.sh path/to/rs2ii.upt
```

On a Mac, or anywhere with Docker, run the same build in a Linux container:

```sh
./dev.sh ./build.sh path/to/rs2ii.upt
```

The build produces:

| File | What it is |
|---|---|
| `out/upt/rs2ii.upt` | the whole firmware image, flashed with HiBy's own updater |
| `player/out/rs2player-mipsel` | the player alone, for updating without a flash |

Building directly on Linux needs python3, git, a C compiler, `gcc-mipsel-linux-gnu`, xorriso, squashfs-tools,
genisoimage, make, and FFmpeg's build dependencies. The image step runs `unsquashfs` as root to keep file owners and
setuid bits.

## Tests

```sh
./dev.sh ./test.sh
```

The player tests run the real player headless, with the screen, touch, keys and audio output simulated. A full run
takes about 2.5 minutes (the player tests run in parallel, 3 workers per CPU). Tests that compare with stock need
`out/stock` from a build and skip without it.

## Repository layout

| Path | Contents |
|---|---|
| `player/` | `rs2player`: interface, playback engine, decoders, MSEB, library, covers, hardware; its tests |
| `player/lang/` | translations: `own.tsv` holds ours, `@` lines are filled from stock at build time |
| `player/mseb_ref/` | runs stock's own MSEB code under qemu to prove the CFW's MSEB is bit-identical |
| `upt/` | image builder (`mkupt.py`), boot hook, player supervisor, card and USB scripts, their tests |
| `cardctl.sh` | every card mount and USB export; never formats, never runs a repairing fsck |
| `usb/` | USB recorder used to study stock's USB modes |
| `tools/` | unpack HiBy's `.upt`, extract stock data, install the player over adb, take screenshots |
| `docs/` | reverse-engineering notes and device findings |

How the pieces fit together (boot, player modules and threads, the audio path, the image): [docs/architecture.md](architecture.md).
Inside the code (each module's types and functions, how a tap or a setting flows through them): [docs/code-guide.md](code-guide.md).

Code comments cite addresses in HiBy's player where behaviour was matched to stock. They describe stock; they don't
copy it.

## Player-only update (no flash)

1. Copy `rs2player` and `rs2player.md5` (and `lang.tsv`) into `cfw/update` on the card in TF1. The kit's
   `make-image.sh` writes this folder to `out/cfw/update/`.
2. On the DAP: Settings > System > Device > Install CFW update from TF1. The player checks the md5, installs, and
   restarts.

Over adb instead: `tools/install-player.sh` (the CFW starts adb itself).

## README screenshots

`docs/screenshots/*.png` come from the headless player with a made-up library (tones, drawn covers):
`./dev.sh python3 tools/readme-shots.py`. `praxis-logo.png` is the owner's logo (corners rounded), not made by the script.
