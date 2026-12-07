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
"""The backplane of an AI chip as a driver attaching to it finds it: the
enumeration ROM, ChipCommon with its PMU, the cores' wrappers and the PCIe
core's indirect ports. Cores of a Board (board.py) at their backplane
addresses; each answers the registers it gives a meaning to (models()) and
leaves the rest to the board's fallback, the capture.

CHIPS describes a chip: its EROM components, ChipCommon's identification
and capabilities, and the values the registers hold before the driver
writes them. The EROM is generated from the components in aidmp.h's
layout: CIA, CIB, a master port descriptor per master port, the address
descriptors of each slave port, then the master and slave wrappers.
"""

ER_VALID, ER_CI, ER_MP, ER_ADD, ER_END = 1, 0, 2, 4, 0xE
AD_ST_SLAVE, AD_ST_BRIDGE, AD_ST_SWRAP, AD_ST_MWRAP = 0x00, 0x40, 0x80, 0xC0
AD_SZ = {0x1000: 0x00, 0x2000: 0x10, 0x4000: 0x20}
AD_SZ_SZD, AD_AG32, SD_SG32 = 0x30, 0x08, 0x08
CORE_SIZE = 0x1000

MFG_ARM, MFG_BRCM = 0x43B, 0x4BF

CCS_ALPAVAIL, CCS_HTAVAIL = 0x10000, 0x20000
OTPS_READY = 0x1000
PST_HTAVAIL, PST_ALPAVAIL = 0x4, 0x8
ILP_HZ = 32768
MDIOCTL_ACCESS_DONE = 0x100
MDIODATA_WRITE, MDIODATA_READ = 0x10000000, 0x20000000
MDIODATA_BLK_ADDR = 0x1F
MDIOCTL2_REGADDR_SHF, MDIODATA2_DEVADDR_SHF = 8, 4
MDIODATA2_DONE, MDIODATA2_MASK = 0x80000000, 0x7FFFFFFF


class Component:
    """An EROM component. slaves: per slave port, its regions as (address,
    size, bridge); masters: the master port IDs; mwraps, swraps: wrapper
    addresses."""

    def __init__(self, mfg, cid, rev, slaves, masters=(), mwraps=(), swraps=()):
        self.mfg, self.cid, self.rev = mfg, cid, rev
        self.slaves, self.masters = slaves, masters
        self.mwraps, self.swraps = mwraps, swraps

    @property
    def base(self):
        return self.slaves[0][0][0]

    @property
    def wrapper(self):
        return (self.mwraps or self.swraps or (None,))[0]


def asd(sp, st, addr, size):
    """An address descriptor and the words that follow it."""
    lo, hi = addr & 0xFFFFFFFF, addr >> 32
    word = (lo & 0xFFFFF000) | sp << 8 | st | ER_ADD | ER_VALID
    if hi:
        word |= AD_AG32
    words = [word, hi] if hi else [word]
    if size in AD_SZ:
        words[0] |= AD_SZ[size]
        return words
    words[0] |= AD_SZ_SZD
    szl, szh = size & 0xFFFFFFFF, size >> 32
    words.append((szl & 0xFFFFF000) | (SD_SG32 if szh else 0))
    if szh:
        words.append(szh)
    return words


def erom(components):
    words = []
    for c in components:
        nsp, nmw, nsw, nmp = len(c.slaves), len(c.mwraps), len(c.swraps), len(c.masters)
        words.append(c.mfg << 20 | c.cid << 8 | ER_CI | ER_VALID)
        words.append(c.rev << 24 | nsw << 19 | nmw << 14 | nsp << 9 | nmp << 4 |
                     ER_CI | ER_VALID)
        for mui in c.masters:
            words.append(mui << 8 | ER_MP | ER_VALID)
        for sp, regions in enumerate(c.slaves):
            for addr, size, bridge in regions:
                words += asd(sp, AD_ST_BRIDGE if bridge else AD_ST_SLAVE, addr, size)
        for i, addr in enumerate(c.mwraps):
            words += asd(i, AD_ST_MWRAP, addr, CORE_SIZE)
        fwp = 0 if nsp == 1 else 1
        for i, addr in enumerate(c.swraps):
            words += asd(fwp + i, AD_ST_SWRAP, addr, CORE_SIZE)
    words.append(ER_END | ER_VALID)
    return words


