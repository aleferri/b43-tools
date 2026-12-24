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
"""What the driver programmed the radio to do, against the channel it says it
is on: the errors a register file takes without a word and a real board
answers with silence.

The channel is the driver's own, B43_SHM_SH_CHAN (wl writes it in b43's
format before corerev 40: the centre, 0x100 at 5 GHz, 0x200 at 40 MHz). The
rest is what it wrote to the PHY, the radio, their tables, MACCONTROL and the
core's I/O control. RULES judges it each time the MAC is enabled, FRAME_RULES
each frame that goes on the air. A complaint is given once, and again when it
comes back.

The synthesizer of radio 2057 (N-PHY rev 7 on) runs at MMD (0x02D:0x02C)
times the step its reference 0x022 gives: 1 MHz at 0x30, 5 at 0x20, 10 at
0x10. So on every row of the channel tables of radio revs 9 and 14.

A rule marked DEAF costs the traffic: nothing the peers send is received and
nothing sent is heard. The others only complain: what they cost on a board is
not known.

On the virtual chip attach() does it (boardd.py, unless --no-rfcheck). Alone
it reads a capture, mmio2ops' lines:

    rfcheck.py CAPTURE [--corerev N] [--phy-type T]
"""

import argparse
import collections
import re
import sys

import txe
import vchip

DEAF = True

SHM_CHAN = 0x00A0
CHAN_5GHZ, CHAN_40MHZ = 0x0100, 0x0200
IFSSLOT, IFSSLOT_BASE = 0x684, 510      # the slot in us, over the base
MACCTL_ENABLED, MACCTL_GMODE = 0x00000001, 0x80000000
IOCTL = 0x408
IOCTL_PHY_RESET, IOCTL_BW, IOCTL_GMODE = 0x0008, 0x00C0, 0x2000
IOCTL_BW_MHZ = {0x00: 10, 0x40: 20, 0x80: 40}

PHYTYPE_N, PHYTYPE_LCNXN = 0x04, 0x09
RADIO_2057 = 0x2057
# What the BCM43228 (corerev 30) read back of radio 0x022 after 0x10 through
# 0x3f6/0x3fa
REFMASTER_OLD_PORT = 0x30

# Radio 2057
R_REFMASTER, R_MMD0, R_MMD1, R_CASCOFFV_PU_CORE1 = 0x022, 0x02C, 0x02D, 0x0FE
SYNTH_STEP_MHZ = {0x30: 1, 0x20: 5, 0x10: 10}
# N-PHY
P_BANDCTL, P_BW2, P_PAPD_START, P_PRIMARY, P_PAPD_358 = 0x009, 0x1CF, 0x2BE, 0x310, 0x358
P_TABLE_ADDR, P_TABLE_LO, P_TABLE_HI = 0x072, 0x073, 0x074
BANDCTL_5GHZ, PRIMARY_UPPER = 0x0001, 0x8000
ANT_SWITCH_TABLE, ANT_SWITCH_5GHZ = 9, 0x10

# The PHY control words, the N-PHY's
PHY0_CORES = 0x00C0
PHY1_BW, PHY1_MODE = 0x0007, 0x0038
PHY1_BW_20L, PHY1_BW_20U = 2, 3
PHY1_MODE_CDD = 0x0008
SPR_PHYCTL1 = 0x08A
MIN_MEMBER_US = 4.0
FC_BEACON = b"\x80\0"


def centre_mhz(channel, ghz5):
    if ghz5:
        return 5000 + 5 * channel
    return 2484 if channel == 14 else 2407 + 5 * channel


