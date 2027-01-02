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
"""PHY and radio models: a register file plus behaviours, each owning some
registers. What a PHY or radio type does is the list of its behaviours;
devcheck.py measures each against captures.

A device may have a source, source(addr): the value the board would give a
host read of a register, from a capture, or None. A host read
(host_read()) of a register no behaviour owns then reads the source's value
but for the bits that read back as written, `rw[addr]` (all of them where
rw has no entry), once the register has been written; of a register a
behaviour owns, the source's where the behaviour does not know the value.
What a host read returns is what the ucode reads after it. calibrated()
learns rw, and the table cells the hardware changes, from a capture."""

import vchip


class Device(vchip.RegisterFile):
    """now() is the time in microseconds, set by whoever runs the device."""

    def __init__(self, name, behaviours=(), initial=None):
        super().__init__(name, initial)
        self.now = lambda: 0
        self.source = None
        self.rw = {}
        self.wrote = set()
        self.owner = {}
        for b in behaviours:
            b.device = self
            for reg in b.registers:
                self.owner[reg] = b

    def read(self, addr):
        b = self.owner.get(addr)
        return b.read(addr) if b else super().read(addr)

    def write(self, addr, value):
        b = self.owner.get(addr)
        if b:
            b.write(addr, value & 0xFFFF)
        else:
            self.wrote.add(addr)
            super().write(addr, value)

    def host_read(self, addr):
        """A host read: the source is asked every time, so that a source
        that answers in order stays in step with the host."""
        b = self.owner.get(addr)
        if self.source is None:
            return self.read(addr)
        value = self.source(addr)
        if b:
            known = b.known(addr)
            got = b.read(addr)
            if known or value is None:
                return got
            b.observe(addr, value)
            return value
        if value is None:
            return super().read(addr)
        if addr in self.wrote:
            mask = self.rw.get(addr, 0xFFFF)
            value = (self.regs.get(addr, 0) & mask) | (value & ~mask & 0xFFFF)
        self.regs[addr] = value
        return value

    def known(self, addr):
        b = self.owner.get(addr)
        return b.known(addr) if b else super().known(addr)

    def observe(self, addr, value):
        b = self.owner.get(addr)
        if b:
            b.observe(addr, value & 0xFFFF)
        else:
            super().observe(addr, value)

    def latch(self, addr, bits=0):
        b = self.owner.get(addr)
        return b.latch(bits) if isinstance(b, WriteOneClear) else None

    def waiting(self):
        return any(b.waiting() for b in dict.fromkeys(self.owner.values()))

    def next_change(self):
        times = [b.next_change() for b in dict.fromkeys(self.owner.values())]
        times = [t for t in times if t is not None]
        return min(times) if times else None

    def snapshot(self):
        return (super().snapshot(),
                tuple(b.snapshot() for b in dict.fromkeys(self.owner.values())))


class TablePort:
    """Tables reached through an id register, an offset register and data
    ports: a 32-bit cell is written HI then LO, LO storing the cell and
    stepping the offset; a read of LO fetches the cell, steps the offset and
    latches the high half for HI. The alternate port moves 16 bits a step.
    Without an id register the offset register holds the whole address,
    table << 10 | offset, and steps as one."""

    def __init__(self, id_reg, offset_reg, lo, hi, alt=None):
        self.id_reg, self.offset_reg, self.lo, self.hi, self.alt = id_reg, offset_reg, lo, hi, alt
        self.registers = tuple(r for r in (id_reg, offset_reg, lo, hi, alt) if r is not None)
        self.tables = {}
        self.table_id = self.offset = 0
        self.hi_in = self.hi_out = 0
        self.hi_known = True        # hi_out is the cell's, not a guess
        self.volatile = set()       # (table, offset) of cells the hardware changes

    def cell(self):
        return self.tables.setdefault(self.table_id, {})

    def step(self):
        self.offset = (self.offset + 1) & 0xFFFF

    def write(self, addr, value):
        if addr == self.id_reg:
            self.table_id = value
        elif addr == self.offset_reg:
            self.offset = value
        elif addr == self.hi:
            self.hi_in = value
        elif addr == self.lo:
            self.cell()[self.offset] = self.hi_in << 16 | value
            self.hi_in = 0
            self.step()
        else:
            self.cell()[self.offset] = value
            self.step()

    def read(self, addr):
        if addr == self.id_reg:
            return self.table_id
        if addr == self.offset_reg:
            return self.offset
        if addr == self.hi:
            return self.hi_out
        known = self.cell_known()
        value = self.cell().get(self.offset, 0)
        self.step()
        if addr == self.lo:
            self.hi_out, self.hi_known = value >> 16, known
        return value & 0xFFFF

    def cell_known(self):
        return self.offset in self.cell() and (self.table_id, self.offset) not in self.volatile

    def known(self, addr):
        if addr in (self.id_reg, self.offset_reg):
            return True
        if addr == self.hi:
            return self.hi_known
        return self.cell_known()

    def learn(self, addr, value):
        """A captured read: the cell is volatile where it differs from what
        was written there."""
        if addr in (self.lo, self.alt):
            cell = self.cell().get(self.offset)
            if cell is not None and (cell & 0xFFFF if addr == self.lo else cell) != value:
                self.volatile.add((self.table_id, self.offset))
        elif addr == self.hi and self.hi_out != value:
            self.volatile.add((self.table_id, (self.offset - 1) & 0xFFFF))
        if addr != self.hi:
            self.read(addr)
        if addr in (self.lo, self.alt, self.hi):
            self.observe(addr, value)

    def observe(self, addr, value):
        """A captured read: the cell read holds that value (the read stepped
        the offset already; a read of the high half follows the low one's)."""
        off = (self.offset - 1) & 0xFFFF
        old = self.cell().get(off, 0)
        if addr in (self.lo, self.alt):
            self.cell()[off] = old & ~0xFFFF | value if addr == self.lo else value
        elif addr == self.hi:
            self.hi_out, self.hi_known = value, True
            self.cell()[off] = old & 0xFFFF | value << 16

    def waiting(self):
        return False

    def next_change(self):
        return None

    def snapshot(self):
        return (self.table_id, self.offset, {t: dict(c) for t, c in self.tables.items()})


