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
"""The transmit FIFOs of the virtual chip: frames the host queues, the TX
engine's moves of their bytes, and the TX status the ucode reports.

A model of the FIFO interface of the cores before corerev 40, read from
OpenFWWF and spr.inc (SPR_TXE0_FIFO_CMD, _FIFO_RDY, _SELECT, _TX_COUNT,
_TX_SHM_ADDR, SPR_TX_STATUS0..3); the corerev 40+ ucode drives another
engine and has none here. A queued frame is what the host's DMA puts in a
FIFO: the TX header in the firmware's format, then the frame.

  tx_frame()     appends a frame to FIFO n and sets bit n of
                 SPR_TXE0_FIFO_RDY while the FIFO is not empty, and bit 0 of
                 SPR_TXE0_STATUS while any is: the ucode picks a FIFO to send
                 from only with it set (ucode30_mimo 0x01CC, ucode11 0x017B),
                 a hypothesis. The profile's gpt1_cond sets it too.
  FIFO_CMD       bit 14 (COPY) makes FIFO (bits 8..10) the one the engine
                 reads, from the start of its first frame; bit 13 (TXDONE)
                 takes that frame off the FIFO.
  SELECT         source in bits 8..12 (FIFO n, 0x800 template RAM),
                 destination in bits 0..1: 1 copies TX_COUNT bytes (bit 2)
                 from the read position to shared memory at byte address
                 TX_SHM_ADDR, 3 skips them, 2 sends to the PHY (the chip's TX
                 engine conditions follow, as after its tx_go), none rewinds
                 to the frame's start (ucode30_mimo 0x019E, before it skips
                 the TX header up to the PLCP). COND_TX_BUSY while a copy
                 lasts. From template RAM, 1 copies TX_COUNT bytes from the
                 template TX pointer (SPR 0x0A6, in the profile's tram_unit):
                 the beacon's TIM, for its DTIM count (ucode30_mimo
                 0x03D1..0x03D7, ucode11 0x0326..0x032C); 2 sends them to
                 the PHY, `sent` with FIFO "tpl": with 0x0826 ucode24_lcn
                 sends the beacon at each TBTT and its ACKs, 16 bytes from
                 pointer 0 (core.py's TX_TEMPLATE raises the TX
                 conditions).
  FIFO read      the engine reads what it sends to the PHY out of the FIFO at
                 READ_BYTES_PER_US, and a copy from the FIFO to shared memory
                 starts once that read ends, a hypothesis (before corerev 40):
                 on the RT-AC56U (b43-next #54) 182-byte A-MPDU members
                 underflow at MCS 15 40 MHz with a short GI, 5.0 us, and not
                 with a long one, 5.6 us, while 106-byte ones padded to
                 4.05 us go: 54 to 62 bytes/us with ucode30_mimo at 35.
  template data  a write of SPR 0x0B0 or 0x0B1 goes to its half of the
                 template RAM cell at the pointer in SPR 0x0A8 (ucode30_mimo
                 0x03E6..0x03EC); on which of the two the hardware stores
                 the cell is not known.
  FRAME_CNT      SPR 0x091 (d11.h's xmtfifo_frame_cnt, corerev 16+): the frames
                 in the FIFO the engine reads. Which FIFO it counts is a
                 hypothesis; 784.2's ucode30_mimo sends the next member of an
                 A-MPDU only with more than one there (0x0575), and the
                 RT-AC56U reads 0x19 at HT20 and 0 at HT40+ while uploading.
  TX_STATUS0     a write with bit 0 set queues SPR_TX_STATUS0..3 as the two
                 words b43 reads from XMITSTAT_0/1: STATUS1 << 16 | STATUS0,
                 STATUS3 << 16 | STATUS2 (`status`).

Measured black-box on the RT-AC56U (corerev 30 and 42), for every core:

  WEP_CTL        the crypto engine in RX mode (bit 9; corerev 40+: bits 4..8
                 0x15, 0x0150) during a frame starves the TXE: underflow. The
                 stock ucode leaves RX mode right after the launch and goes
                 back to it after COND_TX_DONE (ucode30_mimo 0x040E, 0x0598;
                 ucode42 0x0471, 0x0604); here a frame underflows when RX mode
                 is there while the frame's data streams, from the end of
                 its preamble to its end on the air, for a frame of a FIFO;
                 where the air time is not known (corerev 40+), from its
                 start on the air to COND_TX_POWER. OpenFWWF and 832.127's
                 ucode30_mimo, ucode33_lcn40 and ucode43 go back to RX mode
                 on COND_TX_POWER (0x8700; 0x0700 at 0x05A5; 0x0AE), which
                 comes at the frame's end. Not on corerev 24 (core.py's
                 CRYPTO24), nor for a frame from template RAM, which does
                 not come through the DMA, a hypothesis.

A-MPDUs of the host's MPDUs (784.2's ucode30_mimo with HOSTF3 bit 6 clear,
the mode b43-next and wl 6.37 both leave it in): the ucode writes SPR 0x0B8
(A-MPDU control) before it hands each member to the PHY, 0x080A for the
first, 0x000B for one in the middle, bit 3 cleared for the last (0x0476,
0x047C, 0x0489), 0x000C after COND_TX_POWER once the next member is queued
(0x0587). It waits for COND_TX_POWER twice for each member: after the
launch (0x054C, or the main loop's 0x0088) and after it took the member off
the FIFO and copied the next one's TX header (0x0594), with no other way out
of either wait. A hypothesis for what raises them, `launch_member()`:
  - a member launched with bit 3 set streams its MPDU in its delimiter,
    then its padding to 4 bytes and the null delimiters of its TX header
    (byte 51, brcmsmac's AMPDU_FBR_NULL_DELIM of RTSPLCPFallback), at the
    rate of the first member's HT-SIG; COND_TX_POWER as its MPDU starts to
    stream, the engine having taken it (A);
  - the engine fetches the next member once it is the FIFO's head (FIFO_CMD's
    TXDONE took this one off), and COND_TX_POWER comes again then (B); the
    member streams from the tail's end, whenever the ucode hands it over;
  - a fetch that starts later than `ampdu_lead_us` before the tail's end
    leaves the PHY without data: a TX underflow ends the PPDU, and no
    COND_TX_POWER or COND_TX_DONE comes, B included, so the ucode stays at
    0x0594 (the PC of the RT-AC56U's PSM watchdogs at HT40+);
  - a member launched with bit 3 clear ends the PPDU, COND_TX_POWER and
    COND_TX_DONE after it as after a frame alone, and the Block Ack is
    awaited.
With B at the tail's end instead the model's ucode30_mimo hands the next
member over 4.5 us after it (L195..L258), which no PPDU could wait out; with
a deadline on the hand-over rather than on the fetch it stops at 0x054C.
`roles` holds, for each entry of sent, ("more", end) for a member others
follow, ("last", end) for the one that ends an A-MPDU, end the clock its MPDU
ends on the air, None for a frame alone.

TX timing: a frame launched before SIFS has passed since the end of a
received frame goes on the air then (hold()): every ucode launches its ACK
4.6 to 6.9 us after the frame's end, 832.127, so the hardware must hold it.
COND_TX_POWER comes the TX engine's start delay after the frame's end on
the air, COND_TX_DONE its done delay after it (vchip's tx);
the air time is the PLCP's, with the encoding of SPR_TXE0_PHY_CTL
(air_us()), or 0 where they do not give it. OpenFWWF reports a frame that
wants no ACK as sent on COND_TX_POWER and samples the noise after the
transmission on COND_TX_DONE.
  TX errors      AC-PHY register 0x007 latches them, bit 13 underflow, bits 5
                 and 2 others (TxEngine40.refused()), until a write of 1
                 clears them; a frame that starts
                 with one latched faults too. An underflow raises
                 COND_TX_UNDERFLOW (0x2B): the ucode counts txfunfl of the FIFO
                 (txtplunfl for a template), reads 0x007 and writes 0xFFFF
                 there (ucode42 0x00B2, 0x0B21; ucode30_mimo 0x0089, 0x0AFC).
                 Hypotheses: a frame that faults gets no COND_TX_DONE, and
                 COND_TX_PHYERR (0x2D, which the main loop tests without an
                 EOI) is held while bit 5 or 2 is latched.
  TXE0_WM0       the template modifications it enables apply to the frame
                 handed to the PHY, a queued one too when the ucode leaves it
                 set after a response; `sent` records it.

With b43-next's host side (txframe.py: DFQ_VALID in MACCMD, EDCF and its
queue parameters) every 784.2 ucode before corerev 40 sends the frames
b43-next queued on a BCM43217 (corerev 30), captured with their TX headers,
and reports for each the first status word the router reported: all 39 on
ucode30_mimo, three of them alike on ucode11, 16_lp and 16..29 mimo. The
second word, the sequence number, comes from the ucode's own counter.

That COPY rewinds the read position and the copy timing are modelling
choices.
"""

import struct
import zlib
from dataclasses import dataclass

SPR_TX_STATUS0, SPR_TXE0_STATUS = 0x08C, 0x087
TXE0_STATUS_FRAME = 0x0001
SPR_TXE0_FIFO_CMD, SPR_TXE0_FIFO_RDY = 0x0A0, 0x0A3
SPR_TXE0_FRAME_CNT = 0x091
SPR_TXE0_SELECT, SPR_TXE0_TX_COUNT, SPR_TXE0_TX_SHM_ADDR = 0x0B4, 0x0B5, 0x0B6
FIFO_CMD_TXDONE, FIFO_CMD_COPY = 0x2000, 0x4000
SELECT_DST, SELECT_DST_SHM, SELECT_DST_PHY, SELECT_DST_DISCARD = 0x3, 0x1, 0x2, 0x3
SELECT_USE_TXCNT, SELECT_SRC_TRAM = 0x4, 0x0800
SPR_TXE0_TPL_TXPTR, SPR_TXE0_TPL_PTR = 0x0A6, 0x0A8
TPL_DATA = (0x0B0, 0x0B1)       # the cell at SPR_TXE0_TPL_PTR, low half first
COND_TX_BUSY = 0x2F             # OpenFWWF's COND_TX_BUSY
COPY_BYTES_PER_US = 400         # FIFO to shared memory, a model
READ_BYTES_PER_US = 58          # FIFO to the PHY, a model
FIFOS = 8
SPR_TXE0_CTL, SPR_TXE0_AUX, SPR_TXE0_WM0, SPR_TXE0_WM1 = 0x080, 0x081, 0x084, 0x085
SPR_TME_MASK0, SPR_TME_VAL0 = 0x0C0, 0x0E0
SPR_WEP_CTL = 0x1E0
PHY_TXERR = 0x007               # AC-PHY: the latched TX errors, write 1 to clear
TXERR_UNDERFLOW, TXERR_OTHER, TXERR_CORES = 0x2000, 0x0020, 0x0004
TXERR_PHY = TXERR_OTHER | TXERR_CORES
COND_TX_POWER, COND_TX_DONE, COND_TX_UNDERFLOW, COND_TX_PHYERR = 0x21, 0x22, 0x2B, 0x2D
SPR_TXE0_AMPDU = 0x0B8          # 784.2's A-MPDU control: 0x080A first, 0x000B middle, bit 3 off last
AMPDU_MORE = 0x0008             # its bit 3: a member follows the one launched
TXH_NULL_DELIM = 51             # TX header byte: the null delimiters after an A-MPDU member
AMPDU_DELIM = 4                 # bytes of an MPDU delimiter
FCS_LEN = 4
WATCHED = (SPR_TXE0_FIFO_CMD, SPR_TXE0_SELECT, SPR_TX_STATUS0, *TPL_DATA, SPR_TXE0_AMPDU)
TXH_MAC_ACK = 0x01              # b43_txhdr mac_ctl: an immediate ACK wanted (pre-40)
SPR_TXE0_PHY_CTL = 0x086        # the PHY control word the frame goes out with (phyctl.py)
PHY_CTL_ENC, PHY_CTL_SHORTPRMBL = 0x0003, 0x0010    # b43's B43_TXH_PHY_ENC, _SHORTPRMBL
ENC_CCK, ENC_OFDM, ENC_HT, ENC_VHT = 0, 1, 2, 3
PLCP_LEN = 6                    # the PLCP bytes before an entry of sent's PSDU
OFDM_MBPS = {0xB: 6, 0xF: 9, 0xA: 12, 0xE: 18, 0x9: 24, 0xD: 36, 0x8: 48, 0xC: 54}
CCK_SIGNAL = (0x0A, 0x14, 0x37, 0x6E)   # 1, 2, 5.5, 11 Mb/s
HT_BITS = (26, 52, 78, 104, 156, 208, 234, 260)   # data bits per symbol, MCS 0..7, 20 MHz
HT_BITS40 = (54, 108, 162, 216, 324, 432, 486, 540)
HTSIG1_BW40, HTSIG2_SGI, HTSIG2_AGGREGATE = 0x80, 0x80, 0x08
HT_LTFS = {1: 1, 2: 2, 3: 4, 4: 4}     # HT-LTFs of N spatial streams, after L-STF..HT-STF
# no ACK within SIFS + a slot + the PHY's RX start delay after the end of a
# frame that wants one: COND_RX_RSPTMOUT (0x23; the ucode counts it in
# macstat rxrsptmout, d11.h; OpenFWWF's COND_TX_PMQ). The hardware's own
# retries are not modelled.
ACK_TIMEOUT_US = 16 + 9 + 25
COND_RX_RSPTMOUT = 0x23