class Tuning:
    """The registers as the host last wrote them; None: not written."""

    def __init__(self, corerev=None, phy_type=None):
        self.corerev, self.phy_type = corerev, phy_type
        self.phy_rev = self.radio_id = self.radio_rev = None
        self.radio_words = {}
        self.phy, self.radio, self.cells = {}, {}, set()
        self.table = 0
        self.chan = self.slot = self.macctl = self.ioctl = None
        self.old_port = set()       # radio registers written through 0x3F6

    @property
    def nphy(self):
        return self.phy_type == PHYTYPE_N

    @property
    def synth2057(self):
        return self.nphy and self.radio_id == RADIO_2057

    @property
    def ghz5(self):
        return bool(self.chan & CHAN_5GHZ)

    @property
    def width(self):
        return 40 if self.chan & CHAN_40MHZ else 20

    @property
    def centre(self):
        return centre_mhz(self.chan & 0xFF, self.ghz5)

    def synth_mhz(self):
        mmd0, mmd1 = self.radio.get(R_MMD0), self.radio.get(R_MMD1)
        step = SYNTH_STEP_MHZ.get(self.radio.get(R_REFMASTER))
        if None in (mmd0, mmd1, step):
            return None
        return ((mmd1 & 0xFF) << 8 | mmd0 & 0xFF) * step

    def phy_write(self, reg, value):
        self.phy[reg] = value
        if not self.nphy:
            return
        if reg == P_TABLE_ADDR:
            self.table = value
        elif reg == P_TABLE_LO:
            self.cells.add((self.table >> 10, self.table & 0x3FF))
            self.table = (self.table + 1) & 0xFFFF

    def radio_write(self, reg, value, old_port=False):
        self.radio[reg] = value
        (self.old_port.add if old_port else self.old_port.discard)(reg)

    def radio_seen(self, reg, value):
        """The radio's identity as the host reads it: revision, then the
        id's two bytes (corerev 24 on)."""
        if reg > 2 or self.radio_id is not None:
            return
        self.radio_words[reg] = value
        if len(self.radio_words) == 3:
            self.radio_id = (self.radio_words[2] & 0xFF) << 8 | self.radio_words[1] & 0xFF
            self.radio_rev = self.radio_words[0] & 0xF

    def phy_version(self, value):
        ptype, rev = value >> 8 & 0xF, value & 0xFF
        if ptype == PHYTYPE_LCNXN:
            ptype, rev = PHYTYPE_N, rev + 16
        self.phy_type, self.phy_rev = ptype, rev

    def io_control(self, value):
        if value & IOCTL_PHY_RESET:
            self.phy.clear()
            self.cells.clear()
        self.ioctl = value


# ---- the tuning, when the MAC is enabled ----
def synthesizer(t):
    mhz = t.synth_mhz() if t.synth2057 else None
    if mhz is not None and mhz != t.centre:
        return f"the synthesizer runs at {mhz} MHz, the channel's centre is {t.centre} MHz " \
               f"(radio 0x022 {t.radio[R_REFMASTER]:#04x})"


def radio_port(t):
    if t.nphy and t.corerev is not None and t.corerev >= 24 and t.old_port:
        return f"{len(t.old_port)} radio registers written through 0x3f6/0x3fa, " \
               f"corerev {t.corerev} has 0x3d8/0x3da"


def resampler(t):
    bw2 = t.phy.get(P_BW2) if t.synth2057 else None
    if bw2 is not None and abs(bw2 * 5 - t.centre * 2) > 2:
        return f"PHY 0x1cf is {bw2:#06x}, for {bw2 * 5 // 2} MHz, " \
               f"the channel's centre is {t.centre} MHz"


def phy_band(t):
    ctl = t.phy.get(P_BANDCTL) if t.nphy else None
    if ctl is not None and bool(ctl & BANDCTL_5GHZ) != t.ghz5:
        return f"PHY 0x009 is {ctl:#06x}, the channel is at {'5' if t.ghz5 else '2.4'} GHz"


def macctl_gmode(t):
    if t.nphy and t.corerev is not None and t.corerev >= 17 and t.macctl & MACCTL_GMODE:
        return "G mode written to MACCONTROL, the I/O control's from corerev 17"


def core_gmode(t):
    if t.nphy and t.ioctl is not None and bool(t.ioctl & IOCTL_GMODE) == t.ghz5:
        return f"the I/O control is {t.ioctl:#06x}, the channel is at {'5' if t.ghz5 else '2.4'} GHz"


def core_width(t):
    mhz = IOCTL_BW_MHZ.get(t.ioctl & IOCTL_BW) if t.nphy and t.ioctl is not None else None
    if mhz is not None and mhz != t.width:
        return f"the PHY's clock is for {mhz} MHz, the channel is {t.width} MHz wide"


def antenna_switch(t):
    if not t.synth2057:
        return None
    ours = {bool(off & ANT_SWITCH_5GHZ) for table, off in t.cells if table == ANT_SWITCH_TABLE}
    if ours and t.ghz5 not in ours:
        return f"table 9 has no cell of the {'5' if t.ghz5 else '2.4'} GHz band, bit 4 of the offset"


def slot_time(t):
    if t.nphy and t.ghz5 and t.slot is not None and t.slot != 9:
        return f"a slot of {t.slot} us at 5 GHz, 802.11 has 9"


