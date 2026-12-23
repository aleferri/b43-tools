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
"""The hardware around the PSM, per core revision, as read from the ucode of
each generation: OpenFWWF for corerev 5, the DSL-3580_EU driver's ucode for
the others (STATUS.md).

  isa         psm5 up to corerev 14, psm15 from 15 (b43-asm's %arch mapping)
  buses       address/command SPR and data SPRs of each indirect register
              interface, named after the device behind it (buses.SprBus)
  four_wire   the PHY registers through which the ucode reaches the radio
              where it has no bus of its own (buses.FourWireBus)
  handshakes  SPR bits the ucode sets and waits on, answered at once
  tx_go       the SPR write that launches a prepared frame
  crypto      the crypto engine's key port and its RX mode
  tram_unit   bytes a unit of the template TX pointer (SPR 0x0A6) addresses
  copy_lead   the received frame starts a word into the RX copy (rxe.py)
  host_regs   IHR registers that answer host accesses on their own
  macctl_conds  conditions that follow MACCONTROL bits

A revision without a ucode of its own gets the profile of its generation,
marked as assumed. read_from also lists the revisions whose ucode, from wl
6.30.223.271 (STATUS.md), boots, beacons and receives on the profile.
"""

from dataclasses import dataclass, replace
import psm5
import psm15
import psm64
import psm130


@dataclass(frozen=True)
class BusCommand:
    """A command with all `read` bits set reads the register into the data
    SPR; one with all `write` bits set (and not a read) writes the data SPR
    to it. `busy` reads as set until the transaction completes, which clears
    the command bits."""
    read: int
    write: int
    busy: int
    addr_mask: int

    def command(self, cmd):
        if cmd & self.read == self.read:
            return "read"
        if cmd & self.write == self.write:
            return "write"
        return None

    def complete(self, cmd):
        return cmd & ~(self.read | self.write | self.busy)


@dataclass(frozen=True)
class IndirectBus:
    """`data_sprs` hold the register, or the cell of a wider device, low half
    first."""
    name: str
    addr_spr: int
    data_sprs: tuple
    command: BusCommand


@dataclass(frozen=True)
class FourWire:
    """PHY registers in front of the radio: the radio register, its data."""
    addr: int
    data: int


@dataclass(frozen=True)
class SprFollow:
    """`ack` reads as set while `request` is set."""
    spr: int
    request: int
    ack: int

    def respond(self, value):
        return (value & ~self.ack) | (self.ack if value & self.request else 0)


@dataclass(frozen=True)
class SprSelfClear:
    """The hardware clears `bits` once the ucode has set them."""
    spr: int
    bits: int

    def respond(self, value):
        return value & ~self.bits


@dataclass(frozen=True)
class BackplaneRead:
    """Setting `go` reads the backplane address in the `addr` SPRs, low half
    first, into the `data` SPRs; the bit clears when done."""
    spr: int
    go: int
    addr: tuple
    data: tuple

    def respond(self, value):
        return value & ~self.go


@dataclass(frozen=True)
class HostTaken:
    """Bits of a host write the hardware takes at once: never read back."""
    spr: int
    bits: int

    def after_write(self, value):
        return value & ~self.bits

    def after_read(self, value):
        return value


@dataclass(frozen=True)
class HostBusy:
    """Bits of a host write still set at the first read after it, then clear."""
    spr: int
    bits: int

    def after_write(self, value):
        return value

    def after_read(self, value):
        return value & ~self.bits


@dataclass(frozen=True)
class SprTrigger:
    spr: int
    bits: int


@dataclass(frozen=True)
class KeyPort:
    """The crypto engine's key memory: a write of `ctl` with `start` set
    opens a segment, which its other bits name; each write of `data` adds a
    word to it."""
    ctl: int
    data: int
    start: int = 0x0100


@dataclass(frozen=True)
class Crypto:
    """The crypto engine as the ucode drives it. `rx_mode` is the (mask,
    value) of SPR_WEP_CTL with the engine receiving."""
    key: KeyPort
    rx_mode: tuple