class Registers:
    """A core's registers that read back what was written, from initial
    values; MODELLED are the offsets it answers itself."""
    MODELLED = frozenset()

    def __init__(self, init=None):
        self.regs = dict(init or {})

    def models(self, off, bits):
        return off in self.MODELLED

    def mmio_read(self, off, bits):
        return self.read(off) & ((1 << bits) - 1)

    def mmio_write(self, off, val, bits):
        if off in self.MODELLED:
            self.write(off, val)

    def read(self, off):
        return self.regs.get(off, 0)

    def write(self, off, val):
        self.regs[off] = val


class Rom(Registers):
    def __init__(self, words):
        super().__init__({4 * i: w for i, w in enumerate(words)})
        self.MODELLED = frozenset(range(0, CORE_SIZE, 4))

    def write(self, off, val):
        pass


class Wrapper(Registers):
    """An agent: ioctrl, resetctrl, resetstatus, the core's interrupt line
    in oobselouta30 and, where the chip gives it, iostatus. A write that
    puts the core in reset (resetctrl bit 0) calls on_reset."""
    MODELLED = frozenset((0x100, 0x408, 0x800, 0x804))
    RESETCTRL = 0x800

    def __init__(self, flag, iostatus=None):
        super().__init__({0x100: flag})
        self.on_reset = None
        if iostatus is not None:
            self.regs[0x500] = iostatus
            self.MODELLED = self.MODELLED | {0x500}

    def write(self, off, val):
        if off == self.RESETCTRL and val & 1 and self.on_reset:
            self.on_reset()
        if off not in (0x100, 0x500, 0x804):
            super().write(off, val)


class ChipCommon(Registers):
    """Identification and the EROM's address, which a driver reads before
    a capture of it can start, the chip status where the chip gives it (a
    capture reads 0x2C under the EROM's window too), the core clock status,
    the OTP's ready bit where the chip names the PMU resource that powers
    the OTP, and the PMU: the clocks and the resources are there as soon as
    they are asked for, the PMU timer counts the ILP clock, the PMU's
    control registers behind their address/data pairs read back what was
    written, the PLL's from the chip's values where it gives them. The rest
    is the capture's."""
    INDIRECT = {0x654: 0x650, 0x65C: 0x658, 0x664: 0x660}
    READONLY = frozenset((0x000, 0x004, 0x0AC, 0x0FC, 0x604, 0x608, 0x60C, 0x614))

    MODELLED = frozenset((0x000, 0x004, 0x0AC, 0x0FC, 0x1E0, 0x604, 0x608,
                          0x60C, 0x614, 0x618, 0x61C, 0x650, 0x658, 0x660))

    def __init__(self, chip):
        super().__init__({0x000: chip["chipid"], 0x004: chip["caps"],
                          0x0AC: chip.get("caps_ext", 0), 0x0FC: chip["erom"],
                          0x604: chip["pmucaps"]})
        self.indirect = {data: {} for data in self.INDIRECT}
        self.indirect[0x664].update(chip.get("pllctl", {}))
        self.us = 0.0
        if "chipst" in chip:
            self.regs[0x02C] = chip["chipst"]
            self.MODELLED = self.MODELLED | {0x02C}
            self.READONLY = self.READONLY | {0x02C}
        self.otp_res = chip.get("otp_res")
        if self.otp_res is not None:
            self.MODELLED = self.MODELLED | {0x010}
            self.READONLY = self.READONLY | {0x010}

    def models(self, off, bits):
        if off in self.INDIRECT:
            return self.regs.get(self.INDIRECT[off], 0) in self.indirect[off]
        return off in self.MODELLED

    def mmio_write(self, off, val, bits):
        if off in self.MODELLED or off in self.INDIRECT:
            self.write(off, val)

    def advance(self, us):
        self.us += us

    def read(self, off):
        if off == 0x1E0:
            return self.regs.get(off, 0) | CCS_ALPAVAIL | CCS_HTAVAIL
        if off == 0x608:
            return PST_HTAVAIL | PST_ALPAVAIL
        if off == 0x60C:
            return self.regs.get(0x618, 0) | self.regs.get(0x61C, 0)
        if off == 0x010:
            return OTPS_READY if self.read(0x60C) & 1 << self.otp_res else 0
        if off == 0x614:
            return int(self.us * ILP_HZ / 1e6) & 0xFFFFFFFF
        if off in self.INDIRECT:
            return self.indirect[off].get(self.regs.get(self.INDIRECT[off], 0), 0)
        return super().read(off)

    def write(self, off, val):
        if off in self.READONLY:
            return
        if off in self.INDIRECT:
            self.indirect[off][self.regs.get(self.INDIRECT[off], 0)] = val
            return
        super().write(off, val)


