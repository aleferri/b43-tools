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
"""A board as the host sees it through its PCI function: BAR0 and the vendor
part of the configuration space, routed to the chip's cores by backplane
address.

BAR0 of a 16 KiB host interface, pcicfg.h's PCI_16KB0_*:
  0x0000-0x0FFF  window on the backplane at PCI_BAR0_WIN (config 0x80)
  0x1000-0x1FFF  second window at PCI_BAR0_WIN2 (0xAC; 0x70 on PCIe gen2)
  0x2000-0x2FFF  the host core, PCI or PCIe
  0x3000-0x3FFF  ChipCommon, at the backplane's first core
The vendor configuration registers (0x40-0xFF) read back what was written.
With a window, BAR0 maps the backplane flat from it instead, as the
BCM63178's integrated WLAN does at 0x84000000.
A dongle's BAR2 is a window on the backplane at PCI_BAR1_WIN (config 0x84).

A core is a model of its registers at a backplane address: mmio_read(off,
bits) and mmio_write(off, val, bits) with core-relative offsets, and
optionally models(off, bits), whether it answers a read itself, advance(us),
irq(), set_host(host) to master the bus (host.read(addr, n), host.write(addr,
data)) and observed(off, bits, val), a value the tap changed. A read no core
models goes to the fallback by BAR0 offset, which sees every write, and is
counted by backplane address: what of the board something else than a model
still answers. A region is a model of a range larger than a core's, a
memory: (base, size, model), offsets from its base. Through BAR2 a read no
model answers goes to the fallback by backplane address, if it has
backplane_read(addr, bits) (and backplane_write), else reads 0. While the host core's address is not known, its region counts
as "host". A model may take the fallback's value of the read being answered
with source(): None where the fallback has none.

A tap sees every access after it is answered: tap.read(off, bits, val)
returns the value the host gets; where it changed it, the core that
answered then observes it with hold, as what the register holds from then
on, and else forgets it; tap.write(off, val, bits), tap.event(text), what the
cores report, and if it has them tap.config_write(off, val, bits),
tap.advance(us), tap.bar2_read(off, bits, val) and tap.bar2_write(off, val,
bits).
"""

import collections

CC_BASE = 0x18000000
BAR0_WIN, BAR0_WIN2 = 0x80, 0xAC
BAR1_WIN = 0x84
PCIE2_BAR0_WIN2 = 0x70


class Board:
    def __init__(self, fallback, host_core=None, pcie_gen=1, cores=None, hold=False,
                 window=None):
        self.fallback = fallback
        self.window = window
        self.host_core = host_core
        self.win2_reg = PCIE2_BAR0_WIN2 if pcie_gen == 2 else BAR0_WIN2
        self.cores = cores or {}
        self.regions = []
        self.config = bytearray(0x100)
        self.unmodelled = collections.Counter()
        self.tap = None
        self.hold = hold
        self.host = None
        self.current = None             # (offset, bits) of the read a core answers

    def config_word(self, off):
        return int.from_bytes(self.config[off:off + 4], "little")

    def backplane(self, off):
        """The backplane address BAR0 offset off reaches."""
        if self.window is not None:
            return self.window + off
        region, rel = off & ~0xFFF, off & 0xFFF
        if region == 0x0000:
            return self.config_word(BAR0_WIN) + rel
        if region == 0x1000:
            return self.config_word(self.win2_reg) + rel
        if region == 0x2000:
            return self.host_core + rel if self.host_core is not None else None
        return CC_BASE + rel

    def core(self, addr):
        if addr is None:
            return None, None
        for base, size, model in self.regions:
            if base <= addr < base + size:
                return model, addr - base
        base = addr & ~0xFFF
        return self.cores.get(base), addr - base

    def mmio_read(self, off, bits):
        addr = self.backplane(off)
        core, rel = self.core(addr)
        modelled = core is not None and (not hasattr(core, "models") or core.models(rel, bits))
        if modelled:
            self.current = (off, bits)
            val = core.mmio_read(rel, bits)
            self.current = None
            self.fallback.follow(False, bits, off, val)
        else:
            self.unmodelled[addr if addr is not None else f"host+{off & 0xFFF:#05x}"] += 1
            val = self.fallback.read(off, bits)
        if self.tap is None:
            return val
        seen = self.tap.read(off, bits, val)
        if self.hold and modelled and seen != val and hasattr(core, "observed"):
            core.observed(rel, bits, seen)
        return seen

    def source(self, *_):
        """The fallback's value of the read a core is answering."""
        return self.fallback.value(*self.current) if self.current else None

    def mmio_write(self, off, val, bits):
        if self.tap is not None:
            self.tap.write(off, val, bits)
        core, rel = self.core(self.backplane(off))
        if core is not None:
            core.mmio_write(rel, val, bits)
        self.fallback.write(off, val, bits)

    def backplane_read(self, addr, bits):
        """A read at a backplane address, as the chip's own masters make it."""
        core, rel = self.core(addr)
        if core is not None and (not hasattr(core, "models") or core.models(rel, bits)):
            return core.mmio_read(rel, bits)
        self.unmodelled[addr] += 1
        return (self.fallback.backplane_read(addr, bits)
                if hasattr(self.fallback, "backplane_read") else 0)

    def backplane_write(self, addr, val, bits):
        core, rel = self.core(addr)
        if core is not None:
            core.mmio_write(rel, val, bits)
        elif hasattr(self.fallback, "backplane_write"):
            self.fallback.backplane_write(addr, val, bits)

    def bar2_read(self, off, bits):
        val = self.backplane_read(self.config_word(BAR1_WIN) + off, bits)
        if self.tap is not None and hasattr(self.tap, "bar2_read"):
            self.tap.bar2_read(off, bits, val)
        return val

    def bar2_write(self, off, val, bits):
        if self.tap is not None and hasattr(self.tap, "bar2_write"):
            self.tap.bar2_write(off, val, bits)
        self.backplane_write(self.config_word(BAR1_WIN) + off, val, bits)

    def event(self, text):
        if self.tap is not None:
            self.tap.event(text)

    def set_host(self, host):
        self.host = host
        for core in self.cores.values():
            if hasattr(core, "set_host"):
                core.set_host(host)

    def config_read(self, off, bits):
        return int.from_bytes(self.config[off:off + bits // 8], "little")

    def config_write(self, off, val, bits):
        if self.tap is not None and hasattr(self.tap, "config_write"):
            self.tap.config_write(off, val, bits)
        self.config[off:off + bits // 8] = val.to_bytes(bits // 8, "little")

    def advance(self, us):
        if self.tap is not None and hasattr(self.tap, "advance"):
            self.tap.advance(us)
        for core in self.cores.values():
            if hasattr(core, "advance"):
                core.advance(us)

    def irq(self):
        return any(core.irq() for core in self.cores.values() if hasattr(core, "irq"))

    def report(self, out, top=40):
        for addr, core in sorted(self.cores.items()):
            if hasattr(core, "report"):
                out.write(f"core {addr:#010x}:\n")
                core.report(out)
        n = sum(self.unmodelled.values())
        out.write(f"board: {n} reads of {len(self.unmodelled)} registers no core models, "
                  f"by backplane address:\n")
        for addr, count in self.unmodelled.most_common(top):
            out.write(f"  {addr:#010x}: {count}\n" if isinstance(addr, int) else f"  {addr}: {count}\n")
