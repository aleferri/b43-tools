#!/bin/sh
# A BCA 4.16 kernel with the FASTGate's dhd chain on the bcm63138 board:
# DIR/console.log, DIR/unimp.log (the accesses to unmodelled registers).
#
#   run.sh UIMAGE INITRAMFS NAND DIR [qemu options]
#
# UIMAGE from uimage.py, INITRAMFS from initramfs.py, NAND the NAND's first block
# (the FASTGate's, or nvram.py's).
# TIMEOUT (seconds, default 300) ends it.
set -eu
QEMU=${QEMU:-qemu-system-arm}
UIMAGE=$1 INITRAMFS=$2 NAND=$3 DIR=$4
shift 4
mkdir -p "$DIR"

timeout "${TIMEOUT:-300}" "$QEMU" -M bcm63138 -m 256M -nographic \
	-kernel "$UIMAGE" -initrd "$INITRAMFS" -append "" \
	-device "loader,file=$NAND,addr=0xffe00000,force-raw=on" \
	-d unimp,guest_errors -D "$DIR/unimp.log" \
	"$@" > "$DIR/console.log" 2>&1 || true