def cascode(t):
    if t.synth2057 and t.radio_rev == 9 and t.ghz5 and t.radio.get(R_CASCOFFV_PU_CORE1):
        return f"radio 0x0fe is {t.radio[R_CASCOFFV_PU_CORE1]:#04x}, core 2's cascode power-up; " \
               "the bias filter is 0x102"


RULES = (
    ("synthesizer", synthesizer, DEAF),
    ("radio-port", radio_port, not DEAF),
    ("resampler", resampler, not DEAF),
    ("phy-band", phy_band, not DEAF),
    ("macctl-gmode", macctl_gmode, not DEAF),
    ("core-gmode", core_gmode, not DEAF),
    ("core-width", core_width, not DEAF),
    ("antenna-switch", antenna_switch, not DEAF),
    ("slot", slot_time, not DEAF),
    ("cascode", cascode, not DEAF),
)


# ---- a frame ----
class Frame:
    """A frame going out: its encoding, its PLCP, its PHY control words,
    whether it is a beacon; of an A-MPDU's member the time on the air."""

    def __init__(self, enc, plcp, word0=None, word1=None, beacon=False, member_us=None):
        self.enc, self.plcp, self.word0, self.word1 = enc, plcp, word0, word1
        self.beacon, self.member_us = beacon, member_us

    @property
    def ht40(self):
        return self.enc == txe.ENC_HT and bool(self.plcp[0] & txe.HTSIG1_BW40)


def cck_at_5ghz(t, f):
    if f.enc == txe.ENC_CCK and t.ghz5:
        return "a CCK frame at 5 GHz"


def too_wide(t, f):
    if f.ht40 and t.width == 20:
        return "a 40 MHz frame on a 20 MHz channel"


def chains(t, f):
    """A legacy OFDM frame goes out of one chain in SISO or of both in CDD: wl
    does the first at 2.4 GHz and the second at 5, its beacons included."""
    if not t.nphy or f.enc != txe.ENC_OFDM or None in (f.word0, f.word1):
        return None
    both, cdd = f.word0 & PHY0_CORES == PHY0_CORES, f.word1 & PHY1_MODE == PHY1_MODE_CDD
    if both != cdd:
        return f"an OFDM frame on {'both chains without' if both else 'one chain with'} CDD, " \
               f"PHY control words {f.word0:#06x} {f.word1:#06x}"


def wrong_half(t, f):
    upper = t.phy.get(P_PRIMARY)
    if not t.nphy or t.width != 40 or None in (upper, f.word1) or not f.beacon:
        return None
    half = f.word1 & PHY1_BW
    if half in (PHY1_BW_20L, PHY1_BW_20U) and (half == PHY1_BW_20U) != bool(upper & PRIMARY_UPPER):
        return f"the beacon on the secondary channel, PHY control word 1 {f.word1:#06x}"


def short_gi(t, f):
    if t.nphy and f.ht40 and f.plcp[3] & txe.HTSIG2_SGI:
        return "HT at 40 MHz with the short guard interval: wl sends the long one, " \
               "short A-MPDU members underflow the FIFO"


def member_spacing(t, f):
    if t.nphy and f.member_us is not None and f.member_us < MIN_MEMBER_US:
        return f"an A-MPDU member of {f.member_us:.2f} us, " \
               f"the ucode needs {MIN_MEMBER_US:g} to fetch the next"


FRAME_RULES = (
    ("cck", cck_at_5ghz, DEAF),
    ("wide", too_wide, DEAF),
    ("half", wrong_half, DEAF),
    ("chains", chains, not DEAF),
    ("sgi40", short_gi, not DEAF),
    ("spacing", member_spacing, not DEAF),
)


