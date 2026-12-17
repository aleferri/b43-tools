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
"""A FullMAC chip's DMA as its own CPU drives it: the memory its engines
reach, and the PCIe2 core's memory-to-memory channels that move msgbuf's
rings between the host and the chip.

Memory: an address in one of the chip's memories (`chip_ranges`, its ROM and
RAM) is the chip's own, through QEMU (dongled.ChipMemory); any other is the
host's, as the 43664's firmware gives the PCIe2 channels the host's
addresses as they are, and a high word with bit 31 (the PCIe address
extension, as dma.py has it) is the host's too. HostMemory is the host's,
sparse, 4 KiB pages.

A channel of the PCIe2 core is a pair of 64-bit engines, transmit at 0x200 +
0x40 * N and receive at + 0x20, laid out as the D11 core's (dma.py). The
transmit engine reads each frame posted, the receive engine writes it in its
next buffers: a buffer takes what it holds, the rest goes on in the next.
Their interrupt status and mask are at 0x190 + 8 * N, written 1 to clear:
bit 16 (RI) for a frame written, bit 24 (XI) for a transmit descriptor that
asks for it. The pointer and the current descriptor of status 0 are the low
16 bits of the descriptor's address, as the 43664's firmware reads them;
status 1 has the active descriptor's the same way, which its dma64_txinit
checks against the ring's address.
"""

import struct

import dma

PCIE = 0x80000000
PAGE = 0x1000
PTR_MASK = 0xFFFF
CH_INT_BASE = 0x190


class HostMemory:
    def __init__(self):
        self.pages = {}

    def read(self, addr, n):
        out = bytearray()
        while n:
            page, off = divmod(addr, PAGE)
            k = min(n, PAGE - off)
            out += self.pages.get(page, bytes(PAGE))[off:off + k]
            addr, n = addr + k, n - k
        return bytes(out)

    def write(self, addr, data):
        data = memoryview(bytes(data))
        while data:
            page, off = divmod(addr, PAGE)
            k = min(len(data), PAGE - off)
            buf = self.pages.setdefault(page, bytearray(PAGE))
            buf[off:off + k] = data[:k]
            addr, data = addr + k, data[k:]


class Memory:
    """What a DMA engine reaches: (high, low) addresses."""

    def __init__(self, chip, host, chip_ranges):
        self.chip, self.host = chip, host
        self.chip_ranges = chip_ranges

    def split(self, hi, lo):
        addr = (hi & ~PCIE) << 32 | lo
        local = not hi & PCIE and any(b <= addr < b + n for b, n in self.chip_ranges)
        return not local, addr

    def read(self, hi, lo, n):
        host, addr = self.split(hi, lo)
        return self.host.read(addr, n) if host else self.chip.read(addr, n)

    def write(self, hi, lo, data):
        host, addr = self.split(hi, lo)
        if host:
            self.host.write(addr, data)
        else:
            self.chip.write_rom(addr, bytes(data))