class ClockControl:
    """A core's clk_ctl_st (0x1E0) in front of the core's own model: what
    the driver writes, with the clocks and the external resources up and
    the backplane on HT, as the R6400 captures read it once the PMU has
    brought them up. Everything else is the core's."""
    CLK_CTL_ST = 0x1E0
    STATUS = 0x070B0000

    def __init__(self, core):
        self.core = core
        self.clk_ctl = 0

    def __getattr__(self, name):
        return getattr(self.core, name)

    def models(self, off, bits):
        return off == self.CLK_CTL_ST or (not hasattr(self.core, "models") or
                                          self.core.models(off, bits))

    def mmio_read(self, off, bits):
        if off == self.CLK_CTL_ST:
            return self.clk_ctl | self.STATUS
        return self.core.mmio_read(off, bits)

    def mmio_write(self, off, val, bits):
        if off == self.CLK_CTL_ST:
            self.clk_ctl = val & 0xFFFF
        else:
            self.core.mmio_write(off, val, bits)


class PCIeCore(Registers):
    """The PCIe gen1 core's indirect ports: its configuration space
    (configaddr/data) and the protocol layers' registers (pcieindaddr/data)
    read back what was written there and leave the rest to the capture; the
    SERDES behind MDIO keeps what was written by device, block and
    register, and a transaction is done as soon as it is started."""
    MODELLED = frozenset((0x120, 0x124, 0x128, 0x12C, 0x130, 0x134))

    def __init__(self):
        super().__init__()
        self.config = {}
        self.ind = {}
        self.serdes = {}
        self.block = {}

    def models(self, off, bits):
        if off == 0x124:
            return self.regs.get(0x120, 0) & 0xFFC in self.config
        if off == 0x134:
            return self.regs.get(0x130, 0) in self.ind
        return off in self.MODELLED

    def read(self, off):
        if off == 0x124:
            return self.config.get(self.regs.get(0x120, 0) & 0xFFC, 0)
        if off == 0x128:
            return self.regs.get(off, 0) | MDIOCTL_ACCESS_DONE
        if off == 0x134:
            return self.ind.get(self.regs.get(0x130, 0), 0)
        return super().read(off)

    def write(self, off, val):
        if off == 0x124:
            self.config[self.regs.get(0x120, 0) & 0xFFC] = val
        elif off == 0x134:
            self.ind[self.regs.get(0x130, 0)] = val
        elif off == 0x12C:
            self.mdio(val)
        else:
            super().write(off, val)

    def mdio(self, val):
        dev, reg = val >> 23 & 0x1F, val >> 18 & 0x1F
        key = (dev, self.block.get(dev, 0), reg)
        if val & MDIODATA_WRITE:
            if reg == MDIODATA_BLK_ADDR:
                self.block[dev] = val & 0xFFFF
            self.serdes[key] = val & 0xFFFF
            self.regs[0x12C] = val
        elif val & MDIODATA_READ:
            self.regs[0x12C] = (val & ~0xFFFF) | self.serdes.get(key, 0)


class PCIe2Core(Registers):
    """The PCIe gen2 core's indirect port: its configuration space and the
    private registers after it (configaddr/configdata) read back what was
    written there and leave the rest to the capture; the SERDES behind MDIO
    (mdiocontrol, mdiowrdata, mdiorddata) keeps what was written by block and
    register, and a transaction is done as soon as it is started."""
    MODELLED = frozenset((0x120, 0x124, 0x128, 0x12C, 0x130))
    CONFIG_MASK = 0x1FFC

    def __init__(self):
        super().__init__()
        self.config = {}
        self.serdes = {}
        self.block = 0

    def models(self, off, bits):
        if off == 0x124:
            return self.regs.get(0x120, 0) & self.CONFIG_MASK in self.config
        return off in self.MODELLED

    def mdio_reg(self):
        return self.regs.get(0x128, 0) >> MDIOCTL2_REGADDR_SHF & 0xFFFF

    def read(self, off):
        if off == 0x124:
            return self.config.get(self.regs.get(0x120, 0) & self.CONFIG_MASK, 0)
        if off == 0x12C:
            return self.regs.get(off, 0) & ~MDIODATA2_DONE
        if off == 0x130:
            return self.serdes.get((self.block, self.mdio_reg()), 0)
        return super().read(off)

    def write(self, off, val):
        if off == 0x124:
            self.config[self.regs.get(0x120, 0) & self.CONFIG_MASK] = val
        elif off == 0x12C:
            data = val & MDIODATA2_MASK
            if self.mdio_reg() == MDIODATA_BLK_ADDR:
                self.block = data >> MDIODATA2_DEVADDR_SHF
            else:
                self.serdes[(self.block, self.mdio_reg())] = data
            self.regs[0x12C] = data
        elif off != 0x130:
            super().write(off, val)


