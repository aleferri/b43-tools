#!/bin/sh
# The firmware a QEMU built without its own (--disable-install-blobs) needs
# to boot pmap.py's guest, from Ubuntu noble's seabios and qemu-system-data:
#
#   fetch-firmware.sh OUTDIR FILE...    -> OUTDIR/FILE...
#
# FILE is bios-256k.bin, linuxboot_dma.bin or kvmvapic.bin. Needs curl,
# zcat, dpkg-deb (or ar and tar) and zstd.
set -eu
OUT=$(mkdir -p "$1" && cd "$1" && pwd)
shift
MIRROR=http://archive.ubuntu.com/ubuntu
W=$(mktemp -d)
trap 'rm -rf "$W"' EXIT
cd "$W"

# The package's file in the newest of noble's indexes that has it
fetch() {
	for suite in noble-updates noble; do
		f=$(curl -sf "$MIRROR/dists/$suite/main/binary-amd64/Packages.gz" | zcat |
			awk -v p="$1" '$1 == "Package:" { x = $2 == p } x && $1 == "Filename:" { print $2; exit }')
		if [ -n "$f" ]; then
			curl -sfO "$MIRROR/$f"
			if command -v dpkg-deb >/dev/null; then
				dpkg-deb -x "$(basename "$f")" root
			else
				mkdir -p root x && (cd x && ar x "../$(basename "$f")" && tar xf data.tar* -C ../root)
				rm -rf x
			fi
			return
		fi
	done
	echo "fetch-firmware: no $1 in noble" >&2
	exit 1
}

fetch seabios
fetch qemu-system-data
for f in "$@"; do
	src=$(find root -name "$f" -type f | head -1)
	[ -n "$src" ] || { echo "fetch-firmware: no $f" >&2; exit 1; }
	rm -f "$OUT/$f"
	cp "$src" "$OUT/$f"
done
echo "fetch-firmware: $OUT"
