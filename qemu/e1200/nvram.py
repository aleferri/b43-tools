#!/usr/bin/env python3
"""The E1200 kernel's NVRAM for the bcm4704 machine: the 64 KiB at the top
of its RAM, where prom_init() takes it from as the CFE leaves it.

    nvram.py BCMUTILS_C OUT [KEY=VALUE ...]

The header is bcmnvram.h's, its CRC bcmutils.c's crc8_table over the
header's last 11 bytes and the data. kernel_args roots the kernel on the
initrd; the arguments add or replace keys.
"""

import re
import struct
import sys

NVRAM_MAGIC = 0x48534C46
NVRAM_VERSION = 1
NVRAM_SPACE = 0x10000
HEADER = 20
DEFAULTS = {
    "boardtype": "0x0472",
    "boardnum": "1",
    "boardrev": "0x10",
    "boardflags": "0",
    "kernel_args": "root=/dev/ram0 ramdisk_size=32768 ramdisk_blocksize=4096 "
                   "console=ttyS0,115200 init=/init",
}


def crc8_table(path):
    body = re.search(r"crc8_table\[256\]\s*=\s*\{(.*?)\};", open(path).read(), re.S).group(1)
    table = [int(x, 16) for x in re.findall(r"0x[0-9A-Fa-f]{2}", body)]
    assert len(table) == 256
    return table


def crc8(table, data, crc=0xFF):
    for b in data:
        crc = table[(crc ^ b) & 0xFF]
    return crc


def main():
    bcmutils, out, *extra = sys.argv[1:]
    pairs = dict(DEFAULTS)
    for kv in extra:
        k, v = kv.split("=", 1)
        pairs[k] = v
    table = crc8_table(bcmutils)
    data = b"".join(f"{k}={v}".encode() + b"\0" for k, v in pairs.items()) + b"\0"
    data += b"\0" * (-(HEADER + len(data)) % 4)
    ver_init = NVRAM_VERSION << 8
    crc = crc8(table, data, crc8(table, struct.pack("<III", ver_init, 0, 0)[1:]))
    blob = struct.pack("<IIIII", NVRAM_MAGIC, HEADER + len(data), ver_init | crc, 0, 0) + data
    assert len(blob) <= NVRAM_SPACE
    open(out, "wb").write(blob.ljust(NVRAM_SPACE, b"\0"))


main()
