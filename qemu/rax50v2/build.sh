#!/bin/sh
# The RAX50v2 guest for pmap.py --rax50v2 (rax50v2.md), into OUT:
#
#   build.sh KBUILD WLSHIM_KO NVRAM OUT
#
# KBUILD the kernel's build directory (O=) of the RAX50v2 project's
# kernel (github.com/negrusti/RAX50v2, kernel/, its rax50v2_defconfig with
# CONFIG_CMDLINE_FORCE off), with zImage and the modules built; WLSHIM_KO
# its wlshim.ko built against it; NVRAM the stock firmware's
# /etc/wlan/nvram/RAX50v2.nvm. OUT gets zImage, rax50v2.dtb (the board's,
# without the devices the bcm63178 machine lacks), init (init.c), the
# modules and their order in modules, and RAX50v2.nvm.
set -e
here=$(cd "$(dirname "$0")" && pwd)
kb=$1 wlshim=$2 nvram=$3 out=$4
cc=${CROSS_COMPILE:-arm-linux-gnueabihf-}gcc
mkdir -p "$out"
cp "$kb/arch/arm/boot/zImage" "$out/"
dtb="$out/rax50v2.dtb"
cp "$kb/arch/arm/boot/dts/broadcom/bcm6750-netgear-rax50v2.dtb" "$dtb"
for n in /bus@ff800000/nand-controller@1800 /bus@ff800000/led-controller@3000 \
	 /bus@ff800000/watchdog@480 /bus@ff800000/spi@1000 /bus@ff800000/rng@b80 \
	 /bus@ff800000/dma-controller@11000 /keys /bus@8000c000 /pcie@80040000 \
	 /bus@80400000; do
	fdtput -t s "$dtb" "$n" status disabled
done
$cc -static -Os -Wall -o "$out/init" "$here/init.c"
cp "$kb/net/rfkill/rfkill.ko" "$kb/net/wireless/cfg80211.ko" "$wlshim" "$out/"
cp "$nvram" "$out/RAX50v2.nvm"
printf '%s\n' rfkill.ko cfg80211.ko wlshim.ko > "$out/modules"
