#!/bin/sh
# The Linksys E1200's kernel, wl and a root filesystem for the bcm4704
# machine, from the E1200's GPL release (e1200_v1.0.04.001_us.tar.gz):
#
#   build.sh TARBALL OUT
#
# OUT/vmlinux, OUT/rootfs.gz and OUT/nvram.bin, for run.sh. The release's
# toolchains are i386 binaries that look for themselves in /opt/brcm: the
# links there are made (root), and they want libc6:i386, zlib1g:i386 and,
# for mksquashfs-lzma, libstdc++6:i386.
#
# The kernel is the release's configuration with a RAM disk and an initrd.
# drivers/net/hnd takes its file list and flags from wl/config/wl.mk, which
# the release leaves out: the one written here gives what
# broadcom-wl-5.100.104.2's gives for wlconfig_lx_shared. The root
# filesystem is squashfs (LZMA, the release's mksquashfs-lzma) in gzip: the
# kernel's initrd code finds squashfs only by the LZMA magic, which its
# squashfs does not mount, and its BLOCK_SIZE of 4 KiB keeps ext2, romfs and
# minix from the RAM disk. In it: busybox (the release's 0.60.0, static),
# wl_sta.o and wl_apsta.o without their debug sections, the wl utility,
# uClibc, and pmap's wltx.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
TAR=$1 OUT=$2
mkdir -p "$OUT"
OUT=$(cd "$OUT" && pwd)
R=e1200_v1.0.04.001_us
S=$OUT/src/$R
if [ ! -d "$S/release/src" ]; then
	mkdir -p "$OUT/src"
	tar xzf "$TAR" -C "$OUT/src" "$R/release/src" "$R/tools/brcm" 2>/dev/null ||
		[ -d "$S/release/src" ]
fi
B=$S/tools/brcm
# The toolchains' links come out of the tarball as files holding their target
for f in $(find "$B" -type f -size -200c); do
	t=$(cat "$f")
	case "$t" in /opt/brcm/*) rm "$f"; ln -s "$t" "$f" ;; esac
done
mkdir -p /opt/brcm
for t in hndtools-mipsel-linux-3.2.3 hndtools-mipsel-uclibc-3.2.3; do
	ln -sfn "$B/$t" "/opt/brcm/$t"
done
ln -sfn "$B/hndtools-mipsel-linux-3.2.3" /opt/brcm/hndtools-mipsel-linux
ln -sfn "$B/hndtools-mipsel-uclibc-3.2.3" /opt/brcm/hndtools-mipsel-uclibc
PATH=/opt/brcm/hndtools-mipsel-linux/bin:/opt/brcm/hndtools-mipsel-uclibc/bin:$PATH
export PATH

SRC=$S/release/src
cat > "$SRC/wl/config/wl.mk" <<'MK'
WLFILES := aiutils.c bcmotp.c bcmsrom.c bcmutils.c hnddma.c hndpmu.c \
	linux_osl.c nicpci.c sbutils.c siutils.c
WLFLAGS := -DBCMDBG_TRAP -DWLC_LOW -DWLC_HIGH -DBCMDMA32 -DBCMNVRAMR -DPHY_HAL
MK

K=$SRC/linux/linux
if [ ! -e "$K/vmlinux" ]; then
	sed -i -e 's/^# CONFIG_BLK_DEV_RAM is not set/CONFIG_BLK_DEV_RAM=y\nCONFIG_BLK_DEV_RAM_SIZE=32768/' \
	       -e 's/^# CONFIG_BLK_DEV_INITRD is not set/CONFIG_BLK_DEV_INITRD=y/' "$K/.config"
	(cd "$K" && yes "" | make oldconfig >/dev/null && make dep >/dev/null &&
	 make -j"$(nproc)" vmlinux >"$OUT/kernel.log" 2>&1)
fi
cp "$K/vmlinux" "$OUT/vmlinux"

# Next to the release's, as its Makefile wants ../../cy_conf.h
BB=$SRC/router/busybox-static
if [ ! -e "$BB/busybox" ]; then
	rm -rf "$BB"
	cp -a "$SRC/router/busybox" "$BB"
	rm -f "$BB/Config.h" "$BB/busybox"
	{
		echo '#define SAMBA_SUPPORT 1'	# its ash
		sed -e '/cy_conf.h/d' -e 's|^  #define BB_FEATURE_SH_IS_MSH|//&|' \
		    "$SRC/router/busybox/configs/router.h"
	} > "$BB/Config.h"
	for a in HEAD MKNOD MOUNT SED UMOUNT USLEEP WC; do
		sed -i "s|^//#define BB_$a\$|#define BB_$a|" "$BB/Config.h"
	done
	(cd "$BB" && make CROSS=mipsel-uclibc- CC=mipsel-uclibc-gcc AR=mipsel-uclibc-ar \
		LD=mipsel-uclibc-ld STRIPTOOL=mipsel-uclibc-strip DOSTATIC=true \
		LIBBB_LIB=libbb.a busybox >"$OUT/busybox.log" 2>&1)
fi

RT=$OUT/root
rm -rf "$RT"
mkdir -p "$RT/bin" "$RT/lib/modules" "$RT/proc" "$RT/tmp" "$RT/dev"
cp "$BB/busybox" "$RT/bin/"
for a in sh ls cat echo grep sed head wc mount umount mkdir mknod insmod rmmod \
	 lsmod dmesg ifconfig route ping sleep usleep ps kill; do
	ln -s busybox "$RT/bin/$a"
done
cp "$SRC/router/utils/wl" "$RT/bin/wl"
L=/opt/brcm/hndtools-mipsel-uclibc/lib
cp -L "$L/ld-uClibc.so.0" "$L/libc.so.0" "$RT/lib/"
for m in wl_sta wl_apsta; do
	mipsel-linux-strip -g -o "$RT/lib/modules/$m.o" "$SRC/wl/linux/$m.o"
done
mipsel-uclibc-gcc -static -Os -o "$RT/bin/wltx" "$HERE/../../pmap/wltx.c"
mipsel-uclibc-strip "$RT/bin/wltx"
cat > "$RT/init" <<'INIT'
#!/bin/sh
export PATH=/bin
mount -t proc proc /proc
mount -t ramfs ramfs /tmp
exec /bin/sh
INIT
chmod +x "$RT/init"
rm -f "$OUT/rootfs.sqfs"
"$K/scripts/squashfs/mksquashfs-lzma" "$RT" "$OUT/rootfs.sqfs" -noappend -le -all-root >/dev/null
gzip -9 -c "$OUT/rootfs.sqfs" > "$OUT/rootfs.gz"

python3 "$HERE/nvram.py" "$SRC/shared/bcmutils.c" "$OUT/nvram.bin"
ls -l "$OUT/vmlinux" "$OUT/rootfs.gz" "$OUT/nvram.bin"