def air_us(plcp, phy_ctl):
    """(preamble, whole) air time in microseconds of a frame from its PLCP
    (b43_generate_plcp_hdr(), the HT-SIG of htsig()) and the
    encoding of its PHY control word, or None if they do not give it."""
    enc = phy_ctl & PHY_CTL_ENC
    if enc == ENC_OFDM:
        word = int.from_bytes(plcp[:4], "little")
        mbps = OFDM_MBPS.get(word & 0xF)
        return mbps and (20, 20 + 4 * -(-(22 + 8 * (word >> 5 & 0xFFF)) // (4 * mbps)))
    if enc == ENC_CCK:
        if plcp[0] not in CCK_SIGNAL:
            return None
        pre = 96 if phy_ctl & PHY_CTL_SHORTPRMBL else 192
        return pre, pre + (plcp[2] | plcp[3] << 8)
    if enc == ENC_HT:
        mcs, length = plcp[0] & 0x7F, plcp[1] | plcp[2] << 8
        streams = mcs // 8 + 1
        pre = 20 + 8 + 4 + 4 * HT_LTFS[streams]
        symbols = -(-(22 + 8 * length) // ht_bits(plcp))
        # short GI symbols of 3.6 us, the PPDU to the 4 us boundary after them
        return pre, pre + 4 * -(-(symbols * 9) // 10) if plcp[3] & HTSIG2_SGI else pre + 4 * symbols
    return None


def ht_bits(plcp):
    """Data bits per OFDM symbol of an HT frame from its HT-SIG (htsig())."""
    mcs = plcp[0] & 0x7F
    table = HT_BITS40 if plcp[0] & HTSIG1_BW40 else HT_BITS
    return table[mcs % 8] * (mcs // 8 + 1)


def ht_bits_per_us(plcp):
    return ht_bits(plcp) / (3.6 if plcp[3] & HTSIG2_SGI else 4.0)


def htsig_crc(bits):
    """HT-SIG's CRC-8 (x^8 + x^2 + x + 1, ones in, complemented out)."""
    c = [1] * 8
    for b in bits:
        fb = b ^ c[7]
        c = [fb, c[0] ^ fb, c[1] ^ fb] + c[2:7]
    return [1 - x for x in reversed(c)]


def htsig(mcs, length, sig2=0x06, bw40=False):
    """The six PLCP bytes of an HT frame as b43 sees them: HT-SIG1 (MCS,
    20 or 40 MHz, length), HT-SIG2's first byte (0x06, or 0x0E with the
    aggregation bit, bit 7 the short GI), its CRC over the 34 bits before
    it, the tail. Checked at 20 MHz against the copies of the RT-AC56U's
    BCM43217."""
    b = [mcs & 0x7F | (0x80 if bw40 else 0), length & 0xFF, length >> 8 & 0xFF, sig2]
    bits = [(x >> i) & 1 for x in b for i in range(8)] + [0, 0]
    rest = [0, 0] + htsig_crc(bits) + [0] * 6
    return bytes(b + [sum(v << i for i, v in enumerate(rest[:8])),
                      sum(v << i for i, v in enumerate(rest[8:]))])


def ampdu_delimiter(length, eof=False):
    """An A-MPDU's delimiter before an MPDU of length bytes: the length's
    low 12 bits in 15:4 and its next two in 3:2, the CRC-8 of HT-SIG's
    polynomial over those 16 bits, the signature."""
    word = (length & 0xFFF) << 4 | (length >> 12 & 3) << 2 | int(eof)
    crc = htsig_crc([word >> i & 1 for i in range(16)])
    return struct.pack("<HBB", word, sum(b << i for i, b in enumerate(crc)), AMPDU_DELIM_SIG)


@dataclass
class AmpduTx:
    bits_per_clock: float       # the PPDU's rate, from the first member's HT-SIG
    air_from: int               # clock its preamble starts
    data_start: int = 0         # clock the member last handed over starts its MPDU
    a_at: int = 0               # clock its COND_TX_POWER (A) comes
    data_end: int = 0           # and ends it
    tail_end: int = 0           # and its padding and null delimiters
    deadline: int = 0           # the clock by which the next member's fetch must start
    popped: bool = False        # the member is off the FIFO, the next fetched


@dataclass
class TxStatus:
    words: tuple                # (XMITSTAT_0, XMITSTAT_1); corerev 40+: XMITSTAT_0..3 twice
    clock: int


XMITSTAT_REGS = (0x170, 0x174)
XMITSTAT40_REGS = (0x170, 0x174, 0x178, 0x17C)


class StatusFifo:
    """The TX statuses between the ucode and the host's XMITSTAT reads, one
    entry a status: a package of len(regs) words before corerev 40, two
    from 40. A read of regs[i] gives word i of the head package, 0 with
    none; the read of the last register takes the package off (b43 and wl
    read them in order).

    Unbounded before corerev 40. With depth, a ring of that many entries
    whose read and write positions are compared alone: it holds depth - 1,
    and the write that would make depth looks to the host as an empty ring,
    the depth entries unread lost (counted in lost). TxEngine40 sets 16
    entries, statuses rather than packages, as the BCM4360 (corerev 42,
    RT-AC66U B1) shows it: with the open ucode holding its picks while N of
    its statuses were unread (a host read count in SHM), N = 20 and N = 24
    lost exactly 16 statuses at each overrun (one ring, 32 DMA slots of
    b43-next's ring), N = 14 none in 5 runs; with no such count it lost 16
    or 32. 784.2 stops sending at ~15 unread with the host's reads held
    (b43-next#18). on_read is called after each entry the host takes
    off."""

    def __init__(self, regs, on_read=None):
        self.regs = regs
        self.on_read = on_read
        self.depth = None
        self.slots = {}
        self.rd = self.wr = 0       # entries read and written
        self.pkg = 0                # packages of the head entry read
        self.lost = 0

    def __len__(self):
        n = self.wr - self.rd
        return n if self.depth is None else n % self.depth

    def _key(self, i):
        return i if self.depth is None else i % self.depth

    def full(self):
        return self.depth is not None and len(self) == self.depth - 1

    def push(self, st):
        """An entry the ucode wrote; True if it overran the ring."""
        self.slots[self._key(self.wr)] = st
        self.wr += 1
        if self.depth is not None and self.wr - self.rd == self.depth:
            self.rd += self.depth
            self.lost += self.depth
            return True
        return False

    def read(self, off):
        if not len(self):
            return 0
        i, n = self.regs.index(off), len(self.regs)
        st = self.slots[self._key(self.rd)]
        word = st.words[self.pkg * n + i]
        if i == n - 1:
            self.pkg += 1
            if self.pkg * n >= len(st.words):
                self.pkg = 0
                if self.depth is None:
                    del self.slots[self.rd]
                self.rd += 1
                if self.on_read:
                    self.on_read()
        return word


class TxEngine:
    TXS_REGS = XMITSTAT_REGS
    WATCHED = WATCHED
    REARMS = True                   # a frame's end and a queued one start the contention (vchip's tx_rearm())

    def __init__(self, chip):
        self.chip = chip
        self.fifos = [[] for _ in range(FIFOS)]   # queued frames, bytes
        self.cur = None             # FIFO the engine reads
        self.pos = 0                # read position in its first frame
        self.busy_until = None      # clock at which a copy ends
        self.read_until = 0         # clock at which the read of what went to the PHY ends
        self.sent = []              # (clock, fifo, bytes, WM0) handed to the PHY
        self.streams = []           # (clock its data streams, clock, fifo, bytes) not in sent yet
        self.status = []            # TxStatus, every one the ucode wrote
        self.txs = StatusFifo(self.TXS_REGS)   # those the host has not read
        self.log = []               # (clock, event)
        self.writes = []            # (spr, value) of the ucode, to serve
        self.ack_due = None         # clock by which the sent frame's ACK must start
        self.ack_rx = 0             # RX engine log entries before that send
        self.streaming = None       # (from, to) clock a FIFO's frame streams its data
        self.air_span = None        # (from, to) clock the frame launched last is on the air
        self.roles = []             # for each entry of sent: None, ("more" or "last", end) for A-MPDU members
        self.ampdu = None           # the A-MPDU going out: AmpduTx
        self.ampdu_lead_us = 0.0    # a hypothesis: how long before a tail's end the next fetch must start
        self.missed = False         # the frame launched last had no response in time

    # ---- the host side ----
    def tx_frame(self, fifo, data):
        self.fifos[fifo].append(bytes(data))
        self.publish()
        if not self.chip.launched:
            self.chip.tx_rearm()
        self.chip.napping = False
        self.log.append((self.chip.clock, f"queued {len(data)} bytes in FIFO {fifo}"))

    def report(self, st):
        self.status.append(st)
        if self.txs.push(st):
            self.log.append((self.chip.clock, f"TX status FIFO overrun, {self.txs.depth} entries lost"))

    def publish(self):
        spr = self.chip.m.spr
        rdy = 0
        for n, q in enumerate(self.fifos):
            if q:
                rdy |= 1 << n
        spr[SPR_TXE0_FIFO_RDY] = spr.get(SPR_TXE0_FIFO_RDY, 0) & ~0xFF | rdy
        spr[SPR_TXE0_STATUS] = spr.get(SPR_TXE0_STATUS, 0) & ~TXE0_STATUS_FRAME | \
            (TXE0_STATUS_FRAME if rdy or self.chip.hw.gpt1_cond in self.chip.events else 0)
        spr[SPR_TXE0_FRAME_CNT] = len(self.fifos[self.cur]) if self.cur is not None else 0

    # ---- time ----
    def busy(self):
        return self.busy_until is not None

    def next_clock(self):
        due = [t for t in (self.busy_until, self.ack_due, *(s[0] for s in self.streams))
               if t is not None]
        return min(due) if due else None

    def tick(self):
        c = self.chip
        if self.busy_until is not None and c.clock >= self.busy_until:
            self.busy_until = None
        while self.streams and c.clock >= self.streams[0][0]:
            _at, clock, fifo, chunk, role = self.streams.pop(0)
            self.to_sent(clock, fifo, chunk, role)
        self.ampdu_tick()
        if self.streaming is not None and c.clock >= self.streaming[0]:
            if c.clock >= self.streaming[1]:
                self.streaming = None
            elif self.crypto_rx(c.m.spr.get(SPR_WEP_CTL, 0)):
                self.fault(TXERR_UNDERFLOW)
        if self.ack_due is not None and c.clock >= self.ack_due:
            self.ack_due = None
            if not any(e == "plcp" for _, e in c.rxe.log[self.ack_rx:]):
                c.events.add(COND_RX_RSPTMOUT)
                c.napping = False
                self.no_response()
                self.log.append((c.clock, "no ACK: response timeout"))

    def no_response(self):
        self.missed = True

    def keeps_awake(self):
        """Whether the PSM does not stop on nap."""
        return False

    def air(self, chunk, phy=None):
        """(preamble, whole) air time of chunk in PSM instructions, (0, 0)
        if not known; phy its PHY control word (default SPR 0x086's)."""
        c = self.chip
        us = air_us(chunk[:6], c.m.spr.get(SPR_TXE0_PHY_CTL, 0) if phy is None else phy) \
            if len(chunk) >= 6 and c.mhz else None
        return (0, 0) if us is None else (int(us[0] * c.mhz), int(us[1] * c.mhz))

    def hold(self):
        """PSM instructions a frame launched now waits to go on the air: until
        SIFS after the end of the frame received last."""
        c = self.chip
        if c.rxe.ended is None or not c.mhz:
            return 0
        return max(0, c.rxe.ended + c.sifs_us() * c.mhz - c.clock)

    def done_steps(self, chunk=b""):
        """PSM instructions from a frame's launch to its COND_TX_DONE."""
        c = self.chip
        return (c.tx[2] if c.tx else 0) + self.hold() + self.air(chunk)[1]

    def contention(self, ifs):
        """PSM instructions from TXE0_CTL bit 0 to COND_TX_NOW, ifs the
        model's delay (vchip's tx)."""
        return ifs

    def launch(self, chunk, from_fifo):
        """The TX engine conditions of a frame handed to the PHY now."""
        c = self.chip
        pre, whole = self.air(chunk)
        hold = self.hold()
        _ifs, start, done = c.tx or (0, 0, 0)
        end = whole or start
        self.missed = False
        self.streaming = (c.clock + hold + pre, c.clock + hold + end) if from_fifo and end else None
        self.air_span = (c.clock + hold, c.clock + hold + end) if end else None
        if c.tx:
            c.pending.append((c.steps + hold + whole + start, COND_TX_POWER))
            c.pending.append((c.steps + hold + whole + done, COND_TX_DONE))

    def ack_wait(self, done=None):
        """A frame that wants an ACK went out: the response timeout from its
        end, `done` instructions on (OpenFWWF: the ACK timeout's expiry
        raises 0x23)."""
        c = self.chip
        if c.mhz:
            if done is None:
                done = self.done_steps()
            self.ack_due = c.clock + done + ACK_TIMEOUT_US * c.mhz
            self.ack_rx = len(c.rxe.log)

    def held(self):
        held = {COND_TX_BUSY} if self.busy_until is not None else set()
        if (self.chip.phy.latch(PHY_TXERR) or 0) & TXERR_PHY:
            held.add(COND_TX_PHYERR)
        return held

    def due(self, sel):
        """A TX engine condition comes due; False if a TX error takes its
        place."""
        if sel == COND_TX_POWER:
            latched = (self.chip.phy.latch(PHY_TXERR) or 0) & (TXERR_UNDERFLOW | TXERR_PHY)
            if latched:
                self.fault(latched)
        return True

    def crypto_rx(self, wep_ctl):
        rx_mode = self.chip.hw.crypto.rx_mode
        return rx_mode is not None and wep_ctl & rx_mode[0] == rx_mode[1]

    def fault(self, err):
        """The frame ends in the TX errors err: no COND_TX_DONE and no
        response awaited."""
        c = self.chip
        c.pending = [p for p in c.pending if p[1] not in (COND_TX_POWER, COND_TX_DONE)]
        self.ack_due, c.launched, self.streaming, self.air_span = None, False, None, None
        self.ampdu = None
        c.phy.latch(PHY_TXERR, err)
        if err & TXERR_UNDERFLOW:
            c.events.add(COND_TX_UNDERFLOW)
        c.napping = False
        self.log.append((c.clock, f"TX error {err:#06x}"))

    # ---- the ucode side ----
    def service_all(self):
        while self.writes:
            self.service(*self.writes.pop(0))

    def service(self, n, value):
        """A ucode write of a watched SPR."""
        c = self.chip
        if n == SPR_TXE0_FIFO_CMD:
            fifo = value >> 8 & 0x7
            if value & FIFO_CMD_COPY:
                self.cur, self.pos = fifo, 0
                self.publish()
            if value & FIFO_CMD_TXDONE and self.fifos[fifo]:
                self.fifos[fifo].pop(0)
                if self.ampdu is not None:
                    self.ampdu_fetch()
                if self.cur == fifo:
                    self.pos = 0
                self.publish()
                self.log.append((c.clock, f"FIFO {fifo} frame done"))
        elif n == SPR_TXE0_SELECT:
            self.select(value)
        elif n == SPR_TX_STATUS0 and value & 1:
            spr = c.m.spr
            w0 = (spr.get(SPR_TX_STATUS0 + 1, 0) << 16) | (value & 0xFFFF)
            w1 = (spr.get(SPR_TX_STATUS0 + 3, 0) << 16) | spr.get(SPR_TX_STATUS0 + 2, 0)
            self.log.append((c.clock, f"TX status {w0:08x} {w1:08x}"))
            self.report(TxStatus((w0, w1), c.clock))
        elif n == SPR_TXE0_AMPDU:
            self.log.append((c.clock, f"A-MPDU control {value:#06x}"))
        elif n in TPL_DATA:
            addr, half = c.m.spr.get(SPR_TXE0_TPL_PTR, 0) & ~3, 16 * TPL_DATA.index(n)
            c.template.write(addr, c.template.read(addr) & ~(0xFFFF << half) | value << half)

    def modified(self, chunk):
        """The bytes the PHY gets: word n of the frame, from its PLCP, is
        replaced under TME_MASKn (SPR 0x0C0 + n) by TME_VALn (0x0E0 + n)
        where bit n of WM1:WM0 is set. ucode24_lcn fills its ACK, CTS and
        Block Ack so (784.2 0x0375, 610.812 0x0710..0x073F); their initvals
        give the masks 0xFFFF, word 14's 0xFFF0 (the sequence number).
        Words past 16 are not seen used. The ucode sets some only after the
        launch: 832.127's the sequence number of a FIFO's frame and the
        Retry bit of its retransmissions (word 3, 0x0800), 0.1 to 0.3 us
        on; what goes to sent is the frame as its data starts to stream,
        after its preamble (on_air())."""
        spr = self.chip.m.spr
        wm = spr.get(SPR_TXE0_WM1, 0) << 16 | spr.get(SPR_TXE0_WM0, 0)
        out = bytearray(chunk)
        for n in range(min(32, len(out) // 2)):
            if wm >> n & 1:
                mask = spr.get(SPR_TME_MASK0 + n, 0)
                word = out[2 * n] | out[2 * n + 1] << 8
                word = word & ~mask | spr.get(SPR_TME_VAL0 + n, 0) & mask
                out[2 * n:2 * n + 2] = word.to_bytes(2, "little")
        return bytes(out)

    def psdu(self, data):
        """The PLCP and PSDU of an entry of sent: the FCS, which the PHY
        appends, after its MPDU."""
        mpdu = bytes(data[PLCP_LEN:])
        return bytes(data[:PLCP_LEN]) + mpdu + zlib.crc32(mpdu).to_bytes(4, "little")

    def phy_ctl(self):
        """The PHY control word of the frame going out, None where its
        encoding is not known."""
        c = self.chip
        return c.m.spr.get(SPR_TXE0_PHY_CTL) if c.hw.corerev < 40 else None

    def launch_member(self, fifo, chunk, ndelim):
        """An A-MPDU member handed to the PHY (the class docstring's
        hypothesis)."""
        c = self.chip
        more = bool(c.m.spr.get(SPR_TXE0_AMPDU, 0) & AMPDU_MORE)
        a = self.ampdu
        if a is None:
            pre = self.air(self.modified(chunk))[0]
            start = c.clock + self.hold()
            a = self.ampdu = AmpduTx(bits_per_clock=ht_bits_per_us(chunk[:PLCP_LEN]) / c.mhz,
                                     air_from=start)
            data_start = start + pre
        else:
            data_start = a.tail_end
        mpdu = len(chunk) - PLCP_LEN + FCS_LEN
        tail = (-mpdu % 4 + AMPDU_DELIM * ndelim) if more else 0
        a.data_start = data_start
        a.a_at = max(c.clock, data_start)
        a.data_end = data_start + int((AMPDU_DELIM + mpdu) * 8 / a.bits_per_clock)
        a.tail_end = a.data_end + int(tail * 8 / a.bits_per_clock)
        a.popped = False
        a.deadline = a.tail_end - int(self.ampdu_lead_us * c.mhz)
        self.streams.append((data_start, data_start, fifo, chunk, ("more" if more else "last", a.data_end)))
        self.streams.sort(key=lambda s: s[0])
        self.streaming = (data_start, a.data_end)
        self.air_span = (a.air_from, a.tail_end)
        self.missed = False
        _ifs, start_delay, done_delay = c.tx or (0, 0, 0)
        if more:
            c.pending.append((c.steps + max(0, data_start - c.clock), COND_TX_POWER))
            return
        c.pending.append((c.steps + a.data_end - c.clock + start_delay, COND_TX_POWER))
        c.pending.append((c.steps + a.data_end - c.clock + done_delay, COND_TX_DONE))
        self.ack_wait(a.data_end - c.clock + done_delay)
        self.ampdu = None

    def ampdu_tick(self):
        """A TX underflow if the next member's fetch has not started by the
        deadline."""
        a, c = self.ampdu, self.chip
        if a is not None and not a.popped and c.clock >= a.deadline:
            self.log.append((c.clock, f"A-MPDU: no member fetched "
                             f"{(c.clock - a.data_start) / c.mhz:.2f} us after the last started"))
            self.fault(TXERR_UNDERFLOW)

    def ampdu_fetch(self):
        """The member off the FIFO, the next at its head: fetched, COND_TX_POWER
        (B)."""
        a, c = self.ampdu, self.chip
        a.popped = True
        c.pending.append((c.steps, COND_TX_POWER))
        self.log.append((c.clock, f"A-MPDU: next member fetched {(a.deadline - c.clock) / c.mhz:.2f} us "
                         f"before the deadline, {(c.clock - a.data_start) / c.mhz:.2f} us after "
                         f"the last started, {(c.clock - a.a_at) / c.mhz:.2f} us after its A"))

    def on_air(self, fifo, chunk):
        """chunk handed to the PHY now: into sent, with the clock it goes on
        the air, once its data streams."""
        c = self.chip
        pre = self.air(self.modified(chunk))[0]
        start = c.clock + self.hold()
        if pre:
            self.streams.append((start + pre, start, fifo, chunk, None))
        else:
            self.to_sent(start, fifo, chunk, None)

    def to_sent(self, clock, fifo, chunk, role):
        self.roles.append(role)
        data = self.modified(chunk)
        if self.chip.crypto is not None and fifo != "tpl" and self.chip.hw.corerev < 40:
            data = self.chip.crypto.send(data)
        self.sent.append((clock, fifo, data, self.chip.m.spr.get(SPR_TXE0_WM0, 0)))

    def template_chunk(self):
        """TX_COUNT bytes of template RAM from the template TX pointer."""
        c = self.chip
        start = c.m.spr.get(SPR_TXE0_TPL_TXPTR, 0) * c.hw.tram_unit
        return bytes(c.template.read(at & ~3) >> 8 * (at & 3) & 0xFF
                     for at in range(start, start + c.m.spr.get(SPR_TXE0_TX_COUNT, 0)))

    def to_shm(self, chunk, source, start=None):
        """Copy chunk to shared memory at byte address TX_SHM_ADDR, from start
        on (default now)."""
        c = self.chip
        shm = c.m.shm
        addr = c.m.spr.get(SPR_TXE0_TX_SHM_ADDR, 0)
        for i in range(0, len(chunk), 2):
            w = chunk[i] | (chunk[i + 1] << 8 if i + 1 < len(chunk) else 0)
            shm[((addr + i) >> 1) & (len(shm) - 1)] = w
        start = c.clock if start is None else max(c.clock, start)
        self.busy_until = start + c.rxe._clock(1 + len(chunk) / COPY_BYTES_PER_US)
        self.log.append((c.clock, f"{source} -> SHM {addr:#06x}, {len(chunk)} bytes"))

    def select(self, value):
        c = self.chip
        dst = value & SELECT_DST
        if value & SELECT_SRC_TRAM:
            if dst == SELECT_DST_SHM and value & SELECT_USE_TXCNT:
                self.to_shm(self.template_chunk(), "template RAM")
            elif dst == SELECT_DST_PHY and value & SELECT_USE_TXCNT:
                chunk = self.template_chunk()
                self.on_air("tpl", chunk)
                self.log.append((c.clock, f"template RAM -> PHY, {len(chunk)} bytes"))
            return
        fifo = value >> 8 & 0x7
        if not dst:
            # Source alone: the FIFO the next move reads, the read position
            # kept. ucode24_lcn writes it between a skip and the move that
            # follows it (0x0442..0x0444: the RTS, 88 bytes into the TX
            # header); FIFO_CMD's COPY rewinds.
            if fifo != self.cur:
                self.cur, self.pos = fifo, 0
                self.publish()
            return
        q = self.fifos[fifo]
        if not q:
            return
        if fifo != self.cur:
            self.cur, self.pos = fifo, 0
            self.publish()
        frame = q[0]
        spr = c.m.spr
        count = spr.get(SPR_TXE0_TX_COUNT, 0) if value & SELECT_USE_TXCNT else len(frame) - self.pos
        chunk = frame[self.pos:self.pos + count]
        if dst == SELECT_DST_SHM:
            self.to_shm(chunk, f"FIFO {fifo}", self.read_until)
        elif dst == SELECT_DST_PHY:
            self.read_until = (max(c.clock, self.read_until)
                               + c.rxe._clock(len(chunk) / READ_BYTES_PER_US))
            if self.ampdu is not None or spr.get(SPR_TXE0_AMPDU, 0) & AMPDU_MORE:
                self.launch_member(fifo, chunk, frame[TXH_NULL_DELIM])
            else:
                sent = self.modified(chunk)
                self.on_air(fifo, chunk)
                if frame[0] & TXH_MAC_ACK:
                    self.ack_wait(self.done_steps(sent))
                self.launch(sent, from_fifo=True)
            self.log.append((c.clock, f"FIFO {fifo} -> PHY, {len(chunk)} bytes"))
        else:
            self.log.append((c.clock, f"FIFO {fifo} skip {len(chunk)} bytes"))
        self.pos += len(chunk)


# ---- corerev 40 and later ----
# Names from Broadcom's d11.h (the corerev 40+ register block, as published
# in its GPL source drops): SPR n is MMIO 0x400 + 2n.
SPR_TXE40_FIFO = 0x0A4          # BMCCmd
BMC_UPDATE_BA = 0x0080          # BMCCmd_UpdateBA
BMC_CONSUME = 0x0100            # BMCCmd_Consume
BMC_AGGREGATE = 0x0200          # BMCCmd_Aggregate: the next frame handed over
BMC_GO = 0x8000                 # with UpdateBA/Consume (no d11.h name)
BMC_COMMANDS = BMC_GO | BMC_UPDATE_BA | BMC_CONSUME | BMC_AGGREGATE
SPR_TXE40_CMD, SPR_TXE40_OFFSET, SPR_TXE40_COUNT, SPR_TXE40_SHM = 0x093, 0x094, 0x095, 0x097
TXE40_GO, TXE40_FROM_OFFSET, TXE40_SENDING = 0x8000, 0x0080, 0x0400
TXE40_INDEX = 0x007F            # the MPDU of the hand-over a copy to shared memory reads
SPR_TXE40_DESCS = 0x0BC         # txe_status1; ucode42 sends only with it at 2 or more (0x0229)
# the aggregation queue manager
SPR_AQM_RCVDBA = 0x203          # AQMRcvdBA0..3: a block ack bitmap, 64 bits
SPR_AQM_BASSN, SPR_AQM_REFSN = 0x207, 0x208
SPR_AQM_UPDBA = 0x216           # AQMUpdBA0..3
SPR_AQM_AGGPARAMS = 0x20B       # AQMAggParams: MPDUs less one in 5:0, window less one in 11:6
SPR_AQM_AGGSTATS = 0x210        # AQMAggStats: MPDUs in 6:0, a reason in 15:13
AGG_REASON_DONE = 4 << 13       # AQMAggStats 15:13 once the aggregate is done (784.2 on the chip: always 4)
SPR_AQM_AGGLEN = 0x211          # AQMAggLenLow, AQMAggLenHi in 0x212
SPR_AQM_AGGIDX = 0x213          # AQMAggIdx: the MPDU of the hand-over to send next
SPR_AQM_ACKCNT, SPR_AQM_CONSCNT = 0x21A, 0x21B
WEP_DROP = 0x0075               # SPR_WEP_CTL: the crypto engine reset (crypto.py)
SPR_TXE0_PHY_CTL1 = 0x08A       # the PHY control word 1: the 20 MHz sub-band in bits 2:0
PHY_CTL_CORES = 6               # word 0: the TX cores in bits 8:6
PHY_WIDTH = 0x076               # AC-PHY: the channel width in bits 2:0, 1 to 3 for 20, 40 and 80 MHz
SPR_IRQ_LO, IRQ_PHY_TXERR = 0x042, 0x0800
SPR_TXE40_FIFO_RDY = 0x21C      # AQMFifoReady
SPR_TXE40_SEND, TXE40_SEND_FRAME = 0x320, 0x8001   # a queued frame (0x8000 alone: the beacon)
SPR_TXSTAT40_CMD, SPR_TXSTAT40_DATA = 0x08C, 0x08D
STAT40_NEXT = 0x0080            # the next package of a status entry
TOE_LEN = 4                     # b43_txhdr_ac's offload header
TOE_EPOCH = 0x02                # in its byte 2, wl's TOE_F2_EPOCH
AC_MAC_AMPDU = 0x0040           # b43_txhdr_ac mac_ctl_lo
SPR_TXE40_LENCALC, SPR_TXE40_LENCALC_OUT = 0x220, 0x225
# The length calculator a PLCP goes through before the send (784.2 per frame:
# 0x220 = 4, 0x221 / 0x222 = the PLCP's words 0 and 1, 0x223 = the PSDU length
# with its FCS, 0x220 = 5; a legacy frame 2 ... 3, an aggregate 6 ... 7). On the
# RT-AC56U's BCM4352 under 784.2, read back during a UDP flood of 1482-byte
# PSDUs (the AQM / length block): SPR 0x229 holds the data symbols,
# ceil((16 + 8 * length + 6) / N_DBPS), 0x01C9 / 0x0073 / 0x002E / 0x0016 at
# HT20 MCS 0 / 3 / 7 and HT40 MCS 7, 0x0017 at HT20 MCS 15, 0x007C at 24 Mb/s;
# SPR 0x225 the TX time in us, the preamble plus 4 us a symbol (3.6 us with the
# short guard interval, rounded up to 4 us as TXTIME), 0x0748 / 0x0694 at MCS 0
# long / short GI, 0x01F0 / 0x01C4 at MCS 3, 0x00CC at MCS 7 short, 0x0074 at
# HT40 MCS 7 short; idle, a 6 Mb/s beacon 0x002C symbols and 0x00C4 us (20 us
# of preamble). The time is air_us()'s for the PLCP (measured: one stream at 20
# and 40 MHz, legacy at 6 Mb/s). A VHT frame (command 6 with the VHT-SIG-A in
# 0x221 / 0x222) gets 802.11ac's TXTIME, vht_txtime(): on the RT-AC66U B1's BCM4360
# under 784.2 (VHT80, two streams, LDPC, 142 bytes) 0x0030 at MCS 9 / 8 short GI
# and MCS 4 long GI, 0x003C at MCS 1 short GI (the LDPC extra symbol), and on
# the RT-AC56U's BCM4352 under the open ucode (VHT20 MCS 0 BCC) 0x0208 for 386
# bytes and 0x0098 for 86; 784.2 builds the L-SIG (0x321) and VHT-SIG-B
# (0x326 / 0x327) from them, so with 0 here it wrote 0x000B and 0.
SPR_LENCALC_PLCP0, SPR_LENCALC_PLCP1, SPR_LENCALC_LEN = 0x221, 0x222, 0x223
SPR_LENCALC_SYMBOLS = 0x229
SPR_LENCALC_SIGB, SPR_LENCALC_PSDU = 0x226, 0x22B   # a VHT PPDU's SIG-B length (words), PSDU_LENGTH: vht_psdu()
SPR_LENCALC_SIGB_HI, SPR_LENCALC_LSIG = 0x227, 0x228  # VHT-SIG-B's reserved ones above the length, the L-SIG LENGTH
# The calculator's further outputs, read back on the RT-AC56U's BCM4352 (ac56lc, 2027-01-01): 0x228 = the L-SIG LENGTH for its TX
# time, ceil((0x225 - 20) / 4) * 3 - 3 (HT command 4: 0x000F at 44 us, 0x002A at 80 us; VHT: 0x0042 at 112 us, 784.2's 0x003C at
# 104 us and 0x0045 at 116 us); for a VHT PPDU 0x227 = VHT-SIG-B's reserved bits above its length field in SIG-B bits 31:16 (0x0018 at
# 40 MHz, 784.2's 0x0060 at 80 MHz). 784.2 copies 0x228 into the L-SIG (SPR 0x321, with rate 6 Mb/s 0x000B) and 0x226 / 0x227 into
# VHT-SIG-B (0x326 / 0x327); without them the model's 784.2 wrote 0x000B and 0 there.
VHT_SIGB_RSVD = {0: 0x000E, 1: 0x0018, 2: 0x0060}
LENCALC_ENC = {4: ENC_HT, 6: ENC_HT, 2: ENC_OFDM}   # 0x220's command: an HT frame, an aggregate, a legacy one


def lencalc(cmd, plcp0, plcp1, length):
    """The length calculator's (data symbols, TX time in us) for its command,
    the PLCP's words 0 and 1 and the PSDU length (0x223), as air_us() gives the
    time; None where the model does not know the format."""
    enc = LENCALC_ENC.get(cmd)
    if enc == ENC_HT and (plcp0 & 0x7F) > 31:
        # not an HT-SIG: 784.2 gives a VHT frame's VHT-SIG-A the aggregate command too
        return vht_txtime(plcp0, plcp1, length) if cmd == 6 else None
    # the length from 0x223, in the HT-SIG's bytes 1-2 or the L-SIG's bits 16:5
    if enc == ENC_HT:
        plcp = bytes((plcp0 & 0xFF, length & 0xFF, length >> 8 & 0xFF, plcp1 >> 8 & 0xFF, 0, 0))
    else:
        plcp = ((plcp0 & 0x1F) | (length & 0xFFF) << 5).to_bytes(4, "little") + bytes(2)
    air = enc is not None and air_us(plcp, enc)
    if not air:
        return None
    bits = ht_bits(plcp) if enc == ENC_HT else 4 * OFDM_MBPS[plcp0 & 0xF]
    return -(-(22 + 8 * length) // bits), air[1]
def ldpc_extra(n_sym, n_dbps, n_cbps, num, den):
    """Whether LDPC encoding adds a symbol (802.11-2016 19.3.11.7.5, the
    codeword count and length from the payload and the bits available)."""
    pld, avbits = n_sym * n_dbps, n_sym * n_cbps
    if avbits <= 648:
        ncw, lcw = 1, 1296 if avbits >= pld + 912 else 648
    elif avbits <= 1296:
        ncw, lcw = 1, 1944 if avbits >= pld + 1464 else 1296
    elif avbits <= 1944:
        ncw, lcw = 1, 1944
    elif avbits <= 2592:
        ncw, lcw = 2, 1944 if avbits >= pld + 2916 else 1296
    else:
        ncw, lcw = -(-pld * den // (1944 * num)), 1944
    shrt = max(0, ncw * lcw * num // den - pld)
    punc = max(0, ncw * lcw - avbits - shrt)
    parity = ncw * lcw * (den - num) / den
    return (punc > 0.1 * parity and shrt < 1.2 * punc * num / (den - num)) or punc > 0.3 * parity


def vht_txtime(plcp0, plcp1, length):
    """(data symbols, TX time in us) of a single-user VHT PPDU of length
    bytes from its VHT-SIG-A as the length calculator takes it: word 0 =
    VHT-SIG-A1 bits 15:0 (bandwidth 1:0, STBC 3, NSTS - 1 12:10), word 1 bits
    15:8 = VHT-SIG-A2 bits 7:0 (short GI 0, LDPC 2, MCS 7:4). The preamble
    is L-STF, L-LTF, L-SIG, VHT-SIG-A, VHT-STF and VHT-SIG-B (36 us) and a
    VHT-LTF per 4 us; short GI symbols of 3.6 us to the 4 us boundary. Unlike
    vht_us()'s airtime, the exact symbol count: LDPC without the tail, with
    its extra symbol."""
    bw, stbc, nsts = plcp0 & 3, plcp0 >> 3 & 1, (plcp0 >> 10 & 7) + 1
    a2 = plcp1 >> 8
    sgi, ldpc, mcs = a2 & 1, a2 >> 2 & 1, a2 >> 4 & 0xF
    if bw not in VHT_TONES or mcs > 9 or nsts not in HT_LTFS:
        return None
    nss = nsts // 2 if stbc else nsts
    bpsc, num, den = VHT_MCS[mcs]
    n_cbps = VHT_TONES[bw] * bpsc * nss
    n_dbps = n_cbps * num // den
    if ldpc:
        n_sym = -(-(8 * length + 16) // n_dbps)
        n_sym += ldpc_extra(n_sym, n_dbps, n_cbps, num, den)
    else:
        n_sym = -(-(8 * length + 16 + 6) // n_dbps)
    pre = 36 + 4 * HT_LTFS[nsts]
    return n_sym, pre + (4 * -(-(n_sym * 9) // 10) if sgi else 4 * n_sym)


def vht_psdu(plcp0, plcp1, length):
    """(VHT-SIG-B length field, PSDU_LENGTH) the length calculator also gives
    for a VHT PPDU (command 6): SPR 0x226 = the length in 4-byte words,
    ceil(length / 4); SPR 0x22B = 802.11ac's PSDU_LENGTH, the bytes the PHY
    takes for the data symbols, floor((N_SYM x N_DBPS - 16 - 6) / 8) with BCC
    (one encoder), floor((N_SYM x N_DBPS - 16) / 8) with LDPC (N_SYM without
    its extra symbol). The MAC delivers them: the MPDUs and delimiters, then
    EOF padding. On the RT-AC56U's BCM4352 under the open ucode (VHT40 MCS 2
    short GI BCC, 386 bytes: 20 symbols) 0x226 = 0x0061 and 0x22B = 0x0192
    (ac56lc); HT commands leave 0x22B at 0."""
    bw, stbc, nsts = plcp0 & 3, plcp0 >> 3 & 1, (plcp0 >> 10 & 7) + 1
    a2 = plcp1 >> 8
    ldpc, mcs = a2 >> 2 & 1, a2 >> 4 & 0xF
    if bw not in VHT_TONES or mcs > 9 or nsts not in HT_LTFS:
        return None
    nss = nsts // 2 if stbc else nsts
    bpsc, num, den = VHT_MCS[mcs]
    n_dbps = VHT_TONES[bw] * bpsc * nss * num // den
    if ldpc:
        n_sym = -(-(8 * length + 16) // n_dbps)
        return -(-length // 4), (n_sym * n_dbps - 16) // 8
    n_sym = -(-(8 * length + 16 + 6) // n_dbps)
    return -(-length // 4), (n_sym * n_dbps - 16 - 6) // 8


AC_TXH_LEN = 128                # b43_txhdr_ac, the offload header included
AIFS_US = 16 + 2 * 9            # SIFS and AIFSN 2 short slots, with no backoff
SPR_IFS_BKOFFDELAY = 0x145
COND_TX_NOW = 0x20
TXE40_AUX_MODE, TXE40_AUX_BLOCK = 0x00E0, 0x00C0  # 0x0060 from the initvals sends
TXE40_CTL_QUEUED = 0x0C01      # TXE0_CTL bits of a queued frame's contention (0x4C1D)
# TXE0_CTL of a queued frame: 0x481D (BE; 784.2 0x4C1D), 0x481B (VO) to contend; 0x4001,
# which ucode42 writes inside a TXOP (928.10005 0x03F0) and after an MBURST
# frame, to send it a SIFS after the last response
TXE40_CTL_CONTEND = 0x0800
# A TXOP: ucode42 writes its AC's limit in us to SPR 0x115 (928.10005 0x058B)
# and 0 to end it (0x02A1). It tests condition 0x28 for being in one, then
# ends it if the next exchange is longer than SPR 0x115 (0x03DA) and holds an
# A-MPDU to it (0x1600): here it counts down to 0, where the condition falls
COND_TXOP40, SPR_TXOP40 = 0x28, 0x115
WATCHED40 = (SPR_TXE0_CTL, SPR_TXE40_FIFO, SPR_TXE40_CMD, SPR_TXSTAT40_CMD, SPR_TXSTAT40_DATA, SPR_TXE40_SEND,
             SPR_TXE40_LENCALC)
# A frame's PLCP as the PHY sends it: the TX header's first rate block's (its
# b43_txhdr_ac rate[0].plcp, 6 bytes at 30), a hypothesis: which block the
# engine takes at a retry or fallback is not known. wl 7.14 fills it as
# b43-next does: its auth response on the R7000 (Revèrbd, a 169-byte FIFO 3
# frame) carries the CCK PLCP of its 45 bytes at 1 Mb/s there.
TXH40_PLCP = 30
# An A-MPDU's encoding: the TX header's PHY control word 0 (b43_txhdr_ac rate[0], byte 24 here, the ucode's word 10 of its copy
# behind the 4-byte offload header), bits 1:0, not SPR 0x086's. On the RT-AC66U B1 (BCM4360, open ucode with a counter at each
# aggregate start, b1physnap 2026-12-29) SPR 0x086 held 0x0045 or 0x0000 at 35 of 293 aggregate starts, and every one of those
# A-MPDUs went out HT on the air (a station monitor: 0 legacy data frames). The rest of the word (chains, power) stays SPR 0x086's.
TXH40_PHYCTL0 = 24
# The beacon templates in template RAM (b43-next main.c's b43_tpl_layout_ac_*,
# from what each driver writes): 12 header bytes, the PLCP at byte 3 (OFDM) or
# 6 (CCK), then the frame; their total length in SHM bytes 0x18 and 0x1A
# (B43_SHM_SH_BTL0/1). wl 7.14 writes 0x200 and 0x480 and their lengths there
# on the R7000 (Revèrbd), as b43-next's 832/928 layout has them; 784.2's are
# at 0xD8 and 0x2D8. By the ucode's major revision, SHM word 0.
BCN40_BASES = {784: (0x00D8, 0x02D8)}
BCN40_BASES_DEFAULT = (0x0200, 0x0480)
BCN40_HDR, BCN40_PLCP_OFDM, BCN40_PLCP_CCK = 12, 3, 6
SHM_BCN40_LEN = (0x18 >> 1, 0x1A >> 1)
SPR_MAC_CMD40 = 0x047           # MACCMD: bits 0 and 1 the beacon templates' valid bits
# SPR 0x150..0x157 (MMIO 0x6A0..0x6AE): wl 7.14's ucode (0x03A0/0x2716)
# writes 0x151 = 0, 0x152 = 0, 0x153 = 0x8000 and 0x150 = 2 when a frame is
# queued, then polls 0x150 on every pass of its main loop. On the RT-AC56U's
# BCM4352 under that ucode the host reads them unchanging through two 20 s
# watches and 39 matrix passes while frames went out and a station
# associated: 0x150 0, 0x151 0x82D5, 0x152 0x000F, 0x153 0, 0x155 0x001F,
# 0x156 0x05AA, 0x157 0x82D5 (0x154 holds what wl writes, 0x05DC). So a
# write of 0x150 completes before the host's next read (~11 us there) and
# the others read as the chip does whatever is written to them: a model
# of what the host sees, not of what they do
SPR_TXE40_CMD150 = 0x150
TXE40_REGS150 = {0x151: 0x82D5, 0x152: 0x000F, 0x153: 0x0000, 0x155: 0x001F,
                 0x156: 0x05AA, 0x157: 0x82D5}


@dataclass(frozen=True)
class AqmSprs:
    """The SPRs of the aggregation queue manager a generation's ucode reads
    and writes."""
    fifo_rdy: int
    descs: int
    rcvdba: int
    bassn: int
    refsn: int
    aggparams: int
    aggstats: int
    agglen: int
    updba: int
    ackcnt: int
    conscnt: int
    aggmpdus: int = None    # the aggregate's MPDUs, where AQMAggLen is not
    aggidx: int = None


AQM40 = AqmSprs(fifo_rdy=SPR_TXE40_FIFO_RDY, descs=SPR_TXE40_DESCS, rcvdba=SPR_AQM_RCVDBA,
                bassn=SPR_AQM_BASSN, refsn=SPR_AQM_REFSN, aggparams=SPR_AQM_AGGPARAMS,
                aggstats=SPR_AQM_AGGSTATS, agglen=SPR_AQM_AGGLEN, updba=SPR_AQM_UPDBA,
                ackcnt=SPR_AQM_ACKCNT, conscnt=SPR_AQM_CONSCNT, aggidx=SPR_AQM_AGGIDX)


class TxEngine40(TxEngine):
    """The corerev 40+ engine as far as ucode42 drives it, a model of what it
    reads and writes for single frames and A-MPDUs:

    - BMCCmd (SPR 0x0A4) picks the FIFO in bits 3:0; bit 15 (GO) with
      UpdateBA or Consume runs that command, without either clears at once;
      Aggregate hands the next
      frame over to the aggregation queue manager, which takes the frames
      after it into its aggregate (aggregate()) and reports them in
      AQMAggStats and AQMAggLen: without them the ucode sends nothing
      (0x02F6). A write of SPR 0x093 with
      bit 15 copies SPR 0x095 bytes of a frame, from offset 0 or with bit 7
      from the byte offset in SPR 0x094, to shared memory at byte address
      SPR 0x097, of the next frame to hand over. With bit 10, written
      before each MPDU's send, they are the one handed over last's, for the
      PHY: ucode42 (832.127, 928.10005) sets the offset alone for it and
      reads the frame's header in shared memory after it. COND_TX_BUSY
      while either lasts.
    - The contention (contention()) after a hand-over COND_TX_NOW, only with bit 0 of TXE0_CTL set
      (0x4001) and not with TXE_AUX bits 5..7 at corerev 30's 0x00C0, which
      blocks TX on the RT-AC56U where the initvals' 0x0060 sends; at which
      step the hardware stops is not known. The ucode starts each MPDU with
      SPR 0x320 = 0x8001 (vchip's TX_SERIAL), the frames handed over last
      going on the air at the first (launch_mpdu(): sent, the PLCP of their
      TX header's first rate block, TX_POWER and TX_DONE after each MPDU's
      end), and the beacon with 0x8000 alone (launch_beacon(): from a
      beacon template, a TODO for which one),
      for a VHT PPDU or an A-MPDU after a write of SPR 0x0B8, which the
      hardware leaves as written (the ucode tests its bits 0 and 3,
      0x04CA, 0x05FA). A unicast frame with no PLCP received
      within the ACK timeout after its end: COND_RX_RSPTMOUT (0x23, counted in
      macstat rxrsptmout). The hardware's own retries and rate fallback are
      not modelled.
    - SPR 0x220 bit 0 starts an engine the ucode gives the PLCP words (SPR
      0x221/0x222) and the aggregate's length (0x223/0x224), and waits for
      (0x032E) before it reads SPR 0x225 and the PLCP words back. Here it
      ends at once with the words as written and 0 in SPR 0x225; what it
      computes is not known.
    - The response goes to the aggregation queue manager (aqm_update()), then
      the ucode writes the TX status to SPR 0x08C/0x08D (close_entry()).
    - Bit 0 of TXE0_STATUS (SPR 0x087) is set while a FIFO is ready and the
      TX status FIFO has room. On the BCM4352 (RT-AC56U) with b43-next's
      status reads held, 784.2 sends about 15 frames, then stops with SPR
      0x087 = 0x0400 and SPR 0x21C = 0x0002 (FIFO 1 ready) until the host
      reads again; it reads 0x0401 while it sends (b43-next#18). An open
      ucode that picks from SPR 0x21C alone writes past the host's read
      position; one that also waits for this bit comes through.
    - The BMCCmd commands with a bit in bmc_hold wait while the TX status
      FIFO is full, their bits set, until a read frees an entry: a
      hypothesis. 784.2 waits for Consume (bit 8) between package 1's slots
      7..1 and its slot 0 (ucode42 0x0698, ucode40 0x06A5) and for
      Aggregate (bit 9) before a send (0x12A2, 0x12DE). On the BCM4352 with
      the reads held, both complete within a few polls of SPR 0x0A4
      (b43-next#18), so the chip does not hold them.
    - A PPDU the PHY refuses (refused()) does not go out and ends in a TX
      error (refuse()), with b43's B43_IRQ_PHY_TXERR, which the hardware
      raises.
    - ucode40 (784.2 0x04AE..0x04C5, 802.208, 832.127; no ucode42) reads the
      first word of each further MPDU's TX header, at AQMAggIdx, and where
      bit 9, wl's epoch on corerev 40, is not the first MPDU's it writes
      WEP_DROP, waits for COND_TX_UNDERFLOW and hands the MPDUs before that
      one over again, through the window of AQMAggParams. So WEP_DROP between
      two MPDUs of a PPDU starves it (drop()); no error stays latched, since
      the ucode sends again without clearing 0x007. That corerev 40's AQM
      takes MPDUs of another epoch is inferred from that check and not seen
      on a chip: cross_epoch makes it, off by default. A station that listens
      to `sent` has taken the PPDU whole at its launch."""

    TXS_REGS = XMITSTAT40_REGS
    WATCHED = WATCHED40 + (SPR_MAC_CMD40, SPR_TXE40_CMD150, SPR_TXOP40, SPR_WEP_CTL, *TXE40_REGS150)
    REGS150 = TXE40_REGS150         # SPR 0x151..0x157 as the host reads them
    SEND_CLEARS = TXE40_GO          # SPR 0x320's bits the engine clears when it takes a send
    AQM = AQM40
    BMC = SPR_TXE40_FIFO            # BMCCmd, the SPR whose bits read clear when done
    REARMS = False                  # the hand-over starts it (contend())
    HOLDS_READY = True              # AQMFifoReady keeps a FIFO whose frames are in flight

    TXS_DEPTH = 16                  # StatusFifo: the corerev 40+ TX status FIFO's entries

    def __init__(self, chip):
        super().__init__(chip)
        self.txs.depth = self.TXS_DEPTH
        self.fetched = [0] * FIFOS  # frames of each FIFO handed over
        self.package = None         # the status package being written, 1 or 2
        self.slot = 0               # its next 16-bit slot
        self.halves = [None] * 16   # the status entry, two packages of 8 halves
        self.marked = [set() for _ in range(FIFOS)]  # in-flight MPDUs a response acknowledged
        self.unanswered = [False] * FIFOS   # a FIFO's hand-over went out and had no response
        self.acked = 0              # the MPDUs the last block ack update acknowledged, a bitmap
        self.tried = 0              # the MPDUs in flight at the last consume
        self.frame_read = False     # a read of the frame being sent (TXE40_SENDING) issued, not yet sent
        self.tx_now = None          # the hand-over's COND_TX_NOW still pending, as queued in chip.pending
        self.withdrawn = False      # the handed-over frame's TX_NOW withdrawn by a TXE0_CTL bit 0 clear
        self.txs.on_read = self.txs_read
        self.cross_epoch = False    # the AQM does not stop where the epoch changes
        self.bmc_hold = 0           # BMCCmd bits whose commands wait while self.txs is full
        self.bmc_held = []          # those commands waiting
        self.on_ppdu, self.on_ppdu_phy = None, None   # the PPDU going out, its PHY control word
        self.ppdu_start = None      # the clock it goes on the air
        self.agg_mpdus = 0          # the MPDUs of the last hand-over
        self.mpdus_sent = 0         # and those of them sent
        self.offered = None         # and its FIFO
        self.mpdu_launched = False  # the last SPR 0x320 write started an MPDU (launch())
        self.txop_until = None      # the clock at which the TXOP's limit runs out
        self.bcn_taken = 0          # the beacon template whose valid bit the ucode cleared last
        # The TX FIFO between the host's DMA and the PHY, a hypothesis to
        # calibrate on chip captures: off (None) by default. A member's data
        # starts to arrive fifo_lead_us after the ucode's send read for it
        # (SPR 0x093 with TXE40_SENDING, its index in TXE40_INDEX) and comes
        # at fifo_bytes_per_us (None: all at once). The PHY needs each MPDU's
        # bytes where they fall in the PPDU; data later than that ends the
        # PPDU in a TX underflow (fifo_tick()).
        self.fifo_lead_us = None
        self.fifo_bytes_per_us = None
        self.fifo_reads = {}        # member index -> clock of its first send read since the PPDU's launch
        self.fifo_needs = []        # (clock of first byte, index, length, clock of last byte) of the PPDU's MPDUs
        self.fifo_plan = []         # the same, kept whole for the PPDU (fifo_needs drops what passed)
        chip.m.spr.update(self.REGS150)

    def due(self, sel):
        if sel == COND_TX_NOW:
            # the contention won ends it, as ucode65's: ucode42 looks for the next
            # frame with TXE0_CTL bit 0 clear (928.10005 0x00FC) and clears it
            # only after a response
            spr = self.chip.m.spr
            spr[SPR_TXE0_CTL] = spr.get(SPR_TXE0_CTL, 0) & ~1
        return super().due(sel)

    def contention(self, ifs):
        """PSM instructions to the COND_TX_NOW of the frame handed over, from
        the end of the last one on the air: a SIFS and with
        TXE40_CTL_CONTEND the slots of SPR_IFS_BKOFFDELAY, where ucode42
        writes its queue's AIFSN and backoff, the RNG masked by the window
        (928.10005 0x12E2..0x12E5). ifs with none handed over."""
        c = self.chip
        spr = c.m.spr
        if self.mpdus_sent >= self.agg_mpdus or not c.mhz:
            return ifs
        gap = c.sifs_us()
        own_end = self.air_span[1] if self.air_span else 0
        heard = (c.rxe.ended or 0) >= own_end
        # A new access rather than a burst: the medium last carried a frame
        # that was no response to ours (a station's own frame), or the chip's
        # own response or beacon. On the RT-AC66U B1 (BCM4360, open ucode
        # armed 0x4001) a handed-over frame waited across a station's frame
        # and the response to it: the engine's set-up for it had to be
        # restored then (b1bcnprot, b43-next#18: ~1000 such waits in 4 s of
        # TCP), where SIFS alone never let it wait.
        # 784.2's own TCP download on the same chip: the next data PPDU a
        # median 300-400 us after the block ack (b1tcpshape), not a SIFS: a
        # burst holds only inside an open TXOP
        txop = self.txop_until is not None and c.clock < self.txop_until
        new_access = not txop and ((heard and c.rxe.ended_response is not None) or
                                   (not heard and getattr(self, "last_own", None) is not None))
        if spr.get(SPR_TXE0_CTL, 0) & TXE40_CTL_CONTEND or new_access:
            gap += c.slot_us() * spr.get(SPR_IFS_BKOFFDELAY, 2)
        idle = max(c.rxe.ended or 0, own_end)
        return max(1, int(idle + gap * c.mhz) - c.clock)

    def contend(self):
        """The contention, then COND_TX_NOW for the frame handed over."""
        c = self.chip
        self.tx_now = (c.steps + self.contention(0), COND_TX_NOW)
        c.pending = [p for p in c.pending if p[1] != COND_TX_NOW] + [self.tx_now]
        self.withdrawn = False

    def txop_end(self):
        """The clock at which the TXOP's limit runs out, None without one."""
        return self.txop_until

    def held(self):
        held, end = super().held(), self.txop_until
        if end is None:
            return held
        c = self.chip
        c.m.spr[SPR_TXOP40] = max(0, -int(-(end - c.clock) // c.mhz))
        return held | {COND_TXOP40}

    def next_clock(self):
        due = [t for t in (super().next_clock(), self.txop_end()) if t is not None]
        return min(due) if due else None

    def publish(self):
        spr = self.chip.m.spr
        rdy, waiting = 0, 0
        for n, q in enumerate(self.fifos):
            left = len(q) - (0 if self.HOLDS_READY else self.fetched[n])
            if left > 0:
                rdy |= 1 << n
                waiting += left
        # the frames not yet consumed: 928.10005 compares AQMFifoReady with
        # its value at the hand-over and takes the frame back once it changed
        # (0x01E6..0x01E9). ucode65's, those not yet handed over
        spr[self.AQM.fifo_rdy] = spr.get(self.AQM.fifo_rdy, 0) & ~0xFF | rdy
        # a hypothesis: the DMA descriptors waiting, two a frame (header, body)
        spr[self.AQM.descs] = 2 * waiting
        spr[SPR_TXE0_STATUS] = spr.get(SPR_TXE0_STATUS, 0) & ~TXE0_STATUS_FRAME | \
            (TXE0_STATUS_FRAME if rdy and not self.txs.full() else 0)

    def service(self, n, value):
        c = self.chip
        spr = c.m.spr
        if n == SPR_TXE40_SEND:
            # the host never reads bit 15 set on the BCM4352 (wl 7.14): taken at once
            spr[n] = value & ~self.SEND_CLEARS
            q = self.fifos[self.cur] if self.cur is not None else None
            # from the end of the last MPDU of the PPDU
            if value == TXE40_SEND_FRAME and q:
                self.log.append((c.clock, f"FIFO {self.cur} -> PHY, WM0 {spr.get(SPR_TXE0_WM0, 0):#06x}"))
            if self.mpdu_launched:
                # launch() put the MPDU on the air and timed its response
                self.mpdu_launched = False
                return
            if value == TXE40_SEND_FRAME and q \
                    and len(q[0]) > AC_TXH_LEN + 4 \
                    and not q[0][AC_TXH_LEN + 4] & 1 and c.mhz:
                self.ack_wait()
            return
        if n == SPR_WEP_CTL:
            if value == WEP_DROP and 0 < self.mpdus_sent < self.agg_mpdus:
                self.drop()
            return
        if n == SPR_TXE40_CMD150:
            spr[n] = 0
            return
        if n in self.REGS150:
            spr[n] = self.REGS150[n]
            return
        if n == SPR_TXOP40:
            self.txop_until = c.clock + value * c.mhz if value and c.mhz else None
            return
        if n == SPR_MAC_CMD40:
            # the ucode clears a beacon template's valid bit when it takes it,
            # a hypothesis (the host writes both bits, or neither)
            if value & 3 in (1, 2):
                self.bcn_taken = (value & 3) >> 1
            return
        if n == SPR_TXE40_FIFO:
            self.cur = value & 0xF
            if value & self.bmc_hold and (self.bmc_held or self.txs.full()):
                self.bmc_held.append(value)
                self.log.append((c.clock, f"BMCCmd {value:#06x} held: TX status FIFO full"))
            else:
                self.bmc(value)
            for held in self.bmc_held:
                spr[SPR_TXE40_FIFO] = spr.get(SPR_TXE40_FIFO, 0) | held & BMC_COMMANDS
            return
        if n == SPR_TXE0_CTL:
            # bit 0 is the handed-over frame's contention: cleared before its
            # TX_NOW, the frame waits for good (the RT-AC56U, a test ucode
            # whose TX_DONE after an ACK sent meanwhile writes TXE0_CTL 0:
            # 1035 frames whose wait saw an encrypted frame arrive, none sent
            # until handed over again); the queued value 0x4C1D written back
            # at that TX_DONE, such frames were sent. Other values with bit 0
            # (0x4021, a response's) are not taken as the frame's contention:
            # not observed
            if not value & 1:
                if self.tx_now in c.pending:
                    c.pending.remove(self.tx_now)
                    self.withdrawn = True
                    self.log.append((c.clock, "TXE0_CTL bit 0 cleared: the handed-over frame's TX_NOW withdrawn"))
                self.tx_now = None
            elif self.withdrawn and value & TXE40_CTL_QUEUED == TXE40_CTL_QUEUED and c.tx and c.mhz:
                self.contend()
            return
        if n == SPR_TXE40_LENCALC:
            if value & 1:
                spr[SPR_TXE40_LENCALC] = value & ~1
                out = lencalc(value & ~1, spr.get(SPR_LENCALC_PLCP0, 0), spr.get(SPR_LENCALC_PLCP1, 0),
                              spr.get(SPR_LENCALC_LEN, 0))
                spr[SPR_TXE40_LENCALC_OUT] = out[1] if out else 0
                if out:
                    spr[SPR_LENCALC_SYMBOLS] = out[0]
                    # the L-SIG LENGTH for the TX time: 3 bytes per 4 us after the
                    # 20 us legacy preamble, less 3 (HT mixed and VHT)
                    spr[SPR_LENCALC_LSIG] = max(0, -(-(out[1] - 20) // 4) * 3 - 3)
                psdu = vht_psdu(spr.get(SPR_LENCALC_PLCP0, 0), spr.get(SPR_LENCALC_PLCP1, 0),
                                spr.get(SPR_LENCALC_LEN, 0)) if value & ~1 == 6 else None
                if psdu:
                    spr[SPR_LENCALC_SIGB], spr[SPR_LENCALC_PSDU] = psdu
                    spr[SPR_LENCALC_SIGB_HI] = VHT_SIGB_RSVD.get(spr.get(SPR_LENCALC_PLCP0, 0) & 3, 0)
            return
        if n == SPR_TXSTAT40_CMD:
            # bit 7: the next package, written from 16-bit slot (bits 2:0)
            # down; without it slot 0 of the same package
            if value & STAT40_NEXT:
                self.package = (self.package or 0) + 1
            self.slot = value & 7
            return
        if n == SPR_TXSTAT40_DATA:
            if not self.package or self.package > 2 or self.slot < 0:
                return
            self.halves[8 * (self.package - 1) + self.slot] = value & 0xFFFF
            self.slot -= 1
            if self.package == 2 and self.slot < 0:
                self.close_entry()
            return
        if n != SPR_TXE40_CMD or not value & TXE40_GO:
            return
        self.frame_read = bool(value & TXE40_SENDING)
        self.copy(self.cur, spr.get(SPR_TXE40_OFFSET, 0) if value & TXE40_FROM_OFFSET else 0,
                  spr.get(SPR_TXE40_COUNT, 0), spr.get(SPR_TXE40_SHM, 0), value)

    def copy(self, fifo, start, count, addr, value):
        """count bytes of FIFO's frame fetched next from start to SHM byte
        address addr, for the command value; with TXE40_SENDING of the one
        being sent, to the PHY."""
        c = self.chip
        q = self.fifos[fifo] if fifo is not None and fifo < FIFOS else []
        if not q:
            # Nothing to read: the command is done at once. On the RT-AC66U B1
            # and the RT-AC56U the open ucode's read of an empty FIFO (0x8581,
            # written while idle) reads back as 0x0581 / 0x0580 (MMIO 0x526,
            # ac56eng3 / ac56eng4 / b1eng3), so a ucode polling bit 15 is not
            # held; before, the go bit stayed set until the next copy.
            c.m.spr[SPR_TXE40_CMD] = value & ~TXE40_GO
            return
        sending = value & TXE40_SENDING
        if sending:
            self.fifo_reads.setdefault(value & TXE40_INDEX, c.clock)
        k = self.fetched[fifo] - 1 if sending else self.next_frame(fifo)
        if not sending and value & TXE40_INDEX and self.mpdus_sent < self.agg_mpdus:
            k = self.fetched[fifo] - self.agg_mpdus + (value & TXE40_INDEX)
        # the offload header is not in what the ucode copies: it reads the
        # chanspec 6 bytes in (0x02B3)
        frame = q[max(0, min(k, len(q) - 1))][TOE_LEN:]
        chunk = frame[start:start + count]
        shm = c.m.shm
        for i in range(0, 0 if sending else len(chunk), 2):
            w = chunk[i] | (chunk[i + 1] << 8 if i + 1 < len(chunk) else 0)
            shm[((addr + i) >> 1) & (len(shm) - 1)] = w
        self.busy_until = c.clock + c.rxe._clock(1 + len(chunk) / COPY_BYTES_PER_US)
        to = "the PHY" if sending else f"SHM {addr:#06x}"
        self.log.append((c.clock, f"FIFO {fifo} [{start}:+{count}] -> {to}, command {value:#06x}"))

    def bmc(self, value, fifo=None):
        """A BMCCmd command: its bits read as clear once it is done."""
        c = self.chip
        spr = c.m.spr
        fifo = value & 0xF if fifo is None else fifo
        done = 0
        if value & (BMC_UPDATE_BA | BMC_CONSUME):
            self.aqm_update(fifo, value & BMC_CONSUME)
            done |= BMC_GO | BMC_UPDATE_BA | BMC_CONSUME
        elif value & BMC_GO:
            # GO with no command: nothing to do, done at once; on the RT-AC56U's
            # BCM4352 the open ucode's no-ACK path writes FIFO | GO, then waits
            # for bit 15 to clear before Consume, and its unacknowledged frames
            # get their TX status there
            done |= BMC_GO
        if value & BMC_AGGREGATE:
            done |= BMC_AGGREGATE
            n = self.aggregate(fifo)
            self.publish()
            self.log.append((c.clock, f"FIFO {fifo} frame handed over, {n} MPDU(s)"))
            aux = spr.get(SPR_TXE0_AUX, 0)
            if c.tx and c.mhz and spr.get(SPR_TXE0_CTL, 0) & 1 \
                    and aux & TXE40_AUX_MODE != TXE40_AUX_BLOCK:
                self.contend()
        if self.BMC is not None:
            spr[self.BMC] = spr.get(self.BMC, value) & ~done

    def txs_read(self):
        """A read freed an entry: TXE0_STATUS bit 0 again if a FIFO is ready,
        and the BMCCmd commands held for one complete."""
        self.publish()
        if not self.bmc_held or self.txs.full():
            return
        held, self.bmc_held = self.bmc_held, []
        for value in held:
            self.log.append((self.chip.clock, f"BMCCmd {value:#06x} released"))
            self.bmc(value)
        self.chip.poke()

    def tick(self):
        """The copy's end also clears the go bit (15) of the read command in
        SPR 0x093: on the RT-AC56U's BCM4352 a read left 0x0180 / 0x0580
        there once done (MMIO 0x526 sampled under 784.2's ucode42 and under
        the open ucode), so a ucode polling bit 15 for the end sees it."""
        was = self.busy_until
        super().tick()
        self.fifo_tick()
        if self.txop_until is not None and self.chip.clock >= self.txop_until:
            self.txop_until = None
            self.chip.m.spr[SPR_TXOP40] = 0
        if was is not None and self.busy_until is None:
            spr = self.chip.m.spr
            spr[SPR_TXE40_CMD] = spr.get(SPR_TXE40_CMD, 0) & ~TXE40_GO

    def fifo_tick(self):
        """The fifo_lead_us model: a TX underflow once the PHY needs an MPDU's
        first byte before its data has started to arrive, or its last before
        all of it has."""
        c = self.chip
        if self.fifo_lead_us is None or not self.fifo_needs or not c.mhz:
            return
        first, k, length, last = self.fifo_needs[0]
        if c.clock < first:
            return
        lead = int(self.fifo_lead_us * c.mhz)
        read = self.fifo_reads.get(k)
        why = None
        if read is None:
            why = "never read"
        elif read + lead > first:
            why = f"read {(first - read) / c.mhz:.2f} us before its first byte"
        elif self.fifo_bytes_per_us and \
                read + lead + int(length / self.fifo_bytes_per_us * c.mhz) > last:
            if c.clock < last:
                return
            why = f"{length} bytes arrive too slowly for its {(last - first) / c.mhz:.2f} us on the air"
        if why is None:
            if self.fifo_bytes_per_us and c.clock < last:
                return
            self.fifo_needs.pop(0)
            return
        self.log.append((c.clock, f"TX FIFO underflow: MPDU {k} {why}"))
        self.fifo_needs = []
        self.fault(TXERR_UNDERFLOW)

    def rate_plcp(self, frames):
        """The PLCP of the frames' rate: TXH40_PLCP's."""
        return bytes(frames[0][TXH40_PLCP:TXH40_PLCP + PLCP_LEN])

    def frame_phy(self, frames):
        """The PHY control word frames go out with: SPR 0x086's, for an
        A-MPDU with the encoding of the TX header's word 0
        (TXH40_PHYCTL0)."""
        spr = self.chip.m.spr.get(SPR_TXE0_PHY_CTL, 0)
        f = frames[0] if frames else b""
        if len(f) < TXH40_PHYCTL0 + 2 or not f[6] & AC_MAC_AMPDU:
            return spr
        return spr & ~PHY_CTL_ENC | (f[TXH40_PHYCTL0] | f[TXH40_PHYCTL0 + 1] << 8) & PHY_CTL_ENC

    def launch_phy(self):
        """The PHY control word of the PPDU launch_mpdu() builds (frame_phy()),
        else SPR 0x086's."""
        if self.on_ppdu_phy is not None:
            return self.on_ppdu_phy
        return self.chip.m.spr.get(SPR_TXE0_PHY_CTL, 0)

    def ppdu(self, frames):
        """The PLCP of the rate the ucode sends at (rate_plcp()), the PSDU of
        frames (an A-MPDU for MPDUs of a block ack session, else the MPDU)
        and where each MPDU ends in it. With an HT-SIG the length is the
        PSDU's; a VHT-SIG has none (ppdu_air())."""
        plcp = bytearray(self.rate_plcp(frames))
        mpdus = [f[AC_TXH_LEN:] for f in frames]
        mpdus = [m + struct.pack("<I", zlib.crc32(m)) for m in mpdus]
        aggregate = bool(frames[0][6] & AC_MAC_AMPDU)
        psdu, ends = b"", []
        if not aggregate:
            psdu, ends = mpdus[0], [len(mpdus[0])]
        for m in mpdus if aggregate else ():
            psdu += bytes(-len(psdu) % 4) + ampdu_delimiter(len(m)) + m
            ends.append(len(psdu))
        return self.plcp_len(plcp, len(psdu), aggregate), psdu, ends

    def plcp_len(self, plcp, length, aggregate=False):
        """plcp as the PHY sends it: an HT-SIG with length, the aggregation
        bit, its CRC and tail, which the TX header has not; as it is with
        another encoding."""
        if self.launch_phy() & PHY_CTL_ENC != ENC_HT:
            return bytes(plcp)
        return htsig(plcp[0] & 0x7F, length, plcp[3] | (HTSIG2_AGGREGATE if aggregate else 0),
                     bool(plcp[0] & HTSIG1_BW40))

    def wire(self, plcp, psdu):
        """A PPDU for sent."""
        return plcp + psdu

    def ppdu_air(self, plcp, length):
        """air() of a PPDU up to length bytes of its PSDU."""
        c = self.chip
        if self.launch_phy() & PHY_CTL_ENC != ENC_VHT:
            return self.air(self.plcp_len(plcp, length), self.launch_phy())
        us = vht_us(plcp, length - AMPDU_DELIM) or (0, 0)
        return tuple(int(t * c.mhz) for t in us)

    def psdu(self, data):
        """sent holds the PSDU whole, its FCS included."""
        return bytes(data)

    def launch(self, chunk, from_fifo):
        """SPR 0x320: 0x8001 starts an MPDU of the frame handed over last
        (launch_mpdu()), 0x8000 alone the beacon (launch_beacon()); what the
        model cannot send keeps TxEngine's conditions alone."""
        if from_fifo and self.launch_mpdu():
            self.last_own = "data"
            return
        self.last_own = "other"
        if not from_fifo and self.launch_beacon():
            return
        super().launch(chunk, from_fifo)

    def launch_mpdu(self):
        """The MPDUs of the frame handed over last, each started by its own
        SPR 0x320 write: the PPDU into sent at the first, each one's
        COND_TX_POWER and COND_TX_DONE after its end on the air (its PSDU's
        bytes up to it), the response timeout from the last one's end. False
        with no hand-over to send."""
        c = self.chip
        q = self.fifos[self.cur] if self.cur is not None and self.cur < FIFOS else []
        if not (self.agg_mpdus and self.mpdus_sent < self.agg_mpdus and q and c.mhz):
            return False
        k = self.mpdus_sent
        self.mpdus_sent += 1
        first = self.fetched[self.cur] - self.agg_mpdus
        frames = q[first:first + self.agg_mpdus]
        if not frames:
            return False
        if self.AQM.aggidx is not None:
            c.m.spr[self.AQM.aggidx] = min(self.mpdus_sent, self.agg_mpdus - 1)
        plcp = c.m.spr.get(SPR_TXE40_SIG_LO, 0).to_bytes(2, "little")
        err = self.refused(plcp) if k == 0 else 0
        # The engine's PHY control word left at a beacon's (CCK encoding, as
        # the beacon path writes it) while a non-CCK frame was handed over:
        # on the RT-AC66U B1 a frame re-armed after our beacon / response
        # without its own PHY words put back ended in a PHY TX error every
        # time (b1bcnsplit, b43-next#18: 27-30 errors per 4 s of TCP without
        # the restore, 0 with it)
        if k == 0 and not err and len(frames[0]) > 25 and \
                c.m.spr.get(SPR_TXE0_PHY_CTL, 0) & PHY_CTL_ENC == ENC_CCK and \
                frames[0][24] & PHY_CTL_ENC != ENC_CCK:
            err = TXERR_OTHER
        if err:
            self.on_ppdu = None
            self.mpdu_launched = self.unanswered[self.cur] = True
            self.refuse(err)
        if k and self.on_ppdu is None or err:
            return True             # the MPDUs of a refused PPDU
        if k == 0:
            self.on_ppdu_phy = self.frame_phy(frames)
            self.on_ppdu = self.ppdu(frames)
            self.ppdu_start = c.clock + self.hold()
            plcp, psdu, _ends = self.on_ppdu
            air = self.ppdu_air(plcp, len(psdu))[1]
            self.air_span = (self.ppdu_start, self.ppdu_start + air) if air else None
            self.roles.append(None)
            self.sent.append((self.ppdu_start, self.cur, self.wire(plcp, psdu),
                              c.m.spr.get(SPR_TXE0_WM0, 0)))
            self.fifo_reads = {}
            self.fifo_needs = []
            if self.fifo_lead_us is not None:
                pre = self.ppdu_air(plcp, 0)[0]
                begin = 0
                for k_, end_ in enumerate(_ends):
                    first = self.ppdu_start + (pre if not begin else self.ppdu_air(plcp, begin)[1])
                    last = self.ppdu_start + self.ppdu_air(plcp, end_)[1]
                    self.fifo_needs.append((first, k_, end_ - begin, last))
                    begin = end_
                self.fifo_plan = list(self.fifo_needs)
            self.log.append((c.clock, f"FIFO {self.cur} -> PHY, {self.agg_mpdus} MPDU(s), "
                                      f"{len(psdu)} bytes"))
        plcp, _psdu, ends = self.on_ppdu
        end = self.ppdu_start - c.clock + self.ppdu_air(plcp, ends[min(k, len(ends) - 1)])[1]
        _ifs, start, done = c.tx or (0, 0, 0)
        self.missed = False
        self.mpdu_launched = True
        if self.fifo_lead_us is not None and k < len(self.fifo_plan):
            # with the TX FIFO model, COND_TX_POWER as the MPDU starts to
            # stream: on the RT-AC66U B1 784.2 reads member 1 about 37 us
            # after its first member's read and each next one about 83 us
            # later, a 1478-byte MPDU at MCS 15 short GI (latch windows of
            # SPR 0x093, b1agg / b1cons)
            first = self.fifo_plan[k][0]
            if first is not None:
                c.pending.append((c.steps + max(0, first - c.clock) + start, COND_TX_POWER))
                c.pending.append((c.steps + end + done, COND_TX_DONE))
                if k == len(frames) - 1 and len(frames[0]) > AC_TXH_LEN + 4 \
                        and not frames[0][AC_TXH_LEN + 4] & 1:
                    self.ack_wait(end + done)
                return True
        c.pending.append((c.steps + end + start, COND_TX_POWER))
        c.pending.append((c.steps + end + done, COND_TX_DONE))
        if k == len(frames) - 1 and len(frames[0]) > AC_TXH_LEN + 4 \
                and not frames[0][AC_TXH_LEN + 4] & 1:
            self.ack_wait(end + done)
        return True

    def phy_words(self):
        """The PHY control words 0 and 1 a PPDU launched now goes out with."""
        spr = self.chip.m.spr
        return spr.get(SPR_TXE0_PHY_CTL, 0), spr.get(SPR_TXE0_PHY_CTL1, 0)

    def refused(self, plcp):
        """The TX error bits a PPDU launched now ends in, 0 if the PHY takes
        it. On 784.2's ucode42 (b43-next docs/ucode42/07-SUBSYSTEMS.md), one
        case each:
          bit 2   cores 0x7 on a board with two chains; here any core out of
                  chip.tx_chains, None not to check
          bit 5   a beacon on sub-band 4 of a 40 MHz channel; here any
                  sub-band the width of PHY_WIDTH does not have
          bit 13  a CTS-to-self whose SIGNAL had no valid rate
        A CCK frame is not judged: the ucode reads its errors from another
        register, 0x007 | SHM word 0x55 (0x0B3B)."""
        c = self.chip
        (word0, word1), width = self.phy_words(), (c.phy.read(PHY_WIDTH) or 0) & 7
        enc, err = word0 & PHY_CTL_ENC, 0
        if enc == ENC_CCK:
            return 0
        if c.tx_chains is not None and word0 >> PHY_CTL_CORES & 7 & ~c.tx_chains:
            err |= TXERR_CORES
        if width and word1 & 7 >= 1 << width - 1:
            err |= TXERR_OTHER
        if enc == ENC_OFDM and plcp[0] & 0xF not in OFDM_MBPS:
            err |= TXERR_UNDERFLOW
        return err

    def refuse(self, err):
        """The PHY does not send the PPDU launched: err latched and
        COND_TX_POWER alone, where due() makes it a TX error. With the frame
        in progress (SPR_BRC bit 5) ucode42 gets to its PHY error handler
        only from that condition (784.2 0x00B1, 0x0609), and on the
        DSL-3580L it did at each TBTT of the beacon on the wrong sub-band."""
        c = self.chip
        c.phy.latch(PHY_TXERR, err)
        self.missed, self.air_span = False, None
        c.pending.append((c.steps + (c.tx[1] if c.tx else 0), COND_TX_POWER))
        self.log.append((c.clock, f"PPDU refused: {err:#06x}, PHY control words "
                                  + " ".join(f"{w:#06x}" for w in self.phy_words())))

    def fault(self, err):
        spr = self.chip.m.spr
        spr[SPR_IRQ_LO] = spr.get(SPR_IRQ_LO, 0) | IRQ_PHY_TXERR
        super().fault(err)

    def drop(self):
        """The crypto engine reset between two MPDUs of a PPDU: it ends after
        the ones sent, and the hand-over is offered again."""
        c = self.chip
        plcp, psdu, ends = self.on_ppdu
        start, fifo, _wire, wm0 = self.sent[-1]
        self.sent[-1] = (start, fifo, self.wire(plcp, psdu[:ends[self.mpdus_sent - 1]]), wm0)
        c.pending = [p for p in c.pending if p[1] not in (COND_TX_POWER, COND_TX_DONE)]
        self.ack_due = self.air_span = None
        c.events.add(COND_TX_UNDERFLOW)
        self.log.append((c.clock, f"PPDU dropped after {self.mpdus_sent} of {self.agg_mpdus} MPDU(s)"))

    def launch_beacon(self):
        """The beacon template the ucode took last (bcn_taken) into sent: its
        PLCP (CCK or OFDM by SPR_TXE0_PHY_CTL's encoding) and the frame after
        the template's header, its FCS appended, up to the length in shared
        memory; COND_TX_POWER and COND_TX_DONE after its air time, no
        response. False with no length there.
        On the RT-AC56U's BCM4352 under wl 7.14 the host never reads SPR
        0x320 with bit 15 set; its bit 0, set between beacons (0x8001's), is
        clear again 14 to 35 us after a TBTT, as 0x8000 would leave it: the
        beacon goes at the TBTT. With the model's SPR 0x150 block and RX gate
        (TXE40_REGS150, rxe.py's SPR 0x290) wl 7.14's ucode writes 0x8000 25
        us after each TBTT in Revèrbd's R7000.
        TODO: which template and which bytes 0x8000 sends are not read from
        a chip. The bases, the header and the lengths are what the drivers
        write (BCN40_BASES); which of the two is the one whose valid bit the
        ucode cleared last is a hypothesis."""
        c = self.chip
        bases = BCN40_BASES.get(c.m.shm[0], BCN40_BASES_DEFAULT)
        total = c.m.shm[SHM_BCN40_LEN[self.bcn_taken]]
        if total <= BCN40_HDR or not c.mhz:
            return False
        base = bases[self.bcn_taken]
        cck = c.m.spr.get(SPR_TXE0_PHY_CTL, 0) & PHY_CTL_ENC == ENC_CCK
        at = BCN40_PLCP_CCK if cck else BCN40_PLCP_OFDM

        def byte(i):
            a = base + i
            return c.template.read(a & ~3) >> 8 * (a & 3) & 0xFF
        plcp = bytes(byte(at + i) for i in range(PLCP_LEN))
        err = self.refused(plcp)
        if err:
            self.refuse(err)
            return True
        mpdu = bytes(byte(i) for i in range(BCN40_HDR, total))
        data = plcp + mpdu + struct.pack("<I", zlib.crc32(mpdu))
        start = c.clock + self.hold()
        self.roles.append(None)
        self.sent.append((start, "tpl", data, c.m.spr.get(SPR_TXE0_WM0, 0)))
        self.log.append((c.clock, f"beacon template {self.bcn_taken} ({base:#05x}) -> PHY, "
                                  f"{len(mpdu)} bytes"))
        air = self.air(data)[1]
        self.air_span = (start, start + air) if air else None
        end = start - c.clock + air
        _ifs, tx_start, done = c.tx or (0, 0, 0)
        self.missed = False
        c.pending.append((c.steps + end + tx_start, COND_TX_POWER))
        c.pending.append((c.steps + end + done, COND_TX_DONE))
        return True

    def agg_limits(self):
        """The most MPDUs and bytes of an aggregate (None: no limit). The
        window counts the FIFO's MPDUs, retries included, as ucode40 needs
        of its cut (784.2 0x12BB): a hypothesis."""
        params = self.chip.m.spr.get(self.AQM.aggparams, 0)
        return min(params & 0x3F, params >> 6 & 0x3F) + 1, None

    def keeps_awake(self):
        """With a FIFO ready, none contending and none in flight, a hypothesis:
        ucode 928.10005 naps so at the end of a beacon (0x0015). It writes
        0x7360, 0x0001, 0x730F and 0x0E57 to SPR 0x05C..0x05F before, which
        look like what wakes it; 832.127 writes none and looks at the FIFOs
        before it naps."""
        spr = self.chip.m.spr
        return bool(spr.get(SPR_TXE0_STATUS, 0) & TXE0_STATUS_FRAME) and self.HOLDS_READY \
            and not spr.get(SPR_TXE0_CTL, 0) & 1 and not any(self.fetched)

    def no_response(self):
        super().no_response()
        if self.offered is not None and self.fetched[self.offered]:
            self.unanswered[self.offered] = True

    def next_frame(self, fifo):
        """The first of FIFO's frames the next hand-over takes. One not sent,
        or sent without a response, and not consumed is offered again: on
        the RT-AC56U a frame whose contention was cleared goes out once
        handed over again."""
        if self.HOLDS_READY and (self.unanswered[fifo] or
                                 fifo == self.offered and self.mpdus_sent < self.agg_mpdus):
            return 0
        return self.fetched[fifo]

    def aggregate(self, fifo):
        """aqm_take(), and the MPDUs of the hand-over for launch()."""
        self.fetched[fifo] = self.next_frame(fifo)
        self.offered, self.unanswered[fifo] = fifo, False
        self.agg_mpdus, self.mpdus_sent = self.aqm_take(fifo), 0
        return self.agg_mpdus

    def aqm_take(self, fifo):
        """The frame handed over and the ones after it that the AQM takes, up
        to agg_limits() (AQMAggParams' count, 1 outside an A-MPDU, 0x1279):
        each one aggregatable and with the first one's epoch. That the epoch
        bounds an aggregate is a hypothesis from wl 6.30, which changes it
        where the peer, TID or rate change (wlc_ampdu_chgnsav_epoch()), and
        from ucode40's check of it; ucode42 reads neither the epoch nor the
        MPDUs after the first.
        AQMAggLen is the A-MPDU's length, a delimiter before each MPDU and
        each but the last padded to 4 bytes. AQMAggStats gets the count in
        6:0 and reason 4 in 15:13 (AGG_REASON_DONE): the chip's latches
        under 784.2 read reason 4 on every aggregate and lone MPDU (0x8001
        on the BCM4352, 0x8082 / 0x8103 / 0x8286 / 0x8790 / 0x8994 on the
        BCM4360, b43-next#18); an open ucode's also read reason 3 (0x6001)
        before that, which the aggregate here, done at once, never shows."""
        spr = self.chip.m.spr
        q, k = self.fifos[fifo], self.fetched[fifo]
        if k >= len(q):
            spr[self.AQM.aggstats] = spr[self.AQM.agglen] = spr[self.AQM.agglen + 1] = 0
            return 0
        limit, max_len = self.agg_limits()
        epoch = q[k][2] & TOE_EPOCH

        def mpdu_len(f):
            return int.from_bytes(f[14:16], "little")
        length = 4 + mpdu_len(q[k])
        n = 1
        while n < limit and k + n < len(q):
            f = q[k + n]
            more = length + (-length & 3) + 4 + mpdu_len(f)
            if not f[6] & AC_MAC_AMPDU or f[2] & TOE_EPOCH != epoch and not self.cross_epoch \
                    or max_len is not None and more > max_len:
                break
            length = more
            n += 1
        self.fetched[fifo] = k + n
        spr[self.AQM.aggstats] = n | AGG_REASON_DONE
        if self.AQM.aggidx is not None:
            spr[self.AQM.aggidx] = 0
        if self.AQM.aggmpdus is not None:
            spr[self.AQM.aggmpdus] = n
        spr[self.AQM.agglen], spr[self.AQM.agglen + 1] = length & 0xFFFF, length >> 16
        return n

    def aqm_update(self, fifo, consume):
        """BMCCmd UpdateBA: mark the in-flight MPDUs the block ack bitmap in
        AQMRcvdBA0..3 acknowledges, bit i for sequence AQMBaSSN + i and MPDU k
        of the FIFO at AQMRefSN + k (ucode42 writes the bitmap of a block ack
        with its SSN and the first MPDU's, and for an ACK bit 0 with both 0);
        AQMAckCnt and AQMUpdBA0..3 report them. With Consume the marked MPDUs
        leave the FIFO and AQMConsCnt counts them (after a block ack or none,
        ucode42 consumes with every bit set). Only the MPDUs a response
        acknowledged go; without one, all in flight go."""
        c = self.chip
        spr = c.m.spr
        bitmap = 0
        for i in range(4):
            bitmap |= spr.get(self.AQM.rcvdba + i, 0) << 16 * i
        ssn, ref = spr.get(self.AQM.bassn, 0), spr.get(self.AQM.refsn, 0)
        hit = {k for k in range(self.fetched[fifo])
               if (ref + k - ssn) & 0xFFF < 64 and bitmap >> ((ref + k - ssn) & 0xFFF) & 1}
        if not consume:
            self.marked[fifo] |= hit
            upd = sum(1 << k for k in hit)
            self.acked = upd
            if self.AQM.ackcnt is not None:
                spr[self.AQM.ackcnt] = len(hit)
            for i in range(4):
                spr[self.AQM.updba + i] = upd >> 16 * i & 0xFFFF
            return
        # after a response the MPDUs it acknowledged go, the rest stay for a
        # retry (the real statuses count only those in AQMConsCnt); with none
        # every MPDU in flight goes, as after the hardware's last retry
        gone = self.marked[fifo] or hit
        self.tried = self.fetched[fifo]
        n = 0
        for k in sorted(gone, reverse=True):
            if k < len(self.fifos[fifo]):
                self.fifos[fifo].pop(k)
                n += 1
        # the ones left are offered again, to go out in the next A-MPDU
        self.fetched[fifo] = 0
        self.unanswered[fifo] = False
        self.marked[fifo] = set()
        if self.AQM.conscnt is not None:
            spr[self.AQM.conscnt] = n
        self.publish()
        self.log.append((c.clock, f"FIFO {fifo}: {n} MPDU(s) consumed"))

    def close_entry(self):
        """A TX status entry: the two packages b43-next reads from
        XMITSTAT_0..3 (b43_txstatus_read_ac()). The ucode writes word 0
        (frame ID << 16 | status: the MPDU count from SPR 0x21B in bits 14:8,
        ACKED bit 15), word 1 (the sequence number) and the second package's
        last word; the attempt and acknowledged counts of word 2, the second
        package's first word and the block ack bitmap are the hardware's, here
        for one attempt with the acknowledged count of the last block ack
        update. 269 of the 297 real corerev 42 statuses (BCM4352) are of that
        form; the rest are the hardware's retries and fallback."""
        c = self.chip
        h = [x or 0 for x in self.halves]
        self.package, self.halves = None, [None] * 16
        w = [h[2 * i] | h[2 * i + 1] << 16 for i in range(8)]
        mpdus = w[0] >> 8 & 0x7F
        bitmap = self.acked if w[0] & 0x8000 else 0
        self.acked = 0
        w[2] = bin(bitmap).count("1") << 8 | max(self.tried, mpdus)
        self.tried = 0
        w[3] = 0
        w[4], w[5], w[6] = 1, bitmap & 0xFFFFFFFF, bitmap >> 32
        self.log.append((c.clock, "TX status " + " ".join(f"{x:08x}" for x in w)))
        self.report(TxStatus(tuple(w), c.clock))
        self.publish()


SPR_TXE40_SIG_LO, SPR_TXE40_SIG_HI = 0x323, 0x324
SPR_TXE40_SIG_EXT = 0x325
TXE40_BEACON = 0x8000
AC_PHY_LEN = 12


def vhtsig(signal):
    """Complete the low 34 bits of VHT-SIG-A with the CRC and tail."""
    signal &= (1 << 34) - 1
    crc = htsig_crc([signal >> i & 1 for i in range(34)])
    return (signal | sum(b << (34 + i) for i, b in enumerate(crc))).to_bytes(6, "little")


VHT_TONES = {0: 52, 1: 108, 2: 234}     # data subcarriers by VHT-SIG-A1's width
VHT_MCS = ((1, 1, 2), (2, 1, 2), (2, 3, 4), (4, 1, 2), (4, 3, 4), (6, 2, 3), (6, 3, 4), (6, 5, 6),
           (8, 3, 4), (8, 5, 6))        # bits a subcarrier, coding rate


def vht_us(plcp, length):
    """(preamble, whole) air time in microseconds of a VHT PPDU at 20, 40 or
    80 MHz from its VHT-SIG-A, SU without STBC, or None. Approximate airtime
    using one encoder tail, with LDPC as well. length counts the MPDU with
    its FCS, before its four-byte delimiter."""
    sig = int.from_bytes(plcp, "little")
    nss, mcs = 1 + (sig >> 10 & 7), sig >> 28 & 15
    if sig & 3 not in VHT_TONES or sig >> 4 & 63 not in (0, 63) or sig & 8 or nss > 3 or mcs > 9:
        return None
    bpsc, num, den = VHT_MCS[mcs]
    bits, part = divmod(VHT_TONES[sig & 3] * bpsc * nss * num, den)
    if part:
        return None                     # no such rate (MCS 9 at 20 MHz but with three streams)
    pre = 36 + 4 * HT_LTFS[nss]
    symbols = -(-(22 + 8 * (length + 4)) // bits)
    return pre, pre + 4 * ((symbols * 9 + 9) // 10 if plcp[3] & 1 else symbols)


class VhtAggregate(bytes):
    """Complete PLCP and PSDU, including delimiters and MPDU checksums."""


def vht_members(wire):
    at = PLCP_LEN
    while at < len(wire):
        word = int.from_bytes(wire[at:at + 2], "little")
        n = word >> 4 | (word >> 2 & 3) << 12
        if not n or wire[at:at + 4] != ampdu_delimiter(n) or at + 4 + n > len(wire):
            return
        yield wire[at + 4:at + 4 + n]
        at += 4 + n + (-n & 3)


@dataclass
class ACExchange:
    fifo: int
    frames: list
    phy: int
    plcp: bytes
    seq: list
    state: str = "cts"
    end: int = 0
    rounds: int = 0
    attempts: int = 0
    acked: int = 0


class TxEngine4360(TxEngine40):
    """D11 40/42 AC transmit path. At the serializer the PSM uses a 12-byte
    PHY header, so TME word 6 is the frame control, 7 the duration and
    17 the sequence control. The simulated air takes a 6-byte PLCP.
    Model inferred from R6200 wl 6.30.163.2002 on 5 GHz. Both OFDM
    SIGNAL and HT-SIG count the FCS. With vht_offload the queued
    VHT frames also go on air after an addressed CTS. This continuation,
    the retry budget and status construction are model assumptions.
    A VHT A-MPDU that 832.127's or 928.10005's PSM sends MPDU by MPDU, with
    no RTS, is TxEngine40's (launch_mpdu()), at the signal of the serializer;
    its response and status are the PSM's.
    The host writes real DMA descriptors and reads the simulated TX statuses.
    """

    def __init__(self, chip):
        super().__init__(chip)
        self.exchange = self.deadline = None
        self.vht_offload = False
        self.max_attempts = 3
        self.header_cache = {}
        self.refresh = set()
        self.responses = []
        self.last_response = None
        self.tx_airtime = 0
        self.formats = []  # PHY control words in sent order, for captures

    def copy(self, fifo, start, count, addr, value):
        # On 802.208 the first read copies 20 bytes at offset 0. After
        # an offloaded completion the next read can start at 20, reusing
        # the previous frame ID for a BAR. Refresh the header window at
        # its observed address, leaving the PSM to form the BAR status.
        if self.vht_offload and fifo is not None and fifo < FIFOS and not value & TXE40_SENDING:
            if start == 0 and count == 20:
                self.header_cache[fifo] = addr
                self.refresh.discard(fifo)
            elif start == 20 and fifo in self.refresh and fifo in self.header_cache:
                self.refresh.discard(fifo)
                self.log.append((self.chip.clock, f"VHT model refresh FIFO {fifo} header"))
                super().copy(fifo, 0, 20, self.header_cache[fifo], value)
        super().copy(fifo, start, count, addr, value)

    def agg_limits(self):
        count, _ = super().agg_limits()
        spr = self.chip.m.spr
        # AQMMaxAggLen at MMIO 0x812/0x814. The guest sets 65535.
        if self.cur is not None and self.cur < FIFOS:
            q, k = self.fifos[self.cur], self.fetched[self.cur]
            if k < len(q) and (len(q[k]) < AC_TXH_LEN or not q[k][6] & AC_MAC_AMPDU):
                count = 1
        return count, (spr.get(0x209, 0) | spr.get(0x20A, 0) << 16) or 65535

    def protected(self, fifo):
        """Arm only a VHT BA session actually handed over by BMCCmd."""
        if not self.vht_offload or self.exchange or not 1 <= self.agg_mpdus <= 64:
            return
        frames = self.fifos[fifo][:self.agg_mpdus]
        if len(frames) != self.agg_mpdus or len(frames) != self.fetched[fifo]:
            return
        hdr = frames[0]
        if len(hdr) < AC_TXH_LEN + 26 or hdr[24] & PHY_CTL_ENC != ENC_VHT:
            return
        phy = int.from_bytes(hdr[24:26], "little")
        plcp = vhtsig(int.from_bytes(self.rate_plcp(frames), "little"))
        if not vht_us(plcp, 0):
            return
        seq = []
        first = hdr[AC_TXH_LEN:]
        for frame in frames:
            m = frame[AC_TXH_LEN:]
            if len(m) < 26 or not frame[6] & AC_MAC_AMPDU or m[0] != 0x88 or m[1] & 3 != 2 \
                    or m[4:16] != first[4:16] or m[24] & 15 != first[24] & 15 \
                    or frame[24:36] != hdr[24:36] or len(m) + FCS_LEN != int.from_bytes(frame[14:16], "little"):
                return
            sn = int.from_bytes(m[22:24], "little") >> 4
            if sn in seq or (seq and (sn - seq[0]) % 4096 >= 64):
                return
            seq.append(sn)
        self.exchange = ACExchange(fifo, frames, phy, plcp, seq)
        self.exchange.end = self.chip.clock + self.done_steps() + self.tx_airtime
        self.deadline = self.exchange.end + 100 * self.chip.mhz

    def next_clock(self):
        t = super().next_clock()
        if self.deadline is None:
            return t
        return self.deadline if t is None else min(t, self.deadline)

    def response(self, data):
        """Only a complete addressed control frame with a valid FCS can advance TX."""
        x, c = self.exchange, self.chip
        if not x or c.clock < x.end or c.clock > self.deadline:
            return
        m = data[PLCP_LEN:]
        first = x.frames[0][AC_TXH_LEN:]
        if len(m) < 14 or m[1] & 3 or m[4:10] != first[10:16] \
                or zlib.crc32(m[:-4]) != int.from_bytes(m[-4:], "little"):
            return
        if x.state == "cts" and len(m) == 14 and m[0] == 0xc4:
            x.state = "send"
            self.deadline = c.clock + c.sifs_us() * c.mhz
        elif x.state == "ba" and len(m) == 32 and m[0] == 0x94 and m[10:16] == first[4:10]:
            ctl, start, bitmap = struct.unpack_from("<HHQ", m, 16)
            if ctl & 0xffe != 4 or ctl >> 12 != first[24] & 15 or start & 15:
                return
            if all((sn - (start >> 4)) & 4095 >= 64 for sn in x.seq):
                return
            for i, sn in enumerate(x.seq):
                offset = (sn - (start >> 4)) & 4095
                if offset < 64 and bitmap & (1 << offset):
                    x.acked |= 1 << i
            self.resolve()

    def resolve(self):
        x, c = self.exchange, self.chip
        if x.acked == (1 << len(x.frames)) - 1 or x.rounds >= self.max_attempts:
            x.state = "status"
            self.deadline = c.clock
        else:
            x.state = "send"
            self.deadline = c.clock + AIFS_US * c.mhz

    def tick(self):
        super().tick()
        x, c = self.exchange, self.chip
        f = c.rxe.frame
        if c.rxe.complete and f and f.response and f is not self.last_response and f.fcs_ok \
                and not c.rxe.lost and c.rxe.cut is None:
            self.last_response = f
            self.responses.append((c.clock, f.data))
            self.response(f.data)
        if not x:
            return
        if c.clock < self.deadline:
            return
        if x.state == "cts":
            # The PSM owns the RTS timeout and its retry.
            self.exchange = self.deadline = None
        elif x.state == "ba":
            self.log.append((c.clock, "VHT model BA timeout"))
            self.resolve()
        elif x.state == "send":
            self.transmit(x)
        elif self.txs.full():
            self.deadline = c.clock + 10 * c.mhz
        else:
            self.finish(x)

    def transmit(self, x):
        """A single PSDU for the outstanding members. A retry preserves SN."""
        c = self.chip
        frames = []
        for i, frame in enumerate(x.frames):
            if x.acked >> i & 1:
                continue
            if x.rounds:
                frame = bytearray(frame)
                frame[AC_TXH_LEN + 1] |= 8
            frames.append(frame)
        x.attempts += len(frames)
        x.rounds += 1
        _, psdu, _ = self.ppdu(frames)
        wire = VhtAggregate(x.plcp + psdu)
        x.end = c.clock + self.air(wire)[1]
        self.air_span = c.clock, x.end
        # Allow RX start through ACK_TIMEOUT_US and completion of a
        # 32-byte BA at the lowest OFDM basic rate (68 us in total).
        self.deadline = x.end + (ACK_TIMEOUT_US + 68) * c.mhz
        x.state = "ba"
        self.formats.append(x.phy)
        self.roles.append(None)
        self.log.append((c.clock, f"VHT model FIFO {x.fifo} round {x.rounds} MPDUs {len(frames)} "
                                  f"PSDU {len(psdu)} bytes"))
        self.sent.append((c.clock, x.fifo, wire, 0))

    def finish(self, x):
        """Model one completion for the original DMA group, including holes."""
        c, n = self.chip, len(x.frames)
        if self.fifos[x.fifo][:n] != x.frames:
            raise RuntimeError("AQM changed during VHT exchange")
        cookie = int.from_bytes(x.frames[0][16:18], "little")
        bitmap = sum(1 << ((sn - x.seq[0]) & 4095)
                     for i, sn in enumerate(x.seq) if x.acked >> i & 1)
        w = (cookie << 16 | n << 8 | (0x8000 if bitmap else 0) | 3, x.seq[0],
             x.attempts | bin(x.acked).count("1") << 8, 0, 1, bitmap & 0xffffffff,
             bitmap >> 32, int(c.tsf()) & 0xffff)
        self.refresh.add(x.fifo)
        del self.fifos[x.fifo][:n]
        self.marked[x.fifo].clear()
        self.fetched[x.fifo] = self.agg_mpdus = self.mpdus_sent = 0
        self.exchange = self.deadline = None
        self.log.append((c.clock, "VHT model TX status " + " ".join(f"{v:08x}" for v in w)))
        self.report(TxStatus(w, c.clock))
        self.publish()
        c.poke()

    def to_sent(self, clock, fifo, chunk, role):
        self.formats.append(self.phy_ctl())
        super().to_sent(clock, fifo, chunk, role)

    def air(self, chunk, phy=None):
        if isinstance(chunk, VhtAggregate):
            us = vht_us(chunk[:PLCP_LEN], len(chunk) - PLCP_LEN - 4)
            return tuple(int(t * self.chip.mhz) for t in us)
        if chunk and (self.phy_ctl() if phy is None else phy) & PHY_CTL_ENC == ENC_VHT:
            us = vht_us(chunk[:PLCP_LEN], len(chunk) - PLCP_LEN + FCS_LEN)
            return tuple(int(t * self.chip.mhz) for t in us) if us and self.chip.mhz else (0, 0)
        return super().air(chunk, phy)

    def psdu(self, data, phy=None):
        # The PSM and local peer see the MPDU. The medium gets the
        # delimiter of a VHT single MPDU in front of it as well.
        if isinstance(data, VhtAggregate):
            return bytes(data)
        out = TxEngine.psdu(self, data)
        if (self.phy_ctl() if phy is None else phy) & PHY_CTL_ENC == ENC_VHT:
            m = out[PLCP_LEN:]
            return out[:PLCP_LEN] + ampdu_delimiter(len(m), eof=True) + m
        return out

    def ack_wait(self, done=None):
        # TxEngine40.service starts the timer just after the launch.
        if done is None:
            done = self.done_steps() + self.tx_airtime
        super().ack_wait(done)

    def phy_ctl(self):
        return self.chip.m.spr.get(SPR_TXE0_PHY_CTL, 0)

    def modified(self, chunk):
        if not chunk:
            return chunk
        # Apply the PSM's masks at the AC offsets. Leave the PLCP alone.
        return chunk[:PLCP_LEN] + super().modified(bytes(AC_PHY_LEN) + chunk[PLCP_LEN:])[AC_PHY_LEN:]

    def serialize(self, command):
        c = self.chip
        spr = c.m.spr
        enc = self.phy_ctl() & PHY_CTL_ENC
        if enc not in (ENC_OFDM, ENC_HT, ENC_VHT):
            return None
        if command == TXE40_BEACON and enc == ENC_OFDM:
            start = spr.get(SPR_TXE40_OFFSET, 0)
            count = spr.get(SPR_TXE40_COUNT, 0)
            if not AC_PHY_LEN + 36 <= count <= AC_PHY_LEN + 4091:
                return None
            raw = b"".join(c.template.read(at).to_bytes(4, "little")
                           for at in range(start & ~3, start + count, 4))
            raw = raw[start & 3:(start & 3) + count]
            signal = int.from_bytes(raw[3:6], "little")
            mpdu = bytearray(raw[AC_PHY_LEN:])
            if mpdu[0] != 0x80 or not c.mhz:
                return None
            mpdu[24:32] = (int(c.tsf()) & 0xFFFFFFFFFFFFFFFF).to_bytes(8, "little")
            fifo = "tpl"
        elif command == TXE40_SEND_FRAME:
            signal = spr.get(SPR_TXE40_SIG_LO, 0) | spr.get(SPR_TXE40_SIG_HI, 0) << 16
            fifo = self.cur
            if fifo == 7 and enc == ENC_OFDM:
                # The PSM fills the response in TME, starting at word 6.
                size = (signal >> 5 & 0xFFF) - FCS_LEN
                if size != 10 or self.modified(bytes(PLCP_LEN + size))[PLCP_LEN] not in (0xC4, 0xD4):
                    return None
                mpdu = bytes(size)
                fifo = "tpl"
            elif fifo is not None and 0 <= fifo < 6 and self.fifos[fifo] and self.fetched[fifo]:
                frame = self.fifos[fifo][0]
                if enc == ENC_OFDM and signal >> 5 & 0xFFF == 20 and spr.get(SPR_TXE40_COUNT) == 16 \
                        and len(frame) >= AC_TXH_LEN + 16:
                    # RTS uses the queued RA and TA with TME words 6 and 7.
                    return fifo, (signal & 0x1FFFF).to_bytes(6, "little") + frame[AC_TXH_LEN:AC_TXH_LEN + 16]
                if len(frame) < AC_TXH_LEN + 10 or frame[6] & AC_MAC_AMPDU:
                    return None
                mpdu = frame[AC_TXH_LEN:]
                if int.from_bytes(frame[14:16], "little") != len(mpdu) + FCS_LEN:
                    return None
            else:
                return None
        else:
            return None
        if enc == ENC_VHT:
            plcp = vhtsig(signal | spr.get(SPR_TXE40_SIG_EXT, 0) << 32)
            if len(mpdu) + FCS_LEN > 4095 or not vht_us(plcp, len(mpdu) + FCS_LEN):
                return None
            return fifo, plcp + mpdu
        if enc == ENC_HT:
            mcs, length, sig2 = signal & 0x7F, signal >> 8 & 0xFFFF, signal >> 24
            if mcs > 31 or sig2 & HTSIG2_AGGREGATE or length != len(mpdu) + FCS_LEN:
                return None
            return fifo, htsig(mcs, length, sig2, bool(signal & HTSIG1_BW40)) + mpdu
        if signal & 0x1F not in OFDM_MBPS or (signal >> 5 & 0xFFF) != len(mpdu) + FCS_LEN:
            return None
        return fifo, (signal & 0x1FFFF).to_bytes(PLCP_LEN, "little") + mpdu

    def vht_ampdu(self):
        """Whether the PSM sends MPDUs of the VHT A-MPDU handed over."""
        q = self.fifos[self.cur] if self.cur is not None and self.cur < FIFOS else []
        return bool(q) and self.exchange is None and self.phy_ctl() & PHY_CTL_ENC == ENC_VHT \
            and bool(q[0][6] & AC_MAC_AMPDU)

    def ppdu(self, frames):
        plcp, psdu, ends = super().ppdu(frames)
        if self.vht_ampdu():
            spr = self.chip.m.spr
            plcp = vhtsig(spr.get(SPR_TXE40_SIG_LO, 0) | spr.get(SPR_TXE40_SIG_HI, 0) << 16 |
                          spr.get(SPR_TXE40_SIG_EXT, 0) << 32)
        return plcp, psdu, ends

    def wire(self, plcp, psdu):
        self.formats.append(self.phy_ctl())
        return VhtAggregate(plcp + psdu)

    def launch(self, chunk, from_fifo):
        command = self.chip.m.spr.get(SPR_TXE40_SEND, 0)
        if command == TXE40_SEND_FRAME and self.vht_ampdu():
            if not self.launch_mpdu():
                self.log.append((self.chip.clock, f"send with no MPDU handed over, FIFO {self.cur}"))
            return
        frame = self.serialize(command)
        self.tx_airtime = 0
        if frame:
            fifo, chunk = frame
            if fifo != "tpl":
                self.mpdus_sent = self.agg_mpdus
            err = self.refused(chunk[:PLCP_LEN])
            if err:
                self.refuse(err)
                return
            self.tx_airtime = self.air(chunk)[1]
            if fifo != "tpl" and self.modified(chunk)[PLCP_LEN] == 0xb4:
                self.protected(fifo)
            self.on_air(fifo, chunk)
            from_fifo = fifo != "tpl"
        elif command in (TXE40_SEND_FRAME, TXE40_BEACON):
            self.log.append((self.chip.clock, f"not serialized: send {command:#x}, FIFO {self.cur}, "
                                              f"PHY {self.phy_ctl():#x}"))
        TxEngine.launch(self, chunk, from_fifo)



# ---- corerev 64 and later ----
SPR_TXE65_FIFO_RDY = 0x3DE      # ucode65 0x01EC: its low byte, the FIFOs to pick from
# A TXOP: the ucode starts one with its AC's limit in SPR 0x115 (0x061C),
# in us as b67 and the firmware give it, and the TSF's low half in SPR 0x112
# (0x061B), and ends it, 0 there, where the next exchange would not fit
# (0x0477, 0x02FD); here 0x15 holds while SPR 0x115 is not 0 and the TSF is
# not that far past SPR 0x112. Without the limit's end the ucode, which
# contends for a queued frame only out of a TXOP (0x0197), never sends one
# after a TXOP that no exchange ended
COND_TXOP65, SPR_TXOP65, SPR_TXOP65_START = 0x15, 0x115, 0x112
# MACCMD (SPR 0x047) bit 2, frames queued: ucode65 contends in software only
# with it set (0x0373: the AC by EDCA at 0x12C1, its backoff to SPR 0x145 at
# 0x12F9, the copy and hand-over from 0x037F) and clears it itself (0x0151).
# The firmware writes it at its init and with its beacons (efw-full), b67
# never, and b67's frames go out: here a frame queued sets it, a hypothesis
SPR_MACCMD65, MACCMD65_QUEUED = 0x047, 0x0004
TXE65_AFTER_TXH = 0x0200        # a copy from the MPDU, after the TX header (0x01C8)
SPR_TXE65_DONE = 0x08E          # the frames done, a bit a slot, 1 clears (0x0809..0x080E)
SPR_TXE65_FIFO = 0x3B3          # ucode65 0x0382: the FIFO it picked, in bits 12:8
SPR_BMC65 = 0x3B4               # BMCCmd's place: bits 3:0 hand over (0x1381), 7 UpdateBA
                                # (0x1304), 8 Consume (0x08C8), each polled until clear
BMC65_AGGREGATE, BMC65_UPDATE_BA, BMC65_CONSUME, BMC65_OTHER = 0x000F, 0x0080, 0x0100, 0x0C60
# BMC65_OTHER: bits 6:5 (0x106A, after a frame is done) and 11:10 (0x020D,
# 0x0F4F), polled until clear like the rest; what they do is not known
# With SPR 0x200 set, as the firmware leaves it (efw-full): the TX header
# and the MPDU's first bytes in one copy (0x01B0..0x01B6), the FIFO in bits
# 12:8 of SPR 0x3EC, bit 15 polled until clear, the bytes in SPR 0x3EE, the
# shared memory's byte address in 0x3EF; at a frame done (0x0811..0x0815)
# a bit of SPR 0x3B5 written, polled until clear. With SHM 0x30 bit 13 as
# well, a FIFO's bit written to SPR 0x3B6 after the hand-over (0x13D8, and
# 0x060F..0x0612), SPR 0x214 waited non-zero after it (0x13D9) and read
# nowhere else: the model answers with the bits written. What either does
# is not known.
SPR_TXE65_COPY, SPR_TXE65_COPY_LEN, SPR_TXE65_COPY_SHM = 0x3EC, 0x3EE, 0x3EF
SPR_TXE65_RELEASE = 0x3B5
SPR_TXE65_FIFOS, SPR_TXE65_FIFOS_ACK = 0x3B6, 0x214
# The aggregate's limits ucode65 sets before a hand-over (0x1352..0x137D):
# the most bytes, low and high, the lesser of the TX header's longest
# A-MPDU and its longest time at its first rate; the most MPDUs less one in
# bits 5:0 of AggParams and the block ack window less one in 13:8; the
# shortest MPDU in bytes, of the density, in SPR 0x3C1 (not modelled)
SPR_AQM65_MAXLEN = 0x3BE
AQM65_WINDOW = 0x3F00
TXE65_COPY_GO = 0x8000
SPR_TXE65_RATE = 0x351          # the TX header's rate block being sent (0x02CC..0x02D4)
# What goes to the PHY at SPR 0x320 = 0x8000 outside an aggregate: ucode65
# sets it in SPR 0x093 with bit 10 (TXE40_SENDING), and with bit 8 from
# template RAM at the byte address of SPR 0x093's bits 6:0 above SPR
# 0x094's 8:0 (0x0A42..0x0A45), SPR 0x095 bytes; without bit 8 a FIFO, in
# bits 6:0 (0x06A5, 0x06A7). The beacon is a template's (0x05A5..0x05B4:
# 0x200 or 0x480, past its 12 bytes, its length less them), its PLCP the
# template's first 6 bytes, which it moves to SPR 0x323..0x325; a response
# comes from address 0 with SPR 0x095 its MPDU's bytes, 10 for an ACK or a
# CTS, 16 for an RTS, 28 for a block ack (0x0521, 0x0536, 0x0540), whose
# fields the ucode writes to SPR 0x0E0 on: the frame control, the duration,
# the RA (0x09F0..0x09F2, the received frame's TA) and on, and its PLCP to
# SPR 0x323..0x325 (0x09E7..0x09EB). The MPDU is those SPRs, words in order:
# a hypothesis. For a block ack, after an A-MPDU, ucode65 writes no frame
# control (0x09F4 goes past those of the ACK and the CTS): here a response
# of 28 bytes has a block ack's, a hypothesis. The model appends the FCS.
# A send copies nothing to shared memory, as corerev 42's commands with bit
# 10 do (TxEngine40.copy())
TXE65_TEMPLATE = 0x0100
SPR_TXE65_PLCP, SPR_TXE65_RESP = 0x323, 0x0E0
RESP65_BA_LEN, FC_BA = 28, 0x0094
# Without a send command in SPR 0x093 since the last launch, SPR 0x320's
# bit 3 sends a frame from shared memory: SPR 0x329 bytes from the word
# address in SPR 0x232, its PLCP in SPR 0x323..0x325, the TME's words
# counted from the MPDU. So go an RTS, from the copy of the frame's header
# with its frame control and duration in SPR 0x0E0 and 0x0E1 (0x05EC..0x05EF,
# 0x06F6, 0x0A47..0x0A4B: 0x800A), and the frame at SHM 0x808 with its PLCP
# from SHM 0x1EE (0x0509). After a command the frame is the FIFO's, which
# bit 3 says the copy holds whole (0x06A2). A reading of the ucode
TXE65_SEND_SHM = 0x0008
SPR_TXE65_SHM_ADDR, SPR_TXE65_SHM_LEN = 0x232, 0x329
FC_RTS, FC_BAR = 0x00B4, 0x0084
AMPDU_DELIM_SIG = 0x4E
# Before it contends again for a frame it handed over and did not send, as
# after an RTS no CTS answered, ucode65 stops the FIFOs (0x0250..0x0266):
# bits 13:8 of SPR 0x3E5, then waits for their bits 5:0 in SPR 0x384 to rise
# and to fall, waits SHM 0xDBB us, releases them (SPR 0x3B5's bits 13:8) and
# hands the frame over anew (0x1381). Here the bits stand in SPR 0x384 for
# STOP65_US, and the FIFOs' frames not yet consumed are offered again, as
# after a response timeout: a model, the bits from where the ucode polls
SPR_TXE65_STOP, SPR_TXE65_STOPPED = 0x3E5, 0x384
STOP65_US = 1
WATCHED65 = WATCHED40 + (SPR_TXE65_FIFO, SPR_BMC65, SPR_TXE65_COPY, SPR_TXE65_RELEASE,
                         SPR_TXE65_FIFOS, SPR_TXE65_STOP)
# The AQM's SPRs as ucode65 uses them: the block ack bitmap it writes before
# UpdateBA (0x1300..0x1303) with two SSNs (0x12FE, 0x12FF), the bitmap it
# reads after (0x08B7..0x08BA), the MPDUs of a hand-over in bits 5:0 of
# SPR 0x3C5 (0x0977, 0x13A7) and in SPR 0x3C6, its count of MPDUs left to
# send (0x0642, 0x081D); the aggregate's length in SPR 0x3C7/0x3C8, which
# it multiplies as 32 bits (0x139B..0x139D), a guess. Its counters not known.
AQM65 = AqmSprs(fifo_rdy=SPR_TXE65_FIFO_RDY, descs=SPR_TXE40_DESCS, rcvdba=0x3B8,
                bassn=0x3BC, refsn=0x3BD, aggparams=0x3C0, aggstats=0x3C5, agglen=0x3C7,
                updba=0x3D8, ackcnt=None, conscnt=None, aggmpdus=0x3C6)


class TxEngine65(TxEngine40):
    """The corerev 40+ engine with what ucode65 reads of it otherwise: the
    ready FIFOs in SPR 0x3DE, MACCMD bit 2 (MACCMD65_QUEUED) for its EDCA,
    a TXOP's condition 0x15 (the rest are core.py's COND_MAP64), and SPR
    0x093's bit 9, a copy from the MPDU rather than from the TX header. The
    ucode writes the FIFO it picked to SPR 0x3B3 in place of BMCCmd's bits
    3:0, copies the TX header (0x01BC, 124 bytes) and the MPDU's first bytes
    (0x01C8), sets the aggregate's limits (agg_limits()) and hands it over
    in SPR 0x3B4 (SPR_BMC65); the AQM's SPRs are AQM65's. It starts each
    MPDU with SPR 0x320 = 0x8000; after the last one of the aggregate a
    response is due. At COND_TX_DONE the bit of the slot in SPR 0x305 (0
    for a frame alone, 0x0816) goes up in SPR 0x08E, which the ucode reads
    for the frames done (0x0809). With SPR 0x200 set the copy is
    SPR_TXE65_COPY's. A model, from where the ucode reads and writes them,
    like TxEngine40's."""

    WATCHED = WATCHED65
    REGS150 = {}
    SEND_CLEARS = 0
    AQM = AQM65
    BMC = None
    REARMS = True
    HOLDS_READY = False

    def __init__(self, chip):
        super().__init__(chip)
        self.copied = [False] * FIFOS   # a copy of the head frame, none handed over
        self.source = None              # SPR 0x093's template send, not launched yet
        self.commanded = False          # a send command since the last launch
        self.stop_req = 0               # the FIFOs SPR_TXE65_STOP stops
        self.stopped_until = None       # clock at which SPR_TXE65_STOPPED falls

    def refused(self, plcp):
        """Not known for its PHY control words."""
        return 0

    def copy(self, fifo, start, count, addr, value):
        if fifo is not None and fifo < FIFOS and not self.fetched[fifo]:
            self.copied[fifo] = True
        super().copy(fifo, start, count, addr, value)

    def tx_frame(self, fifo, data, epoch=False):
        """A frame and its AQM descriptor's epoch (bit 16), which goes where
        TxEngine40 reads one, the offload header's byte 2."""
        if epoch:
            data = bytearray(data)
            data[2] |= TOE_EPOCH
        spr = self.chip.m.spr
        spr[SPR_MACCMD65] = spr.get(SPR_MACCMD65, 0) | MACCMD65_QUEUED
        super().tx_frame(fifo, bytes(data))

    def rate_plcp(self, frames):
        """The PLCP of the rate block being sent, at SPR 0x351 in shared
        memory."""
        c = self.chip
        rate = c.m.spr.get(SPR_TXE65_RATE, 0)
        return bytes(b"".join(c.m.shm[(rate + 3 + i) & (len(c.m.shm) - 1)].to_bytes(2, "little")
                              for i in range(3)))

    def phy_ctl(self):
        return self.on_ppdu_phy

    def ppdu_air(self, plcp, length):
        """TxEngine40's without VHT's, not tried on ucode65."""
        return self.air(self.plcp_len(plcp, length))

    def contention(self, ifs):
        """ucode65 contends in software, its own backoff in SPR 0x145."""
        return ifs or int(AIFS_US * self.chip.mhz)

    def launch(self, chunk, from_fifo):
        """A template's or shared memory's frame where SPR 0x093 or SPR 0x320's
        bit 3 says so (launch_ppdu()), else an MPDU of the frame handed over
        last (launch_mpdu()), each started by SPR 0x320 = 0x8000."""
        c = self.chip
        commanded, self.commanded = self.commanded, False
        if self.source is not None and c.mhz:
            return self.launch_ppdu(*self.template_ppdu(), "template")
        if c.m.spr.get(SPR_TXE40_SEND, 0) & TXE65_SEND_SHM and not commanded and c.mhz:
            return self.launch_ppdu(*self.shm_ppdu(), "shared memory")
        if not self.launch_mpdu():
            TxEngine.launch(self, chunk, from_fifo)

    def template_ppdu(self):
        """The PLCP and the PSDU, FCS appended, of SPR 0x093's template send."""
        c = self.chip
        spr = c.m.spr
        plcp = b"".join(spr.get(SPR_TXE65_PLCP + i, 0).to_bytes(2, "little") for i in range(3))
        addr = (self.source & 0x7F) << 9 | spr.get(SPR_TXE40_OFFSET, 0) & 0x1FF
        n = spr.get(SPR_TXE40_COUNT, 0)
        if addr:
            mpdu = bytes(c.template.read(at & ~3) >> 8 * (at & 3) & 0xFF
                         for at in range(addr, addr + n))
        else:
            mpdu = b"".join(spr.get(SPR_TXE65_RESP + i, 0).to_bytes(2, "little")
                            for i in range((n + 1) // 2))[:n]
            if n == RESP65_BA_LEN:
                mpdu = struct.pack("<H", FC_BA) + mpdu[2:]
        return plcp, mpdu + struct.pack("<I", zlib.crc32(mpdu))

    def shm_ppdu(self):
        """The PLCP and the PSDU, FCS appended, of a send from shared memory
        (TXE65_SEND_SHM)."""
        c = self.chip
        spr = c.m.spr
        plcp = b"".join(spr.get(SPR_TXE65_PLCP + i, 0).to_bytes(2, "little") for i in range(3))
        at, n = spr.get(SPR_TXE65_SHM_ADDR, 0), spr.get(SPR_TXE65_SHM_LEN, 0)
        words = b"".join(c.m.shm[(at + i) & (len(c.m.shm) - 1)].to_bytes(2, "little")
                         for i in range((n + 1) // 2))
        mpdu = self.modified(words[:n])
        return plcp, mpdu + struct.pack("<I", zlib.crc32(mpdu))

    def launch_ppdu(self, plcp, psdu, source):
        """A frame from template RAM, SPRs or shared memory to the PHY: into
        sent, its COND_TX_POWER and COND_TX_DONE after its air time, as an
        aggregate's; for an RTS, a BAR or a unicast frame that is not a
        control one, the response timeout."""
        c = self.chip
        self.source = None
        self.on_ppdu_phy = c.m.spr.get(SPR_TXE0_PHY_CTL, 0)
        start = c.clock + self.hold()
        self.roles.append(None)
        self.sent.append((start, "tpl", plcp + psdu, c.m.spr.get(SPR_TXE0_WM0, 0)))
        self.log.append((c.clock, f"{source} -> PHY, {len(psdu)} bytes"))
        air = self.air(self.plcp_len(plcp, len(psdu)))[1]
        self.air_span = (start, start + air) if air else None
        end = start - c.clock + air
        _ifs, go, done = c.tx or (0, 0, 0)
        self.missed = False
        c.pending.append((c.steps + end + go, COND_TX_POWER))
        c.pending.append((c.steps + end + done, COND_TX_DONE))
        if len(psdu) >= 10:
            fc = psdu[0] | psdu[1] << 8
            control = fc & 0x000C == 0x0004
            if fc & 0x00FC in (FC_RTS, FC_BAR) or not control and not psdu[4] & 1:
                self.ack_wait(end + done)

    def agg_limits(self):
        spr = self.chip.m.spr
        params = spr.get(self.AQM.aggparams, 0)
        count = min(params & 0x3F, (params & AQM65_WINDOW) >> 8) + 1
        return count, spr.get(SPR_AQM65_MAXLEN, 0) | spr.get(SPR_AQM65_MAXLEN + 1, 0) << 16

    def aqm_update(self, fifo, consume):
        """A frame the ucode drops after its header's copy (its status
        written, ucode65 0x0499..0x04A2, 0x08C8) leaves at Consume though
        never handed over."""
        if consume:
            if not self.fetched[fifo] and self.copied[fifo] and self.fifos[fifo]:
                self.fetched[fifo] = 1
                self.marked[fifo] = {0}
            self.copied[fifo] = False
        super().aqm_update(fifo, consume)

    def due(self, sel):
        spr = self.chip.m.spr
        if sel == COND_TX_DONE:
            spr[SPR_TXE65_DONE] = spr.get(SPR_TXE65_DONE, 0) | 1 << (spr.get(0x305, 0) & 3)
        elif sel == COND_TX_NOW:
            # the contention won ends it, unlike ucode30_mimo's (vchip's tx_rearm()):
            # ucode65 sets a frame up for its COND_TX_NOW only when it starts the
            # contention, with TXE0_CTL bit 0 clear (0x0094), and leaves the bit set
            # after a frame that wants no response
            spr[SPR_TXE0_CTL] = spr.get(SPR_TXE0_CTL, 0) & ~1
        return super().due(sel)

    def txop_end(self):
        """The clock at which the TXOP's limit runs out, None without one
        or once it has."""
        c = self.chip
        spr = c.m.spr
        limit = spr.get(SPR_TXOP65, 0)
        if not limit or not c.mhz:
            return None
        gone = (c.tsf() - spr.get(SPR_TXOP65_START, 0)) & 0xFFFF
        return c.clock + (limit - gone) * c.mhz if gone < limit else None

    def held(self):
        held = super().held()
        if self.txop_end() is not None:
            held = held | {COND_TXOP65}
        return held

    def next_clock(self):
        due = [t for t in (super().next_clock(), self.stopped_until) if t is not None]
        return min(due) if due else None

    def tick(self):
        super().tick()
        c = self.chip
        if self.stopped_until is not None and c.clock >= self.stopped_until:
            self.stopped_until = None
            c.m.spr[SPR_TXE65_STOPPED] = c.m.spr.get(SPR_TXE65_STOPPED, 0) & ~0x3F

    def stop(self, fifos):
        """SPR_TXE65_STOP's bits 13:8 rising: the FIFOs stop, their frames
        handed over and not consumed to be handed over again."""
        c = self.chip
        c.m.spr[SPR_TXE65_STOPPED] = c.m.spr.get(SPR_TXE65_STOPPED, 0) | fifos
        self.stopped_until = c.clock + c.rxe._clock(STOP65_US)
        for fifo in range(min(6, FIFOS)):
            if fifos >> fifo & 1:
                self.fetched[fifo] = 0
                self.marked[fifo] = set()
                if fifo == self.cur:
                    self.agg_mpdus = self.mpdus_sent = 0
        self.log.append((c.clock, f"FIFOs {fifos:#04x} stopped"))

    def service(self, n, value):
        spr = self.chip.m.spr
        if n == SPR_TXE65_FIFO:
            self.cur = value >> 8 & 0x1F
            return
        if n == SPR_BMC65:
            cmd = (BMC_AGGREGATE if value & BMC65_AGGREGATE else 0) | \
                (BMC_GO | BMC_UPDATE_BA if value & BMC65_UPDATE_BA else 0) | \
                (BMC_GO | BMC_CONSUME if value & BMC65_CONSUME else 0)
            if cmd and self.cur is not None and self.cur < FIFOS:
                self.bmc(cmd, self.cur)
            spr[SPR_BMC65] = value & ~(BMC65_AGGREGATE | BMC65_UPDATE_BA | BMC65_CONSUME |
                                       BMC65_OTHER)
            return
        if n == SPR_TXE65_COPY:
            if value & TXE65_COPY_GO:
                self.copy(value >> 8 & 0x1F, 0, spr.get(SPR_TXE65_COPY_LEN, 0),
                          spr.get(SPR_TXE65_COPY_SHM, 0), value)
                spr[SPR_TXE65_COPY] = value & ~TXE65_COPY_GO
            return
        if n == SPR_TXE65_RELEASE:
            spr[SPR_TXE65_RELEASE] = 0
            return
        if n == SPR_TXE65_STOP:
            fifos = value >> 8 & 0x3F
            if fifos & ~self.stop_req:
                self.stop(fifos & ~self.stop_req)
            self.stop_req = fifos
            return
        if n == SPR_TXE65_FIFOS:
            spr[SPR_TXE65_FIFOS_ACK] = value
            return
        if n == SPR_TXE40_CMD and value & TXE40_GO and value & TXE40_SENDING:
            self.source = value if value & TXE65_TEMPLATE else None
            self.commanded = True
            spr[SPR_TXE40_CMD] = value & ~TXE40_GO
            return
        if n == SPR_TXE40_CMD and value & TXE40_GO and value & TXE65_AFTER_TXH:
            spr[SPR_TXE40_OFFSET] = AC_TXH_LEN - TOE_LEN + \
                (spr.get(SPR_TXE40_OFFSET, 0) if value & TXE40_FROM_OFFSET else 0)
            value |= TXE40_FROM_OFFSET
        super().service(n, value)
