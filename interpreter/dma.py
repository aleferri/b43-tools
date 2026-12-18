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
"""The D11 core's 64-bit DMA engines, as brcmsmac's dma.c and sbhnddma.h
drive them: a descriptor ring in host memory per direction and FIFO, its
registers at 0x200 + 0x40 * FIFO, the transmit ones first, then the receive
ones at + 0x20, and each FIFO's interrupt status and mask at 0x20 + 8 *
FIFO.

  control      read back as written; transmit bit 0 (XE) and receive bit 0
               (RE) enable, receive bits 1..7 the offset of the frame in its
               buffer, after the RX header (b43's frameoffset, brcmsmac's
               BRCMS_HWRXOFF).
  pointer      the low bits (0..12) of the address of the descriptor past
               the last one posted; reads 0x1FF0 until written, as on the
               BCM43142.
  address      the ring's, low and high; a write of the low word starts the
               engine from the ring's first descriptor, once the pointer is
               written. The low word keeps bits 4..31: all ones written read
               0xFFFFFFF0, as wl probes it.
  status 0     bits 28..31 the state (0 disabled, 1 active, 2 idle), bits
               0..12 the low bits of the current descriptor's address.
  status 1     0: no error.

A descriptor is four little-endian words: control 1 (bit 31 start of frame,
30 end of frame, 29 interrupt on completion, 28 end of ring), control 2
(bits 0..14 the buffer's length), the buffer's address low and high; bit
31 of each high word is the PCIe address extension, not part of the
address.

A transmit engine takes the frames posted, from start to end of frame, as
soon as the pointer is written past them, hands each to `tx_frame(fifo,
data)` and goes idle; bit 24 (XI) of its interrupt status for
a descriptor that asks for it. A receive engine puts a frame given to
`rx_frame(fifo, data, header)` in the next buffer posted: the RX header
the ucode pushed at the buffer's start, its first word the frame's length
as b43 and brcmsmac read it there, and the frame at the offset; without a
header, the length alone. It raises bit 16 (RI); with no buffer posted it
drops the frame and raises bit 13 (RU). The interrupt status bits clear on a write of
1. How long a transfer takes is not modelled: it is done at once.
"""

import struct

DMA_BASE, DMA_END, DMA_STRIDE = 0x200, 0x2FF, 0x40
INT_BASE, INT_STRIDE = 0x20, 8
CONTROL, POINTER, ADDR_LO, ADDR_HI, STATUS0, STATUS1 = 0x00, 0x04, 0x08, 0x0C, 0x10, 0x14
RX_OFFSET = 0x20

ENABLE = 0x1
RC_OFFSET_SHIFT, RC_OFFSET_MASK = 1, 0x7F
PTR_MASK = 0x1FFF
PTR_RESET = 0x1FF0
ADDR_LO_MASK = 0xFFFFFFF0
ADDR_EXT = 0x80000000
STATE_SHIFT = 28
STATE_DISABLED, STATE_ACTIVE, STATE_IDLE = 0, 1, 2
DESC_SIZE = 16
RING_MAX = (PTR_MASK + 1) // DESC_SIZE
CTRL1_SOF, CTRL1_EOF, CTRL1_IOC, CTRL1_EOT = 1 << 31, 1 << 30, 1 << 29, 1 << 28
CTRL2_BC_MASK = 0x7FFF

I_RU, I_RI, I_XI = 1 << 13, 1 << 16, 1 << 24


class Ring:
    """One direction of one FIFO."""

    def __init__(self, dma, fifo, rx):
        self.dma, self.fifo, self.rx = dma, fifo, rx
        self.control = 0
        self.pointer = None
        self.addr_lo = self.addr_hi = 0
        self.cur = 0                # the next descriptor the engine takes
        self.seen = 0               # receive: the next descriptor not yet shown
        self.armed = False          # the pointer written since the ring's address

    def enabled(self):
        return bool(self.control & ENABLE)

    def base(self):
        return (self.addr_hi & ~ADDR_EXT) << 32 | (self.addr_lo & ADDR_LO_MASK)

    def last(self):
        """The index past the last descriptor posted."""
        return (((self.pointer or 0) - self.addr_lo) & PTR_MASK) // DESC_SIZE

    def offset(self, i):
        return (self.addr_lo + i * DESC_SIZE) & PTR_MASK

    def read(self, reg):
        if reg == CONTROL:
            return self.control
        if reg == POINTER:
            return PTR_RESET if self.pointer is None else self.pointer
        if reg == ADDR_LO:
            return self.addr_lo
        if reg == ADDR_HI:
            return self.addr_hi
        if reg == STATUS0:
            if not self.enabled():
                state = STATE_DISABLED
            elif self.rx or self.cur == self.last():
                state = STATE_IDLE
            else:
                state = STATE_ACTIVE
            return state << STATE_SHIFT | self.offset(self.cur)
        return 0

    def write(self, reg, val):
        if reg == CONTROL:
            self.control = val
            if not self.enabled():
                self.cur = 0
        elif reg == POINTER:
            self.pointer = val
            self.armed = True
        elif reg == ADDR_LO:
            self.addr_lo = val & ADDR_LO_MASK
            self.cur = self.seen = 0
            self.armed = False
        elif reg == ADDR_HI:
            self.addr_hi = val
        if reg in (CONTROL, POINTER):
            if self.rx:
                self.dma.posted(self)
            else:
                self.dma.transmit(self)

    def descriptor(self, i):
        ctrl1, ctrl2, lo, hi = struct.unpack(
            "<4I", self.dma.host.read(self.base() + i * DESC_SIZE, DESC_SIZE))
        return ctrl1, ctrl2, (hi & ~ADDR_EXT) << 32 | lo

    def next(self, i, ctrl1):
        return 0 if ctrl1 & CTRL1_EOT else (i + 1) % RING_MAX

    def step(self, ctrl1):
        self.cur = self.next(self.cur, ctrl1)


