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
"""A station on the air of the virtual chip (vchip.py), for a driver that
runs an AP on it (boardd.py --station): it joins the AP and sends it
A-MPDUs, as an HT client uploading.

It starts when the host reads init.c's step mark `start` (BAR0 0x3f00 + 4 *
N) and then follows what the chip hands to the PHY from its FIFOs (txe.py's
`sent`), reacting to the frames addressed to it:

  start                     Authentication, open system
  Authentication from AP    Association Request: HT capabilities (HT_CAP,
                            40 MHz, two streams), WMM
  Association Response      ADDBA Request, TID 0, immediate, 64 MPDUs
  ADDBA Response            `ppdus` A-MPDUs of `members` QoS data MPDUs of
                            `length` bytes each, at MCS `mcs` (HT40 when
                            `bw40`, short GI when `sgi`)
  Block Ack or ACK          the next A-MPDU, a DIFS and `gap_us` after the
                            response's end; without one the upload stops

Every unicast management or data frame of the AP to it gets an ACK
`SIFS_US` after the TX engine's end of it, an RTS a CTS. What it does goes to
`log(text)` as "STA ..." lines, with the receive engine's events (rxe.py's
log) and each push's RX header.
The air times are the frames' at their rates; the chip's TX engine ends a
frame after its own delays (vchip's `tx`), not after its air time.
"""

import struct
import zlib

import rxe
import rxframe

MARK_BASE = 0x3F00
SIFS_US = 16
REPLY_US = 300                  # from a management frame of the AP to the station's next one
PLCP_LEN = 6
HT_PREAMBLE_US = {1: 32, 2: 36, 3: 40, 4: 44}     # L-STF/LTF/SIG, HT-SIG, HT-STF, the HT-LTFs
FC_AUTH, FC_ASSOC_REQ, FC_ASSOC_RESP, FC_ACTION = 0x00B0, 0x0000, 0x0010, 0x00D0
FC_QOS_DATA_TODS = 0x0188
FC_RTS, FC_CTS, FC_ACK, FC_BA = 0x00B4, 0x00C4, 0x00D4, 0x0094
DIFS_US = 34
CAT_BA, ADDBA_REQ, ADDBA_RESP = 3, 0, 1
# HT capabilities info: LDPC, 40 MHz, SM power save disabled, short GI 20 and
# 40, TX STBC, RX STBC 1
HT_CAP = 0x01EF
AMPDU_PARAMS = 0x17             # 64 KiB, 4 us density


def fcs(mpdu):
    return mpdu + struct.pack("<I", zlib.crc32(mpdu))


def ofdm_plcp(mpdu, rate=0xB):
    """The six PLCP bytes b43 sees for a legacy OFDM frame: rate code (0xB:
    6 Mb/s) and length."""
    return struct.pack("<I", rate | len(mpdu) << 5) + b"\0\0"


def ht_mbps(mcs, bw40, sgi):
    per_stream = (52, 108)[bw40] * (0.5, 1, 1.5, 2, 3, 4, 4.5, 5)[mcs & 7] / (4.0 if not sgi else 3.6)
    return per_stream * ((mcs >> 3) + 1)


def ie(eid, body):
    return bytes([eid, len(body)]) + body