class BusyBits:
    """A command register whose bits stay set for `us` microseconds after a
    write that sets them, then clear; the `taken` bits of a write never read
    back."""

    def __init__(self, reg, bits, us, taken=0):
        self.reg, self.bits, self.us, self.taken = reg, bits, us, taken
        self.registers = (reg,)
        self.value = None
        self.since = None

    def write(self, addr, value):
        self.value = value & ~self.taken
        self.since = self.device.now() if value & self.bits else None

    def read(self, addr):
        if self.since is not None and self.device.now() - self.since >= self.us:
            self.value &= ~self.bits
            self.since = None
        return self.value or 0

    def known(self, addr):
        return self.value is not None

    def observe(self, addr, value):
        self.value = value
        if not value & self.bits:
            self.since = None

    def waiting(self):
        return self.since is not None and self.device.now() - self.since < self.us

    def next_change(self):
        return self.since + self.us if self.waiting() else None

    def snapshot(self):
        return (self.value, self.since)


class IqEstimate(BusyBits):
    """An I/Q estimator whose START bits clear once the sample count (the
    `samcnt` register, written before the start) is taken at `msps`
    million samples a second; the count reads 0 where nothing wrote it."""

    def __init__(self, reg, bits, samcnt, msps):
        super().__init__(reg, bits, us=0)
        self.samcnt, self.msps = samcnt, msps

    def write(self, addr, value):
        self.us = self.device.read(self.samcnt) / self.msps
        super().write(addr, value)


class BusyByCommand(BusyBits):
    """BusyBits whose time is the command's: `times` by the written value's
    `mask` bits, `us` for a command not in it."""

    def __init__(self, reg, bits, us, times, mask):
        super().__init__(reg, bits, us)
        self.default, self.times, self.mask = us, times, mask

    def write(self, addr, value):
        self.us = self.times.get(value & self.mask, self.default)
        super().write(addr, value)


class SamplePlay:
    """A sample player: `start` written to `cmd` sets `playing` in `stat`
    until `stop` is; the command's bits read back clear, `stat` reads only
    the player's state."""

    def __init__(self, cmd, stat, start, stop, playing):
        self.cmd, self.stat, self.start, self.stop, self.playing = cmd, stat, start, stop, playing
        self.registers = (cmd, stat)
        self.value = None
        self.on = False

    def write(self, addr, value):
        if addr != self.cmd:
            return
        self.value = value & ~(self.start | self.stop)
        if value & self.stop:
            self.on = False
        elif value & self.start:
            self.on = True

    def read(self, addr):
        if addr == self.stat:
            return self.playing if self.on else 0
        return self.value or 0

    def known(self, addr):
        return addr == self.stat or self.value is not None

    def observe(self, addr, value):
        if addr == self.stat:
            self.on = bool(value & self.playing)
        else:
            self.value = value

    def waiting(self):
        return False

    def next_change(self):
        return None

    def snapshot(self):
        return (self.value, self.on)


