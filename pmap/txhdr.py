#!/usr/bin/env python3
"""The TX headers in an access log (boardx.py's --log), one line per frame
handed to the DMA, in b43's format_598 (ucode 598 and later, pre-AC):

    txhdr.py ACCESS_LOG [FIFO]

The descriptor that starts a frame holds its header, then the 802.11
header when the driver gives both in one buffer (wl), or only the TX header
(b43, the frame in the next descriptor). Each line has the fields that
change with the MAC flags and the protection: MAC control, the copies of
the frame control, PHY control and its words, the rates, the extra frame
types, the RTS and fallback durations, the RTS's PLCP and frame, the main
PLCP and the start of the 802.11 header.
"""

import struct
import sys

FIELDS = (("mac_ctl", 0, "<I"), ("fctl", 4, "<H"), ("phy_ctl", 8, "<H"),
          ("pc1", 10, "<H"), ("pc1fb", 12, "<H"), ("pc1rts", 14, "<H"),
          ("pc1rtsfb", 16, "<H"), ("rate", 18, "B"), ("rate_rts", 19, "B"),
          ("xft", 20, "B"), ("rts_dur_fb", 52, "<H"), ("dur_fb", 60, "<H"),
          ("cookie", 76, "<H"))
RTS_PLCP, RTS_FRAME, PLCP, HDR = 88, 94, 112, 118


def main():
    path = sys.argv[1]
    fifo = sys.argv[2] if len(sys.argv) > 2 else None
    for line in open(path):
        if not line.startswith("DMA tx"):
            continue
        f = line.split()
        if fifo is not None and f[2] != fifo:
            continue
        b = bytes.fromhex(f[6])
        if len(b) < HDR or (len(b) >= HDR + 2 and b[4:6] != b[HDR:HDR + 2]):
            continue
        vals = " ".join(f"{n}={struct.unpack_from(t, b, o)[0]:#x}" for n, o, t in FIELDS)
        print(f"fifo {f[2]} idx {f[3]} {vals} rts={b[RTS_PLCP:RTS_FRAME].hex()}:"
              f"{b[RTS_FRAME:RTS_FRAME + 16].hex()} plcp={b[PLCP:HDR].hex()} "
              f"hdr={b[HDR:HDR + 26].hex()}")


main()
