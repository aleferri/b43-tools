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
"""A FullMAC chip's own CPU's accesses to its D11 core, as trace-tools'
efw-monitor-dbg records them (b43-next-traces' efw-init, efw-full), answered
again: the D11 core of a board that runs the chip's firmware (dongled.py).

A record is `seq pc mode d11+OFF OPBITS VALUE reg insn`: OP R or W, BITS
the bytes, VALUE `--------` where the tracer has none; `#` lines are gaps
and notes. The offsets are the D11 core's, as a host capture's are BAR0's
with the window on the D11 core, so replay.py answers them as it answers a
host's.
"""

import gzip

import replay


def accesses(path):
    """(write, bits, offset, value) of each record, in order."""
    with (gzip.open if path.endswith(".gz") else open)(path, "rt") as f:
        for line in f:
            p = line.split()
            if len(p) < 6 or line.startswith("#") or not p[3].startswith("d11+"):
                continue
            if p[5] == "--------":
                continue
            yield p[4][0] == "W", int(p[4][1:]) * 8, int(p[3][4:], 16), int(p[5], 16)


class Core:
    """The D11 core's registers, a replay of the trace's: reads come from
    it, writes go to it to be followed."""

    def __init__(self, path):
        self.replay = replay.Replay(accesses(path))

    def mmio_read(self, off, bits):
        return self.replay.read(off, bits)

    def mmio_write(self, off, val, bits):
        self.replay.write(off, val, bits)

    def report(self, out):
        self.replay.report(out)
