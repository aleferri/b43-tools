#!/bin/sh
# One boot of pmap.py's guest on a board that boardx.py serves from a
# capture, with boardx.py's options (--set, --d11, --hold): DIR/console.log,
# DIR/access.log (boardx.py's log), DIR/report.txt.
#
#   boot.sh QEMU MMIOTRACE DEVICE DIR [boardx.py options]
#
# MMIOTRACE is the capture, uncompressed, or with DUMP=1 an efw-bpdump dump
# (boardx.py --dump); DEVICE bcm-board's IDs
# (device-id=0x4727,subsys-vendor=0x103c,subsys-id=0x1795,revision=1);
# BAR0's size is BAR (default 0x4000). SCAN=1 has the guest ask for a scan
# (with --d11, so that the driver gets its frames out), WAIT is the seconds
# it waits after the up (default 5), MPC=0 turns wl's minimum power
# consumption off (its watchdog runs), TIMEOUT the boot's (default 300).
# IOC, VAR, JOIN and TX are the guest's (build-guest.sh): with --ap, JOIN=b43test
# TX=10.0.0.1,20,1472 has wl join boardd.py's AP and send it data.
# BOARDX replaces boardx.py, with its options (noisex.py).
# GUEST_ENV adds KEY=VALUE words to the guest's environment (build-guest-b43.sh's).
# PCIE=1 puts the board behind a PCI Express root port of a q35 machine
# (bcm-board then has its PCI Express capability), for bcma's drivers.
#
# The guest and QEMU's firmware are pmap.py's, in ~/.cache/b43-pmap (or
# XDG_CACHE_HOME): build-guest.sh and fetch-firmware.sh fill it, as pmap.py
# does on its first run. GUEST and BIOS take other directories.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
QEMU=$1 TRACE=$2 DEVICE=$3 DIR=$4
shift 4
CACHE=${XDG_CACHE_HOME:-$HOME/.cache}/b43-pmap
GUEST=${GUEST:-$CACHE/guest}
BIOS=${BIOS:-$CACHE/firmware}
BAR=${BAR:-0x4000}
[ -e "$GUEST/vmlinuz" ] || "$HERE/build-guest.sh" "$GUEST" >&2
if [ -n "${MPC:-}" ] &&
	! zcat "$GUEST/initrd.gz" | cpio -t 2>/dev/null | grep -qx bin/wlvar; then
	echo "boot.sh: $GUEST has no wlvar for MPC, build it again (build-guest.sh)" >&2
	exit 2
fi
[ -e "$BIOS/bios-256k.bin" ] ||
	"$HERE/fetch-firmware.sh" "$BIOS" bios-256k.bin linuxboot_dma.bin \
		kvmvapic.bin >&2

mkdir -p "$DIR"
SOCK=$DIR/s
rm -f "$SOCK"
SRC=--trace
[ "${DUMP:-0}" = 1 ] && SRC=--dump
${BOARDX:-python3 "$HERE/boardx.py"} --socket "$SOCK" $SRC "$TRACE" --bar-size "$BAR" \
	--log "$DIR/access.log" --report "$DIR/report.txt" "$@" \
	>/dev/null 2>"$DIR/boardx.err" &
while [ ! -S "$SOCK" ]; do
	kill -0 $! 2>/dev/null || { cat "$DIR/boardx.err" >&2; exit 1; }
	sleep 0.1
done

if [ "${PCIE:-0}" = 1 ]; then
	MACHINE=q35 BUS=-device\ pcie-root-port,id=rp0,chassis=1 AT=,bus=rp0
else
	MACHINE=pc BUS= AT=
fi
timeout "${TIMEOUT:-300}" $QEMU -L "$BIOS" -M $MACHINE -m 512 -nographic -vga none \
	-nic none -no-reboot -icount shift=0,sleep=off \
	-kernel "$GUEST/vmlinuz" -initrd "$GUEST/initrd.gz" \
	-append "console=ttyS0 panic=-1 loglevel=4 nokaslr page_alloc.shuffle=0 randomize_kstack_offset=off WAIT=${WAIT:-5} SCAN=${SCAN:-0}${MPC:+ MPC=$MPC}${IOC:+ IOC=$IOC}${VAR:+ VAR=$VAR}${JOIN:+ JOIN=$JOIN}${TX:+ TX=$TX}${GUEST_ENV:+ $GUEST_ENV}" \
	$BUS -device "bcm-board,socket=$SOCK,bar-size=$BAR,$DEVICE$AT" \
	>"$DIR/console.log" 2>&1 || true
wait
grep -q "== done" "$DIR/console.log"
