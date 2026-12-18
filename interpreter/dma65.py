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
"""The DMA engines of a D11 core rev 65 (the 4366c0's) for the virtual chip,
in the host's memory, as d11dma65.py has them under the firmware and b67's
ac_dma.c drives them:

  0x0C0          INDQSEL, the queue the engines below are of (32)
  0x080..0x097   that queue's transmit engine, 0x0A0..0x0B7 its AQM engine
  0x200 + 0x40 * N + 0x20..0x37   receive FIFO N's engine, as dma.py's
  0x020 + 8 * N  FIFO N's interrupt status and mask, as dma.py's

A frame takes a descriptor of its queue's transmit ring, for its buffer, and
one of its AQM ring that names it: the transmit descriptor's address in bits
15:0, the epoch in bit 16, its transmit descriptors in 23:20, the FIFO in
27:24; a frame whose last one has no end of frame is dropped. The transmit engine fetches
nothing on its own: a frame goes to the TX engine (txe.TxEngine65) once its
AQM descriptor is posted, its buffer that of the transmit descriptor named,
its epoch the AQM descriptor's. Bit 29 of the AQM descriptor raises the
FIFO's XI.

A receive FIFO's control has the RX header's size in bits 7:1 (48 for b67,
as for the firmware); the RXE's push lands as dma.py writes it, the header
first, padded with zeros to that size, its first word the bytes after it:
the two bytes of padding, the PLCP, the MPDU and its FCS. b67 takes the
frame by that word, as the firmware does (docs/b67-4366c0.md), so the
padding is in it; the ucode's own first word (SPR 0x2A3) is not.

Which FIFO a frame goes to is the firmware's classification (pktclassify):
its probe responses came in FIFO 2 and it posts its data buffers in FIFO 0.
Here a management frame goes to FIFO 2 when that FIFO is enabled, every other
one to FIFO 0: a hypothesis, the classification's registers not known.
"""

import struct

import dma

INDQSEL = 0x0C0
XMT, AQM = 0x080, 0x0A0
ENGINE_SIZE = 0x18
QUEUES = 32
RX_FIFOS = 6
AQM0_SOFPTR, AQM0_EPOCH, AQM0_NUMD_SHIFT, AQM0_FIFO_SHIFT = 0xFFFF, 1 << 16, 20, 24
MGMT_FIFO = 2
RXH_STATUS1, RXS1_PAD = 16, 0x0004
PLCP_LEN = 6


class Dma65(dma.Dma):
    """dma.Dma's receive engines and interrupt registers, with transmit and
    AQM engines per queue behind INDQSEL. `tx_frame(fifo, data, epoch)` takes
    the frames sent."""

    def __init__(self, host, tx_frame=None, descriptor=None):
        super().__init__(host, RX_FIFOS, tx_frame, descriptor)
        self.sel = 0
        self.xmt = [dma.Ring(self, q, False) for q in range(QUEUES)]
        self.aqm = [dma.Ring(self, q, False) for q in range(QUEUES)]
        self.dropped_tx = 0             # AQM descriptors whose frame has no end

    def ring(self, off):
        if XMT <= off < XMT + ENGINE_SIZE:
            return self.xmt[self.sel], off - XMT
        if AQM <= off < AQM + ENGINE_SIZE:
            return self.aqm[self.sel], off - AQM
        n, rel = divmod(off - dma.DMA_BASE, dma.DMA_STRIDE)
        if 0 <= n < len(self.rxr) and dma.RX_OFFSET <= rel < dma.RX_OFFSET + ENGINE_SIZE:
            return self.rxr[n], rel - dma.RX_OFFSET
        return None, None

    def handles(self, off):
        if off == INDQSEL or self.ring(off)[0] is not None:
            return True
        n, rel = divmod(off - dma.INT_BASE, dma.INT_STRIDE)
        return off >= dma.INT_BASE and n < len(self.rxr) and rel in (0, 4)

    def read(self, off):
        if off == INDQSEL:
            return self.sel
        ring, reg = self.ring(off)
        if ring is not None:
            return ring.read(reg)
        n, rel = divmod(off - dma.INT_BASE, dma.INT_STRIDE)
        return self.intstatus[n] if rel == 0 else self.intmask[n]

    def write(self, off, val):
        if off == INDQSEL:
            self.sel = val % QUEUES
            return
        ring, reg = self.ring(off)
        if ring is not None:
            ring.write(reg, val)
            return
        n, rel = divmod(off - dma.INT_BASE, dma.INT_STRIDE)
        if rel == 0:
            self.intstatus[n] &= ~val
        else:
            self.intmask[n] = val

    def transmit(self, ring):
        """The frames of the AQM descriptors posted on ring; a transmit
        ring's are taken through them."""
        if ring not in self.aqm or not ring.enabled() or self.host is None or not ring.armed:
            return
        xmt = self.xmt[ring.fifo]
        while ring.cur != ring.last():
            index = ring.cur
            ctrl1, ctrl2, addr = ring.descriptor(index)
            ring.step(ctrl1)
            fifo = ctrl1 >> AQM0_FIFO_SHIFT & 0xF
            slot = ((ctrl1 & AQM0_SOFPTR) - xmt.addr_lo) % (dma.PTR_MASK + 1) // dma.DESC_SIZE
            data, x1 = b"", 0
            for _ in range(max(1, ctrl1 >> AQM0_NUMD_SHIFT & 0xF)):
                x1, x2, buf = xmt.descriptor(slot)
                n = x2 & dma.CTRL2_BC_MASK
                data += self.host.read(buf, n) if n else b""
                self.descriptor(ring.fifo, False, slot, x1, x2, data)
                slot = xmt.next(slot, x1)
            xmt.cur = slot
            if not x1 & dma.CTRL1_EOF:
                self.dropped_tx += 1
                continue
            if ctrl1 & dma.CTRL1_IOC and fifo < len(self.intstatus):
                self.intstatus[fifo] |= dma.I_XI
            self.tx_frame(ring.fifo, data, bool(ctrl1 & AQM0_EPOCH))

    def rx_fifo(self, header, data):
        """FIFO 2 for a management frame, if it is enabled; FIFO 0 else."""
        pad = len(header) > RXH_STATUS1 and header[RXH_STATUS1] & RXS1_PAD
        at = (2 if pad else 0) + PLCP_LEN
        mgmt = len(data) > at and data[at] >> 2 & 3 == 0
        return MGMT_FIFO if mgmt and self.rxr[MGMT_FIFO].enabled() else 0

    def rx_frame(self, fifo, data, header=b""):
        """dma.Dma's, the header's first word the bytes after it."""
        if header:
            header = struct.pack("<H", len(data)) + bytes(header[2:])
        return super().rx_frame(fifo, data, header)