def ns(base, cid, rev, mui, wrap, extra=()):
    return Component(MFG_BRCM, cid, rev, [[(base, CORE_SIZE, False)], *extra],
                     masters=(mui,), mwraps=(wrap,))


def ai_components(cc_rev, d11_rev, pcie_rev):
    """ChipCommon, the D11, the PCIe gen1 core and the ARM interconnect as
    the 4331 and the 4313 lay them out."""
    return [
        ns(0x18000000, 0x800, cc_rev, 0, 0x18100000),
        ns(0x18001000, 0x812, d11_rev, 1, 0x18101000),
        Component(MFG_BRCM, 0x820, pcie_rev,
                  [[(0x18002000, CORE_SIZE, False)],
                   [(0x08000000, 0x08000000, False),
                    (1 << 63, 1 << 63, False)]],
                  masters=(2,), mwraps=(0x18102000,), swraps=(0x18103000,)),
        Component(MFG_ARM, 0x135, 0, [[(0x18000000, 0x4000, True)]],
                  swraps=(0x18104000,)),
        Component(MFG_ARM, 0x135, 0, [[(0x18100000, 0x9000, True)]],
                  swraps=(0x18105000,)),
        Component(MFG_ARM, 0x367, 0, [[(0x18106000, CORE_SIZE, False)]]),
        Component(MFG_ARM, 0x366, 0, [[(0x18107000, CORE_SIZE, False)]]),
        Component(MFG_ARM, 0x301, 0, [[(0x18003000, CORE_SIZE, False)]]),
        Component(MFG_ARM, 0xFFF, 0,
                  [[(0x00000000, 0x08000000, False),
                    (0x10000000, 0x08000000, False),
                    (0x18004000, 0x000FC000, False),
                    (0x18109000, (1 << 63) - 0x18109000, False)]],
                  swraps=(0x18108000,)),
    ]


# BCM4331: the EROM as FreeBSD's bhnd(4) enumerates it (landonf/freebsd
# wiki, BCM43xx BHND Hardware); chip revision, package and PMU capabilities
# as bcma reports them on the 4331 radios of routers; the D11's iostatus
# (DMA64) as the R6400 v2 attach capture reads it.
# BCM4313: the identification, capabilities, chip status, EROM and the
# D11's iostatus as the Compaq CQ57's attach capture reads them.
CHIPS = {
    "4313": {
        "chipid": 1 << 28 | 3 << 24 | 8 << 20 | 1 << 16 | 0x4313,
        "caps": 0x58500009,
        "caps_ext": 0x1,
        "chipst": 0x2,
        "pmucaps": 0x084C3008,
        "erom": 0x18107000,
        "host": 0x18002000,
        "d11": (0x18001000, 24),
        "iostatus": {0x18101000: 0x100C},
        "components": ai_components(0x24, 0x18, 0x11),
    },
    "4331": {
        "chipid": 1 << 28 | 3 << 24 | 8 << 20 | 2 << 16 | 0x4331,
        "caps": 0x10000000,
        "pmucaps": 0x108C260A,
        "erom": 0x18107000,
        "host": 0x18002000,
        "d11": (0x18001000, 29),
        "iostatus": {0x18101000: 0x100C},
        "components": ai_components(0x25, 0x1D, 0x13),
    },
}

# BCM43217: the 4331's layout, with the core revisions bcma reports for a
# chip revision 0, package 8 (the log in kernel commit ed96c03ec013):
# ChipCommon 0x27, D11 0x1E, PCIe 0x14. The PMU capabilities are the 4331's,
# which wl drives on the same paths (hndpmu.c), not a reading.
CHIPS["43217"] = dict(CHIPS["4331"],
                      chipid=1 << 28 | 3 << 24 | 8 << 20 | 0 << 16 | 43217,
                      d11=(0x18001000, 30),
                      components=ai_components(0x27, 0x1E, 0x14))

