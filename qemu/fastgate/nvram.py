#!/usr/bin/env python3
"""The NAND's first block of a BCM63138 board with its NVRAM, for the boot
window at 0xffe00000 (kerSysEarlyFlashInit()):

    nvram.py OUT [--board-id ID] [--mac MAC]

The 63138's image starts at 64 KiB, after the PMC's, so with 128 KiB
blocks the NVRAM is at 0x10580. NVRAM_DATA version 6, 1 KiB, in the ARM's
byte order (bcm_hwdefs.h, INC_BTRM_BOOT off): the board id the boardparms are taken from, the PSI
size and number of MAC addresses, a base MAC address, the checksum as the
board driver writes it (crc32 from 0xffffffff, no final xor, over the data
with the checksum 0). The rest of the block is erased flash.
"""

import argparse
import struct
import zlib

BLOCK = 128 * 1024
NVRAM_DATA_OFFSET = 0x10000 + 0x580
NVRAM_LENGTH = 1024
VERSION = 6
OFF_BOARD_ID = 260
OFF_PSI_SIZE = 280
OFF_BASE_MAC = 288
OFF_CHECKSUM = 1020


def nvram(board_id, mac):
    nd = bytearray(NVRAM_LENGTH)
    struct.pack_into("<I", nd, 0, VERSION)
    nd[OFF_BOARD_ID:OFF_BOARD_ID + len(board_id)] = board_id.encode()
    struct.pack_into("<II", nd, OFF_PSI_SIZE, 48, 11)
    nd[OFF_BASE_MAC:OFF_BASE_MAC + 6] = bytes(int(b, 16) for b in mac.split(":"))
    struct.pack_into("<I", nd, OFF_CHECKSUM, zlib.crc32(nd) ^ 0xFFFFFFFF)
    return nd


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--board-id", default="963138REF_P502")
    ap.add_argument("--mac", default="02:00:00:63:13:80")
    a = ap.parse_args()
    img = bytearray(b"\xff" * BLOCK)
    img[NVRAM_DATA_OFFSET:NVRAM_DATA_OFFSET + NVRAM_LENGTH] = nvram(a.board_id, a.mac)
    open(a.out, "wb").write(img)


main()
