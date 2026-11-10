#!/bin/sh
# usb_dev_mass_storage.sh guard: while the CFW runs, never hand a block device to the PC while it is mounted here
# (the PC would write a filesystem Linux has mounted). Stock firmware boots: stock's script as it is (hiby_player
# unmounts / exports the card its own way).
MOUNTS=${CARDCTL_MOUNTS:-/proc/mounts}
REAL=${USB_STORAGE_REAL:-/usr/bin/usb_dev_mass_storage.sh.stock}
[ -e "${CFW_FLAG:-/tmp/rs2cfw}" ] || exec "$REAL" "$@"
if [ "${1:-}" = start ]; then
    shift
    for dev in "$@"; do
        if awk -v d="$dev" 'index($1, d) == 1 { f = 1 } END { exit !f }' "$MOUNTS"; then
            echo "usb storage: $dev is mounted, not exporting" >&2
            exit 1
        fi
    done
    exec "$REAL" start "$@"
fi
exec "$REAL" "$@"
