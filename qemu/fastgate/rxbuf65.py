#!/usr/bin/env python3
"""
A receive buffer of the 4366c0's D11 core (rev 65), as hex for
msgbufhost.py's `rx FIFO HEX`: 48 bytes of RX header, the PLCP's 6 bytes,
the MPDU and its FCS (docs/b67-4366c0.md of b43-next, "Frames").

    rxbuf65.py probe|beacon|auth|assoc [KEY=HEX ...]

The frame is from AP 02:11:22:33:44:55 (SSID "vchip", channel 36) to the
dongle's address (--me). KEY=HEX sets a field of the header: phy0 (offset
4), rxs1 (16), rxs2 (18), tsf (20), chan (22), fill (every byte from 4 not
set otherwise), bN (byte N); by default PHY status 0 OFDM, status 2 0x0100,
byte 10 -40 dBm and the other bytes -100.
"""

import argparse
import struct
import zlib

AP = bytes.fromhex("021122334455")


def mgmt(subtype, da, body, seq=0x100):
    f = struct.pack("<HH6s6s6sH", subtype << 4, 0, da, AP, AP, seq << 4) + body
    return f + struct.pack("<I", zlib.crc32(f) & 0xFFFFFFFF)


def bss_body(ssid=b"vchip", chan=36):
    ies = bytes([0, len(ssid)]) + ssid
    ies += bytes([1, 8, 0x8C, 0x12, 0x98, 0x24, 0xB0, 0x48, 0x60, 0x6C])
    ies += bytes([3, 1, chan])
    return struct.pack("<QHH", 0x1234567, 100, 0x0001) + ies


def frame(kind, me):
    if kind == "probe":
        return mgmt(5, me, bss_body())
    if kind == "beacon":
        return mgmt(8, b"\xff" * 6, bss_body())
    if kind == "auth":
        return mgmt(11, me, struct.pack("<HHH", 0, 2, 0))
    rates = bytes([1, 8, 0x8C, 0x12, 0x98, 0x24, 0xB0, 0x48, 0x60, 0x6C])
    return mgmt(1, me, struct.pack("<HHH", 0x0001, 0, 0xC001) + rates)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("kind", choices=("probe", "beacon", "auth", "assoc"))
    ap.add_argument("fields", nargs="*", metavar="KEY=HEX")
    ap.add_argument("--me", default="a2578c418cba")
    ap.add_argument("--plcp", default="0b0f00000000", help="6 bytes, hex")
    args = ap.parse_args()
    kw = dict(f.split("=") for f in args.fields)
    f = frame(args.kind, bytes.fromhex(args.me))
    plcp = bytes.fromhex(args.plcp)
    h = bytearray([int(kw.get("fill", "9c"), 16)] * 48)
    if "fill" not in kw:
        h[10] = 0xD8
    struct.pack_into("<HHH", h, 0, len(plcp) + len(f), 0, int(kw.get("phy0", "1"), 16))
    struct.pack_into("<HHHH", h, 16, int(kw.get("rxs1", "0"), 16),
                     int(kw.get("rxs2", "100"), 16), int(kw.get("tsf", "1234"), 16),
                     int(kw.get("chan", "d024"), 16))
    for k, v in kw.items():
        if k.startswith("b") and k[1:].isdigit():
            h[int(k[1:])] = int(v, 16)
    print((bytes(h) + plcp + f).hex())


if __name__ == "__main__":
    main()
