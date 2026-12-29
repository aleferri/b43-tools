#!/bin/sh
# Builds a guest for boot.sh (GUEST=) that runs b43-next as an AP: Ubuntu
# resolute's 7.0 kernel (b43-next follows the API from 6.18), b43-next from
# $B43_NEXT built against its headers (gcc-14 or newer: the kernel's flags),
# the firmware in $FW (b43/*.fw, b43-fwcutter's output, and b67/*.fw,
# b67-fwcutter's, where there is one), and the host's hostapd and iw with
# their libraries. The init loads b43-next, starts hostapd on wlan0 (SSID
# b43test, band HW_MODE, g by default, channel CHANNEL, HT40+ with HT40=1,
# the country COUNTRY if given, from the host's wireless-regdb), waits
# UPWAIT seconds, sets the TX rate mask RATES if given (iw's set bitrates,
# commas for spaces: ht-mcs-2.4,15,sgi-2.4) and minstrel_ht's FIXED_RATE
# (its rc_stats index: 215 HT40 short GI MCS15), takes IP (10.0.0.1/24)
# with a TCP sink on port 5001 (boardd.py --station-tcp), reads init.c's
# step mark MARK (boardd.py --station MARK), pings PEER if given, then WAIT
# seconds, and prints the station table. With ROLE=sta it joins b43test
# instead (iw connect), waits UPWAIT seconds and pings PEER (10.0.0.1 by
# default) from IP (10.0.0.2), then with TX=DST,COUNT,LEN[,PRIO] queues UDP
# datagrams to DST (wltx.c).
#
#   B43_NEXT=... FW=... build-guest-b43.sh OUTDIR    -> OUTDIR/vmlinuz, OUTDIR/initrd.gz
#
# Needs curl, dpkg-deb, zstd, cpio, gzip, make, gcc-14, hostapd, iw and wireless-regdb.
set -eu
OUT=$(mkdir -p "$1" && cd "$1" && pwd)
HERE=$(cd "$(dirname "$0")" && pwd)
: "${B43_NEXT:?the b43-next tree}" "${FW:?the firmware directory}"
KVER=7.0.0-48
MIRROR=http://archive.ubuntu.com/ubuntu
CC=${CC:-gcc-14}
W=$(mktemp -d)
trap 'rm -rf "$W"' EXIT
cd "$W"

for f in \
	linux-image-unsigned-${KVER}-generic_${KVER}.48_amd64.deb \
	linux-modules-${KVER}-generic_${KVER}.48_amd64.deb \
	linux-headers-${KVER}-generic_${KVER}.48_amd64.deb \
	linux-headers-${KVER}_${KVER}.48_all.deb; do
	curl -sfO "$MIRROR/pool/main/l/linux/$f"
	dpkg-deb -x "$f" root
done
curl -sfO "$MIRROR/pool/main/b/busybox/busybox-static_1.36.1-6ubuntu3.1_amd64.deb"
dpkg-deb -x busybox-static_1.36.1-6ubuntu3.1_amd64.deb root

K=$W/root/usr/src/linux-headers-${KVER}-generic
make -C "$B43_NEXT" KSRC="$K" BUILD="$W/b43" B43_NEXT_DEBUG=${B43_NEXT_DEBUG:-y} \
	CC="$CC" HOSTCC="$CC" -j"$(nproc)" >b43.log 2>&1 || { tail -30 b43.log; exit 1; }

I=$W/initrd
mkdir -p "$I/bin" "$I/proc" "$I/sys" "$I/dev" "$I/run" "$I/etc" "$I/lib/modules" \
	"$I/lib/firmware/b43" "$I/lib/firmware/b67"
cp root/usr/bin/busybox "$I/bin/"
for a in sh mount insmod ip sleep cat echo poweroff ls dmesg nc ping; do
	ln -sf busybox "$I/bin/$a"
done
"$CC" -static -Os -o "$I/bin/mark" "$HERE/mark.c"
"$CC" -static -Os -o "$I/bin/wltx" "$HERE/wltx.c"
M=root/usr/lib/modules/${KVER}-generic/kernel
for m in net/wireless/cfg80211 lib/crypto/libarc4 net/mac80211/mac80211; do
	zstd -dqf "$M/$m.ko.zst" -o "$I/lib/modules/${m##*/}.ko"
