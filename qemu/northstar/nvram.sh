#!/bin/sh
# OUT/zImage.NAME: build.sh's Image with an nvram at ram_nvram_buf, where the
# kernel takes it before any flash, compressed by the tree's own zImage rule.
#
#   DDWRT=... nvram.sh OUT NAME NVRAM.txt [key=value ...]
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
: "${DDWRT:?the DD-WRT linux-4.4 tree}"
CROSS=${CROSS_COMPILE:-arm-linux-gnueabi-}
OUT=$1 NAME=$2 NV=$3
shift 3

python3 "$HERE/nvram-image.py" "$OUT/Image" "$OUT/System.map" \
	"$DDWRT/brcm/arm/shared/bcmutils.c" "$NV" "$OUT/Image.$NAME" "$@"
cp "$OUT/Image.$NAME" "$DDWRT/arch/arm/boot/Image"
make -C "$DDWRT" ARCH=arm CROSS_COMPILE="$CROSS" KBUILD_MODPOST_WARN=1 \
	zImage >/dev/null 2>&1
cp "$DDWRT/arch/arm/boot/zImage" "$OUT/zImage.$NAME"
echo "$OUT/zImage.$NAME"