class StatusBits:
    """A register that reads `status` on top of what was written while the
    `trigger` bits are written set."""

    def __init__(self, reg, trigger, status):
        self.reg, self.trigger, self.status = reg, trigger, status
        self.registers = (reg,)
        self.value = None

    def write(self, addr, value):
        self.value = value

    def read(self, addr):
        value = self.value or 0
        return value | self.status if value & self.trigger else value

    def known(self, addr):
        return self.value is not None

    def observe(self, addr, value):
        self.value = value

    def waiting(self):
        return False

    def next_change(self):
        return None

    def snapshot(self):
        return self.value


class DoneAfter:
    """A calibration started by `bits` written set in `start`: the `done`
    bits of `status` read set `us` microseconds later, until the `keep` bits
    (default `bits`) are written clear. The status register's other bits
    read as written."""

    def __init__(self, start, bits, status, done, us, keep=None):
        self.start, self.bits, self.status, self.done, self.us = start, bits, status, done, us
        self.keep = bits if keep is None else keep
        self.registers = (start, status)
        self.values = {}
        self.since = None

    def write(self, addr, value):
        self.values[addr] = value
        if addr == self.start:
            if not value & self.keep:
                self.since = None
            elif value & self.bits and self.since is None:
                self.since = self.device.now()

    def read(self, addr):
        value = self.values.get(addr, 0)
        if addr == self.status and self.since is not None and \
                self.device.now() - self.since >= self.us:
            value |= self.done
        return value

    def known(self, addr):
        return addr in self.values or addr == self.status and self.since is not None

    def observe(self, addr, value):
        self.values[addr] = value

    def waiting(self):
        return self.since is not None and self.device.now() - self.since < self.us

    def next_change(self):
        return self.since + self.us if self.waiting() else None

    def snapshot(self):
        return (tuple(sorted(self.values.items())), self.since)


class WriteOneClear:
    """A register whose bits the hardware sets (latch()) and a write of 1
    clears."""

    def __init__(self, reg):
        self.reg = reg
        self.registers = (reg,)
        self.value = None

    def write(self, addr, value):
        self.value = (self.value or 0) & ~value

    def read(self, addr):
        return self.value or 0

    def known(self, addr):
        return self.value is not None

    def observe(self, addr, value):
        self.value = value

    def latch(self, bits):
        self.value = (self.value or 0) | bits
        return self.value

    def waiting(self):
        return False

    def next_change(self):
        return None

    def snapshot(self):
        return self.value


