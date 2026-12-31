#!/bin/sh -e
# ffbuild.sh <ffmpeg src> <prefix> [cross-prefix]   minimal static libavformat/avcodec/swresample/avutil: decoders only
# (swresample only because ffmpeg's opus decoder depends on it; rs2player never resamples)
src=$1; pre=$2; x=$3
dec=ape,aac,aac_latm,alac,wmav1,wmav2,wmapro,wmalossless,vorbis,opus,wavpack,tta,mjpeg   # mjpeg: cover.c
dmx=ape,mov,aac,asf,ogg,wv,tta,matroska,flac,mp3,dsf,aiff,wav   # the last five: cover.c reads embedded art
cross=""
[ -n "$x" ] && [ "$x" != "cc" ] && cross="--enable-cross-compile --cross-prefix=$x --arch=mips --cpu=mips32r2 --target-os=linux --disable-mipsdsp --disable-mipsdspr2 --disable-msa --disable-mmi --disable-mips32r5 --disable-mips64r2 --disable-mips32r6 --disable-mips64r6 --disable-loongson2 --disable-loongson3"
b=$pre.build; rm -rf $b; mkdir -p $b; cd $b
$src/configure --prefix=$pre $cross --enable-static --disable-shared --disable-programs --disable-doc \
  --disable-everything --disable-network --disable-autodetect --disable-iconv \
  --disable-avdevice --disable-swscale --disable-postproc --disable-avfilter \
  --enable-decoder=$dec --enable-demuxer=$dmx --enable-parser=aac,opus,vorbis,mpegaudio --enable-protocol=file \
  --enable-small --disable-debug --extra-cflags="-ffunction-sections -fdata-sections" >/dev/null   # size: the
                                                                     # player's link drops what it never calls
make -j$(nproc) >/dev/null 2>&1 || make
make install >/dev/null
