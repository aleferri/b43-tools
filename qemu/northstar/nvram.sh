#!/bin/sh
# OUT/zImage.NAME: build.sh's Image with an nvram at ram_nvram_buf, where the
# kernel takes it before any flash, compressed by zimage.sh.
#
#   nvram.sh OUT NAME NVRAM.txt [key=value ...]
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
OUT=$1 NAME=$2 NV=$3
shift 3

python3 "$HERE/nvram-image.py" "$OUT/Image" "$OUT/System.map" \
	"$OUT/bcmutils.c" "$NV" "$OUT/Image.$NAME" "$@"
"$HERE/zimage.sh" "$OUT" "$OUT/Image.$NAME" "$OUT/zImage.$NAME"
echo "$OUT/zImage.$NAME"
