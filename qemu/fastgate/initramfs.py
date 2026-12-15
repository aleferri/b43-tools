#!/usr/bin/env python3
"""The initramfs for the FASTGate's dhd on the bcm63138 board:

    initramfs.py ASUS FASTGATE OUT [--ko FILE]... [--init FILE] [--fastgate-bdmf]

ASUS is the VR9517UAC44-A-ASU target of the ASUS 63138 GPL (fs.install/
and modules/), for busybox, uClibc and the CMS libraries busybox links,
and bdmf.ko; FASTGATE the FASTGate's
WLAN tree (lib/modules, etc/wlan), for the rest of dhd's chain and the
dongle's firmware. The FASTGate's bdmf.ko wants kmap_atomic, which the
ASUS kernel (no HIGHMEM) does not export; the ASUS one exports the same.
--fastgate-bdmf takes the FASTGate's, for the FASTGate's own kernel.

--ko puts a module of the chain in place of its own, wfd.ko from
wfd-stub.S: the FASTGate's needs the Runner. rdpa_stub.ko (rdpa-stub/),
the Runner's CPU port and dhd_helper, is not the FASTGate's: the chain has
it only from --ko.

/init mounts proc, sys and a tmpfs /dev, loads the chain (bdmf, rdpa_gpl,
rdpa_stub, wfd, wlcsm, wlemf, dhd) and starts a shell on the console;
--init gives another /init. dhd has the FASTGate's arguments
(etc/init.d/bcm-base-drivers.sh): it looks for its dongle's firmware at
firmware_path, then /4366, the chip's revision and /rtecdc.bin.
"""

import argparse
import gzip
import io
import os
import stat

MODVER = "lib/modules/3.4.11-rt19"
LIBS = ["ld-uClibc.so.0", "libc.so.0", "libgcc_s.so.1", "libdl.so.0",
        "libm.so.0", "libpthread.so.0", "librt.so.0", "libcrypt.so.0",
        "libutil.so.0", "public/libbcm_crc.so", "public/libbcm_flashutil.so",
        "public/libcms_boardctl.so", "public/libcms_msg.so",
        "public/libcms_util.so"]
CHAIN = ["bdmf", "rdpa_gpl", "rdpa_stub", "wfd", "wlcsm", "wlemf", "dhd"]
OWN = {"rdpa_stub"}
ARGS = {"dhd": "firmware_path=/etc/wlan/dhd mfg_firmware_path=/etc/wlan/dhd/mfg "
               "dhd_dpc_prio=5 iface_name=wl dhd_console_ms=0"}
# The ASUS busybox (1.17.2) has no --install
APPLETS = ["ash", "cat", "chmod", "cp", "dd", "dmesg", "echo", "grep",
           "insmod", "kill", "ln", "ls", "mkdir", "mknod", "mount", "ps",
           "rm", "rmmod", "sleep", "test", "umount", "zcat"]

INIT = """#!/bin/sh
mount -t proc proc /proc
mount -t sysfs sys /sys
mount -t tmpfs dev /dev
mknod /dev/console c 5 1
mknod /dev/null c 1 3
mknod /dev/mem c 1 1
for m in %s; do
	test -f /%s/extra/$m.ko || continue
	case $m in
%s
	*) args= ;;
	esac
	echo "init: insmod $m $args"
	insmod /%s/extra/$m.ko $args
done
exec sh </dev/console >/dev/console 2>&1
""" % (" ".join(CHAIN), MODVER,
       "\n".join("\t%s) args=\"%s\" ;;" % kv for kv in ARGS.items()), MODVER)


class Cpio:
    def __init__(self):
        self.out = io.BytesIO()
        self.ino = 1

    def add(self, name, mode, data=b"", rdev=(0, 0)):
        name = name.encode() + b"\0"
        hdr = "070701" + "".join("%08x" % v for v in (
            self.ino, mode, 0, 0, 1, 0, len(data), 0, 0, rdev[0], rdev[1],
            len(name), 0))
        self.ino += 1
        self.out.write(hdr.encode() + name)
        self.out.write(b"\0" * (-(110 + len(name)) % 4))
        self.out.write(data)
        self.out.write(b"\0" * (-len(data) % 4))

    def dir(self, name):
        self.add(name, stat.S_IFDIR | 0o755)

    def file(self, name, data, mode=0o644):
        self.add(name, stat.S_IFREG | mode, data)

    def link(self, name, target):
        self.add(name, stat.S_IFLNK | 0o777, target.encode())

    def close(self):
        self.add("TRAILER!!!", 0)
        return self.out.getvalue()


def read(path):
    with open(path, "rb") as f:
        return f.read()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("asus")
    ap.add_argument("fastgate")
    ap.add_argument("out")
    ap.add_argument("--ko", action="append", default=[])
    ap.add_argument("--init")
    ap.add_argument("--fastgate-bdmf", action="store_true",
                    help="the FASTGate's bdmf.ko, for its own kernel")
    a = ap.parse_args()

    c = Cpio()
    for d in ["bin", "sbin", "lib", "proc", "sys", "dev", "tmp", "etc",
              "usr", "usr/bin", "usr/sbin", "lib/modules", MODVER,
              MODVER + "/extra", "etc/wlan"]:
        c.dir(d)
    c.add("dev/console", stat.S_IFCHR | 0o600, rdev=(5, 1))
    fs = os.path.join(a.asus, "fs.install")
    c.file("bin/busybox", read(os.path.join(fs, "bin/busybox")), 0o755)
    for applet in ["sh"] + APPLETS:
        c.link("bin/" + applet, "busybox")
    for lib in LIBS:
        c.file("lib/" + os.path.basename(lib), read(os.path.join(fs, "lib", lib)),
               0o755)
    ko = {os.path.basename(k)[:-3]: k for k in a.ko}
    for m in CHAIN:
        if m in OWN and m not in ko:
            continue
        src = os.path.join(a.fastgate, MODVER, "extra", m + ".ko")
        if m == "bdmf" and not a.fastgate_bdmf:
            src = os.path.join(a.asus, "modules", MODVER, "extra", m + ".ko")
        src = ko.get(m, src)
        c.file("%s/extra/%s.ko" % (MODVER, m), read(src))
    wlan = os.path.join(a.fastgate, "etc/wlan")
    for root, dirs, files in sorted(os.walk(wlan)):
        rel = os.path.relpath(root, a.fastgate)
        for d in sorted(dirs):
            c.dir(os.path.join(rel, d))
        for f in sorted(files):
            c.file(os.path.join(rel, f), read(os.path.join(root, f)))
    init = read(a.init) if a.init else INIT.encode()
    c.file("init", init, 0o755)
    with gzip.open(a.out, "wb", compresslevel=6) as f:
        f.write(c.close())


main()
