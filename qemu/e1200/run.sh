#!/bin/sh
# The E1200's kernel and wl on QEMU's bcm4704 machine, with a board behind
# its PCI core that boardx.py serves from a capture:
#
#   run.sh OUT DIR [boardx.py options] -- CMD...
#
# OUT is build.sh's; DIR gets console.log, access.log (boardx.py's log),
# report.txt and boardx.err. The CMDs go to the guest's shell one at a time
# (drive.py), then the run ends. QEMU is qemu-system-mipsel with the
# machine, TRACE the capture (default the HP 550's attach, uncompressed in
# /tmp/attach4312.txt), DEVICE bcm-board's IDs (the HP 550's), TIMEOUT the
# run's seconds (default 600).
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
OUT=$1 DIR=$2
shift 2
BX=
while [ $# -gt 0 ] && [ "$1" != -- ]; do
	BX="$BX $1"
	shift
done
[ $# -gt 0 ] && shift
QEMU=${QEMU:-qemu-system-mipsel}
TRACE=${TRACE:-/tmp/attach4312.txt}
DEVICE=${DEVICE:-device-id=0x4315,subsys-vendor=0x103c,subsys-id=0x137d,revision=1}

mkdir -p "$DIR"
rm -f "$DIR/s" "$DIR/ser"
python3 "$HERE/../../pmap/boardx.py" --socket "$DIR/s" --trace "$TRACE" \
	--bar-size 0x4000 --log "$DIR/access.log" --report "$DIR/report.txt" $BX \
	>/dev/null 2>"$DIR/boardx.err" &
BXPID=$!
while [ ! -S "$DIR/s" ]; do
	kill -0 $BXPID 2>/dev/null || { cat "$DIR/boardx.err" >&2; exit 1; }
	sleep 0.1
done
timeout "${TIMEOUT:-600}" "$QEMU" -M bcm4704 -m 128 \
	-kernel "$OUT/vmlinux" -initrd "$OUT/rootfs.gz" \
	-device loader,file="$OUT/nvram.bin",addr=0x7ff0000,force-raw=on \
	-display none -monitor none -no-reboot -icount shift=0,sleep=off \
	-serial unix:"$DIR/ser",server=on,wait=on \
	-device "bcm-board,socket=$DIR/s,bar-size=0x4000,$DEVICE,bus=pci0,addr=1.0" \
	>"$DIR/qemu.log" 2>&1 &
QPID=$!
python3 "$HERE/drive.py" "$DIR/ser" "$DIR/console.log" "$@" || true
kill $QPID 2>/dev/null || true
wait $QPID 2>/dev/null || true
wait $BXPID 2>/dev/null || true
