#!/bin/sh
# build.sh BDMF OUT: rdpa_stub.ko from rdpa_stub.c, with bdmf's headers from
# BDMF (the ASUS 63138 GPL's bcmdrivers/opensource/char/bdmf/impl1).
# CC is an ARMv7 Linux C compiler (default: zig's, through python's ziglang).
set -e
BDMF=$1
OUT=$2
D=$(dirname "$0")
CC=${CC:-"python3 -m ziglang cc -target arm-linux-musleabi"}
$CC -mcpu=cortex_a9 -marm -O2 -ffreestanding -fno-pic -fno-common \
	-fno-unwind-tables -fno-asynchronous-unwind-tables -fno-builtin -g0 \
	-D__KERNEL__ -I"$D/include" -I"$BDMF/framework" -I"$BDMF/system" \
	-Wall -Wextra -Wno-unused-parameter -c -o "$OUT.o" "$D/rdpa_stub.c"
${LD:-arm-none-eabi-ld} -r -o "$OUT" "$OUT.o"
${OBJCOPY:-arm-none-eabi-objcopy} -R .ARM.exidx -R .rel.ARM.exidx -R .comment "$OUT"
rm -f "$OUT.o"