class RfCheck:
    """The rules on a Tuning, their complaints given to log(text)."""

    def __init__(self, tuning, log):
        self.t, self.log = tuning, log
        self.count = collections.Counter()
        self.standing = set()
        self.deaf = None            # the rule that costs all the traffic

    def complain(self, name, text, lost):
        self.count[name] += 1
        if (name, text) not in self.standing:
            self.standing.add((name, text))
            self.log(f"RF {name}: {text}{', lost' if lost else ''}")

    def clear(self, name):
        self.standing = {s for s in self.standing if s[0] != name}

    def ready(self):
        return self.t.chan is not None and self.t.chan & 0xFF != 0

    def tuned(self):
        """The MAC is enabled: judge the tuning."""
        self.deaf = None
        if not self.ready():
            return
        for name, rule, deaf in RULES:
            text = rule(self.t)
            if text is None:
                self.clear(name)
                continue
            self.complain(name, text, deaf)
            if deaf:
                self.deaf = name

    def carries(self, frame):
        """Whether a peer on the channel hears the frame."""
        if not self.ready():
            return True
        heard = self.deaf is None
        for name, rule, deaf in FRAME_RULES:
            text = rule(self.t, frame)
            if text is not None:
                self.complain(name, text, deaf)
                heard = heard and not deaf
        return heard

    def hears(self, ofdm, wide):
        """Whether the chip receives a frame of a peer on the channel."""
        if not self.ready():
            return True
        if self.t.ghz5 and not ofdm:
            self.complain("rx", "a CCK frame received at 5 GHz", True)
            return False
        if wide and self.t.width == 20:
            self.complain("rx", "a 40 MHz frame received on a 20 MHz channel", True)
            return False
        return self.deaf is None

    # ---- the host's accesses ----
    def mac_control(self, value):
        was, self.t.macctl = self.t.macctl or 0, value
        if value & ~was & MACCTL_ENABLED:
            self.tuned()

    def phy_write(self, reg, value):
        if reg == P_PAPD_START and value & 1 and self.t.synth2057 and self.t.radio_rev == 9:
            before = self.t.phy.get(P_PAPD_358)
            if before is None or before:
                self.complain("papd", "a PAPD run with PHY 0x358 "
                              f"{'not written' if before is None else f'at {before:#06x}'}, "
                              "wl clears it before each", False)
        self.t.phy_write(reg, value)

    def report(self, out):
        out.write("RF: " + (", ".join(f"{name} {n}" for name, n in self.count.most_common())
                            or "no complaint") + "\n")


def attach(chip, log, wrapper=None):
    """The rules on a virtual chip: chip.rf. What a DEAF rule takes from the
    air does not reach the receive engine; the peers (station.py,
    accesspoint.py, airport.py) ask carries() for what the chip sends."""
    t = Tuning(chip.hw.corerev)
    t.phy_version(chip.phy_version or 0)
    rf = ChipRf(chip, t, log)
    if wrapper is not None:
        write = wrapper.write

        def io_write(off, val):
            write(off, val)
            if off == IOCTL:
                t.io_control(val)

        wrapper.write = io_write
    chip.rf = rf
    return rf