# ENABLED is OpenFWWF's COND_MACEN. INFRA and AP are a reading of the ucode:
# none tests bits 1 and 2 of SPR_MAC_CTLHI, every one tests 0x3D and 0x3E
# where the modes differ. OpenFWWF's prepare_beacon_tx sends no beacon with
# 0x3D and not 0x3E (a station); ucode42 patches the TIM only with 0x3D
# (0x0415), ucode30_mimo and ucode11 alike.
MACCTL_CONDS = ((0x24, 0x00000001), (0x3D, 0x00020000), (0x3E, 0x00040000))
# ucode65's main loop goes to its suspend (0x0EB7, the IRQ 0x1 after it)
# while 0x38 is false (0x0041), and waits there until it is true (0x0EC2):
# the enable. INFRA's is 0x34 and AP's 0x35: ucode65 answers a probe
# request only with 0x35 (0x0DA8) and leaves it to the host with 0x34
# (0x0DA9), and its main loop skips the beacon's work without 0x35 (0x0069),
# a reading of the ucode
MACCTL_CONDS64 = ((0x38, 0x00000001), (0x34, 0x00020000), (0x35, 0x00040000))
# ucode65's numbers of the model's conditions, where its main loop tests
# them: TX_NOW at 0x10 (jext 0x90 at 0x0049, whose handler 0x04C6 starts the
# frame with SPR 0x320), TX_DONE at 0x11 (0x004B, and the wait after the
# start, 0x06D2), TX_POWER at 0x12 (0x004C, whose handler 0x088C reads the
# PHY's TX power), TX_BUSY at 0x18 (0x01BD..0x01BE around a copy), the TBTT
# at 0x2B (jnext 0xAB at 0x0067, whose handler raises MI_TBTT, 0x008D;
# 0x2C it never acknowledges), RX_RSPTMOUT at 0x2A (0x0053, the one tested
# while BRC bit 7, set after a send at 0x082F, holds; its handler clears
# it, 0x0922). The TX errors' not known.
# ucode65 receives a frame whose PLCP came (0x02) only with BRC bit 6, which
# it never writes, else it resets the RXE (0x0C68, 0x0EF5..0x0EFC): a frame
# on the air, a hypothesis. It then waits for SPR 0x02B's bit 15 to clear
# (0x0C6E), every frame's as an A-MPDU member's (rx_next_len)
RX_BRC64 = 0x0040
# ucode65 puts SPR 0x2A3, or 0x2A4 with SPR 0x29F bit 10, in the RX header's
# first word and drops a frame where either passes SHM 0x10, the longest
# (0x0D5F..0x0D66): the frame's bytes, PLCP and FCS included, as FRAMELEN,
# a hypothesis. It pushes the header with SPR 0x008 at 0x12 words and waits
# for 0 there (0x104F..0x1052): the RXE counts the words it takes
RX_LEN64 = (0x2A3, 0x2A4)
# The RXE's lookup: the RA's row in bits 7:0 of SPR 0x274 with 0x61 (0x0B4C),
# the TA's in bits 15:8 with 0x62 (0x0B52, 0x0B83: the BSSID row 0x3E there
# is a station's AP), a row of any kind, a hypothesis
RX_LOOKUP_IDX64 = (0, 8)
# addr1's words in SPR 0x249, 0x248, 0x247, which ucode65 compares with SHM
# 0x184..0x186 for a frame no SELF row took (0x0B5C..0x0B63), and addr2's in
# 0x252, 0x251, 0x250, the RA of its ACK (0x09F0..0x09F2)
RX_ADDR_SPRS64 = ((0x249, 0x248, 0x247), (0x252, 0x251, 0x250))
# Its RX conditions where they are tested: a PLCP at 0x07 (0x0051, whose
# handler 0x0AA0 reads the PHY's RSSI and sets the reception up), the
# frame's end at 0x02 (0x0052, and the waits at 0x0B36, 0x0B8E), a good
# FCS at 0x31 (0x0CA8: else SHM 0x85, rxbadfcs, counts it; 0x092C, a
# response). 0x06 and 0x0F go to 0x0E93, which reads the RXE's errors in
# SPR 0x024 and counts or drops: errors, not modelled. 0x03 the ucode
# counts at SHM 0x87, rxcrsglitch, when no frame follows (0x0A98): the
# carrier, not modelled
COND_MAP64 = ((0x20, 0x10), (0x21, 0x12), (0x22, 0x11), (0x23, 0x2A), (0x2F, 0x18),
              (0x2C, 0x2B), (0x0E, 0x07), (0x06, 0x02), (0x03, 0x31))


