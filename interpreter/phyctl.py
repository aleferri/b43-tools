#!/usr/bin/env python3
#
#   Copyright (C) 2026  b43-tools contributors
#
#   This program is free software; you can redistribute it and/or modify
#   it under the terms of the GNU General Public License version 2
#   as published by the Free Software Foundation.
#
#   This program is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty of
#   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#   GNU General Public License for more details.
"""The PHY control words a pre-AC ucode sends a frame with: SPR 0x86 (word 0)
and 0x8A (word 1), each write of them from the frame's start to its launch.

  tx   a frame the host queues (txe.py) in FIFO --fifo: b43-next's format 598
       TX header of a data frame at MCS --mcs, its words 0 and 1 given;
  ack  the ACK the ucode sends for a data frame it receives (rxe.py).

rxframe.setup()'s host side, then B43_SHM_SH_PHYTYPE (SHM word 0x29) as
--phy-type and the SHM words of --shm ADDR=VAL, word addresses. With --po N
the ACK's power offset: when the PSM reaches --po-pc, N goes into word 0x0A
of the rate block SPR --po-off points to.

The HT microcode (wl 6.30.223.271's ucode29_mimo) with the TX core table wl
writes on the R6400 v1:

    phyctl.py fw/b43 ucode29_mimo tx --word0 0x01c2 --word1 0x0002 \\
        --shm 0x374=0x0207 --shm 0x375=0x0207 --shm 0x376=0x0207 \\
        --shm 0x377=0x0307 --shm 0x378=0x0007
    phyctl.py fw/b43 ucode29_mimo ack --po 0x2a

    phyctl.py FWDIR UCODE tx|ack [--phy-type T] [--shm ADDR=VAL ...]
              [--word0 W --word1 W --mcs N --fifo F] [--po N]
              [--po-pc PC] [--po-off SPR] [--us U]
"""

import argparse
import struct

import rxe
import rxframe
import vchip

SPR_PHYCTL0, SPR_PHYCTL1 = 0x86, 0x8A
SHM_PHYTYPE = 0x29


def txhdr_598(word0, word1, mcs, flen, chan):
    """b43-next's format 598 TX header of an HT QoS data frame with an ACK,
    no protection: b43_generate_txhdr_fw4()'s fields the ucode reads."""
    h = bytearray(118)
    struct.pack_into("<IH", h, 0, 0x1 | 0x8, 0x0088)    # ACK, STMSDU
    struct.pack_into("<HHH", h, 8, word0, word1, word1)  # word 0, 1, 1 fallback
    h[18] = mcs
    h[21] = chan
    sig = bytes([mcs]) + struct.pack("<H", flen) + bytes([0x07, 0])
    h[54:59] = sig                                      # fallback PLCP
    struct.pack_into("<H", h, 78, 0x1001)               # cookie
    h[112:117] = sig                                    # PLCP
    return bytes(h)


def qos_data(flen):
    f = bytearray(flen)
    struct.pack_into("<HH", f, 0, 0x0088, 0)
    f[4:10] = rxframe.PEER
    f[10:16] = rxframe.ME
    f[16:22] = rxframe.ME
    return bytes(f)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    num = lambda x: int(x, 0)
    ap.add_argument("fwdir")
    ap.add_argument("ucode")
    ap.add_argument("what", choices=("tx", "ack"))
    ap.add_argument("--phy-type", type=num, default=7, help="SHM word 0x29 (7: HT)")
    ap.add_argument("--shm", action="append", default=[], metavar="ADDR=VAL")
    ap.add_argument("--word0", type=num, default=0x01c2)
    ap.add_argument("--word1", type=num, default=0x0002)
    ap.add_argument("--mcs", type=int, default=7)
    ap.add_argument("--fifo", type=int, default=1)
    ap.add_argument("--po", type=num)
    ap.add_argument("--po-pc", type=num, default=0x078D,
                    help="ucode29_mimo (832.127): the load of the rate block's word 0x0A")
    ap.add_argument("--po-off", type=num, default=0x62, help="the rate block's pointer, off2")
    ap.add_argument("--us", type=int, default=1500)
    args = ap.parse_args()

    chip, _ = rxframe.setup(args.fwdir, args.ucode)
    chip.m.shm[SHM_PHYTYPE] = args.phy_type
    for kv in args.shm:
        addr, val = (int(x, 0) for x in kv.split("="))
        chip.m.shm[addr] = val
    writes, launch, block = [], [], []

    class Rec(vchip.Recorder):
        def step(self, pc, ins, ext_flags):
            if pc == args.po_pc and not block:
                block.append(chip.m.spr.get(args.po_off, 0))
                if args.po is not None:
                    chip.m.shm[block[0] + 0x0A] = args.po

        def store(self, loc, old, new):
            if loc in (("spr", SPR_PHYCTL0), ("spr", SPR_PHYCTL1)):
                writes.append((chip.clock, chip.m.pc, loc[1], new))

        def tx_condition(self, sel):
            launch.append(chip.clock)

    chip.recorder, chip.recording = Rec(), True
    t0 = chip.clock
    if args.what == "tx":
        flen = 100
        chip.txe.tx_frame(args.fifo, txhdr_598(args.word0, args.word1, args.mcs,
                                               flen + 4, chip.m.shm[0x50])
                          + qos_data(flen))
    else:
        chip.rxe.rx_frame(rxe.RxFrame(rxframe.frame(0x0108, 40, rxframe.ME, True),
                                      ra_match=True, bss_match=True))
    chip.wait(args.us, 300000)

    us = lambda clock: (clock - t0) / chip.mhz
    end = launch[0] if launch else chip.clock
    if block:
        print(f"rate block {block[0]:#06x}, word 0x0A {chip.m.shm[block[0] + 0x0A]:#06x}")
    words = {SPR_PHYCTL0: None, SPR_PHYCTL1: None}
    for clock, pc, spr, val in writes:
        if clock > end:
            break
        print(f"  {us(clock):8.2f} us  pc {pc:#06x}  word {spr == SPR_PHYCTL1:d} = {val:#06x}")
        words[spr] = val
    if launch:
        fmt = lambda w: "-" if w is None else f"{w:#06x}"
        print(f"  {us(launch[0]):8.2f} us  TX condition: word 0 {fmt(words[SPR_PHYCTL0])}, "
              f"word 1 {fmt(words[SPR_PHYCTL1])}")
    else:
        print("  nothing sent")


if __name__ == "__main__":
    main()
