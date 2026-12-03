#!/bin/sh
# The guest for the bcm4708 board: DD-WRT's Northstar kernel with an
# initramfs of init.c and wl.ko built from the same tree, as OUT/Image.
#
#   DDWRT=.../src/linux/universal/linux-4.4 build.sh OUT
#
# The tree is configured with .config_northstar_smp; the initramfs is added
# to it (CONFIG_BLK_DEV_INITRD, CONFIG_INITRAMFS_SOURCE).
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
: "${DDWRT:?the DD-WRT linux-4.4 tree}"
CROSS=${CROSS_COMPILE:-arm-linux-gnueabi-}
OUT=$(mkdir -p "$1" && cd "$1" && pwd)
MK="make -C $DDWRT -j$(nproc) ARCH=arm CROSS_COMPILE=$CROSS KBUILD_MODPOST_WARN=1"

${CROSS}gcc -static -Os -Wall -o "$OUT/init" "$HERE/init.c"
${CROSS}strip "$OUT/init"
$MK M=drivers/net/wl modules >/dev/null
cat > "$OUT/initramfs.list" <<EOF
dir /dev 0755 0 0
nod /dev/console 0600 0 0 c 5 1
file /init $OUT/init 0755 0 0
dir /bin 0755 0 0
slink /bin/sh /init 0777 0 0
file /wl.ko $DDWRT/drivers/net/wl/wl.ko 0644 0 0
EOF
"$DDWRT/scripts/config" --file "$DDWRT/.config" --enable BLK_DEV_INITRD \
	--set-str INITRAMFS_SOURCE "$OUT/initramfs.list" \
	--set-val INITRAMFS_ROOT_UID 0 --set-val INITRAMFS_ROOT_GID 0
$MK olddefconfig >/dev/null
rm -f "$DDWRT/arch/arm/boot/Image"
$MK Image >/dev/null
cp "$DDWRT/arch/arm/boot/Image" "$OUT/Image"
cp "$DDWRT/System.map" "$OUT/System.map"
echo "$OUT/Image"