# PHY types as in PHY_VER bits 11:8 (b43.h's B43_PHYTYPE_*).
PHY_BEHAVIOURS = {
    0x04: lambda: [                                                       # N
        TablePort(None, 0x072, 0x073, 0x074),
        # The RX I/Q estimate (IQEST_CMD bit 0, IQEST_SAMCNT): on the HP
        # BCM43228 (mmio-attach) 34..71 us for 0x400 samples, 408..838 for
        # 0x4000; 20 Msps gives the longer ones. wl 7.14's ucode waits on
        # it and answers no MAC suspend meanwhile.
        IqEstimate(0x129, 0x0001, samcnt=0x12B, msps=20),
        # The same capture: the TX I/Q-LO calibration's start (IQLOCAL_CMD
        # bit 15), polled until clear, by the command's low byte 606..1261
        # us for 0x34 and 0x84, the median 634, 891..1864 for 0x56 (918),
        # 1040..2157 for 0x67 (1070); a start at 0x2BE (bit 0, after the
        # AFE and RF overrides), 753..12001 us, the median 783; the RF
        # sequence's triggers (RFSEQTR) and 0x2FF bit 0, never read set
        # (the first read after them 28 and 16 us on at the earliest); the
        # sample player (SAMP_CMD start, stop; SAMP_STAT bit 0 from the
        # start to the stop: wl 6.30 stops it when it reads it).
        BusyByCommand(0x0C0, 0x8000, us=634, mask=0x00FF,
                      times={0x34: 634, 0x84: 634, 0x56: 918, 0x67: 1070}),
        BusyBits(0x2BE, 0x0001, us=783),
        BusyBits(0x0A3, 0x003F, us=0),
        BusyBits(0x2FF, 0x0001, us=0),
        SamplePlay(0x0C3, 0x0C7, start=0x0001, stop=0x0002, playing=0x0001),
    ],
    0x05: lambda: [                                                       # LP
        TablePort(None, 0x455, 0x456, 0x457),
        # The HP 550's BCM4312 (mmio-attach): the RX I/Q estimate, busy at
        # its first read and clear at the next, 147..152 us on; the TX
        # I/Q-LO calibration's start, polled 149..4376 us, 1834 the median;
        # the noise measurement's start, 6.6..19.8 ms.
        BusyBits(0x481, 0x0200, us=100),
        BusyBits(0x451, 0xC000, us=1800),
        BusyBits(0x49C, 0x0001, us=6600),
    ],
    0x07: lambda: [TablePort(None, 0x072, 0x073, 0x074)],                 # HT
    0x08: lambda: [TablePort(None, 0x455, 0x456, 0x457)],                 # LCN
    0x0A: lambda: [                                                       # LCN40
        TablePort(None, 0x455, 0x456, 0x457),
        # The HP 2230's BCM43142 (mmio-attach): the TX I/Q-LO calibration's
        # start, polled 2568..4286 us; the PAPD's, 23..872 us, bit 15 not
        # read back (0xb8a1 written, 0x38a1 then 0x38a0 read).
        BusyBits(0x451, 0x8000, us=2600),
        BusyBits(0x676, 0x0001, us=100, taken=0x8000),
    ],
    0x0B: lambda: [                                                       # AC
        TablePort(0x00D, 0x00E, 0x00F, 0x010, 0x011),
        BusyBits(0x380, 0x8000, us=200),    # RX AFE calibration: 40 us..1 ms captured
        # The RX I/Q estimator: start in 0x270 bit 0, the sample count in
        # 0x272, taken at 160 Msps (an 80 MHz channel, two samples a MHz).
        # b43-next's 80 MHz rxiqcal (0x272 = 0x3000) polls it up to ~40
        # times; 784.2's noise sample (0x272 = 0x0200, MACCMD BG_NOISE)
        # polls it 75 times over ~5.6 us here and then gives up, and its
        # sample reaches the host on the chip (the CRS min-power registers
        # 0x321-0x336 follow it), so it ends within that: 512 samples, 3.2 us.
        IqEstimate(0x270, 0x0001, samcnt=0x272, msps=160),
        WriteOneClear(0x007),               # TX errors (txe.py), measured on the RT-AC56U
    ],
}


# Radio ids as b43 reports them.
RADIO_BEHAVIOURS = {
    # The RC calibration's done bit (R2057_RCCAL_DONE_OSCCAP bit 1) after its
    # start (R2057_RCCAL_START_R1_Q1_P1 0x55 over 0x15), and the resistor
    # calibration's (R2057_RCAL_STATUS bit 0) after its (R2057_RCAL_CONFIG bit
    # 1, while bit 0 enables it). wl 7.14 on the RT-AC56U's rev 14 reads
    # neither: it stops the RC calibration 0.54 ms after each start and the
    # resistor one 0.1 ms after (attach-spinq-2g6l-40 #1310-#1327, #1268-#1270);
    # b43 polls them: done by then, a hypothesis, with a code of 0.
    0x2057: lambda: [
        DoneAfter(0x15A, 0x0040, 0x15E, 0x0002, us=500),
        DoneAfter(0x004, 0x0002, 0x163, 0x0001, us=100, keep=0x0001),
    ],
    0x2069: lambda: [
        StatusBits(0x40B, 0x0001, 0x0168),  # power-on: 0x0001 written, 0x0169 read
    ],
}


def calibrated(make, accesses):
    """A device of make() that answers a host read from its source where the
    capture's accesses ((write, register, value), replay.port_accesses())
    show the hardware changing what was written: the bits of each register
    no behaviour owns (rw), the cells of a table port."""
    probe, rw = make(), {}
    for write, addr, value in accesses:
        b = probe.owner.get(addr)
        if write:
            probe.write(addr, value)
        elif b is None:
            if addr in probe.wrote:
                rw[addr] = rw.get(addr, 0xFFFF) & ~(probe.regs.get(addr, 0) ^ value)
            probe.regs[addr] = value
        elif isinstance(b, TablePort):
            b.learn(addr, value)
    dev = make()
    dev.rw = rw
    for new, old in zip(dict.fromkeys(dev.owner.values()), dict.fromkeys(probe.owner.values())):
        if isinstance(new, TablePort):
            new.volatile = old.volatile
    return dev


def phy_device(phy_type, initial=None):
    make = PHY_BEHAVIOURS.get(phy_type)
    return Device("phy", make() if make else (), initial)


def radio_device(radio_id, initial=None):
    make = RADIO_BEHAVIOURS.get(radio_id)
    return Device("radio", make() if make else (), initial)