class ChipRf(RfCheck):
    def __init__(self, chip, tuning, log):
        super().__init__(tuning, log)
        self.chip = chip
        write, read, receive = chip.mmio_write, chip.mmio_read, chip.rxe.rx_frame
        send, member = chip.txe.to_sent, getattr(chip.txe, "launch_member", None)

        def mmio_write(off, val, bits):
            write(off, self.written(off, val, bits), bits)
            self.shared()

        def mmio_read(off, bits):
            val = read(off, bits)
            if off in (vchip.RADIO_DATA_LOW, vchip.RADIO24_DATA):
                tuning.radio_seen(chip.radio_addr & ~chip.radio_read_flag, val & 0xFFFF)
            return val

        def rx_frame(frame, at=None):
            wide = frame.ftype == 2 and bool(frame.data[0] & txe.HTSIG1_BW40)
            if self.hears(frame.ofdm or frame.ftype is not None, wide):
                receive(frame, at)
            else:
                chip.rxe.log.append((chip.clock, "a frame not received (rfcheck)"))

        def to_sent(clock, fifo, chunk, role):
            self.sends(chunk)
            send(clock, fifo, chunk, role)

        def launch_member(fifo, chunk, ndelim):
            size = len(chunk) - txe.PLCP_LEN + txe.FCS_LEN
            size += -size % 4 + txe.AMPDU_DELIM * (1 + ndelim)
            if chip.m.spr.get(txe.SPR_TXE0_AMPDU, 0) & txe.AMPDU_MORE:
                plcp = chunk[:txe.PLCP_LEN]
                self.carries(Frame(txe.ENC_HT, plcp, member_us=size * 8 / txe.ht_bits_per_us(plcp)))
            member(fifo, chunk, ndelim)

        chip.mmio_write, chip.mmio_read, chip.rxe.rx_frame = mmio_write, mmio_read, rx_frame
        chip.txe.to_sent = to_sent
        if member is not None:
            chip.txe.launch_member = launch_member

    def shared(self):
        self.t.chan = self.chip.m.shm[SHM_CHAN // 2] if self.chip.hw.corerev < 40 else None

    def written(self, off, val, bits):
        """The value the chip takes for a host write."""
        chip, t = self.chip, self.t
        if off == vchip.MACCTL:
            self.shared()
            self.mac_control(val)
        elif off == IFSSLOT:
            t.slot = (val & 0xFFFF) - IFSSLOT_BASE
        elif off == vchip.PHY_CONTROL and bits == 32:
            self.phy_write(val & 0xFFFF, val >> 16)
        elif off == vchip.PHY_DATA:
            self.phy_write(chip.phy_addr, val & 0xFFFF)
        elif off in (vchip.RADIO_DATA_LOW, vchip.RADIO24_DATA):
            old = off == vchip.RADIO_DATA_LOW
            if old and t.synth2057 and chip.hw.corerev >= 24 and chip.radio_addr == R_REFMASTER:
                val = REFMASTER_OLD_PORT
            t.radio_write(chip.radio_addr, val & 0xFFFF, old)
        return val

    def sends(self, data):
        """carries() of a frame as the TX engine hands it to the PHY."""
        word0 = self.chip.txe.phy_ctl()
        if word0 is None or len(data) < txe.PLCP_LEN:
            return self.deaf is None
        fc = bytes(data[txe.PLCP_LEN:txe.PLCP_LEN + 2])
        return self.carries(Frame(word0 & txe.PHY_CTL_ENC, data[:txe.PLCP_LEN], word0,
                                  self.chip.m.spr.get(SPR_PHYCTL1), fc == FC_BEACON))


# ---- a capture ----
OP = re.compile(r"\b(PHY|RAD|OBJ|REG|WRAP)\.(RD|WR)\s+(?:addr|off)=0x([0-9a-fA-F]+)\s+"
                r"val=0x([0-9a-fA-F]+)(?:.*sel=0x([0-9a-fA-F]+))?|\bMAC\.MCTRL\s+val=0x([0-9a-fA-F]+)")
STAMP = re.compile(r"\s*(\S+)\s+(#\d+)\b")
SHARED = 0x10000


def replay(lines, rf):
    """The accesses of mmio2ops' lines. The radio's port is not in them."""
    t = rf.t
    for line in lines:
        m = OP.search(line)
        if not m:
            continue
        if m.group(6):
            rf.where = STAMP.match(line)
            rf.mac_control(int(m.group(6), 16))
            continue
        kind, op, addr, val = m.group(1), m.group(2), int(m.group(3), 16), int(m.group(4), 16)
        if kind == "PHY" and op == "WR":
            rf.where = STAMP.match(line)
            rf.phy_write(addr, val & 0xFFFF)
        elif kind == "RAD":
            if op == "WR":
                t.radio_write(addr, val & 0xFFFF)
            else:
                t.radio_seen(addr, val & 0xFFFF)
        elif kind == "OBJ" and op == "WR" and addr == SHM_CHAN and \
                (m.group(5) is None or int(m.group(5), 16) & 0xF0000 == SHARED):
            t.chan = val & 0xFFFF
        elif kind == "REG" and addr == vchip.MMIO_PHY_VER and op == "RD":
            t.phy_version(val & 0xFFFF)
        elif kind == "REG" and op == "WR" and addr == IFSSLOT:
            t.slot = (val & 0xFFFF) - IFSSLOT_BASE
        elif kind == "REG" and op == "WR" and addr == vchip.MACCTL:
            rf.where = STAMP.match(line)
            rf.mac_control(val)
        elif kind == "WRAP" and op == "WR" and addr == IOCTL:
            t.io_control(val)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("capture")
    num = lambda x: int(x, 0)
    ap.add_argument("--corerev", type=num, default=30)
    ap.add_argument("--phy-type", type=num, default=PHYTYPE_N,
                    help="where the capture does not read PHY_VER (default 4, the N-PHY)")
    args = ap.parse_args()

    def log(text):
        where = " ".join(rf.where.groups()) if rf.where else "-"
        chan = f"channel {rf.t.chan & 0xFF}/{rf.t.width}" if rf.ready() else "no channel"
        print(f"{where} {chan}: {text}")

    rf = RfCheck(Tuning(args.corerev, args.phy_type), log)
    rf.where = None
    with open(args.capture) as f:
        replay(f, rf)
    rf.report(sys.stdout)
    return 1 if rf.count else 0


if __name__ == "__main__":
    raise SystemExit(main())