# BCM4360: the cores and revisions bcma reports on a BCM4352 of chip revision
# 3, package 0, the 4360's two-stream variant (Launchpad bug 1119842):
# ChipCommon 0x2B, D11 0x2A, ARM CR4 2, PCIe gen2 1, USB 2.0 device 0x11. The
# addresses follow the 4331's layout with those five cores, not a reading: no
# capture of the R7000 holds the attach. The PMU capabilities are the 4331's
# and the D11's iostatus the R6400 v2's, until a reading of a 4360 gives them.
# The OTP is powered by resource 8 (sbchipc.h's RES4360_OTP_PU). The radio is
# a 2069 rev 4 (wl's revinfo on the R7000), its revision and id in registers
# 0 and 1 as b43 reads them on corerev 42. PHY register 0x00B, whose bits 2:0
# wl takes for the number of cores, is the R7000's cold-2g20 capture's. PLL
# control 2 makes the BB PLL's VCO 960 MHz on the 40 MHz crystal wl assumes
# (si_pmu_get_bb_vcofreq()), not a reading: with 0 wl divides by zero.
CHIPS["4360"] = {
    "chipid": 1 << 28 | 5 << 24 | 0 << 20 | 3 << 16 | 0x4360,
    "caps": 0x10000000,
    "pmucaps": 0x108C260A,
    "erom": 0x18109000,
    "host": 0x18003000,
    "pcie_gen": 2,
    "otp_res": 8,
    "pllctl": {2: 24 << 7},
    "radio": (0x2069, {0x0: 0x0004, 0x1: 0x2069}),
    "phy": {0x00B: 0x2BDB},
    "d11": (0x18001000, 42),
    "iostatus": {0x18101000: 0x100C},
    "components": [
        ns(0x18000000, 0x800, 0x2B, 0, 0x18100000),
        ns(0x18001000, 0x812, 0x2A, 1, 0x18101000),
        ns(0x18002000, 0x83E, 0x02, 2, 0x18102000),
        Component(MFG_BRCM, 0x83C, 0x01,
                  [[(0x18003000, CORE_SIZE, False)],
                   [(0x08000000, 0x08000000, False),
                    (1 << 63, 1 << 63, False)]],
                  masters=(3,), mwraps=(0x18103000,), swraps=(0x18105000,)),
        ns(0x18004000, 0x81A, 0x11, 4, 0x18104000),
        Component(MFG_ARM, 0x135, 0, [[(0x18000000, 0x5000, True)]],
                  swraps=(0x18106000,)),
        Component(MFG_ARM, 0x135, 0, [[(0x18100000, 0xB000, True)]],
                  swraps=(0x18107000,)),
        Component(MFG_ARM, 0x367, 0, [[(0x18108000, CORE_SIZE, False)]]),
        Component(MFG_ARM, 0x366, 0, [[(0x18109000, CORE_SIZE, False)]]),
        Component(MFG_ARM, 0x301, 0, [[(0x18005000, CORE_SIZE, False)]]),
        Component(MFG_ARM, 0xFFF, 0,
                  [[(0x00000000, 0x08000000, False),
                    (0x10000000, 0x08000000, False),
                    (0x18006000, 0x000FA000, False),
                    (0x1810B000, (1 << 63) - 0x1810B000, False)]],
                  swraps=(0x1810A000,)),
    ],
}


def wrapper(name, base):
    """The wrapper of the chip's core at base."""
    for c in CHIPS[name]["components"]:
        if any(addr == base for port in c.slaves for addr, _size, _bridge in port):
            return c.wrapper
    return None


def cores(name):
    """The chip's modelled cores by backplane address: the EROM, ChipCommon,
    the PCIe core's ports and every wrapper, with the Broadcom cores'
    interrupt line their index."""
    chip = CHIPS[name]
    out = {chip["erom"]: Rom(erom(chip["components"]))}
    out[0x18000000] = ChipCommon(chip)
    out[chip["host"]] = PCIe2Core() if chip.get("pcie_gen") == 2 else PCIeCore()
    for idx, c in enumerate(chip["components"]):
        for addr in (*c.mwraps, *c.swraps):
            out[addr] = Wrapper(idx if c.mfg == MFG_BRCM else 0,
                                chip.get("iostatus", {}).get(addr))
    return out