class Ring(dma.Ring):
    """A ring in the chip's memory, its pointer the low 16 bits of the
    descriptor past the last one posted."""

    def __init__(self, mem, fifo, rx):
        super().__init__(None, fifo, rx)
        self.mem = mem

    def last(self):
        return (((self.pointer or 0) - self.addr_lo) & PTR_MASK) // dma.DESC_SIZE

    def offset(self, i):
        return (self.addr_lo + i * dma.DESC_SIZE) & PTR_MASK

    def next(self, i, ctrl1):
        return 0 if ctrl1 & dma.CTRL1_EOT else i + 1

    def read(self, reg):
        if reg == dma.STATUS1:
            return self.offset(self.cur)
        return super().read(reg)

    def write(self, reg, val):
        if reg == dma.CONTROL:
            self.control = val
            if not self.enabled():
                self.cur = 0
        elif reg == dma.POINTER:
            self.pointer = val & PTR_MASK
            self.armed = True
        elif reg == dma.ADDR_LO:
            self.addr_lo = val & dma.ADDR_LO_MASK
            self.cur = self.seen = 0
            self.armed = False
        elif reg == dma.ADDR_HI:
            self.addr_hi = val

    def raw(self, i):
        """ctrl1, ctrl2, low and high of descriptor i."""
        return struct.unpack("<4I", self.mem.read(self.addr_hi, self.addr_lo +
                                                  i * dma.DESC_SIZE, dma.DESC_SIZE))

    def frames(self):
        """Take the whole frames posted: [(index, ctrl1, ctrl2, lo, hi)] each."""
        out = []
        if not self.enabled() or not self.armed:
            return out
        while self.cur != self.last():
            start, descs = self.cur, []
            while True:
                d = self.raw(self.cur)
                descs.append((self.cur, *d))
                self.step(d[0])
                if d[0] & dma.CTRL1_EOF or self.cur == self.last():
                    break
            if not descs[-1][1] & dma.CTRL1_EOF:
                self.cur = start
                break
            out.append(descs)
        return out

    def fill(self, data):
        """data into the next receive buffers; the buffers' (high, low,
        bytes written), or None if they run out."""
        out = []
        data = bytes(data)
        while data or not out:
            if not self.enabled() or self.cur == self.last():
                return None
            ctrl1, ctrl2, lo, hi = self.raw(self.cur)
            n = ctrl2 & dma.CTRL2_BC_MASK
            self.mem.write(hi, lo, data[:n])
            out.append((hi, lo, min(n, len(data))))
            data = data[n:]
            self.step(ctrl1)
        return out


class Pcie2Dma:
    """The PCIe2 core's memory-to-memory channels."""

    def __init__(self, mem, channels=2, log=None):
        self.mem = mem
        self.tx = [Ring(mem, c, False) for c in range(channels)]
        self.rxr = [Ring(mem, c, True) for c in range(channels)]
        self.intstatus = [0] * channels
        self.intmask = [0] * channels
        self.log = log

    def ring(self, off):
        n, rel = divmod(off - dma.DMA_BASE, dma.DMA_STRIDE)
        if not 0 <= n < len(self.tx):
            return None, None
        if rel >= dma.RX_OFFSET:
            return self.rxr[n], rel - dma.RX_OFFSET
        return self.tx[n], rel

    def int_reg(self, off):
        n, rel = divmod(off - CH_INT_BASE, 8)
        return (n, rel) if off >= CH_INT_BASE and n < len(self.tx) and rel in (0, 4) else (None, None)

    def models(self, off):
        return self.ring(off)[0] is not None or self.int_reg(off)[0] is not None

    def read(self, off):
        ring, reg = self.ring(off)
        if ring is not None:
            return ring.read(reg)
        n, rel = self.int_reg(off)
        return self.intstatus[n] if rel == 0 else self.intmask[n]

    def write(self, off, val):
        ring, reg = self.ring(off)
        if ring is not None:
            ring.write(reg, val)
            if not ring.rx and reg in (dma.CONTROL, dma.POINTER):
                self.move(ring.fifo)
            return
        n, rel = self.int_reg(off)
        if rel == 0:
            self.intstatus[n] &= ~val
        else:
            self.intmask[n] = val

    def move(self, ch):
        for descs in self.tx[ch].frames():
            data = b"".join(self.mem.read(hi, lo, c2 & dma.CTRL2_BC_MASK)
                            for _i, _c1, c2, lo, hi in descs)
            if self.log:
                _i, _c1, _c2, slo, shi = descs[0]
                r = self.rxr[ch]
                dlo, dhi = (r.raw(r.cur)[2:] if r.cur != r.last() else (0, 0))
                self.log.write(f"m2m {ch} {shi:08x}:{slo:08x} -> {dhi:08x}:{dlo:08x} "
                               f"{len(data)}\n")
                self.log.flush()
            if self.rxr[ch].fill(data) is None:
                self.intstatus[ch] |= dma.I_RU
            self.intstatus[ch] |= dma.I_RI
            if any(c1 & dma.CTRL1_IOC for _i, c1, _c2, _lo, _hi in descs):
                self.intstatus[ch] |= dma.I_XI

    def pending(self):
        return [bool(s & m) for s, m in zip(self.intstatus, self.intmask)]
