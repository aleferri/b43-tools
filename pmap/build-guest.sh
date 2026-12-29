#!/bin/sh
# Builds the guest pmap.py boots: Ubuntu noble's 6.8.0-151 kernel, and an
# initramfs with busybox, cfg80211 and the Broadcom STA driver (wl.ko, from
# broadcom-sta-dkms) that loads wl and brings its interface up, then with
# SCAN=1 on the kernel's command line asks it for a scan (wscan.c). IOC=C=V,...
# makes wl's ioctls C with the value V (wlioc.c), VAR=NAME=V,... sets its
# integer iovars (wlvar.c), JOIN=SSID has it join an
# open network (wljoin.c) and TX=DST,COUNT,LEN[,PRIO] queue UDP datagrams
# to the IPv4 address DST from 10.0.0.2 (wltx.c), in that order. Everything
# comes from archive.ubuntu.com; wl.ko is built against the kernel's
# headers with the host's gcc (CC, HOSTCC), the tools statically. With
# MPC=0 the guest turns wl's minimum power consumption off once it is up, so
# that the core stays up and wl's watchdog runs without an association.
#
#   build-guest.sh OUTDIR    -> OUTDIR/vmlinuz, OUTDIR/initrd.gz
#
# Needs curl, dpkg-deb (or ar + tar), zstd, cpio, gzip, make, gcc.
set -eu
OUT=$(mkdir -p "$1" && cd "$1" && pwd)
HERE=$(cd "$(dirname "$0")" && pwd)
KVER=6.8.0-151
MIRROR=http://archive.ubuntu.com/ubuntu
W=$(mktemp -d)
trap 'rm -rf "$W"' EXIT
cd "$W"

extract() {
	if command -v dpkg-deb >/dev/null; then
		dpkg-deb -x "$1" root
	else
		mkdir -p root x && (cd x && ar x "../$1" && tar xf data.tar* -C ../root)
		rm -rf x
	fi
}

for f in \
	pool/main/l/linux/linux-image-unsigned-${KVER}-generic_${KVER}.151_amd64.deb \
	pool/main/l/linux/linux-modules-extra-${KVER}-generic_${KVER}.151_amd64.deb \
	pool/main/l/linux/linux-headers-${KVER}_${KVER}.151_all.deb \
	pool/main/l/linux/linux-headers-${KVER}-generic_${KVER}.151_amd64.deb \
	pool/restricted/b/broadcom-sta/broadcom-sta-dkms_6.30.223.271-23ubuntu1_all.deb \
	pool/main/b/busybox/busybox-static_1.36.1-6ubuntu3.1_amd64.deb; do
	curl -sfO "$MIRROR/$f"
	extract "$(basename "$f")"
done

K=$W/root/usr/src/linux-headers-${KVER}-generic

cp -r root/usr/src/broadcom-sta-6.30.223.271 wl
# wl takes its private ioctl in ndo_do_ioctl, which kernels from 5.15 no
# longer call for SIOCDEVPRIVATE: wlvar's goes through ndo_siocdevprivate
sed -i 's/^\t\.ndo_do_ioctl = wl_ioctl$/&,\n\t.ndo_siocdevprivate = wl_siocdevprivate/' \
	wl/src/wl/sys/wl_linux.c
sed -i '/^static const struct net_device_ops wl_netdev_ops =/i\
static int wl_siocdevprivate(struct net_device *dev, struct ifreq *ifr,\
\t\t\t     void __user *data, int cmd)\
{\
\treturn wl_ioctl(dev, ifr, cmd);\
}\
' wl/src/wl/sys/wl_linux.c
# Ubuntu's headers name the kernel's compiler, gcc-13: the host's instead
make -C "$K" M="$W/wl" CC="${CC:-gcc}" HOSTCC="${HOSTCC:-${CC:-gcc}}" \
	-j"$(nproc)" >wl/build.log 2>&1 ||
	{ tail -30 wl/build.log; exit 1; }

I=$W/initrd
mkdir -p "$I/bin" "$I/proc" "$I/sys" "$I/dev" "$I/lib/modules"
cp "$(find root -name busybox -type f | head -1)" "$I/bin/busybox"
for a in sh mount insmod ip sleep cat echo poweroff ls dmesg; do
	ln -sf busybox "$I/bin/$a"
done
"${CC:-gcc}" -static -Os -o "$I/bin/wscan" "$HERE/wscan.c"
"${CC:-gcc}" -static -Os -o "$I/bin/wlvar" "$HERE/wlvar.c"
"${CC:-gcc}" -static -Os -o "$I/bin/wlioc" "$HERE/wlioc.c"
"${CC:-gcc}" -static -Os -o "$I/bin/wljoin" "$HERE/wljoin.c"
"${CC:-gcc}" -static -Os -o "$I/bin/wltx" "$HERE/wltx.c"
zstd -dqf "$(find root/lib/modules -name cfg80211.ko.zst)" -o "$I/lib/modules/cfg80211.ko"
cp wl/wl.ko "$I/lib/modules/"
cat >"$I/init" <<'EOF'
#!/bin/sh
mount -t proc proc /proc
mount -t sysfs sys /sys
mount -t devtmpfs dev /dev
echo "== insmod"
insmod /lib/modules/cfg80211.ko
insmod /lib/modules/wl.ko
echo "== links"; ls /sys/class/net
for n in /sys/class/net/*; do
	n=${n##*/}
	[ "$n" = lo ] && continue
	echo "== up $n"
	ip link set "$n" up
	[ -n "${MPC:-}" ] && wlvar "$n" mpc "$MPC"
	for c in $(echo "${IOC:-}" | tr , ' '); do
		wlioc "$n" "${c%%=*}" "${c#*=}"
	done
	for v in $(echo "${VAR:-}" | tr , ' '); do
		wlvar "$n" "${v%%=*}" "${v#*=}"
	done
	if [ "${SCAN:-0}" = 1 ]; then
		echo "== scan $n"
		wscan "$n"
	fi
	if [ -n "${JOIN:-}" ]; then
		echo "== join $n"
		wljoin "$n" "$JOIN"
	fi
	if [ -n "${TX:-}" ]; then
		echo "== tx $n"
		set -- $(echo "$TX" | tr , ' ')
		ip addr add 10.0.0.2/24 dev "$n"
		ip link set "$n" txqueuelen 10000
		wltx "$n" "$@"
	fi
done
sleep "${WAIT:-5}"
echo "== done"
dmesg | grep -iE "wl|broadcom|bcm" | tail -20
poweroff -f
EOF
chmod +x "$I/init"
(cd "$I" && find . | cpio -o -H newc 2>/dev/null | gzip -1) >"$OUT/initrd.gz"
cp root/boot/vmlinuz-${KVER}-generic "$OUT/vmlinuz"
echo "build-guest: $OUT/vmlinuz $OUT/initrd.gz"
