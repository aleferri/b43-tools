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
"""An AP on the air of the virtual chip (vchip.py), for a driver that runs a
station on it (boardd.py --ap): station.py the other way round. It follows
what the chip hands to the PHY (txe.py's `sent`) and answers:

  Probe Request             Probe Response, `REPLY_US` later
  Authentication            Authentication, open system, success
  Association Request       Association Response, success, AID 1
  ARP request               ARP reply: every address is the AP's
  data to it                counted, with the gap since the end of the
                            previous frame on the air
  ADDBA Request             ADDBA Response, success, the request's parameters
  A-MPDU                    compressed Block Ack of its MPDUs
  Block Ack Request         compressed Block Ack of the TID's MPDUs so far

and a beacon every `beacon_tu` from the first frame of the chip on. Every
unicast management or data frame to it gets an ACK `SIFS_US` after the TX
engine's end of it, an RTS a CTS. Its frames are legacy OFDM at 6 Mb/s. With
`wmm`, the TXOP limits of BE, BK, VI and VO in 32 us, it announces WMM (the
station then sends QoS data); with `brcm` the Broadcom vendor element whose
flags byte it is (BRF_ABCAP 0x01, the Afterburner capability, ABRQRD 0x02,
FRAMEBURST 0x04).

It is on `channel`, at 5 GHz above 14 (OFDM rates only): where rfcheck.py
follows the chip's tuning, the chip hears it and it hears the chip only
while the chip is tuned there, at 20 MHz or on a 40 MHz channel that has it
as a half, as a driver that scans finds one AP on one channel. With `ht`,
the secondary channel's side (0 none, 1 above, -1 below), it is an HT AP of
two streams: HT capabilities (`ht_cap`, 40 MHz in them with a secondary
channel; A-MPDUs of 64 KiB, MPDUs `density` apart) and HT operation in its
beacons and responses, and WMM, without which no station aggregates. It
logs the HT capabilities of the station's Association Request and each
A-MPDU's PLCP.

With `air` (Channel) the path from the chip to the AP gets worse as the
station's data goes by: an obstacle grows in front of the link, so that the
higher rates lose MPDUs first, and interference takes out an RTS, a run of
an A-MPDU's MPDUs or the AP's Block Ack. What is lost gets no answer, or a
hole in the Block Ack's bitmap.
"""

import math
import random
import struct

import rxe
import txe
from station import (ADDBA_REQ, ADDBA_RESP, AMPDU_PARAMS, CAT_BA, FC_ACK, FC_ACTION,
                     FC_ASSOC_REQ, FC_AUTH, FC_BA, FC_BAR, FC_CTS, FC_RTS, FC_SUBTYPE_QOS,
                     HT_CAP, PLCP_LEN, REPLY_US, SIFS_US, fcs, ie, legacy_us, ofdm_plcp)

FC_ASSOC_RESP, FC_PROBE_REQ, FC_PROBE_RESP, FC_BEACON = 0x0010, 0x0040, 0x0050, 0x0080
FC_DATA_FROMDS = 0x0208
LLC_SNAP = bytes([0xAA, 0xAA, 0x03, 0, 0, 0])
ETH_ARP = 0x0806
TU_US = 1024
CAP = 0x0421                    # ESS, short preamble, short slot
CAP_5GHZ = 0x0001               # ESS
HT_CAP_40MHZ = 0x0002
HT_SECONDARY = {"20": 0, "40+": 1, "40-": -1}   # the secondary channel's side
HT_OP_ANY_WIDTH = 0x04          # HT operation: the STA channel width
EID_HT_CAP, EID_HT_OP = 45, 61
BA_WINDOW = 64
BRCM_OUI = bytes([0x00, 0x10, 0x18])
# WMM's parameter element: each AC's ACI/AIFSN and ECWmin/max, BE, BK, VI, VO
WMM_AC = ((0x03, 0xA4), (0x27, 0xA4), (0x42, 0x43), (0x62, 0x32))
WMM_TXOP = (0, 0, 94, 47)       # in 32 us: VI 3.008 ms, VO 1.504 ms


