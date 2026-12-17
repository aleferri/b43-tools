#!/usr/bin/env python3
"""
The 4366c0 dongle's RTE console through its RAM file (bcm-dongle's
memory-backend-file, share=on), as dhd's console reads and writes it.

    dongle-cons.py RAM log            the console's log
    dongle-cons.py RAM send 'wl up'   a command into its input buffer, with
                                      H2D_HOST_CONS_INT and doorbell 0
                                      (dongled.py --ring's ring, next to RAM)
    dongle-cons.py RAM shared         pciedev_shared's words

RAM is the file of the dongle's RAM from 0x200000. pciedev_shared's address
is in the last word of the RAM the firmware has (RAMSIZE); its console_addr
(word 5) is the hnd_cons_t: vcons_in, vcons_out, the log (buf, buf_size,
idx, out_idx), cbuf_idx, cbuf.
"""

import mmap
import os
import struct
import sys
import time

BASE = 0x200000
RAMSIZE = 0x240000	# rtecdc.bin's, as dhd adjusts it
CBUF = 28
CBUF_LEN = 128
H2D_MB_DATA = 0x28	# pciedev_shared's h2d_mb_data_ptr
H2D_HOST_CONS_INT = 0x80000000


class Ram:
    def __init__(self, path):
        self.f = open(path, "r+b")
        self.m = mmap.mmap(self.f.fileno(), 0)

    def ok(self, a):
        return BASE <= a < BASE + len(self.m)

    def r32(self, a):
        return struct.unpack_from("<I", self.m, a - BASE)[0]

    def w32(self, a, v):
        struct.pack_into("<I", self.m, a - BASE, v)

    def read(self, a, n):
        return bytes(self.m[a - BASE:a - BASE + n])

    def write(self, a, data):
        self.m[a - BASE:a - BASE + len(data)] = data

    def shared(self):
        a = self.r32(BASE + RAMSIZE - 4)
        return a if self.ok(a) else None

    def console(self):
        sh = self.shared()
        if sh is None:
            return None
        c = self.r32(sh + 0x14)
        return c if self.ok(c) else None


def log(ram):
    c = ram.console()
    if c is None:
        sys.exit("no console yet")
    buf, size, idx = ram.r32(c + 8), ram.r32(c + 12), ram.r32(c + 16)
    data = ram.read(buf, size)
    text = data[idx:] + data[:idx]
    sys.stdout.write(text.replace(b"\0", b"").decode("latin-1"))


def send(ram, cmd):
    c = ram.console()
    if c is None:
        sys.exit("no console yet")
    msg = cmd.encode() + b"\0"
    if len(msg) > CBUF_LEN:
        sys.exit("command too long")
    ram.write(c + CBUF, msg)
    ram.w32(c + 0, len(cmd))
    mb = ram.r32(ram.shared() + H2D_MB_DATA)
    ram.w32(mb, ram.r32(mb) | H2D_HOST_CONS_INT)
    with open(os.path.join(os.path.dirname(os.path.abspath(sys.argv[1])),
                           "ring"), "w") as f:
        pass
    for _ in range(100):
        if ram.r32(c + 0) == 0:
            print("taken")
            return
        time.sleep(0.1)
    print("vcons_in still set")


def shared(ram):
    sh = ram.shared()
    if sh is None:
        sys.exit("pciedev_shared not written yet")
    words = struct.unpack_from("<24I", ram.read(sh, 96))
    print(f"pciedev_shared at {sh:#x}")
    for i, w in enumerate(words):
        print(f"  +{i * 4:#04x} {w:#010x}")


def main():
    ram = Ram(sys.argv[1])
    what = sys.argv[2]
    if what == "log":
        log(ram)
    elif what == "send":
        send(ram, sys.argv[3])
    elif what == "shared":
        shared(ram)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