@dataclass(frozen=True)
class Core:
    corerev: int
    isa: object             # psm5 or psm15
    buses: tuple            # IndirectBus, the PHY's named "phy"
    handshakes: tuple
    tx_go: SprTrigger
    read_from: tuple        # corerevs whose ucode this profile was read from, or runs on it
    crypto: Crypto
    host_regs: tuple = ()
    four_wire: FourWire = None
    tram_unit: int = 4
    copy_lead: bool = False
    macctl_conds: tuple = MACCTL_CONDS      # (condition, MACCONTROL bits)
    cond_map: tuple = ()    # (the model's condition, the ucode's) where they differ
    w1c_sprs: tuple = ()    # SPRs a ucode write of 1 clears
    rx_brc: int = 0         # the condition register's SPR_BRC bit a frame on the air holds
    rx_next_len: bool = False   # SPR 0x02B a frame's length from its PLCP, as an A-MPDU member's
    rx_auto_lookup: bool = False    # the AMT lookup once the addresses are in, no command
    rx_dma_gate: bool = False   # a push reaches the RX DMA only with SPR 0x290 bit 0
    rx_len_sprs: tuple = ()     # SPRs that count the frame's bytes, as FRAMELEN
    rx_hdr_taken: bool = False  # SPR_RXE_RXHDR_LEN reads 0 once a push took the header
    rx_lookup_idx: tuple = (8, None)    # the RA's and the TA's AMT rows in SPR 0x274: bit shifts
    rx_addr_sprs: tuple = ()    # the SPRs of addr1's and addr2's words, as they come in
    dma_aqm: bool = False   # the DMA's transmit engines per queue, with AQM ones (dma65.py)
    rx_rssi: bool = False   # the PHY's status words carry a frame's power (rxe.rssi_status)
    rx_ba_sprs: tuple = ()  # the block ack record's SPRs (rxe.BlockAckRecord)
    rx_fcs_held: bool = False   # an A-MPDU member's FCS verdict holds to the next one's end
    rx_end_level: bool = False  # COND_RX_COMPLETE falls with the frame's push or drop
    irq_raise: tuple = ()   # (SPR a ucode write raises IRQ bits through, the IRQ SPR)
    gpt1_cond: int = None   # the condition GPT1's expiry raises, SPR_TXE0_STATUS bit 0 with it
    tx_ctl_ends: bool = False   # SPR_TXE0_CTL bit 0 clears after a frame that wants no response
    assumed: bool = False


# OpenFWWF's sel_phy_reg/write_phy_reg: bit 12 reads, bit 13 writes; every
# access first waits for bit 14 to clear.
CMD_D11 = BusCommand(read=0x1000, write=0x2000, busy=0x4000, addr_mask=0x0FFF)
# Bit 14 starts a transaction and clears when it completes, bit 13 makes it
# a read.
CMD_GO = BusCommand(read=0x6000, write=0x4000, busy=0x4000, addr_mask=0x1FFF)

PHY_D11 = IndirectBus("phy", 0x018, (0x019,), CMD_D11)
# From corerev 64 the ucode starts a transaction with an instruction of its
# own (psm64.py's "bus"), into SPR 0x02F for the PHY and 0x034 for the radio,
# and waits on bit 15. How the instruction encodes it is not known: this is
# the interpreter's, the register in the low 13 bits.
CMD64 = BusCommand(read=0xC000, write=0xA000, busy=0x8000, addr_mask=0x1FFF)
PHY64 = IndirectBus("phy", 0x02F, (0x019,), CMD64)
RADIO64 = IndirectBus("radio", 0x034, (0x031,), CMD64)
PHY_GO = IndirectBus("phy", 0x018, (0x019,), CMD_GO)
# Corerev 130's, with the same instruction: SPR 0x0C2 for the PHY (data SPR
# 0x0C1) and 0x0C5 for the radio (data 0x0C4), the main ucode's routines at
# 0x00AF..0x00B8 and 0x1C87..0x1C91 (register in r33 or r0, data r34 or r1).
PHY130 = IndirectBus("phy", 0x0C2, (0x0C1,), CMD64)
RADIO130 = IndirectBus("radio", 0x0C5, (0x0C4,), CMD64)
# From corerev 24 (STATUS.md).
RADIO = IndirectBus("radio", 0x030, (0x031,), CMD_D11)
# Template RAM from corerev 40, d11.h's XmtTemplatePtr and XmtTemplateDataLo/Hi:
# bit 1 of the pointer reads the cell at it, bit 0 writes it, each cleared
# when done (ucode42 0x0434..0x0450, the DTIM count of the beacon's TIM).
TEMPLATE40 = IndirectBus("template", 0x0B2, (0x0B0, 0x0B1),
                         BusCommand(read=0x0002, write=0x0001, busy=0, addr_mask=0xFFFC))
