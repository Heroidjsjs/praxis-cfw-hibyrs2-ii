#!/bin/sh -e
# Fetch the pinned third-party sources into ./src (MIT/BSD/zlib/public domain; ffmpeg LGPL-2.1, decoders only; see
# each project's LICENSE and ../NOTICE.md)
cd "$(dirname "$0")"; mkdir -p src; cd src
[ -d lvgl ] || git clone -q --depth 1 --branch v9.2.2 https://github.com/lvgl/lvgl.git
[ -d tinyalsa ] || git clone -q --depth 1 --branch v2.0.0 https://github.com/tinyalsa/tinyalsa.git
[ -d dr_libs ] || { git clone -q https://github.com/mackron/dr_libs.git && git -C dr_libs checkout -q 35b5c39; }
[ -d ffmpeg ] || git clone -q --depth 1 --branch n7.1.1 https://github.com/FFmpeg/FFmpeg.git ffmpeg
[ -d stb ] || { git clone -q https://github.com/nothings/stb.git && git -C stb checkout -q d14d46f6b44456eb88beac58cba833a4135d4c89; }
[ -d zlib ] || git clone -q --depth 1 --branch v1.3.1 https://github.com/madler/zlib.git