done
cp "$W/b43/b43-next.ko" "$I/lib/modules/"
strip --strip-debug "$I"/lib/modules/*.ko
cp "$FW"/b43/*.fw "$I/lib/firmware/b43/"
[ ! -d "$FW/b67" ] || cp "$FW"/b67/*.fw "$I/lib/firmware/b67/"
cp /lib/firmware/regulatory.db /lib/firmware/regulatory.db.p7s "$I/lib/firmware/"
for b in $(command -v hostapd) $(command -v iw); do
	cp "$b" "$I/bin/"
	for l in $(ldd "$b" | grep -o '/[^ ]*'); do
		mkdir -p "$I$(dirname "$l")"
		cp -L "$l" "$I$l"
	done
done
cat >"$I/init" <<'EOI'
#!/bin/sh
mount -t proc proc /proc
mount -t sysfs sys /sys
mount -t devtmpfs dev /dev
echo "== insmod"
insmod /lib/modules/cfg80211.ko
insmod /lib/modules/libarc4.ko
insmod /lib/modules/mac80211.ko
insmod /lib/modules/b43-next.ko verbose=${B43V:-3}
for i in 1 2 3 4 5 6 7 8 9 10; do
	[ -e /sys/class/net/wlan0 ] && break
	sleep 1
done
for r in /sys/bus/pci/devices/*/resource0; do
	[ "$(cat "${r%/resource0}/vendor")" = 0x14e4 ] && BAR=$r && break
done
[ -z "${COUNTRY:-}" ] || iw reg set "$COUNTRY"
if [ -e /sys/class/net/wlan0 ] && [ "${ROLE:-ap}" = sta ]; then
	ip link set wlan0 address "${MAC:-02:00:00:43:21:02}"
	ip link set wlan0 up
	echo "== connect"
	iw dev wlan0 connect b43test
	sleep "${UPWAIT:-25}"
	iw dev wlan0 link
	ip addr add "${IP:-10.0.0.2}/24" dev wlan0
	ping -c "${PINGS:-5}" "${PEER:-10.0.0.1}"
	if [ -n "${TX:-}" ]; then
		echo "== tx"
		set -- $(echo "$TX" | tr , ' ')
		wltx wlan0 "$@"
	fi
elif [ -e /sys/class/net/wlan0 ]; then
	ip link set wlan0 address "${MAC:-02:00:00:43:21:01}"
	cat >/etc/hostapd.conf <<EOC
interface=wlan0
driver=nl80211
ssid=b43test
hw_mode=${HW_MODE:-g}
$([ -n "${COUNTRY:-}" ] && echo "country_code=$COUNTRY")
channel=${CHANNEL:-5}
ieee80211n=1
ht_capab=$([ "${HT40:-1}" = 1 ] && echo "[HT40+]")[SHORT-GI-20][SHORT-GI-40]
wmm_enabled=1
EOC
	echo "== hostapd"
	hostapd -t /etc/hostapd.conf >/dev/console 2>&1 &
	sleep "${UPWAIT:-25}"
	[ -n "$RATES" ] && iw dev wlan0 set bitrates ${RATES//,/ }
	if [ -n "$FIXED_RATE" ]; then
		mount -t debugfs none /sys/kernel/debug
		echo "$FIXED_RATE" >/sys/kernel/debug/ieee80211/phy0/rc/fixed_rate_idx
	fi
	ip addr add "${IP:-10.0.0.1}/24" dev wlan0
	(while :; do nc -l -p 5001 >/dev/null; done) &
	mark "$BAR" "${MARK:-7}"
	[ -z "${PEER:-}" ] || ping -c "${PINGS:-5}" "$PEER"
fi
sleep "${WAIT:-5}"
echo "== done"
iw dev wlan0 station dump
dmesg | grep -iE "b43|b67|bcma" | tail -60
poweroff -f
EOI
chmod +x "$I/init"
(cd "$I" && find . | cpio -o -H newc 2>/dev/null | gzip -1) >"$OUT/initrd.gz"
cp root/boot/vmlinuz-${KVER}-generic "$OUT/vmlinuz"
echo "build-guest-b43: $OUT/vmlinuz $OUT/initrd.gz"
