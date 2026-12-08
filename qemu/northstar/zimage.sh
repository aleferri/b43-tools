#!/bin/sh
# A zImage of IMAGE with build.sh's decompressor (OUT/zimage): IMAGE
# compressed as the tree's piggy.xzkern, at the lowest preset, linked as the
# tree links it. No tree, no make: a few seconds, and runs side by side.
#
#   zimage.sh OUT IMAGE ZIMAGE
set -eu
CROSS=${CROSS_COMPILE:-arm-linux-gnueabi-}
KIT=$(cd "$1/zimage" && pwd) IMAGE=$2 ZIMAGE=$3
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT

s=$(stat -c %s "$IMAGE")
{
	xz --check=crc32 --arm --lzma2=preset=0,pb=2,lp=2,lc=1 < "$IMAGE"
	printf "$(printf '\\%03o\\%03o\\%03o\\%03o' $((s & 255)) \
		$((s >> 8 & 255)) $((s >> 16 & 255)) $((s >> 24 & 255)))"
} > "$T/piggy"
printf '\t.section .piggydata,"a"\n\t.globl input_data\ninput_data:\n\t.incbin "%s"\n\t.globl input_data_end\ninput_data_end:\n' \
	"$T/piggy" > "$T/piggy.S"
${CROSS}as -EL -o "$T/piggy.o" "$T/piggy.S"
(cd "$KIT" && ${CROSS}ld $(sed "s|@PIGGY@|$T/piggy.o|" ld.args) -o "$T/vmlinux")
${CROSS}objcopy -O binary -R .comment -S "$T/vmlinux" "$ZIMAGE"
