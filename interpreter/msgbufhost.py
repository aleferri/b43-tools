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
"""A PCIe FullMAC chip's host, as brcmfmac's msgbuf drives it (pcie.c,
msgbuf.c): the five common rings in host memory (m2m.HostMemory), their
indices in the chip's RAM where pciedev_shared's ring_info puts them, 16
bits each, and the doorbell: the PCIe2 core's intstatus bit 16, which the
43664's firmware answers by fetching the rings (bit 8 is the mailbox's).

Once the firmware has written pciedev_shared's address in its RAM's last
word, the host sets the rings, posts eight ioctl response and eight event
buffers and RX_BUFS receive buffers, and takes the commands of the file
CMDS, a line each, removing it, one command waiting on the one before:

    ioctl CMD [HEX]             WLC ioctl CMD (decimal), HEX the input
    get NAME [LEN]              iovar get (WLC_GET_VAR), LEN bytes back
    set NAME [HEX]              iovar set (WLC_SET_VAR)
    rx FIFO HEX                 bytes into the D11's receive FIFO (d11dma65),
                                once it has a buffer posted
    rxring FIFO                 the receive buffers that FIFO has posted
    txs W0,W1,...,W7            a TX status, its eight words in hex
    wait MS                     nothing for MS of the chip's time
    waittx N                    nothing until N more frames were sent

Every completion, event and received frame goes to the log.
"""

import os
import struct

BASE, RAMSIZE = 0x200000, 0x240000
H2DC, H2DR, D2HC, D2HT, D2HR = range(5)
RINGS = [(64, 40), (512, 32), (64, 24), (1024, 16), (512, 32)]
RING_BASE = 0x10000000
IOCTL_BUF = 0x11000000
RESP_BUF, EVENT_BUF, RX_BUF = 0x11100000, 0x11200000, 0x12000000
BUF_SIZE, RX_BUF_SIZE = 0x2000, 0x800
RESP_BUFS = EVENT_BUFS = 8
RX_BUFS = 32
DOORBELL = 0x10000
POST_DELAY_US = 50000

IOCTLPTR_REQ, IOCTLPTR_REQ_ACK, IOCTLRESP_BUF_POST, IOCTL_CMPLT = 0x9, 0xA, 0xB, 0xC
EVENT_BUF_POST, WL_EVENT, TX_STATUS, RXBUF_POST, RX_CMPLT = 0xD, 0xE, 0x10, 0x11, 0x12
GEN_STATUS, RING_STATUS = 0x1, 0x2
IOCTL_REQ_PKTID = 0xFFFE
WLC_GET_VAR, WLC_SET_VAR = 262, 263


