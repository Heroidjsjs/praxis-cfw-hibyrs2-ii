#!/bin/sh -e
# Build rs2player for the PC (headless tests) and for the RS2 II (static MIPS32r2, o32 hard-float).
# usage: build.sh [SRC]   SRC holds lvgl/ (v9.2.2), tinyalsa/ (v2.0.0), dr_libs/, stb/, zlib/ (v1.3.1), ffmpeg/ (n7.1.1):
#        see fetch.sh. Nothing from stock is compiled in (the MSEB seeds are read on the device)
# needs: cc; for the device also gcc-mipsel-linux-gnu
cd "$(dirname "$0")"
SRC=${1:-${SRC:-./src}}
OUT=${OUT:-./out}
mkdir -p "$OUT"
# the PRAXIS icon set: drawn from the mockup's SVGs into LVGL fonts (out/icons.c, icons.h; needs python3, Pillow)
[ -f "$OUT/icons.c" ] && [ ! icons.py -nt "$OUT/icons.c" ] || python3 icons.py "$OUT"
# size: every function and table in its own section, so the link drops what nothing calls (gc-sections). Code that
# stays is compiled exactly as before (same -O2, same -ffp-contract=off: MSEB stays bit-exact)
SECT="-ffunction-sections -fdata-sections"
DEFS="-DLV_CONF_INCLUDE_SIMPLE -I. -I$OUT -I$SRC/lvgl -I$SRC/tinyalsa/include -I$SRC/dr_libs -I$SRC/stb -I$SRC/zlib"
TA="pcm pcm_hw mixer mixer_hw limits snd_card_plugin"
ZL="inflate inftrees inffast adler32 crc32 zutil"
build() {  # build <cc> <tag> <extra flags> [<output name>]
    cc=$1; tag=$2; extra=$3; name=${4:-$tag}; obj="$OUT/obj-$tag"; ff="$(cd "$OUT" && pwd)/ff-$tag"
    mkdir -p "$obj"
    [ -f "$ff/lib/libswresample.a" ] && [ ! ffbuild.sh -nt "$ff/lib/libswresample.a" ] || sh ./ffbuild.sh "$(cd "$SRC/ffmpeg" && pwd)" "$ff" "${cc%gcc}"
    if [ ! -f "$OUT/liblvgl-$tag.a" ] || [ lv_conf.h -nt "$OUT/liblvgl-$tag.a" ] || [ build.sh -nt "$OUT/liblvgl-$tag.a" ]; then
        find "$SRC/lvgl/src" -name '*.c' | xargs -P "$(nproc 2>/dev/null || echo 4)" -I{} sh -c \
            "$cc -O2 $SECT $extra $DEFS -c {} -o $obj/\$(echo {} | md5sum | cut -c1-12).o" 
        rm -f "$OUT/liblvgl-$tag.a"; ${cc%gcc}ar rcs "$OUT/liblvgl-$tag.a" "$obj"/*.o 2>/dev/null || ar rcs "$OUT/liblvgl-$tag.a" "$obj"/*.o
    fi
    srcs="rs2player.c engine.c decode.c mseb.c hw.c cover.c library.c $OUT/icons.c $XSRC"
    for z in $ZL; do srcs="$srcs $SRC/zlib/$z.c"; done
    for t in $TA; do srcs="$srcs $SRC/tinyalsa/src/$t.c"; done
    rm -f "$OUT/rs2player-$name"    # the filter below hides the compiler's exit code: no output = failed
    $cc -O2 -Wall -ffp-contract=off $SECT $extra $DEFS -I"$ff/include" $srcs "$OUT/liblvgl-$tag.a" -L"$ff/lib" -lavformat -lavcodec -lswresample -lavutil \
        -static -Wl,--gc-sections -o "$OUT/rs2player-$name" -lpthread $XLD -lm -ldl 2>&1 \
        | grep -vE 'statically linked applications|dlopen|^/usr/.*ld: .*in function' || true
    [ -f "$OUT/rs2player-$name" ] || { echo "build.sh: rs2player-$name failed" >&2; exit 1; }
}
if [ -n "$FAILALLOC" ]; then    # tests only: allocations that fail on demand (failalloc.c)
    XSRC=failalloc.c XLD="-Wl,--wrap=malloc,--wrap=calloc,--wrap=realloc,--wrap=strdup,--wrap=stat,--wrap=fstatat,--wrap=opendir"
    build cc host "-g" failalloc
    exit 0
fi
build cc host "" & HOST=$!                          # the two at once: each is one compiler on one CPU
if command -v mipsel-linux-gnu-gcc >/dev/null; then
    build mipsel-linux-gnu-gcc mipsel "-march=mips32r2"
    mipsel-linux-gnu-strip "$OUT/rs2player-mipsel"
fi
wait $HOST
ls -l "$OUT"/rs2player-*
