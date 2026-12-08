#!/bin/sh
# init.c's run for each nvram variant, two at a time, stopped at the end of
# bss up (mark 7): OUT/NAME/events (wlops.py), OUT/NAME/access.log.gz.
#
#   QEMU=... variants.sh IMAGES NVRAM.txt MMIOTRACE OUT \
#       NAME[:key=value[,key=value...]] ...
#
# IMAGES is build.sh's directory. Each variant is NVRAM.txt with its
# key=value pairs and the board's own (VARS, default the R6400's
# boardrev/boardtype, a MAC, qemu_chanspec=6). Compare with wldiff.py.
# CHIP is boardd.py's --chip (default 4331); WLOPS wlops.py's options
# (--ac for the 4360's AC-PHY); DEVID, SUBSYS and REVISION go to run.sh.
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
IMAGES=$1 NV=$2 TRACE=$3 OUT=$4
shift 4
VARS=${VARS:-pci/1/1/macaddr=02:00:00:43:31:01 boardrev=0x1601 boardtype=0x0646 qemu_chanspec=6}
mkdir -p "$OUT"

for v in "$@"; do
	name=${v%%:*}; kv=${v#*:}; [ "$kv" = "$v" ] && kv=
	[ -f "$OUT/zImage.$name" ] && continue
	"$HERE/nvram.sh" "$IMAGES" "$name" "$NV" $VARS \
		$(echo "$kv" | tr ',' ' ') >/dev/null &&
		mv "$IMAGES/zImage.$name" "$OUT/zImage.$name"
done

run() {
	d=$OUT/$1
	[ -f "$d/events" ] && return
	rm -rf "$d"; mkdir -p "$d"
	( TIMEOUT=900 setsid "$HERE/run.sh" "$OUT/zImage.$1" "$d" "$TRACE" \
		--chip "${CHIP:-4331}" > "$d/run.out" 2>&1 ) &
	pid=$!
	while kill -0 $pid 2>/dev/null; do
		grep -q "^R32 3f1c" "$d/access.log" 2>/dev/null && break
		sleep 5
	done
	pkill -f "qemu-system-arm.*zImage.$1 " 2>/dev/null
	wait $pid 2>/dev/null
	python3 "$HERE/wlops.py" ${WLOPS:-} "$d/access.log" > "$d/events"
	gzip -f "$d/access.log"
}

while [ $# -gt 0 ]; do
	a=${1%%:*}; run "$a" & p1=$!
	if [ $# -gt 1 ]; then
		b=${2%%:*}; run "$b" & p2=$!; wait $p2; shift
	fi
	wait $p1; shift
done