# Up to corerev 23: b43's B43_NPHY_4WI_ADDR and B43_NPHY_4WI_DATALO.
FOUR_WIRE = FourWire(addr=0x00B, data=0x00D)

# RXE_FIFOCTL1_SUSPEND, set before a MAC suspend. From corerev 40 rxe.py
# answers it, at the end of the frame on the air.
RXE_SUSPEND = SprSelfClear(spr=0x004, bits=0x0004)
# brcmsmac's psm_corectlsts: the arch15 ucode sets bit 5, waits for bit 13.
CORECTL = SprFollow(spr=0x078, request=0x0020, ack=0x2000)
# The same in SPR 0x1F4 on corerev 130 (0x1B3E..0x1B3F, before the boot
# writes UCODEREV).
CORECTL130 = SprFollow(spr=0x1F4, request=0x0020, ack=0x2000)
# Corerev 130's boot writes odd values to SPR 0x400, with SPRs 0x401..0x404,
# 0x488 and 0x48D..0x48E set before, and waits for bit 0 to clear
# (0x1B52..0x1B6A). Answered at once: a model.
GO_400 = SprSelfClear(spr=0x400, bits=0x0001)
# Corerev 130's ucode never writes SPR 0x042/0x043; it writes single bits to
# 0x1C2 and 0x1C3, 0x0001 after setting M_UCODE_DBGST to 3, suspended
# (0x1A4E..0x1A4F).
IRQ_RAISE130 = ((0x1C2, 0x042), (0x1C3, 0x043))
# Enabled at 0x1C: the main loop takes the suspend path (0x1A30) without it
# (0x00A9), which waits for it, or 0x19, to resume (0x1A56..0x1A58).
MACCTL_CONDS130 = ((0x1C, 0x00000001),)

# Up to corerev 39, SPR 0x1E0: every command the ucode writes has bit 15 set
# (0x01xx, 0x11xx, 0x83xx, 0x87xx), and after COND_RX_CRYPTBUSY it copies bit
# 15 to the RX header's B43_RX_MAC_DECERR (ucode30_mimo 0x0A1B, ucode11
# 0x07FC). Cleared at once: the engine done, no error, as on the BCM43217's
# real headers.
CRYPT_GO = SprSelfClear(spr=0x1E0, bits=0x8000)

# A key is 8 words after 0x0110 in the key port's control (ucode30_mimo
# 0x0E6D..0x0E80; ucode11 and ucode16_mimo write 0x0110 alike), 8 zero words
# and a WEP_CTL write before them for the ucode's algorithm 2; algorithm 6
# has two segments, 0x0100 and 0x0101 (0x0E86..0x0E98). From corerev 40 it
# follows 0x0100, with 4 more words for algorithm 2, and algorithm 7 has a
# second segment, 0x0108 (ucode42 0x0E8A..0x0EAD). The RX modes are those
# txe.py's underflows were measured with. ucode24_lcn launches its frames
# with WEP_CTL 0x8300 (0x033D) and keeps bit 9 to COND_TX_DONE, frames the
# BCM4313 sends: no RX mode there. ucode25_mimo (832.127) writes RX mode
# (0x0700, 0x04EC) between COND_TX_POWER and COND_TX_DONE of its ACK: none
# on corerev 25 either.
CRYPTO = Crypto(key=KeyPort(ctl=0x1E3, data=0x1E2), rx_mode=(0x0200, 0x0200))
CRYPTO24 = replace(CRYPTO, rx_mode=None)
CRYPTO40 = Crypto(key=KeyPort(ctl=0x1E4, data=0x1E5), rx_mode=(0x01F0, 0x0150))

# SPR 0x1F0 bit 2: a command the ucode gives with an address from the TX
# header in SPR 0x1F2..0x1F4, then waits for the bit to clear (ucode30_mimo
# 0x02BC/0x02CC, ucode11 0x023D; ucode42 waits on it too). Answered at once.
ADDR_CMD = SprSelfClear(spr=0x1F0, bits=0x0004)

# SPR 0x01D bit 0: a lookup of the address the ucode puts in SPR
# 0x01F..0x021; it waits for the bit to clear, then reads bit 1 as a match
# and bits 2..7 as its index (ucode24_lcn 0x0D36 and 0x0838, ucode33_lcn40
# 832.127 0x0DA2 and 0x0899, 986.137 0x0DA1). Answered at once, without a
# match: a model.
ADDR_LOOKUP = SprSelfClear(spr=0x01D, bits=0x0001)

