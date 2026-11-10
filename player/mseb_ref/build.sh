#!/bin/sh -e
# Reference only (never shipped): msebref runs HiBy's own MSEB module out of the stock hiby_player binary, so
# test_player.py can check rs2player's MSEB bit for bit. slots.h = the .got.plt slots of the RS2 II stock
# hiby_player this was reverse-engineered from (module at 0x628300-0x62a2c0); another firmware needs new addresses.
# -mfp32: the stock code is FP32 (FR=0); an FPXX harness runs in FR=1 and its double compares go wrong.
cd "$(dirname "$0")"
mipsel-linux-gnu-gcc -O1 -mfp32 -static -Wl,-Ttext-segment=0x20000000 msebref.c -o msebref -lm
