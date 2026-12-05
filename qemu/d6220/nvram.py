#!/usr/bin/env python3
"""The D6220's CFE ROM with the board's NVRAM at 0x580, as the NAND's first
block is at 0x18000000 for kerSysEarlyFlashInit():

    nvram.py cfe63268rom.bin OUT [--board-id ID] [--mac MAC]

NVRAM_DATA version 6, 1 KiB (bcm_hwdefs.h, INC_BTRM_BOOT off): the board
id the boardparms are taken from, the profile's PSI size and number of MAC
addresses, a base MAC address, the checksum as the board driver writes it
(crc32 from 0xffffffff, no final xor, over the data with the checksum 0).
"""

import argparse
import struct
import zlib

NVRAM_DATA_OFFSET = 0x580
NVRAM_LENGTH = 1024
VERSION = 6
OFF_BOARD_ID = 260
OFF_PSI_SIZE = 280
OFF_NUM_MACS = 284
OFF_BASE_MAC = 288
OFF_CHECKSUM = 1020


def nvram(board_id, mac):
    nd = bytearray(NVRAM_LENGTH)
    struct.pack_into(">I", nd, 0, VERSION)
    nd[OFF_BOARD_ID:OFF_BOARD_ID + len(board_id)] = board_id.encode()
    struct.pack_into(">II", nd, OFF_PSI_SIZE, 48, 11)
    nd[OFF_BASE_MAC:OFF_BASE_MAC + 6] = bytes(int(b, 16) for b in mac.split(":"))
    struct.pack_into(">I", nd, OFF_CHECKSUM, zlib.crc32(nd) ^ 0xFFFFFFFF)
    return nd


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cfe")
    ap.add_argument("out")
    ap.add_argument("--board-id", default="963168MBV17A302")
    ap.add_argument("--mac", default="02:00:00:63:26:80")
    a = ap.parse_args()
    img = bytearray(open(a.cfe, "rb").read())
    img[NVRAM_DATA_OFFSET:NVRAM_DATA_OFFSET + NVRAM_LENGTH] = nvram(a.board_id, a.mac)
    open(a.out, "wb").write(img)


main()
