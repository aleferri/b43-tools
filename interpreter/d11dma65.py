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
"""The DMA of a D11 core rev 65 (the 4366c0's) around the replay of its
firmware's trace (efw.Core): what efw-full shows the firmware doing with it.

  0x0C0          the queue the engines below are of
  0x080..0x097   that queue's transmit engine, 0x0A0..0x0B7 its AQM engine
  0x200 + 0x40 * N + 0x20..0x37   receive FIFO N's engine
  0x020 + 8 * N  FIFO N's interrupt status (RI, bit 16, written 1 to clear),
                 + 4 its mask
  0x128          GEN_IRQ_REASON: the replay's, with DMAINT (bit 15) while a
                 FIFO's status passes its mask and TXS (bit 29) while a TX
                 status waits
  0x170..0x17C   the TX status FIFO, a status two packages of four words,
                 0 once empty

The engines take what is posted: each frame of a transmit or AQM ring goes
to the log, its descriptors and its buffers' bytes; receive() puts a frame
in a FIFO's next buffer. Each frame of a transmit ring is sent at once and
reported as efw-full's statuses are: its frame ID (TX header byte 0x10,
after the 4-byte offload header) in the high half of word 0, bit 0 valid,
bit 1, one MPDU in bits 14:8, bit 15 when the TX header asks for an ACK
(MAC control low bit 7), which comes; word 1 a sequence of the statuses,
word 2 one attempt at the first rate, word 4 1 and word 7 the TSF's low half
over 6, as the captures' have them. With txe, the TX engine of a chip
running the ucode (efwpsm.py), a frame of a queue the engine has goes to it
instead, and the statuses are those its ucode writes. The core's interrupt
line is up while GEN_IRQ_REASON passes the mask the firmware last wrote at
0x12C.
"""

import collections
import struct

import dma
import m2m

INDQSEL = 0x0C0
XMT, AQM = 0x080, 0x0A0
ENGINE_SIZE = 0x18
RX_FIFOS = 4
INT_BASE, INT_FIFOS = 0x020, 6
GEN_IRQ_REASON, GEN_IRQ_MASK = 0x128, 0x12C
DMAINT, TXS = 1 << 15, 1 << 29
TXSTATUS, TXSTATUS_END = 0x170, 0x180
QUEUES = 32
IACK, ACKED = 0x0080, 0x8000
DEADBEEF = 0xDEADBEEF