class Dma:
    """The engines of `fifos` FIFOs. `host` reads and writes host memory;
    `tx_frame(fifo, data, descriptors)` takes the frames sent,
    `descriptor(fifo, rx, index, ctrl1, ctrl2, data)` sees each transmit
    descriptor the engines take and each receive descriptor once posted."""

    def __init__(self, host, fifos=6, tx_frame=None, descriptor=None):
        self.host = host
        self.tx = [Ring(self, f, False) for f in range(fifos)]
        self.rxr = [Ring(self, f, True) for f in range(fifos)]
        self.intstatus = [0] * fifos
        self.intmask = [0] * fifos
        self.tx_frame = tx_frame or (lambda fifo, data: None)
        self.descriptor = descriptor or (lambda *a: None)
        self.dropped = 0

    def ring(self, off):
        """The ring and its register of a DMA offset, or None."""
        n, rel = divmod(off - DMA_BASE, DMA_STRIDE)
        if not 0 <= n < len(self.tx):
            return None, None
        return (self.rxr[n], rel - RX_OFFSET) if rel >= RX_OFFSET else (self.tx[n], rel)

    def handles(self, off):
        if DMA_BASE <= off <= DMA_END:
            return self.ring(off)[0] is not None
        n, rel = divmod(off - INT_BASE, INT_STRIDE)
        return off >= INT_BASE and n < len(self.tx) and rel in (0, 4)

    def read(self, off):
        if off >= DMA_BASE:
            ring, reg = self.ring(off)
            return ring.read(reg)
        n, rel = divmod(off - INT_BASE, INT_STRIDE)
        return self.intstatus[n] if rel == 0 else self.intmask[n]

    def write(self, off, val):
        if off >= DMA_BASE:
            ring, reg = self.ring(off)
            ring.write(reg, val)
            return
        n, rel = divmod(off - INT_BASE, INT_STRIDE)
        if rel == 0:
            self.intstatus[n] &= ~val
        else:
            self.intmask[n] = val

    def pending(self):
        """Whether a FIFO has an interrupt its mask lets through."""
        return any(s & m for s, m in zip(self.intstatus, self.intmask))

    def transmit(self, ring):
        """Take the whole frames posted on a transmit ring."""
        if not ring.enabled() or self.host is None or not ring.armed:
            return
        while ring.cur != ring.last():
            start, descs = ring.cur, []
            while True:
                ctrl1, ctrl2, addr = ring.descriptor(ring.cur)
                n = ctrl2 & CTRL2_BC_MASK
                descs.append((ring.cur, ctrl1, ctrl2, self.host.read(addr, n) if n else b""))
                ring.step(ctrl1)
                if ctrl1 & CTRL1_EOF or ring.cur == ring.last():
                    break
            if not descs[0][1] & CTRL1_SOF or not descs[-1][1] & CTRL1_EOF:
                ring.cur = start
                return          # the rest of the frame is not posted yet
            for index, ctrl1, ctrl2, buf in descs:
                self.descriptor(ring.fifo, False, index, ctrl1, ctrl2, buf)
                if ctrl1 & CTRL1_IOC:
                    self.intstatus[ring.fifo] |= I_XI
            self.tx_frame(ring.fifo, b"".join(d[3] for d in descs))

    def posted(self, ring):
        """Show the receive descriptors posted since the last time."""
        if not ring.enabled() or self.host is None or not ring.armed:
            return
        while ring.seen != ring.last():
            ctrl1, ctrl2, _ = ring.descriptor(ring.seen)
            self.descriptor(ring.fifo, True, ring.seen, ctrl1, ctrl2, b"")
            ring.seen = ring.next(ring.seen, ctrl1)

    def rx_fifo(self, header, data):
        """The FIFO a frame the RXE pushed goes to."""
        return 0

    def rx_frame(self, fifo, data, header=b""):
        """Put a frame, after its RX header, in FIFO's next receive buffer;
        False if there is none."""
        ring = self.rxr[fifo]
        if not ring.enabled() or self.host is None or not ring.armed or \
                ring.cur == ring.last():
            self.intstatus[fifo] |= I_RU
            self.dropped += 1
            return False
        ctrl1, ctrl2, addr = ring.descriptor(ring.cur)
        offset = ring.control >> RC_OFFSET_SHIFT & RC_OFFSET_MASK
        room = (ctrl2 & CTRL2_BC_MASK) - offset
        body = bytes(data[:max(room, 0)])
        head = bytes(header) if header else struct.pack("<H", len(data))
        self.host.write(addr, head[:offset].ljust(offset, b"\0") + body)
        ring.step(ctrl1)
        self.intstatus[fifo] |= I_RI
        return True