# brcmsmac's 610.812 for corerev 24 (ucode24_lcn of bcm43xx-0.fw) reads
# 0x18000000, ChipCommon's chip ID, at its start: 0x1800 in SPR 0x07B, 0 in
# 0x07A, bit 12 of 0x075, then the ID's low half from 0x076, against 0x4313,
# 0xA8D8 and 0xA8D9, else it stops (0x0CDC..0x0CED). 784.2 never writes them.
# Answered at once: a model.
BP_READ = BackplaneRead(spr=0x075, go=0x1000, addr=(0x07A, 0x07B), data=(0x076, 0x077))

# Up to corerev 30: TX_COUNT bytes of template RAM to the serializer.
TX_TEMPLATE = SprTrigger(spr=0x0B4, bits=0x0826)
# From corerev 40: 0x8001 for a queued frame, 0x8000 for the beacon.
TX_SERIAL = SprTrigger(spr=0x320, bits=0x8000)

# TX FIFO setup on corerev 42, as the stock driver's bus capture shows it.
XMTFIFOCMD_BUSY = HostBusy(spr=0x0A0, bits=0x0001)
AGGFIFODATA0_GO = HostTaken(spr=0x098, bits=0x8000)
# Up to corerev 39: the FIFO reset of XMTFIFOCMD reads back clear (ucode33_lcn40
# mmio-attach: 0x8500 written, 0x0500 read; the same on the BCM4312's, corerev
# 15, at #1215 and #1224).
XMTFIFOCMD_RESET = HostTaken(spr=0x0A0, bits=0x8000)

CORE24 = Core(corerev=24, isa=psm15, buses=(PHY_D11, RADIO),
               handshakes=(RXE_SUSPEND, CORECTL, CRYPT_GO, ADDR_CMD, ADDR_LOOKUP,
                           BP_READ),
               tx_go=TX_TEMPLATE, read_from=(24, 25, 26, 27, 29, 30, 32, 33, 34),
               crypto=CRYPTO, host_regs=(XMTFIFOCMD_RESET,))
# A hypothesis, from wl 5.100.96's ucode 641.2 with a beacon per BSS (HOSTF1
# bit 2): at the TBTT it EOIs 0x0C and arms GPT1 with SHM 0x329 us
# (0x00BD..0x00C6), sends the beacons with 0x0C raised, a test it reaches only
# with SPR_TXE0_STATUS bit 0 set (0x01D9, 0x01F1), and EOIs it after the last
# (0x03BF). Bit 0 always set would keep its main loop from ever napping. It
# leaves SPR_TXE0_CTL bit 0 set after a beacon and sets up no other frame while
# it is (0x00D0): tx_ctl_ends, a hypothesis too.
CORE30 = replace(CORE24, gpt1_cond=0x0C, tx_ctl_ends=True)

# The received frame starts a word into the RX copy: each ucode's off1 at its
# main loop against the initvals' SPR_RXE_COPY_OFFSET, 832.127: +1 on 26, 29,
# 32, 33, 34 and 40..46, 0 on 24, 25, 27, 30 and before, whatever the PHY.
# 28, 31 and 35..39 are assumed to follow their neighbours.
def copy_lead(corerev):
    return corerev in (26, 29) or corerev >= 32