class Station:
    def __init__(self, chip, ap, me, ssid, start, log, mcs=15, bw40=True, sgi=True,
                 ppdus=20, members=16, length=1500, gap_us=100):
        self.chip, self.ap, self.me, self.ssid = chip, ap, me, ssid
        self.start_mark, self.log = start, log
        self.mcs, self.bw40, self.sgi = mcs, bw40, sgi
        self.ppdus, self.members, self.length, self.gap_us = ppdus, members, length, gap_us
        self.state, self.seq, self.left, self.awaiting = "idle", 0, 0, False
        sent = chip.txe.sent
        station = self

        class Watched(list):
            def append(self, item):
                super().append(item)
                station.on_air(*item)

        chip.txe.sent = Watched(sent)
        self.rxe_seen = 0
        service = chip.dma_service

        def dma_service():
            log = chip.rxe.log
            for clock, text in log[self.rxe_seen:]:
                self.log(f"STA rxe {clock / chip.mhz:.1f} us {text}")
            self.rxe_seen = len(log)
            for p in chip.rxe.fifo[chip.delivered:]:
                self.log(f"STA push {p.rxhdr.hex()} pad {int(p.pad)} {p.data[:32].hex()}")
            service()

        chip.dma_service = dma_service

    def attach(self, board):
        """Start on the board's read of the step mark."""
        read = board.mmio_read
        mark = MARK_BASE + 4 * self.start_mark

        def mmio_read(off, bits):
            if off == mark and self.state == "idle":
                self.state = "auth"
                self.send(self.mgmt(FC_AUTH, struct.pack("<HHH", 0, 1, 0)), REPLY_US, "auth")
            return read(off, bits)

        board.mmio_read = mmio_read

    def us(self, n):
        return int(n * self.chip.mhz)

    def next_seq(self):
        self.seq = (self.seq + 1) & 0xFFF
        return self.seq << 4

    def mgmt(self, fc, body):
        return fcs(struct.pack("<HH", fc, 0) + self.ap + self.me + self.ap +
                   struct.pack("<H", self.next_seq()) + body)

    def send(self, mpdu, after_us, what):
        """A legacy frame at 6 Mb/s, after_us from now (or from the end of
        what the air holds)."""
        f = rxe.RxFrame(ofdm_plcp(mpdu) + mpdu, ra_match=True, bss_match=True)
        self.chip.rxe.rx_frame(f, at=self.chip.clock + self.us(after_us))
        self.log(f"STA {what} {len(mpdu)} bytes")

    def on_air(self, clock, fifo, data, wm0):
        mpdu = data[PLCP_LEN:]
        if len(mpdu) < 16 or mpdu[4:10] != self.me:
            return
        fc = mpdu[0] | mpdu[1] << 8
        self.log(f"STA rx fc {fc:#06x} fifo {fifo} {len(mpdu)} bytes, state {self.state}")
        done = self.chip.tx[2] if self.chip.tx else 0
        if fc >> 2 & 3 == 1 and fc != FC_RTS:
            if self.awaiting and fc in (FC_BA, FC_ACK):
                self.awaiting = False
                if fc == FC_BA and len(mpdu) >= 28:
                    ssn, bitmap = struct.unpack_from("<HQ", mpdu, 18)
                    self.log(f"STA Block Ack, SSN {ssn >> 4}, bitmap {bitmap:#018x}")
                else:
                    self.log("STA ACK to the A-MPDU")
                if self.left:
                    self.ppdu(clock + done + self.us(DIFS_US + self.gap_us))
            return
        rsp = fcs(struct.pack("<HH", FC_CTS if fc == FC_RTS else FC_ACK, 0) + mpdu[10:16])
        self.chip.rxe.rx_frame(rxe.RxFrame(ofdm_plcp(rsp) + rsp, ra_match=True, bss_match=True,
                                           plcp_us=10, air_us=34),
                               at=clock + done + self.us(SIFS_US))
        if fc == FC_RTS:
            return
        body = mpdu[24:]
        if fc == FC_AUTH and self.state == "auth":
            self.state = "assoc"
            self.send(self.mgmt(FC_ASSOC_REQ, self.assoc_body()), REPLY_US, "assoc request")
        elif fc == FC_ASSOC_RESP and self.state == "assoc":
            status = struct.unpack_from("<H", body, 2)[0]
            self.log(f"STA associated, status {status}, AID {struct.unpack_from('<H', body, 4)[0] & 0x3FFF}")
            self.state = "addba"
            self.send(self.mgmt(FC_ACTION, bytes([CAT_BA, ADDBA_REQ, 1]) +
                                struct.pack("<HHH", 64 << 6 | 2, 0, (self.seq + 1) << 4)),
                      1000, "ADDBA request")
        elif fc == FC_ACTION and body[:2] == bytes([CAT_BA, ADDBA_RESP]) and self.state == "addba":
            status, params = struct.unpack_from("<HH", body, 3)
            self.log(f"STA ADDBA response, status {status}, parameters {params:#06x}")
            self.state = "data"
            self.left = self.ppdus
            self.ppdu(self.chip.clock + self.us(1000))

    def assoc_body(self):
        rates = ie(1, bytes([0x82, 0x84, 0x8B, 0x96, 0x0C, 0x12, 0x18, 0x24]))
        ext = ie(50, bytes([0x30, 0x48, 0x60, 0x6C]))
        mcs_set = bytes([0xFF, 0xFF] + [0] * 10 + [0x01, 0, 0, 0])
        ht = ie(45, struct.pack("<HB", HT_CAP, AMPDU_PARAMS) + mcs_set + bytes(2 + 4 + 1))
        wmm = ie(221, bytes([0x00, 0x50, 0xF2, 0x02, 0x00, 0x01, 0x00]))
        return struct.pack("<HH", 0x0421, 10) + ie(0, self.ssid) + rates + ext + ht + wmm

    def qos_data(self):
        llc = bytes([0xAA, 0xAA, 0x03, 0, 0, 0, 0x08, 0x00])
        payload = (llc + bytes(self.length))[:self.length]
        return fcs(struct.pack("<HH", FC_QOS_DATA_TODS, 0) + self.ap + self.me +
                   bytes.fromhex("020000000099") + struct.pack("<HH", self.next_seq(), 0) + payload)

    def ppdu(self, at):
        """The next A-MPDU of the upload."""
        mbps = ht_mbps(self.mcs, self.bw40, self.sgi)
        pre = HT_PREAMBLE_US[(self.mcs >> 3) + 1]
        mpdus = [self.qos_data() for _ in range(self.members)]
        first = rxframe.htsig(self.mcs, sum(4 + len(m) for m in mpdus) +
                              sum(-len(m) % 4 for m in mpdus[:-1]),
                              0x0E | (0x80 if self.sgi else 0), self.bw40) + mpdus[0]
        f = rxe.RxFrame(first, ra_match=True, bss_match=True, ofdm=False, ftype=2,
                        behind=tuple(mpdus[1:]), plcp_us=pre,
                        air_us=pre + (4 + len(mpdus[0])) * 8 / mbps)
        self.chip.rxe.rx_frame(f, at=at)
        self.left -= 1
        self.awaiting = True
        self.log(f"STA A-MPDU {self.ppdus - self.left} of {self.ppdus}: {self.members} x "
                 f"{self.length} bytes at MCS {self.mcs}, {'40' if self.bw40 else '20'} MHz, "
                 f"{mbps:.0f} Mb/s")