class Channel:
    """The chip's frames at the AP. `clear` bytes of data arrive untouched;
    over the next `over` bytes the link's `snr` dB lose `fade` dB, and the
    share of PPDUs a burst of interference hits grows to `interference`. An
    MPDU of 1500 bytes arrives half the time at the SNR its rate needs
    (NEED for MCS 0 to 7 at 20 MHz, 3 dB more for a second stream and for
    40 MHz, half a dB for the short guard interval), a legacy frame at 6 dB."""
    NEED = (5.0, 8.0, 10.5, 13.5, 17.0, 21.0, 22.5, 24.0)
    LEGACY_DB, STEEP = 6.0, 1.2

    def __init__(self, snr, fade, interference, clear, over, seed=1):
        self.snr, self.fade, self.interference = snr, fade, interference
        self.clear, self.over, self.offered = clear, over, 0
        self.rng = random.Random(seed)

    def progress(self):
        return min(1.0, max(0.0, (self.offered - self.clear) / self.over))

    def arrives(self, need, nbytes):
        margin = self.snr - self.fade * self.progress() - need
        ok = 1 / (1 + math.exp(-self.STEEP * margin))
        return self.rng.random() < ok ** (nbytes / 1500)

    def legacy(self, nbytes):
        return self.arrives(self.LEGACY_DB, nbytes)

    def ht(self, plcp, nbytes):
        mcs = plcp[0] & 0x7F
        need = self.NEED[mcs % 8] + 3.0 * (mcs // 8) + (3.0 if plcp[0] & txe.HTSIG1_BW40 else 0) + \
            (0.5 if plcp[3] & txe.HTSIG2_SGI else 0)
        return self.arrives(need, nbytes)

    def burst(self, share=1.0):
        return self.rng.random() < self.interference * self.progress() * share


def wmm_params(txop=WMM_TXOP):
    return bytes([0x00, 0x50, 0xF2, 0x02, 0x01, 0x01, 0x80, 0x00]) + \
        b"".join(bytes(ac) + struct.pack("<H", t) for ac, t in zip(WMM_AC, txop))


class AccessPoint:
    def __init__(self, chip, bssid, ssid, channel, log, beacon_tu=100, wmm=None,
                 brcm=None, ht=None, ht_cap=HT_CAP, density=5, air=None):
        self.chip, self.bssid, self.ssid, self.channel = chip, bssid, ssid, channel
        self.log, self.beacon_tu, self.brcm = log, beacon_tu, brcm
        self.wmm = WMM_TXOP if wmm is None and ht is not None else wmm
        self.ht, self.density, self.air = ht, density, air
        self.hit = range(0)         # the members of the A-MPDU on the air a burst takes out
        self.ht_cap = ht_cap | HT_CAP_40MHZ if ht else ht_cap & ~HT_CAP_40MHZ
        self.seq, self.sta, self.next_beacon = 0, None, None
        self.data, self.last_end = 0, None
        self.agg = []               # an A-MPDU's MPDUs so far: (TID, sequence number, bytes)
        self.agg_plcp, self.agg_ok = None, 0   # its first one's PLCP, those that arrived
        self.received = {}          # TID: the sequence numbers received
        sent = chip.txe.sent
        ap = self

        class Watched(list):
            def append(self, item):
                super().append(item)
                ap.on_air(*item)

        chip.txe.sent = Watched(sent)
        service = chip.dma_service

        def dma_service():
            ap.beacons()
            service()

        chip.dma_service = dma_service

    def us(self, n):
        return int(n * self.chip.mhz)

    def next_seq(self):
        self.seq = (self.seq + 1) & 0xFFF
        return self.seq << 4

    def mgmt(self, fc, da, body):
        return fcs(struct.pack("<HH", fc, 0) + da + self.bssid + self.bssid +
                   struct.pack("<H", self.next_seq()) + body)

    @property
    def ghz5(self):
        return self.channel > 14

    @property
    def cap(self):
        return CAP_5GHZ if self.ghz5 else CAP

    def tuned(self):
        """Whether the chip is tuned to the AP's channel."""
        rf = self.chip.rf
        if rf is None or not rf.ready():
            return True
        off = (rf.t.chan & 0xFF) - self.channel
        return rf.t.ghz5 == self.ghz5 and (off == 0 if rf.t.width == 20 else abs(off) == 2)

    def send(self, mpdu, at, what):
        f = rxe.RxFrame(ofdm_plcp(mpdu) + mpdu, ra_match=mpdu[4] & 1 == 0,
                        bss_match=self.sta is not None, heard=self.tuned)
        self.chip.rxe.rx_frame(f, at=at)
        self.log(f"AP {what} {len(mpdu)} bytes")

    def respond(self, mpdu, at):
        """A control frame SIFS after the chip's."""
        self.chip.rxe.rx_frame(rxe.RxFrame(ofdm_plcp(mpdu) + mpdu, ra_match=True, bss_match=True,
                                           plcp_us=10, air_us=legacy_us(mpdu), response=True,
                                           heard=self.tuned),
                               at=at + self.us(SIFS_US))

    def ht_elements(self):
        mcs_set = bytes([0xFF, 0xFF] + [0] * 10 + [0x01, 0, 0, 0])
        cap = ie(EID_HT_CAP, struct.pack("<HB", self.ht_cap, AMPDU_PARAMS | self.density << 2) +
                 mcs_set + bytes(2 + 4 + 1))
        width = {0: 0, 1: 1 | HT_OP_ANY_WIDTH, -1: 3 | HT_OP_ANY_WIDTH}[self.ht]
        return cap + ie(EID_HT_OP, bytes([self.channel, width]) + bytes(2 + 2 + 16))

    def elements(self, ssid=True):
        els = ie(0, self.ssid) if ssid else b""
        if self.ghz5:
            els += ie(1, bytes([0x8C, 0x12, 0x98, 0x24, 0xB0, 0x48, 0x60, 0x6C])) + \
                ie(3, bytes([self.channel]))
        else:
            els += ie(1, bytes([0x82, 0x84, 0x8B, 0x96, 0x0C, 0x12, 0x18, 0x24])) + \
                ie(3, bytes([self.channel])) + ie(42, b"\0") + \
                ie(50, bytes([0x30, 0x48, 0x60, 0x6C]))
        if self.ht is not None:
            els += self.ht_elements()
        if self.wmm is not None:
            els += ie(221, wmm_params(self.wmm))
        if self.brcm is not None:
            els += ie(221, BRCM_OUI + bytes([2, 0, self.brcm, 0, 0, 0]))
        return els

    def fixed(self):
        return struct.pack("<QHH", 0, self.beacon_tu, self.cap)

    def beacons(self):
        """The beacons up to a second ahead of the chip's clock."""
        if self.next_beacon is None:
            return
        horizon = self.chip.clock + self.us(1000000)
        while self.next_beacon < horizon:
            self.send(self.mgmt(FC_BEACON, b"\xff" * 6, self.fixed() + self.elements()),
                      self.next_beacon, "beacon")
            self.next_beacon += self.us(self.beacon_tu * TU_US)

    def on_air(self, clock, fifo, data, wm0):
        if self.chip.rf is not None and not self.chip.rf.sends(data):
            return
        mpdu = data[PLCP_LEN:]
        if len(mpdu) < 10:
            return
        if self.next_beacon is None:
            self.next_beacon = clock + self.us(self.beacon_tu * TU_US)
        if not self.tuned():
            return
        fc = mpdu[0] | mpdu[1] << 8
        sent = self.chip.txe
        role = sent.roles[len(sent.sent) - 1] if len(sent.roles) == len(sent.sent) else None
        if role:
            if mpdu[4:10] == self.bssid and len(mpdu) >= 26:
                self.member(data, mpdu, fc, role)
            return
        end = int(clock + self.chip.txe.done_steps(data))
        if fc == FC_PROBE_REQ:
            ssid = mpdu[26:26 + mpdu[25]] if len(mpdu) > 26 and mpdu[24] == 0 else b""
            if ssid in (b"", self.ssid):
                self.send(self.mgmt(FC_PROBE_RESP, mpdu[10:16], self.fixed() + self.elements()),
                          end + self.us(REPLY_US), "probe response")
            return
        if mpdu[4:10] != self.bssid or len(mpdu) < 16:
            return
        gap = (clock - self.last_end) / self.chip.mhz if self.last_end is not None else None
        self.last_end = end
        rts = fc & 0xFC == FC_RTS
        if fc == FC_BAR and len(mpdu) >= 20:
            ctl, start = struct.unpack_from("<HH", mpdu, 16)
            self.block_ack(ctl >> 12, start >> 4, end, "a Block Ack Request")
            return
        if not rts and self.aggregated(data) and fc & FC_SUBTYPE_QOS and len(mpdu) >= 26:
            self.member(data, mpdu, fc, ("last", end))
            return
        if self.air and self.sta and (self.air.burst(0.5) or not self.air.legacy(len(mpdu))
                                      if rts or fc >> 2 & 3 != 2 else
                                      not self.heard(data, mpdu)):
            self.log(f"AP lost fc {fc:#06x}, {len(mpdu)} bytes")
            return
        self.respond(fcs(struct.pack("<HH", FC_CTS if rts else FC_ACK, 0) + mpdu[10:16]), end)
        if rts:
            return
        body = mpdu[24:]
        if fc == FC_AUTH:
            self.send(self.mgmt(FC_AUTH, mpdu[10:16], struct.pack("<HHH", 0, 2, 0)),
                      end + self.us(REPLY_US), "authentication")
        elif fc == FC_ASSOC_REQ:
            self.sta = mpdu[10:16]
            self.station_ht(body[4:])
            body = struct.pack("<HHH", self.cap, 0, 0xC001) + self.elements(ssid=False)
            self.send(self.mgmt(FC_ASSOC_RESP, self.sta, body),
                      end + self.us(REPLY_US), "association response")
        elif fc == FC_ACTION and body[:2] == bytes([CAT_BA, ADDBA_REQ]) and len(body) >= 9:
            token, params, timeout, ssn = struct.unpack_from("<BHHH", body, 2)
            self.log(f"AP ADDBA request, TID {params >> 2 & 15}, {params >> 6} MPDUs, "
                     f"parameters {params:#06x}, SSN {ssn >> 4}")
            self.send(self.mgmt(FC_ACTION, mpdu[10:16], bytes([CAT_BA, ADDBA_RESP, token]) +
                                struct.pack("<HHH", 0, params, timeout)),
                      end + self.us(REPLY_US), "ADDBA response")
        elif fc >> 2 & 3 == 2:
            self.arp(mpdu, end)
            self.data += 1
            dur = mpdu[2] | mpdu[3] << 8
            self.log(f"AP data {self.data} fc {fc:#06x} {len(mpdu)} bytes, duration {dur}, "
                     f"gap {'-' if gap is None else f'{gap:.1f}'} us, fifo {fifo}")

    def station_ht(self, els):
        """The HT capabilities of the station's Association Request."""
        i = 0
        while i + 2 <= len(els):
            eid, n = els[i], els[i + 1]
            if eid == EID_HT_CAP and n >= 19:
                cap, params = struct.unpack_from("<HB", els, i + 2)
                self.log(f"AP station's HT capabilities {cap:#06x}, A-MPDU parameters "
                         f"{params:#04x}, MCS set {els[i + 5:i + 15].hex()}")
                return
            i += 2 + n
        self.log("AP station without HT capabilities")

    def aggregated(self, data):
        """An HT PPDU with HT-SIG2's aggregation bit (txe.htsig())."""
        ctl = self.chip.txe.phy_ctl()
        return ctl is not None and ctl & txe.PHY_CTL_ENC == txe.ENC_HT and \
            bool(data[3] & txe.HTSIG2_AGGREGATE)

    def heard(self, data, mpdu):
        """Whether a data MPDU of the station arrives (Channel)."""
        self.air.offered += len(mpdu)
        ctl = self.chip.txe.phy_ctl()
        if ctl is not None and ctl & txe.PHY_CTL_ENC == txe.ENC_HT:
            return self.air.ht(self.agg_plcp or data[:PLCP_LEN], len(mpdu))
        return self.air.legacy(len(mpdu))

    def block_ack(self, tid, ssn, end, what):
        seen = self.received.get(tid, ())
        bitmap = sum(1 << ((sn - ssn) & 0xFFF) for sn in seen if (sn - ssn) & 0xFFF < BA_WINDOW)
        self.respond(fcs(struct.pack("<HH", FC_BA, 0) + self.sta + self.bssid +
                         struct.pack("<HHQ", tid << 12 | 0x0004, ssn << 4, bitmap)), end)
        self.log(f"AP Block Ack to {what}, TID {tid}, SSN {ssn}, bitmap {bitmap:#018x}")

    def member(self, data, mpdu, fc, role):
        """An MPDU of the station's A-MPDU: its Block Ack SIFS after the last
        one's end. The first one's PLCP is the A-MPDU's."""
        kind, end = role
        if not self.agg:
            self.agg_plcp, self.agg_ok, self.hit = data[:PLCP_LEN], 0, range(0)
            if self.air and self.air.burst():
                first = self.air.rng.randrange(32)
                self.hit = range(first, first + self.air.rng.randrange(4, 13))
        tid = mpdu[24] & 0xF if fc & FC_SUBTYPE_QOS else 0
        sn = struct.unpack_from("<H", mpdu, 22)[0] >> 4
        ok = not self.air or (self.heard(data, mpdu) and len(self.agg) not in self.hit)
        self.agg.append((tid, sn, len(mpdu)))
        if ok:
            self.agg_ok += 1
            self.received.setdefault(tid, set()).add(sn)
            if fc >> 2 & 3 == 2:
                self.arp(mpdu, end)
                self.data += 1
        if kind != "last":
            return
        p, ssn = self.agg_plcp, self.agg[0][1]
        self.received[tid] = {s for s in self.received.get(tid, ()) if (s - ssn) & 0xFFF < BA_WINDOW}
        self.log(f"AP A-MPDU of {len(self.agg)} MPDUs, {sum(m[2] for m in self.agg)} bytes, "
                 f"SN {ssn}..{self.agg[-1][1]}, MCS {p[0] & 0x7F}, "
                 f"{'40' if p[0] & txe.HTSIG1_BW40 else '20'} MHz, "
                 f"{'short' if p[3] & txe.HTSIG2_SGI else 'long'} GI, HT-SIG length "
                 f"{p[1] | p[2] << 8}" + (f", {self.agg_ok} arrive" if self.air else ""))
        self.last_end = end
        got, self.agg, self.agg_plcp = self.agg_ok, [], None
        if self.air and (not got or self.air.burst(0.25)):
            self.log("AP no Block Ack to the A-MPDU" if not got else "AP Block Ack lost")
            return
        self.block_ack(tid, ssn, end, "the A-MPDU")

    def arp(self, mpdu, end):
        """An ARP request of the station, answered with the AP's address."""
        hdr = 26 if mpdu[0] & 0x80 else 24
        body = mpdu[hdr:]
        if body[:6] != LLC_SNAP or struct.unpack_from(">H", body, 6)[0] != ETH_ARP:
            return
        arp = body[8:]
        if len(arp) < 28 or struct.unpack_from(">H", arp, 6)[0] != 1:
            return
        sha, spa, tpa = arp[8:14], arp[14:18], arp[24:28]
        reply = struct.pack(">HHBBH", 1, 0x0800, 6, 4, 2) + self.bssid + tpa + sha + spa
        frame = fcs(struct.pack("<HH", FC_DATA_FROMDS, 0) + sha + self.bssid + self.bssid +
                    struct.pack("<H", self.next_seq()) + LLC_SNAP +
                    struct.pack(">H", ETH_ARP) + reply)
        self.send(frame, end + self.us(REPLY_US), f"ARP reply, {'.'.join(map(str, tpa))}")
