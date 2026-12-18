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
"""The D11 core of a FullMAC chip with its microcode running: the virtual
chip (vchip.py) of the core's revision, driven by the chip's own firmware
(dongled.py), its PHY and radio answering from the trace of the firmware's
accesses (efw.py) where the capture shows the hardware changing what was
written, as boardd.py's do from a host's capture.

The ucode and the initvals are what the firmware uploads. QEMU lets the
firmware's idle time pass at once, seconds of it: of a wait longer than
MAX_RUN_US the PSM runs that much, and the clock jumps over the rest, its
timers late rather than run through. A register the
chip has no meaning for (vchip.Chip.models()) answers from the trace where
the trace read it: the BMC's, the AQM's, the PHY PLL's of rev 65. The trace
gives PHY_VER and MACCONTROL as the firmware first read them.
"""

import boardd
import core
import devices
import efw
import replay
import vchip

MAX_RUN_US = 20000


class Core:
    def __init__(self, path, corerev, event=None, psm_mhz=8.0, access_us=0):
        self.replay = replay.Replay(efw.accesses(path))
        self.current = None
        phy_ver = boardd.first_read(self.replay, boardd.PHY_VER, 16)
        phy_type = phy_ver >> 8 & 0xF
        phy = devices.calibrated(lambda: devices.phy_device(phy_type),
                                 self.replay.port_accesses("phy"))
        radio = devices.calibrated(lambda: devices.radio_device(None),
                                   self.replay.port_accesses("radio"))
        phy.source = radio.source = self.source
        self.chip = vchip.Chip([], core.for_corerev(corerev), {"phy": phy, "radio": radio},
                               tx=boardd.TX_ENGINE, mhz=psm_mhz, phy_version=phy_ver,
                               skip_time_waits=True, nap_us=boardd.NAP_US,
                               access_us=access_us, event=event)
        self.chip.macctl = boardd.first_read(self.replay, boardd.MACCONTROL, 32)

    def reset(self):
        self.chip.macctl = boardd.MACCONTROL_RESET

    def source(self, *_):
        """The trace's value of the read the chip is answering."""
        return self.replay.value(*self.current) if self.current else None

    def mmio_read(self, off, bits):
        if not self.chip.models(off, bits):
            val = self.replay.value(off, bits)
            if val is not None:
                self.replay.follow(False, bits, off, val)
                return val
        self.current = (off, bits)
        try:
            val = self.chip.mmio_read(off, bits)
        finally:
            self.current = None
        self.replay.follow(False, bits, off, val)
        return val

    def mmio_write(self, off, val, bits):
        self.chip.mmio_write(off, val, bits)
        self.replay.write(off, val, bits)

    def advance(self, us):
        run = min(us, MAX_RUN_US)
        self.chip.advance(run)
        if us > run:
            self.chip.clock += int((us - run) * self.chip.mhz)

    def line(self):
        spr = self.chip.m.spr
        mask = spr.get(vchip.SPR_IRQMASK_LO, 0) | spr.get(vchip.SPR_IRQMASK_HI, 0) << 16
        return bool(self.chip.irq_reason() & mask)

    def report(self, out):
        self.chip.report(out)
        self.replay.report(out)
