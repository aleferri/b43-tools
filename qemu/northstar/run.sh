#!/bin/sh
# A guest on the bcm4708 board with a board on PCIe 0 (bcm-board), the
# R6400's 2.4 GHz radio at 0001:01:00.0, served by pmap/boardx.py from a
# capture: DIR/console.log, DIR/access.log (boardx's log), DIR/report.txt.
#
#   run.sh ZIMAGE DIR MMIOTRACE [boardd options]
#
# DEVID is the PCI device ID, 0x4332 (2.4 GHz) by default; 0x4331 makes the
# chip dual band, 0x4333 5 GHz only. SUBSYS and REVISION are the subsystem ID
# and the PCI revision, the R6400's 0x0646 and 2 by default.
#
# Virtual time runs on instructions (-icount, sleep=off): while the guest
# waits for the board's answer no time passes, so the board never has to
# make up for the time it took. TIMEOUT (seconds, default 900) ends it.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
TOOLS=$(cd "$HERE/../.." && pwd)
QEMU=${QEMU:-qemu-system-arm}
ZIMAGE=$1 DIR=$2 TRACE=$3
shift 3
mkdir -p "$DIR"
SOCK=$DIR/board.sock
BOARD=device-id=${DEVID:-0x4332},subsys-vendor=0x14e4,subsys-id=${SUBSYS:-0x0646},revision=${REVISION:-2}
BOARD=$BOARD,bar-size=0x4000
rm -f "$SOCK"

python3 "$TOOLS/pmap/boardx.py" --socket "$SOCK" --trace "$TRACE" \
	--log "$DIR/access.log" --report "$DIR/report.txt" --bar-size 0x4000 \
	"$@" > "$DIR/boardx.out" 2>&1 &
while [ ! -S "$SOCK" ]; do sleep 0.2; done

timeout "${TIMEOUT:-900}" "$QEMU" -M bcm4708 -m 128M -nographic \
	-icount shift=1,sleep=off -kernel "$ZIMAGE" \
	-device "bcm-board,socket=$SOCK,bus=pcie0,$BOARD" \
	> "$DIR/console.log" 2>&1 || true
wait
