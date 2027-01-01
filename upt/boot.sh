#!/bin/sh
# /etc/sdboot/boot.sh — the CFW lives in internal flash (rootfs, mtd2) next to HiBy's own firmware: same kernel,
# drivers, FPGA firmware and init scripts; rs2player instead of hiby_player. No card is needed to boot.
# rcS runs this right after S21mount_ubifs (mdev, modules, logo and /data are up). exit 0: the CFW runs (rcS stops);
# exit 1: stock boot goes on (S30 .. S92, hiby_player) - for one boot when
#   - /data/sdboot/next is "stock" (the CFW's "Stock firmware" button, or rs2player crashed), or
#   - the previous-track button is held while the DAP powers on (/etc/sdboot/held), or
#   - the CFW's start script is missing.
# A stock boot also runs $STATE/stock.sh once, detached, if the CFW left one (e.g. a logger for a stock-vs-CFW
# measurement: stock binds its own USB gadget, so adb needs its test mode; this needs nothing).
# The next boot is the CFW again. HiBy's player needs a fresh boot: its display driver wants 8 MB of contiguous RAM.
set -u
STATE=${SDBOOT_STATE:-/usr/data/sdboot}
START=${SDBOOT_START:-/etc/sdboot/start}
HELD=${SDBOOT_HELD:-/etc/sdboot/held}
MTD2=${SDBOOT_MTD2:-/dev/mtdblock2}
BOOTMODE=${SDBOOT_BOOTMODE:-/usr/bin/bootmode.sh}
OVERRIDE=${RS2PLAYER_OVERRIDE:-/usr/data/rs2player.override}   # a player update without a flash (run-player)

UPTIME=${SDBOOT_UPTIME:-/proc/uptime}
# boot times, seconds since the kernel started, one line in the log per CFW start (start writes it): "step time ..."
stamp() { read -r up _ < "$UPTIME" 2>/dev/null || up=?; BOOT_T="${BOOT_T:+$BOOT_T }$1 $up"; }
stamp boot.sh
mkdir -p "$STATE"
log() {
    echo "boot: $*"
    echo "$(date '+%Y-%m-%d %H:%M:%S') $*" >> "$STATE/log"
    if [ "$(wc -c < "$STATE/log")" -gt 65536 ]; then
        tail -c 32768 "$STATE/log" > "$STATE/log.n" && mv "$STATE/log.n" "$STATE/log"
    fi
}

# A flash from the CFW's Settings: HiBy's updater (recoveryd) gives up without a word when it can't mount the card
# in time (~11 s + 11 tries; 3 times in 5 with a 1 TB exFAT card) and keeps no log. rs2player leaves
# $STATE/flash = "<rootfs md5> <size> <tries>" before handing over: mtd2 not written -> back to the updater, 3 tries in
# all, then flash.failed for the player to say so. A note older than 15 min is stale (never re-flashes by surprise).
if [ -f "$STATE/flash" ]; then
    read -r want size tries < "$STATE/flash" || true
    if [ -n "$(find "$STATE/flash" -mmin +15 2>/dev/null)" ] || ! echo "${want:-} ${size:-} ${tries:-}" | grep -qE '^[0-9a-f]{32} [0-9]+ [0-9]+$'; then
        log "flash: stale or unreadable note dropped"; rm -f "$STATE/flash"
    else
        got=$(head -c "$size" "$MTD2" 2>/dev/null | md5sum | cut -d' ' -f1)
        if [ "$got" = "$want" ]; then
            log "flash applied (rootfs $want)"; rm -f "$STATE/flash"
            if [ -e "$OVERRIDE" ]; then     # an older player update would run instead of the image's (and could hang:
                rm -f "$OVERRIDE" "${OVERRIDE%.override}.lang.tsv"   # 2026-12-30, 145c0d23 on the new font)
                log "flash: the earlier player update removed, the image's player runs"
            fi
        elif [ "$tries" -lt 3 ]; then
            tries=$((tries + 1)); echo "$want $size $tries" > "$STATE/flash"
            log "flash not applied (rootfs $got, want $want): back to the updater, try $tries/3"
            if "$BOOTMODE" Recovery; then sync; reboot; exit 0; fi
            log "flash: couldn't set the updater flag"; rm -f "$STATE/flash"
        else
            log "flash not applied after 3 tries (rootfs $got, want $want)"; rm -f "$STATE/flash"; echo "$want" > "$STATE/flash.failed"
        fi
    fi
fi

stock() {
    log "stock: $*"
    if [ -f "$STATE/stock.sh" ]; then
        mv -f "$STATE/stock.sh" "$STATE/stock.run" && log "stock: running stock.sh (once)"
        setsid sh "$STATE/stock.run" </dev/null >> "$STATE/stock.out" 2>&1 &
    fi
    exit 1
}

next=$(cat "$STATE/next" 2>/dev/null); rm -f "$STATE/next"
[ "$next" = stock ] && stock "chosen in the CFW"
if [ -x "$HELD" ] && "$HELD" 165; then stock "previous-track button held at power-on"; fi   # KEY_PREVIOUSSONG
stamp held
[ -x "$START" ] || stock "no $START"
log "CFW starting"
export BOOT_T SDBOOT_UPTIME="$UPTIME"
"$START" </dev/null
exit 0
