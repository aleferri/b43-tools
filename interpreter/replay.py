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
"""A capture's reads, answered again: a driver's MMIO as a Linux mmiotrace
recorded it, by BAR0 offset.

Each register has the queue of the values read from it, in the capture's
order; the last one comes again once the queue runs out. The queue is in
polls: a poll is a register read once, or more in a row with nothing in
between but writes that select it again (a data port's index rewritten with
the same value). A poll of the driver takes its values from one of the
capture's: past its last one it gets that one again, and the driver's next
poll takes the capture's next, whatever of the one before it left. So a
driver that polls longer or shorter than the capture, a model being slower
or faster, finds the queue where it would be. A register is its
width and BAR0 offset, and for the D11 core's data ports the index last
written: PHY 0x3FC (0x3FE), radio 0x3F6 (0x3FA, 0x3F8) and 0x3D8 (0x3DA),
object window 0x160 (0x164, 0x166), at the D11 core's BAR0 offset `base`: 0
on a PCI board, whose window the driver points at the core, the core's
offset in the mapping where a SoC's backplane is mapped whole (0x1000 on the
BCM63178's WLAN). The window is the BAR0 offset's, not the backplane's: an
mmiotrace has no configuration writes to move it.

The driver's accesses are followed against the capture's sequence: one that
is the capture's next, or among the next `lookahead`, moves the cursor past
it, any other is a miss; `misses` keeps the first ones.

value() takes a read's value off its queue without following it, None for a
register the capture never read, for a model that answers the read itself
from it. port_accesses() gives the capture's accesses to the registers
behind a data port, for a model to learn from (devices.calibrated()).
"""

INDEX = {0x3FC: "phy", 0x3F6: "radio", 0x3D8: "radio", 0x160: "obj"}
DATA = {0x3FE: "phy", 0x3FA: "radio", 0x3F8: "radio", 0x3DA: "radio",
        0x164: "obj", 0x166: "obj"}
KEEP_MISSES = 50


def reselects(off, val, index, base=0):
    """Whether a write selects again what a data port's index already
    selects, which does not end a poll."""
    kind = INDEX.get(off - base)
    return kind is not None and index.get(kind) == val


def mmiotrace(path, bar_size):
    """(write, bits, BAR0 offset, value) of each access inside the first
    mapping of an mmiotrace."""
    base = None
    for line in open(path):
        f = line.split()
        if not f:
            continue
        if f[0] == "MAP" and base is None:
            base = int(f[3], 16)
        elif f[0] in ("R", "W") and base is not None and len(f) >= 6:
            off = int(f[4], 16) - base
            if 0 <= off < bar_size:
                yield f[0] == "W", 8 * int(f[1]), off, int(f[5], 16)


class Replay:
    def __init__(self, accesses, lookahead=256, base=0):
        self.acc = list(accesses)
        self.lookahead = lookahead
        self.base = base
        self.queues = {}
        self.starts = {}                # per register: whether each read starts a poll
        index, last = {}, None
        for write, bits, off, val in self.acc:
            if write:
                if not reselects(off, val, index, base):
                    last = None
                if off - base in INDEX:
                    index[INDEX[off - base]] = val
            else:
                key = (bits, off, index.get(DATA.get(off - base)))
                self.queues.setdefault(key, []).append(val)
                self.starts.setdefault(key, []).append(key != last)
                last = key
        self.pos = dict.fromkeys(self.queues, 0)
        self.index = {}
        self.last = None                # the register of the driver's last read, while it polls
        self.cursor = 0
        self.accesses = self.skipped = self.unknown = self.exhausted = 0
        self.misses = []
        self.nmisses = 0

    def data_port(self, off):
        """The kind of data port at BAR0 offset off, None for another
        register."""
        return DATA.get(off - self.base)

    def value(self, off, bits):
        key = (bits, off, self.index.get(self.data_port(off)))
        q = self.queues.get(key)
        polling = self.last == key
        if q is None:
            self.unknown += 1
            return None
        pos, starts = self.pos[key], self.starts[key]
        if polling:
            if pos == len(q) or starts[pos]:
                return q[pos - 1]       # the capture's poll ended there
        else:
            while pos < len(q) and not starts[pos]:
                pos += 1                # the rest of the capture's poll
        if pos < len(q):
            self.pos[key] = pos + 1
            return q[pos]
        self.pos[key] = pos
        self.exhausted += 1
        return q[-1]

    def read(self, off, bits):
        val = self.value(off, bits)
        if val is None:
            val = 0
        self.follow(False, bits, off, val)
        return val

    def port_accesses(self, kind, read_flag=0):
        """(write, register, value) of each access of the capture to the
        registers behind the data ports of kind ("phy", "radio"), the
        register's address without read_flag. A 32-bit write of the PHY
        address carries the data in its high half."""
        index = {}
        for write, bits, off, val in self.acc:
            rel = off - self.base
            if write and rel == 0x3FC and bits == 32:
                index["phy"] = val & 0xFFFF
                if kind == "phy":
                    yield True, val & 0xFFFF, val >> 16
            elif write and rel in INDEX:
                index[INDEX[rel]] = val
            elif DATA.get(rel) == kind and rel not in (0x164, 0x166):
                yield write, index.get(kind, 0) & ~read_flag, val

    def write(self, off, val, bits):
        if not reselects(off, val, self.index, self.base):
            self.last = None
        if off - self.base in INDEX:
            self.index[INDEX[off - self.base]] = val
        self.follow(True, bits, off, val)

    def follow(self, write, bits, off, val):
        """Every access of the driver, answered by the replay or not."""
        if not write:
            self.last = (bits, off, self.index.get(self.data_port(off)))
        self.accesses += 1
        end = min(self.cursor + 1 + self.lookahead, len(self.acc))
        for j in range(self.cursor, end):
            w, b, o, v = self.acc[j]
            if w == write and b == bits and o == off and (not write or v == val):
                self.skipped += j - self.cursor
                self.cursor = j + 1
                return
        self.nmisses += 1
        if len(self.misses) < KEEP_MISSES:
            self.misses.append((self.accesses, write, bits, off, val, self.cursor))

    def report(self, out):
        w = out.write
        w(f"replay: {self.accesses} accesses, capture {self.cursor} of {len(self.acc)}, "
          f"misses {self.nmisses}, skipped {self.skipped}, reads of registers the "
          f"capture never read {self.unknown}, past their queue {self.exhausted}\n")
        for n, write, bits, off, val, cur in self.misses:
            t = self.acc[cur] if cur < len(self.acc) else None
            exp = (f"{'W' if t[0] else 'R'}{t[1]} {t[2]:#06x} {t[3]:#010x}" if t else "-")
            w(f"  miss at access {n}: {'W' if write else 'R'}{bits} {off:#06x} {val:#010x}, "
              f"capture #{cur}: {exp}\n")
