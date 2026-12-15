#!/usr/bin/env python3
"""A stripped BCA vmlinux as a uImage QEMU loads at 0x8000, the kernel's
physical start (PHYS_OFFSET 0, TEXT_OFFSET 0x8000), with ATAGs:

    uimage.py VMLINUX OUT

VMLINUX is an ELF or a bootfs vmlinux.lz: CFE's header (load address,
entry, length, "BRCM", 20 bytes) and the image LZMA-compressed.

QEMU loads a raw image at 0x10000 and an ELF as no Linux kernel; the
uImage's load address puts it where its head expects to run.
"""

import lzma
import struct
import sys
import time
import zlib

CFE_HEADER = 20

data = open(sys.argv[1], 'rb').read()
if data[12:16] == b'BRCM':
    img = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE).decompress(data[CFE_HEADER:])
else:
    phoff, = struct.unpack_from('<I', data, 0x1c)
    phnum, = struct.unpack_from('<H', data, 0x2c)
    for i in range(phnum):
        t, off, va, pa, fsz, msz = struct.unpack_from('<6I', data, phoff + i * 32)
        if t == 1:
            img = data[off:off + fsz]
            break
load = 0x8000
name = b'Linux 3.4.11-rt19 bcm63138'.ljust(32, b'\0')
hdr = struct.pack('>7I4B32s', 0x27051956, 0, int(time.time()), len(img), load, load,
                  zlib.crc32(img), 5, 2, 2, 0, name)
hdr = hdr[:4] + struct.pack('>I', zlib.crc32(hdr)) + hdr[8:]
open(sys.argv[2], 'wb').write(hdr + img)
