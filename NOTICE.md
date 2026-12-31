# Third-party components

Fetched at build time by `player/fetch.sh` (pinned versions) and linked statically into `rs2player`, except the fonts
and pinyin data, which are in this repository.

| Component | Version | Licence | Used for |
|---|---|---|---|
| [LVGL](https://github.com/lvgl/lvgl) | v9.2.2 | MIT | user interface |
| [FFmpeg](https://github.com/FFmpeg/FFmpeg) | n7.1.1 | LGPL-2.1-or-later | decoders and demuxers only (`player/ffbuild.sh`: no GPL or non-free parts) |
| [tinyalsa](https://github.com/tinyalsa/tinyalsa) | v2.0.0 | BSD-3-Clause | ALSA PCM and mixer |
| [dr_libs](https://github.com/mackron/dr_libs) | 35b5c39 | Public domain or MIT-0 | FLAC, WAV, MP3 |
| [stb](https://github.com/nothings/stb) (`stb_image`) | d14d46f | MIT or public domain | cover images |
| [zlib](https://github.com/madler/zlib) | v1.3.1 | zlib | PNG covers |
| [Source Code Pro](https://github.com/adobe-fonts/source-code-pro) | `player/fonts` | SIL OFL 1.1 (`player/fonts/OFL-SourceCodePro.txt`) | UI text, boot logo text (rendered at build) |
| [pypinyin data](https://github.com/mozillazg/python-pinyin) | `player/pinyin.h` (`pinyin_gen.py`) | MIT (`player/pinyin.LICENSE`) | sorting Chinese names |

## FFmpeg (LGPL)

`rs2player` links FFmpeg statically. If you distribute a built `rs2player` or a CFW image, the LGPL requires that the
recipient can get FFmpeg's source and relink `rs2player` against a modified FFmpeg. This repository provides the
complete source of `rs2player` and the scripts that build it (`player/fetch.sh`, `player/ffbuild.sh`,
`player/build.sh`); FFmpeg's source is at the tag above. Ship this notice, or a link to this repository at the
version you built, with any binary you distribute.

## HiBy

The stock firmware (kernel, rootfs, HiBy's player, its fonts and resources, the FPGA firmware) is HiBy's and is not
part of this repository; the build reads it from a copy of HiBy's own firmware file. The ready image in each release
(`rs2ii.upt`) contains HiBy's kernel and system unchanged, with PRAXIS added; those parts remain HiBy's and are not
under this project's licence. The release kit contains no HiBy files.
