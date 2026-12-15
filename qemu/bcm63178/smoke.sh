#!/bin/sh
# The bcm63178 machine's WLAN window against a capture: a bare-metal guest
# (smoke.c) makes wl's first reads (chipid, EROM, PHY version, radio
# revision and id) through boardx.py's replay and prints them on UART0.
#
#   smoke.sh QEMU MMIOTRACE OUTDIR
#
# QEMU a qemu-system-arm with bcm63178, MMIOTRACE the RAX50v2's
# mmio-cold-2g6 (mmio-redacted.txt, uncompressed). The guest is built with
# CROSS_COMPILE (default arm-linux-gnueabihf-). OUTDIR gets console.log,
# boardx.py's access.log and report.txt.
set -e
here=$(cd "$(dirname "$0")" && pwd)
qemu=$1 trace=$2 out=$3
cc=${CROSS_COMPILE:-arm-linux-gnueabihf-}gcc
mkdir -p "$out"
$cc -march=armv7-a+sec+fp -marm -mgeneral-regs-only -O2 -ffreestanding \
	-nostdlib -fno-pic -no-pie -static -fno-stack-protector \
	-T "$here/smoke.ld" -Wl,--no-warn-rwx-segments -o "$out/smoke.elf" "$here/smoke.c"
rm -f "$out/s"
python3 "$here/../../pmap/boardx.py" --socket "$out/s" --trace "$trace" \
	--bar-size 0x1000000 --d11-offset 0x1000 \
	--log "$out/access.log" --report "$out/report.txt" &
board=$!
while [ ! -S "$out/s" ]; do sleep 0.2; done
timeout 120 "$qemu" -M bcm63178,wlan-socket="$out/s" -kernel "$out/smoke.elf" \
	-nographic -serial mon:stdio -icount shift=4 -no-reboot \
	< /dev/null > "$out/console.log" 2>&1 || true
wait $board || true
cat "$out/console.log"
