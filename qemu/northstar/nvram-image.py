#!/usr/bin/env python3
"""Put an nvram into a DD-WRT Northstar kernel Image at ram_nvram_buf, where
the kernel looks for one before the flash, as the CFE leaves it.

    nvram-image.py Image System.map bcmutils.c nvram.txt out [key=value ...]

nvram.txt has key=value lines; the arguments add or replace keys. The CRC
table is bcmutils.c's crc8_table.
"""

import re
import struct
import sys

NVRAM_MAGIC = 0x48534C46
NVRAM_VERSION = 1
HEADER = 20


def crc8_table(path):
    src = open(path).read()
    body = re.search(r"crc8_table\[256\]\s*=\s*\{(.*?)\};", src, re.S).group(1)
    table = [int(x, 16) for x in re.findall(r"0x[0-9A-Fa-f]{2}", body)]
    assert len(table) == 256
    return table


def crc8(table, data, crc=0xFF):
    for b in data:
        crc = table[(crc ^ b) & 0xFF]
    return crc


def symbol(system_map, name):
    for line in open(system_map):
        f = line.split()
        if len(f) == 3 and f[2] == name:
            return int(f[0], 16)
    raise SystemExit(f"{name} not in {system_map}")


def nvram(table, pairs):
    data = b"".join(f"{k}={v}".encode() + b"\0" for k, v in pairs.items())
    data += b"\0"
    data += b"\0" * (-(HEADER + len(data)) % 4)
    length = HEADER + len(data)
    ver_init = NVRAM_VERSION << 8
    tail = struct.pack("<III", ver_init, 0, 0)[1:]
    crc = crc8(table, data, crc8(table, tail))
    return struct.pack("<IIIII", NVRAM_MAGIC, length, ver_init | crc, 0, 0) + data


def main():
    image, system_map, bcmutils, text, out, *extra = sys.argv[1:]
    pairs = {}
    for line in list(open(text)) + extra:
        line = line.strip()
        if "=" in line:
            k, v = line.split("=", 1)
            pairs[k] = v
    blob = nvram(crc8_table(bcmutils), pairs)
    off = symbol(system_map, "ram_nvram_buf") - symbol(system_map, "_text")
    img = bytearray(open(image, "rb").read())
    assert off + len(blob) <= len(img)
    img[off:off + len(blob)] = blob
    open(out, "wb").write(img)
    print(f"{len(pairs)} keys, {len(blob)} bytes at Image+{off:#x}")


main()