_PROFILES = (
    ((5, 14), Core(corerev=5, isa=psm5, buses=(PHY_D11,),
                   handshakes=(RXE_SUSPEND, CRYPT_GO, ADDR_CMD), tx_go=TX_TEMPLATE,
                   read_from=(5, 11, 13, 14), crypto=CRYPTO, tram_unit=1)),
    ((15, 23), Core(corerev=22, isa=psm15, buses=(PHY_D11,),
                    handshakes=(RXE_SUSPEND, CORECTL, CRYPT_GO, ADDR_CMD), tx_go=TX_TEMPLATE,
                    read_from=(15, 16, 17, 19, 20, 21, 22), crypto=CRYPTO,
                    four_wire=FOUR_WIRE, host_regs=(XMTFIFOCMD_RESET,))),
    ((24, 25), replace(CORE24, crypto=CRYPTO24)),
    ((26, 29), CORE24),
    ((30, 30), CORE30),
    ((31, 39), CORE24),
    ((40, 63), Core(corerev=42, isa=psm15, buses=(PHY_GO, RADIO, TEMPLATE40),
                    handshakes=(CORECTL, ADDR_CMD), tx_go=TX_SERIAL,
                    read_from=(40, 41, 42, 43, 46, 49), crypto=CRYPTO40,
                    host_regs=(XMTFIFOCMD_BUSY, AGGFIFODATA0_GO), rx_dma_gate=True)),
    # corerev 42's but for the instruction set, the buses, the conditions,
    # the DMA (dma65.py) and the receive engine's ways (RX_LEN64 and on).
    # ucode65 never writes the lookup command of corerev 42 (SPR 0x260 bit
    # 0): it writes 0 there at a frame's start (0x0B34), waits for SPR
    # 0x240's header (0x0B35) and then for SPR 0x271 bit 0 (0x0B49), and
    # reads the rows in SPR 0x274 (0x0B4C, 0x0B52), a control frame's as
    # well. Here the RXE looks the addresses up itself once they are in: a
    # hypothesis. It records an A-MPDU member for the block ack
    # (rxe.BlockAckRecord) only with its good FCS (0x31) still there after
    # its push (0x0D6A), when the next member already streams: the verdict
    # holds until that one's end (rx_fcs_held). A frame's end it takes in its
    # main loop (0x0052) as one to finish, and waits there for one that is
    # not there (0x0C6D..0x0C6F) if the frame went before, as when the ucode
    # drops what it receives to send (0x13E8 at 0x04D1): the end falls with
    # the frame (rx_end_level)
    ((64, 127), Core(corerev=65, isa=psm64, buses=(PHY64, RADIO64, TEMPLATE40),
                      handshakes=(CORECTL, ADDR_CMD), tx_go=TX_SERIAL,
                      read_from=(), crypto=CRYPTO40,
                      host_regs=(XMTFIFOCMD_BUSY, AGGFIFODATA0_GO),
                      macctl_conds=MACCTL_CONDS64, cond_map=COND_MAP64,
                      w1c_sprs=(0x08E,), rx_brc=RX_BRC64, rx_next_len=True,
                      rx_auto_lookup=True, rx_len_sprs=RX_LEN64,
                      rx_hdr_taken=True, rx_lookup_idx=RX_LOOKUP_IDX64,
                      rx_addr_sprs=RX_ADDR_SPRS64, dma_aqm=True,
                      rx_rssi=True, rx_ba_sprs=(0x265, 0x266, 0x267),
                      rx_fcs_held=True, rx_end_level=True)),
    # corerev 65's but for the instruction set, the buses, the handshakes,
    # the IRQs and the enable's condition, without its receive engine's ways
    # and its DMA: nothing else of it read yet
    ((128, None), Core(corerev=130, isa=psm130, buses=(PHY130, RADIO130, TEMPLATE40),
                       handshakes=(CORECTL130, ADDR_CMD, GO_400), tx_go=TX_SERIAL,
                       read_from=(), crypto=CRYPTO40,
                       host_regs=(XMTFIFOCMD_BUSY, AGGFIFODATA0_GO),
                       macctl_conds=MACCTL_CONDS130, cond_map=COND_MAP64,
                       w1c_sprs=(0x08E,), rx_brc=RX_BRC64, rx_next_len=True,
                       irq_raise=IRQ_RAISE130)),
)


def for_corerev(corerev):
    for (first, last), profile in _PROFILES:
        if first <= corerev and (last is None or corerev <= last):
            return replace(profile, corerev=corerev, copy_lead=copy_lead(corerev),
                           assumed=corerev not in profile.read_from)
    raise ValueError(f"corerev {corerev}: no profile")


# PSM instructions per microsecond, by revision: estimates. 30: an A-MPDU
# member costs ucode30_mimo 75 instructions and 1.3 us here; on the RT-AC56U
# (b43-next #54) 4.05 us members keep up and 3 us ones (106-byte TCP ACKs at
# 300 Mb/s) do not, so 27 to 44. Its 180-byte members underflow too, at 5 us:
# their DMA, not modelled, costs more than that. 42: the clock measured on the
# BCM4352 and BCM4360, one instruction a cycle (b43-next's docs/psm-clock.md).
PSM_MHZ = {30: 35.0, 42: 160.0}


def psm_mhz(corerev):
    return PSM_MHZ.get(corerev, 8.0)


def isa_of(corerev):
    return for_corerev(corerev).isa