class Host:
    def __init__(self, chip, hostmem, cmds, log, doorbell, d11=None):
        self.chip, self.mem = chip, hostmem
        self.cmds, self.log = cmds, log
        self.doorbell = doorbell
        self.d11 = d11
        self.shared = None
        self.w = [0] * 5
        self.r = [0] * 5
        self.busy = None
        self.trans = 0
        self.us = 0
        self.wait_until = 0
        self.pktid = 0x100
        self.tx_mark = None

    def r32(self, a):
        return struct.unpack("<I", self.chip.read(a, 4))[0]

    def r16(self, a):
        return struct.unpack("<H", self.chip.read(a, 2))[0]

    def w16(self, a, v):
        self.chip.write_rom(a, struct.pack("<H", v))

    def say(self, text):
        self.log.write(f"{self.us / 1e6:10.6f} {text}\n")
        self.log.flush()

    def start(self, sh):
        self.shared = sh
        ri = self.r32(sh + 0x30)
        self.ringmem = self.r32(ri)
        self.h2d_w, self.h2d_r, self.d2h_w, self.d2h_r = (self.r32(ri + 4 * i) for i in range(1, 5))
        for i, (n, size) in enumerate(RINGS):
            self.chip.write_rom(self.ringmem + 16 * i,
                                struct.pack("<HHHHQ", i, 0, n, size, RING_BASE + i * 0x100000))
        self.say(f"shared {sh:#x} ringmem {self.ringmem:#x} flags {self.r32(sh):#x}")
        self.doorbell(DOORBELL)
        self.wait_until = self.us + POST_DELAY_US
        self.posted = False

    def post_buffers(self):
        self.posted = True
        for i in range(RESP_BUFS):
            self.post(H2DC, struct.pack("<BBBBIH6xQ16x", IOCTLRESP_BUF_POST, 0, 0, 0, i,
                                        BUF_SIZE, RESP_BUF + i * BUF_SIZE))
        for i in range(EVENT_BUFS):
            self.post(H2DC, struct.pack("<BBBBIH6xQ16x", EVENT_BUF_POST, 0, 0, 0, 0x80 + i,
                                        BUF_SIZE, EVENT_BUF + i * BUF_SIZE))
        for i in range(RX_BUFS):
            self.post(H2DR, struct.pack("<BBBBIHHIQQ", RXBUF_POST, 0, 0, 0, 0x400 + i,
                                        0, RX_BUF_SIZE, 0, 0, RX_BUF + i * RX_BUF_SIZE))
        self.doorbell(DOORBELL)

    def post(self, ring, item, ring_now=False):
        n, size = RINGS[ring]
        self.mem.write(RING_BASE + ring * 0x100000 + self.w[ring] * size, item.ljust(size, b"\0"))
        self.w[ring] = (self.w[ring] + 1) % n
        self.w16(self.h2d_w + 2 * ring, self.w[ring])
        if ring_now:
            self.doorbell(DOORBELL)

    def ioctl(self, cmd, data, outlen):
        self.trans = (self.trans + 1) & 0xFFFF
        self.mem.write(IOCTL_BUF, data.ljust(max(outlen, len(data)), b"\0"))
        self.post(H2DC, struct.pack("<BBBBIIHHH6xQ8x", IOCTLPTR_REQ, 0, 0, 0, IOCTL_REQ_PKTID,
                                    cmd, self.trans, len(data), max(outlen, len(data)),
                                    IOCTL_BUF), True)
        self.busy = ("ioctl", cmd)
        self.say(f"ioctl {cmd} in {data[:64].hex()} out {outlen}")

    def tick(self, us):
        self.us += us
        if self.shared is None:
            sh = self.r32(BASE + RAMSIZE - 4)
            if BASE <= sh < BASE + RAMSIZE:
                self.start(sh)
            return
        if self.us < self.wait_until:
            return
        if not self.posted:
            self.post_buffers()
            return
        self.completions()
        if not self.busy:
            self.command()

    def completions(self):
        for ring in (D2HC, D2HT, D2HR):
            idx = ring - D2HC
            w = self.r16(self.d2h_w + 2 * idx)
            n, size = RINGS[ring]
            while self.r[ring] != w:
                item = self.mem.read(RING_BASE + ring * 0x100000 + self.r[ring] * size, size)
                self.r[ring] = (self.r[ring] + 1) % n
                self.item(ring, item)
            self.w16(self.d2h_r + 2 * idx, self.r[ring])

    def item(self, ring, item):
        mtype, ifidx, _flags, _r, reqid = struct.unpack_from("<BBBBI", item)
        status, flowid = struct.unpack_from("<HH", item, 8)
        if mtype == IOCTL_CMPLT:
            resp_len, trans, cmd = struct.unpack_from("<HHI", item, 12)
            data = self.mem.read(RESP_BUF + reqid * BUF_SIZE, resp_len) if reqid < RESP_BUFS else b""
            self.say(f"ioctl {cmd} done status {status} len {resp_len} {data[:256].hex()}")
            self.post(H2DC, struct.pack("<BBBBIH6xQ16x", IOCTLRESP_BUF_POST, 0, 0, 0, reqid,
                                        BUF_SIZE, RESP_BUF + reqid * BUF_SIZE), True)
            self.busy = None
        elif mtype == WL_EVENT:
            dlen = struct.unpack_from("<H", item, 12)[0]
            data = self.mem.read(EVENT_BUF + (reqid - 0x80) * BUF_SIZE, dlen)
            self.say(f"event if {ifidx} len {dlen} {data[:256].hex()}")
            self.post(H2DC, struct.pack("<BBBBIH6xQ16x", EVENT_BUF_POST, 0, 0, 0, reqid,
                                        BUF_SIZE, EVENT_BUF + (reqid - 0x80) * BUF_SIZE), True)
        elif mtype == RX_CMPLT:
            mlen, dlen, doff, flags, s0, s1 = struct.unpack_from("<HHHHII", item, 12)
            data = self.mem.read(RX_BUF + (reqid - 0x400) * RX_BUF_SIZE, doff + dlen)
            self.say(f"rx if {ifidx} id {reqid:#x} len {dlen} off {doff} flags {flags:#x} "
                     f"status {s0:#x} {s1:#x} {data.hex()}")
            self.post(H2DR, struct.pack("<BBBBIHHIQQ", RXBUF_POST, 0, 0, 0, reqid, 0,
                                        RX_BUF_SIZE, 0, 0, RX_BUF + (reqid - 0x400) * RX_BUF_SIZE),
                      True)
        else:
            self.say(f"d2h ring {ring} type {mtype:#x} {item.hex()}")

    def command(self):
        if not os.path.exists(self.cmds):
            return
        with open(self.cmds) as f:
            lines = f.read().splitlines()
        lines = [x for x in lines if x.strip() and not x.startswith("#")]
        if not lines:
            return
        p = lines[0].split()
        if p[0] == "rx" and not self.d11.rx_ready(int(p[1])):
            return
        if p[0] == "waittx":
            sent = sum(kind == "tx" for kind, _q, _d in self.d11.sent)
            if self.tx_mark is None:
                self.tx_mark = sent + int(p[1])
            if sent < self.tx_mark:
                return
            self.tx_mark = None
        with open(self.cmds, "w") as f:
            f.write("\n".join(lines[1:]) + ("\n" if lines[1:] else ""))
        self.say(f"> {lines[0]}")
        if p[0] == "ioctl":
            self.ioctl(int(p[1]), bytes.fromhex(p[2]) if len(p) > 2 else b"", 1024)
        elif p[0] == "get":
            self.ioctl(WLC_GET_VAR, p[1].encode() + b"\0",
                       int(p[2]) if len(p) > 2 else 1024)
        elif p[0] == "set":
            self.ioctl(WLC_SET_VAR, p[1].encode() + b"\0" +
                       (bytes.fromhex(p[2]) if len(p) > 2 else b""), 0)
        elif p[0] == "rx":
            self.d11.receive(int(p[1]), bytes.fromhex(p[2]))
        elif p[0] == "rxring":
            r, descs = self.d11.rx_posted(int(p[1]))
            self.say(f"fifo {p[1]} ctl {r.control:#x} ring {r.addr_hi:08x}:{r.addr_lo:08x} "
                     f"cur {r.cur} last {r.last()}")
            for i, c1, c2, lo, hi in descs:
                self.say(f"  [{i}] {c1:08x} {c2:08x} {hi:08x}:{lo:08x}")
        elif p[0] == "txs":
            self.d11.txs.append([int(x, 16) for x in p[1].split(",")])
        elif p[0] == "wait":
            self.wait_until = self.us + int(p[1]) * 1000
