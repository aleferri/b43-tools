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
"""The agents of an SSB chip's cores (boardd.py --ssb-ids): each core answers
its IDHIGH at 0xFFC itself, so that a driver whose scan reads the cores in
another order than the capture's gets each core's own, which a replay by
BAR0 offset cannot give; a write to TMSLOW that puts the core in reset
resets the MAC control of a model that has one (the virtual chip's), as
MACCONTROL_RESET in boardd.py on the AI chips. The rest of a core is the
model it wraps, or the capture.
"""

SSB_TMSLOW, SSB_IDHIGH = 0xF98, 0xFFC
SSB_TMSLOW_RESET = 0x1
MACCONTROL_RESET = 0
CORE_SIZE = 0x1000
SSB_ENUM_BASE = 0x18000000


class SsbAgent:
    def __init__(self, idhigh, inner=None):
        self.idhigh, self.inner = idhigh, inner

    def models(self, off, bits):
        if off == SSB_IDHIGH and bits == 32:
            return True
        if self.inner is None:
            return False
        return not hasattr(self.inner, "models") or self.inner.models(off, bits)

    def mmio_read(self, off, bits):
        if off == SSB_IDHIGH and bits == 32:
            return self.idhigh
        return self.inner.mmio_read(off, bits)

    def mmio_write(self, off, val, bits):
        if off == SSB_TMSLOW and val & SSB_TMSLOW_RESET and hasattr(self.inner, "macctl"):
            self.inner.macctl = MACCONTROL_RESET
        if self.inner is not None:
            self.inner.mmio_write(off, val, bits)

    def __getattr__(self, name):
        if self.inner is None:
            raise AttributeError(name)
        return getattr(self.inner, name)


def wrap(cores, idhighs):
    """The cores of a board with idhighs[i] the IDHIGH of the core at the
    backplane's i-th address."""
    for i, idhigh in enumerate(idhighs):
        addr = SSB_ENUM_BASE + i * CORE_SIZE
        cores[addr] = SsbAgent(idhigh, cores.get(addr))
