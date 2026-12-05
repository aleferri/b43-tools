#!/bin/sh
# The D6220's kernel and wl on the bcm63268 board with a board on its PCIe
# port (bcm-board) at 0000:02:00.0, served by pmap/boardx.py from a capture:
# DIR/console.log, DIR/access.log (boardx's log), DIR/report.txt.
#
#   run.sh VMLINUX INITRAMFS NAND DIR MMIOTRACE [boardd options]
#
# VMLINUX and INITRAMFS as netgear-d6220-sources' bcm63268/ makes them,
# NAND from nvram.py. DEVID is the PCI device ID, 0x4332 (the 4331, 2.4
# GHz) by default, SUBSYS the subsystem's, 0x14e4:0x0646, REV the revision,
# 2; BAR the size of BAR0, 0x4000.
#
# Virtual time runs on instructions (-icount, sleep=off), as on Northstar.
# TIMEOUT (seconds, default 900) ends it.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
TOOLS=$(cd "$HERE/../.." && pwd)
QEMU=${QEMU:-qemu-system-mips}
VMLINUX=$1 INITRAMFS=$2 NAND=$3 DIR=$4 TRACE=$5
shift 5
SUBSYS=${SUBSYS:-0x14e4:0x0646} BAR=${BAR:-0x4000}
mkdir -p "$DIR"
SOCK=$DIR/board.sock
BOARD=device-id=${DEVID:-0x4332},subsys-vendor=${SUBSYS%:*},subsys-id=${SUBSYS#*:}
BOARD=$BOARD,revision=${REV:-2},bar-size=$BAR
rm -f "$SOCK"

python3 "$TOOLS/pmap/boardx.py" --socket "$SOCK" --trace "$TRACE" \
	--log "$DIR/access.log" --report "$DIR/report.txt" --bar-size "$BAR" \
	"$@" > "$DIR/boardx.out" 2>&1 &
while [ ! -S "$SOCK" ]; do
	kill -0 $! 2>/dev/null || { cat "$DIR/boardx.out" >&2; exit 1; }
	sleep 0.2
done

timeout "${TIMEOUT:-900}" "$QEMU" -M bcm63268 -m 128M -nographic \
	-icount shift=1,sleep=off -kernel "$VMLINUX" -initrd "$INITRAMFS" \
	-append "console=ttyS0,115200 maxcpus=1 rdinit=/init" \
	-device "loader,file=$NAND,addr=0x18000000,force-raw=on" \
	-device "bcm-board,socket=$SOCK,bus=pcie0,$BOARD" \
	> "$DIR/console.log" 2>&1 || true
wait