class D11Dma65:
    def __init__(self, inner, mem, log=None, txe=None):
        self.inner, self.mem, self.log, self.txe = inner, mem, log, txe
        self.sel = 0
        self.tx = [m2m.Ring(mem, q, False) for q in range(QUEUES)]
        self.aqm = [m2m.Ring(mem, q, False) for q in range(QUEUES)]
        self.rxr = [m2m.Ring(mem, f, True) for f in range(RX_FIFOS)]
        self.intstatus = [0] * INT_FIFOS
        self.intmask = [0] * INT_FIFOS
        self.irqmask = 0
        self.txs = collections.deque()
        self.txs_word = 0
        self.txs_seq = 0
        self.sent = []
        self.tsf = 0

    def engine(self, off):
        if XMT <= off < XMT + ENGINE_SIZE:
            return self.tx[self.sel], off - XMT
        if AQM <= off < AQM + ENGINE_SIZE:
            return self.aqm[self.sel], off - AQM
        n, rel = divmod(off - dma.DMA_BASE, dma.DMA_STRIDE)
        if 0 <= n < RX_FIFOS and dma.RX_OFFSET <= rel < dma.RX_OFFSET + ENGINE_SIZE:
            return self.rxr[n], rel - dma.RX_OFFSET
        return None, None

    def int_reg(self, off):
        n, rel = divmod(off - INT_BASE, 8)
        if off >= INT_BASE and n < INT_FIFOS and rel in (0, 4):
            return n, rel
        return None, None

    def reason(self):
        bits = DMAINT if any(s & m for s, m in zip(self.intstatus, self.intmask)) else 0
        return bits | (TXS if self.txs or (self.txe and self.txe.txs) else 0)

    def line(self):
        inner = getattr(self.inner, "line", None)
        return bool(self.reason() & self.irqmask) or bool(inner and inner())

    def advance(self, us):
        if hasattr(self.inner, "advance"):
            self.inner.advance(us)

    def mmio_read(self, off, bits):
        if off == INDQSEL:
            return self.sel
        ring, reg = self.engine(off)
        if ring is not None:
            return ring.read(reg)
        n, rel = self.int_reg(off)
        if n is not None:
            return self.intstatus[n] if rel == 0 else self.intmask[n]
        if TXSTATUS <= off < TXSTATUS_END:
            return self.txstatus(off)
        if off == GEN_IRQ_REASON:
            return self.inner.mmio_read(off, bits) | self.reason()
        return self.inner.mmio_read(off, bits)

    def mmio_write(self, off, val, bits):
        if off == INDQSEL:
            self.sel = val % QUEUES
            return
        ring, reg = self.engine(off)
        if ring is not None:
            ring.write(reg, val)
            if not ring.rx and reg in (dma.CONTROL, dma.POINTER):
                self.take(ring, "aqm" if ring is self.aqm[self.sel] else "tx")
            return
        n, rel = self.int_reg(off)
        if n is not None:
            if rel == 0:
                self.intstatus[n] &= ~val
            else:
                self.intmask[n] = val
            return
        if off == GEN_IRQ_MASK:
            self.irqmask = val
        self.inner.mmio_write(off, val, bits)

    def txstatus(self, off):
        """A status is read 0x170 to 0x17C twice: the word at 0x170 of its
        first package takes it off when its second is read through."""
        if not self.txs:
            return self.txe.txs.read(off) if self.txe else 0
        words = self.txs[0]
        k = (off - TXSTATUS) // 4 + 4 * self.txs_word
        val = words[k] if k < len(words) else 0
        if off == TXSTATUS_END - 4:
            self.txs_word += 1
            if self.txs_word == 2:
                self.txs.popleft()
                self.txs_word = 0
        return val

    def tx_status(self, descs):
        _i, _c1, _c2, lo, hi = descs[0]
        txh = self.mem.read(hi, lo, 0x14)
        macl, fid = struct.unpack_from("<H", txh, 6)[0], struct.unpack_from("<H", txh, 0x10)[0]
        acked = bool(macl & IACK)
        self.txs_seq += 1
        self.txs.append([fid << 16 | (ACKED if acked else 0) | 1 << 8 | 0x3,
                         self.txs_seq, 1, 0, 1, 0, 0, (self.tsf & 0xFFFF) << 16 | 0x6])
        if self.log:
            self.log.write(f"txs fid {fid:#06x} {'acked' if acked else 'no ack'}\n")

    def take(self, ring, kind):
        for descs in ring.frames():
            self.sent.append((kind, ring.fifo, descs))
            if kind == "tx" and self.txe and ring.fifo < len(self.txe.fifos):
                self.txe.tx_frame(ring.fifo, b"".join(
                    self.mem.read(hi, lo, c2 & dma.CTRL2_BC_MASK) for _i, _c1, c2, lo, hi in descs))
            elif kind == "tx":
                self.tx_status(descs)
            if not self.log:
                continue
            self.log.write(f"{kind} q{ring.fifo} ring {ring.addr_hi:08x}:{ring.addr_lo:08x} "
                           f"{len(descs)} descriptors\n")
            for i, c1, c2, lo, hi in descs:
                n = c2 & dma.CTRL2_BC_MASK
                self.log.write(f"  [{i}] {c1:08x} {c2:08x} {hi:08x}:{lo:08x}\n")
                if kind == "tx" and n:
                    data = self.mem.read(hi, lo, min(n, 512))
                    for k in range(0, len(data), 32):
                        self.log.write(f"    {k:03x} {data[k:k + 32].hex()}\n")
            self.log.flush()

    def receive(self, fifo, data):
        """What the RXE pushed, its RX header first, in FIFO's next receive
        buffers."""
        bufs = self.rxr[fifo].fill(data)
        self.intstatus[fifo] |= dma.I_RI if bufs is not None else dma.I_RU
        if self.log:
            where = " ".join(f"{hi:08x}:{lo:08x}+{n}" for hi, lo, n in bufs or ())
            self.log.write(f"rx fifo {fifo} {len(data)} bytes {where or 'dropped'}\n")
            self.log.flush()
        return bufs is not None

    def rx_ready(self, fifo):
        """Whether FIFO's next receive buffer is posted: hnddma leaves a
        reclaimed descriptor's address 0xdeadbeef."""
        r = self.rxr[fifo]
        return r.enabled() and r.armed and r.cur != r.last() and r.raw(r.cur)[2] != DEADBEEF

    def rx_posted(self, fifo):
        """The receive buffers FIFO has posted, from the next one."""
        r = self.rxr[fifo]
        i, out = r.cur, []
        while r.enabled() and i != r.last() and len(out) < 64:
            out.append((i, *r.raw(i)))
            i = r.next(i, out[-1][1])
        return r, out

    def report(self, out):
        if hasattr(self.inner, "report"):
            self.inner.report(out)
