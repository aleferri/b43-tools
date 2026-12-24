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
                            `bw40`, short GI when `sgi`); with `tcp`, an ARP
                            request for the AP's address instead
  Block Ack or ACK          the next A-MPDU, a DIFS and `gap_us` after the
                            response's end; without one the upload stops

With `tcp` (the station's address, the AP's, the sink's port) the upload is
an iperf3-like TCP flow (ipflow.py): ARP, then the SYN, then A-MPDUs of up to
`members` MSS-sized segments while the window lets them out, until `ppdus`
of them or the run's end. The AP's own traffic gets its answers: an ADDBA
Request an ADDBA Response, a Block Ack Request a Block Ack.

Every unicast management or data frame of the AP to it gets an ACK
`SIFS_US` after the TX engine's end of it, an RTS a CTS. What it does goes to
`log(text)` as "STA ..." lines, with the receive and transmit engines' events
(rxe.py's and txe.py's logs) and each push's RX header.
The air times are the frames' at their rates; the chip's TX engine ends a
frame after its own delays (vchip's `tx`), not after its air time.
"""

import struct
import zlib

import ipflow
import rxe
import rxframe
import txe

MARK_BASE = 0x3F00
SIFS_US = 16
REPLY_US = 300                  # from a management frame of the AP to the station's next one
PLCP_LEN = 6
HT_PREAMBLE_US = {1: 32, 2: 36, 3: 40, 4: 44}     # L-STF/LTF/SIG, HT-SIG, HT-STF, the HT-LTFs
FC_AUTH, FC_ASSOC_REQ, FC_ASSOC_RESP, FC_ACTION = 0x00B0, 0x0000, 0x0010, 0x00D0
FC_QOS_DATA_TODS = 0x0188
FC_RTS, FC_CTS, FC_ACK, FC_BA, FC_BAR = 0x00B4, 0x00C4, 0x00D4, 0x0094, 0x0084
FC_TYPE_DATA, FC_SUBTYPE_QOS = 0x0008, 0x0080
BROADCAST = b"\xff" * 6
DIFS_US = 34
BA_TIMEOUT_US = 10000
SILENCE_US = 50000
CAT_BA, ADDBA_REQ, ADDBA_RESP = 3, 0, 1
# HT capabilities info: LDPC, 40 MHz, SM power save disabled, short GI 20 and
# 40, TX STBC, RX STBC 1
HT_CAP = 0x01EF
AMPDU_PARAMS = 0x03             # 64 KiB; the density in bits 4:2
HTSIG2_AGGREGATION = 0x08


def fcs(mpdu):
    return mpdu + struct.pack("<I", zlib.crc32(mpdu))


def ofdm_plcp(mpdu, rate=0xB):
    """The six PLCP bytes b43 sees for a legacy OFDM frame: rate code (0xB:
    6 Mb/s) and length."""
    return struct.pack("<I", rate | len(mpdu) << 5) + b"\0\0"


def legacy_us(mpdu):
    """A frame's air time at 6 Mb/s: preamble and SIGNAL, then its
    symbols (SERVICE, the bits, the tail)."""
    return 20 + 4 * -(-(16 + 8 * len(mpdu) + 6) // 24)


def ht_mbps(mcs, bw40, sgi):
    per_stream = (52, 108)[bw40] * (0.5, 1, 1.5, 2, 3, 4, 4.5, 5)[mcs & 7] / (4.0 if not sgi else 3.6)
    return per_stream * ((mcs >> 3) + 1)


def ie(eid, body):
    return bytes([eid, len(body)]) + body


class Station:
    def __init__(self, chip, ap, me, ssid, start, log, mcs=15, bw40=True, sgi=True,
                 ppdus=20, members=16, length=1500, gap_us=100, tcp=None, density=5,
                 arp=None, vht=False, loss=None, nss=2):
        self.chip, self.ap, self.me, self.ssid = chip, ap, me, ssid
        self.arp, self.vht, self.nss = arp, vht, nss
        self.loss, self.received = loss, {}
        self.flow = ipflow.TcpFlow(tcp[0], tcp[1], 50000, tcp[2]) if tcp else None
        self.density = density      # the minimum MPDU start spacing it asks for: 2^(d - 3) us, none for 0
        self.peer, self.idle = None, False
        self.silent = None          # the AP's last frame when its silence was noted
        self.ppdu_us = 0
        self.end = 0                # the clock the AP's last frame to us ends on the air
        self.agg_rx = []            # sequence numbers of the AP's A-MPDU members so far
        self.start_mark, self.log = start, log
        self.mcs, self.bw40, self.sgi = mcs, bw40, sgi
        self.ppdus, self.members, self.length, self.gap_us = ppdus, members, length, gap_us
        self.state, self.seq, self.left, self.awaiting = "idle", 0, 0, False
        self.data_seq = 0
        sent = chip.txe.sent
        station = self

        class Watched(list):
            def append(self, item):
                super().append(item)
                station.on_air(*item)

        chip.txe.sent = Watched(sent)
        self.rxe_seen = self.txe_seen = 0
        service = chip.dma_service

        def dma_service():
            station.resume()
            station.watch_silence()
            log = chip.rxe.log
            for clock, text in log[self.rxe_seen:]:
                self.log(f"STA rxe {clock / chip.mhz:.1f} us {text}")
            self.rxe_seen = len(log)
            for clock, text in chip.txe.log[self.txe_seen:]:
                self.log(f"STA txe {clock / chip.mhz:.1f} us {text}")
            self.txe_seen = len(chip.txe.log)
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

    def next_data_seq(self):
        """TID 0's own sequence counter, the one the ADDBA's SSN starts."""
        self.data_seq = (self.data_seq + 1) & 0xFFF
        return self.data_seq << 4

    def mgmt(self, fc, body):
        return fcs(struct.pack("<HH", fc, 0) + self.ap + self.me + self.ap +
                   struct.pack("<H", self.next_seq()) + body)

    def now_us(self):
        return self.chip.clock / self.chip.mhz

    def data(self, da, body):
        """A QoS data frame to the AP, TID 0."""
        return fcs(struct.pack("<HH", FC_QOS_DATA_TODS, 0) + self.ap + self.me + da +
                   struct.pack("<HH", self.next_data_seq(), 0) + body)

    def watch_silence(self):
        """The AP holds frames but has sent nothing for SILENCE_US: the
        PSM's PC, once, as the host reads it after a PSM watchdog
        (B43_MMIO_PSM_DEBUG)."""
        c = self.chip
        if self.state != "data" or not any(c.txe.fifos) or not c.txe.sent:
            return
        last = c.txe.sent[-1][0]
        if self.silent != last and c.clock - last > self.us(SILENCE_US):
            self.silent = last
            self.log(f"STA {c.clock / c.mhz:.1f} us: the AP is silent with frames queued since "
                     f"{last / c.mhz:.1f} us, PSM at {c.m.pc:#06x}")

    def resume(self):
        """Out of segments to send after the last A-MPDU's response: the
        next one once the window lets one out (an ACK of the sink's, the
        flow's retransmission timer). An A-MPDU with no response for
        BA_TIMEOUT_US counts as answered."""
        if self.awaiting and self.flow and self.now_us() - self.ppdu_us > BA_TIMEOUT_US:
            self.awaiting, self.idle = False, True
            self.log("STA no Block Ack to the A-MPDU")
        if self.idle and self.left and self.flow.can_send(self.now_us()):
            self.idle = False
            self.ppdu(self.chip.clock + self.us(DIFS_US + self.gap_us))

    def on_data(self, mpdu):
        """A data frame of the AP to us: ARP and the sink's TCP."""
        fc = mpdu[0] | mpdu[1] << 8
        body = mpdu[26 if fc & FC_SUBTYPE_QOS else 24:]
        pkt = ipflow.parse(body)
        if self.arp and self.state == "arp" and pkt and pkt[0] == "arp":
            src, dst = self.arp
            if pkt[1:] == (ipflow.ARP_REPLY, self.ap, dst, self.me, src):
                self.state = "done"
                self.log("STA matched ARP reply from AP")
            return
        if pkt is None or self.flow is None:
            return
        if pkt[0] == "arp":
            _k, op, sha, spa, _tha, tpa = pkt
            if op == ipflow.ARP_REQUEST and tpa == self.flow.src:
                self.send(self.data(sha, ipflow.arp(ipflow.ARP_REPLY, self.me, self.flow.src,
                                                    sha, spa)), REPLY_US, "ARP reply")
            elif op == ipflow.ARP_REPLY and spa == self.flow.dst and self.state == "arp":
                self.peer = sha
                self.state = "tcp"
                self.send(self.data(self.peer, self.flow.syn(self.now_us())), REPLY_US, "TCP SYN")
            return
        for reply in self.flow.on_segment(pkt, self.now_us()):
            self.send(self.data(self.peer, reply), REPLY_US, "TCP ACK")
        if self.flow.state == "established" and self.state == "tcp":
            self.state = "data"
            self.left = self.ppdus
            self.idle = True
        self.resume()

    def send(self, mpdu, after_us, what, vht=False, group=False):
        """A legacy frame at 6 Mb/s or a VHT80 S-MPDU, after_us from now
        or the end of the AP frame it answers, whichever is later. One to a
        group (a probe request) matches neither the AP nor its BSS."""
        if vht:
            # SU uplink, group 0, partial AID from the BSSID, MCS 0, one stream.
            aid = int.from_bytes(self.ap, "little") >> 39
            plcp = txe.vhtsig(0x200C00006 | aid << 13)
            pre, whole = txe.vht_us(plcp, len(mpdu))
            f = rxe.RxFrame(plcp + mpdu, ofdm=False, ftype=3, eof=True,
                            plcp_us=pre, air_us=whole, subbands=0xF)
            self.log("STA VHT80 S-MPDU MCS 0")
        else:
            f = rxe.RxFrame(ofdm_plcp(mpdu) + mpdu, ra_match=not group, bss_match=not group)
        self.chip.rxe.rx_frame(f, at=max(self.chip.clock, self.end) + self.us(after_us))
        self.log(f"STA {what} {len(mpdu)} bytes")

    def block_ack(self, tid, ssn, end):
        bitmap = sum(1 << ((sn - ssn) & 4095) for sn in self.received.get(tid, ())
                     if (sn - ssn) & 4095 < 64)
        ba = fcs(struct.pack("<HH", FC_BA, 0) + self.ap + self.me +
                 struct.pack("<HHQ", tid << 12 | 4, ssn << 4, bitmap))
        self.log(f"STA compressed BA tid {tid} SSN {ssn} bitmap {bitmap:#018x}")
        self.chip.rxe.rx_frame(rxe.RxFrame(ofdm_plcp(ba) + ba, ra_match=True, bss_match=True,
                                           plcp_us=10, air_us=legacy_us(ba), response=True),
                               at=end + self.us(SIFS_US))

    def vht_receive(self, clock, data):
        """One BA per PPDU, including a one-member retransmission."""
        self.end = clock + self.chip.txe.air(data)[1]
        loss = self.loss
        if loss != "exhaust":
            self.loss = None
        tid = ssn = None
        for i, m in enumerate(txe.vht_members(data)):
            if len(m) < 30 or m[4:16] != self.me + self.ap or m[0] != 0x88:
                return
            sn = int.from_bytes(m[22:24], "little") >> 4
            if tid is None:
                tid, ssn = m[24] & 15, sn
            if tid != m[24] & 15:
                return
            ok = fcs(m[:-4]) == m and not (loss == "partial" and i == 1)
            self.log(f"STA VHT SN {sn} retry {int(bool(m[1] & 8))} received {int(ok)}")
            if ok:
                seen = self.received.setdefault(tid, set())
                if sn not in seen:
                    self.on_data(m[:-4])
                seen.add(sn)
        if ssn is None:
            return
        self.received[tid] = {sn for sn in self.received.get(tid, ()) if (sn - ssn) & 4095 < 64}
        if loss in ("timeout", "exhaust"):
            self.log("STA compressed BA suppressed")
        else:
            self.block_ack(tid, ssn, self.end)

    def on_air(self, clock, fifo, data, wm0):
        if isinstance(data, txe.VhtAggregate):
            self.vht_receive(clock, data)
            return
        if self.chip.rf is not None and not self.chip.rf.sends(data):
            return
        mpdu = data[PLCP_LEN:]
        if len(mpdu) < 10 or mpdu[4:10] != self.me:
            return
        fc = mpdu[0] | mpdu[1] << 8
        # sent holds no FCS. ACK and CTS are ten bytes, without a TA.
        if len(mpdu) < 16 and fc not in (FC_ACK, FC_CTS):
            return
        txe_ = self.chip.txe
        role = txe_.roles[len(txe_.sent) - 1] if len(txe_.roles) == len(txe_.sent) else None
        self.log(f"STA rx fc {fc:#06x} fifo {fifo} {len(mpdu)} bytes, state {self.state}"
                 + (f", A-MPDU member ({role[0]})" if role else ""))
        if role:
            self.member(mpdu, fc, role)
            return
        done = txe_.done_steps(data)
        self.end = clock + done
        if fc == FC_RTS and self.vht and mpdu[10:16] == self.ap:
            # 24 Mb/s RTS on 36/80. Reserve the time left after SIFS and CTS.
            duration = max(0, int.from_bytes(mpdu[2:4], "little") - SIFS_US - 28)
            cts = fcs(struct.pack("<HH", FC_CTS, duration) + self.ap)
            self.chip.rxe.rx_frame(rxe.RxFrame(ofdm_plcp(cts, 9) + cts, ra_match=True, bss_match=True,
                                               plcp_us=10, air_us=28, response=True, subbands=15),
                                   at=clock + done + self.us(SIFS_US))
            return
        if fc == FC_BAR and self.vht:
            if len(mpdu) >= 20 and mpdu[10:16] == self.ap:
                ctl, start = struct.unpack_from("<HH", mpdu, 16)
                self.block_ack(ctl >> 12, start >> 4, self.end)
            return
        if fc == FC_BAR:
            ssn = struct.unpack_from("<H", mpdu, 18)[0]
            ba = fcs(struct.pack("<HH", FC_BA, 0) + mpdu[10:16] + self.me +
                     struct.pack("<HHQ", 0x0004, ssn, (1 << 64) - 1))
            self.chip.rxe.rx_frame(rxe.RxFrame(ofdm_plcp(ba) + ba, ra_match=True, bss_match=True,
                                               plcp_us=10, air_us=legacy_us(ba), response=True),
                                   at=clock + done + self.us(SIFS_US))
            self.log("STA Block Ack to a Block Ack Request")
            return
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
        if fc != FC_RTS and self.aggregated(data):
            seq = struct.unpack_from("<H", mpdu, 22)[0] >> 4
            tid = mpdu[24] & 0xF if fc & FC_SUBTYPE_QOS else 0
            rsp = fcs(struct.pack("<HH", FC_BA, 0) + mpdu[10:16] + self.me +
                      struct.pack("<HHQ", tid << 12 | 0x0004, seq << 4, 1))
        else:
            rsp = fcs(struct.pack("<HH", FC_CTS if fc == FC_RTS else FC_ACK, 0) + mpdu[10:16])
        self.chip.rxe.rx_frame(rxe.RxFrame(ofdm_plcp(rsp) + rsp, ra_match=True, bss_match=True,
                                           plcp_us=10, air_us=legacy_us(rsp), response=True),
                               at=clock + done + self.us(SIFS_US))
        if fc == FC_RTS:
            return
        if fc & 0x000C == FC_TYPE_DATA:
            self.on_data(mpdu)
            return
        body = mpdu[24:]
        if fc == FC_ACTION and body[:2] == bytes([CAT_BA, ADDBA_REQ]):
            token, params, timeout, ssn = struct.unpack_from("<BHHH", body, 2)
            self.log(f"STA ADDBA request of the AP, parameters {params:#06x}, SSN {ssn >> 4}")
            self.send(self.mgmt(FC_ACTION, bytes([CAT_BA, ADDBA_RESP, token]) +
                                struct.pack("<HHH", 0, params, timeout)), REPLY_US, "ADDBA response")
            return
        if fc == FC_AUTH and self.state == "auth":
            self.state = "assoc"
            self.send(self.mgmt(FC_ASSOC_REQ, self.assoc_body()), REPLY_US, "assoc request")
        elif fc == FC_ASSOC_RESP and self.state == "assoc":
            status = struct.unpack_from("<H", body, 2)[0]
            self.log(f"STA associated, status {status}, AID {struct.unpack_from('<H', body, 4)[0] & 0x3FFF}")
            self.associated(status)
        elif fc == FC_ACTION and body[:2] == bytes([CAT_BA, ADDBA_RESP]) and self.state == "addba":
            status, params = struct.unpack_from("<HH", body, 3)
            self.log(f"STA ADDBA response, status {status}, parameters {params:#06x}")
            if self.arp or self.flow:
                self.state = "arp"
                src, dst = self.arp or (self.flow.src, self.flow.dst)
                self.send(self.data(BROADCAST, ipflow.arp(ipflow.ARP_REQUEST, self.me, src, bytes(6), dst)),
                          REPLY_US, "ARP request", vht=self.vht)
                return
            self.state = "data"
            self.left = self.ppdus
            self.ppdu(self.chip.clock + self.us(1000))

    def associated(self, status):
        self.state = "addba"
        self.send(self.mgmt(FC_ACTION, bytes([CAT_BA, ADDBA_REQ, 1]) +
                            struct.pack("<HHH", 64 << 6 | 2, 0, (self.data_seq + 1) << 4)),
                  1000, "ADDBA request")

    def member(self, mpdu, fc, role):
        """An MPDU of the AP's A-MPDU: its sequence number noted, the Block
        Ack SIFS after the last one, for those received."""
        kind, end = role
        self.agg_rx.append(struct.unpack_from("<H", mpdu, 22)[0] >> 4)
        if fc & 0x000C == FC_TYPE_DATA:
            self.on_data(mpdu)
        if kind != "last":
            return
        ssn = self.agg_rx[0]
        bitmap = sum(1 << ((s - ssn) & 0xFFF) for s in self.agg_rx if (s - ssn) & 0xFFF < 64)
        tid = mpdu[24] & 0xF if fc & FC_SUBTYPE_QOS else 0
        ba = fcs(struct.pack("<HH", FC_BA, 0) + mpdu[10:16] + self.me +
                 struct.pack("<HHQ", tid << 12 | 0x0004, ssn << 4, bitmap))
        self.end = end
        self.chip.rxe.rx_frame(rxe.RxFrame(ofdm_plcp(ba) + ba, ra_match=True, bss_match=True,
                                           plcp_us=10, air_us=legacy_us(ba), response=True),
                               at=end + self.us(SIFS_US))
        self.log(f"STA Block Ack to an A-MPDU of {len(self.agg_rx)}, SSN {ssn}")
        self.agg_rx = []

    def aggregated(self, data):
        """An HT PPDU with HT-SIG2's aggregation bit (txe.htsig()'s layout of
        the PLCP): its MPDUs want a Block Ack."""
        ctl = self.chip.txe.phy_ctl()
        return ctl is not None and ctl & txe.PHY_CTL_ENC == txe.ENC_HT and bool(data[3] & HTSIG2_AGGREGATION)

    def assoc_body(self):
        rates = ie(1, bytes([0x82, 0x84, 0x8B, 0x96, 0x0C, 0x12, 0x18, 0x24]))
        ext = ie(50, bytes([0x30, 0x48, 0x60, 0x6C]))
        mcs_set = bytes([0xFF, 0xFF] + [0] * 10 + [0x01, 0, 0, 0])
        ht = ie(45, struct.pack("<HB", HT_CAP, AMPDU_PARAMS | self.density << 2) + mcs_set + bytes(2 + 4 + 1))
        # MPDUs of 11454 bytes, short GI at 80 MHz, A-MPDUs of 1 MiB, MCS 0..9
        # on each stream, Rx and Tx.
        mcs_map = 0xFFFF & ~sum(1 << 2 * n for n in range(self.nss))
        vht = ie(191, struct.pack("<IHHHH", 0x03800022, mcs_map, 0, mcs_map, 0)) if self.vht else b""
        wmm = ie(221, bytes([0x00, 0x50, 0xF2, 0x02, 0x00, 0x01, 0x00]))
        return struct.pack("<HH", 0x0421, 10) + ie(0, self.ssid) + rates + ext + ht + vht + wmm

    def qos_data(self):
        llc = bytes([0xAA, 0xAA, 0x03, 0, 0, 0, 0x08, 0x00])
        payload = (llc + bytes(self.length))[:self.length]
        return fcs(struct.pack("<HH", FC_QOS_DATA_TODS, 0) + self.ap + self.me +
                   bytes.fromhex("020000000099") + struct.pack("<HH", self.next_data_seq(), 0) + payload)

    def ppdu(self, at):
        """The next A-MPDU of the upload."""
        mbps = ht_mbps(self.mcs, self.bw40, self.sgi)
        pre = HT_PREAMBLE_US[(self.mcs >> 3) + 1]
        if self.flow:
            mpdus = []
            while len(mpdus) < self.members:
                seg = self.flow.next_data(at / self.chip.mhz)
                if seg is None:
                    break
                mpdus.append(self.data(self.peer, seg))
            if not mpdus:
                self.idle = True
                return
        else:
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
        self.ppdu_us = at / self.chip.mhz
        self.log(f"STA A-MPDU {self.ppdus - self.left} of {self.ppdus}: {len(mpdus)} x "
                 f"{len(mpdus[0])} bytes at MCS {self.mcs}, {'40' if self.bw40 else '20'} MHz, "
                 f"{mbps:.0f} Mb/s" + (f", {self.flow.acked()} bytes acked" if self.flow else ""))
