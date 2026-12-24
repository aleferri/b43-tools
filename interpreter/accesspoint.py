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

and a beacon every `beacon_tu` from the first frame of the chip on. Every
unicast management or data frame to it gets an ACK `SIFS_US` after the TX
engine's end of it, an RTS a CTS. Its frames are legacy OFDM at 6 Mb/s. With
`wmm`, the TXOP limits of BE, BK, VI and VO in 32 us, it announces WMM (the
station then sends QoS data); with `brcm` the Broadcom vendor element whose
flags byte it is (BRF_ABCAP 0x01, the Afterburner capability, ABRQRD 0x02,
FRAMEBURST 0x04).
"""

import struct

import rxe
from station import (FC_ACK, FC_ASSOC_REQ, FC_AUTH, FC_CTS, FC_RTS,
                     PLCP_LEN, REPLY_US, SIFS_US, fcs, ie, ofdm_plcp)

FC_ASSOC_RESP, FC_PROBE_REQ, FC_PROBE_RESP, FC_BEACON = 0x0010, 0x0040, 0x0050, 0x0080
FC_DATA_FROMDS = 0x0208
LLC_SNAP = bytes([0xAA, 0xAA, 0x03, 0, 0, 0])
ETH_ARP = 0x0806
TU_US = 1024
CAP = 0x0421                    # ESS, short preamble, short slot
BRCM_OUI = bytes([0x00, 0x10, 0x18])
# WMM's parameter element: each AC's ACI/AIFSN and ECWmin/max, BE, BK, VI, VO
WMM_AC = ((0x03, 0xA4), (0x27, 0xA4), (0x42, 0x43), (0x62, 0x32))
WMM_TXOP = (0, 0, 94, 47)       # in 32 us: VI 3.008 ms, VO 1.504 ms


def wmm_params(txop=WMM_TXOP):
    return bytes([0x00, 0x50, 0xF2, 0x02, 0x01, 0x01, 0x80, 0x00]) + \
        b"".join(bytes(ac) + struct.pack("<H", t) for ac, t in zip(WMM_AC, txop))


class AccessPoint:
    def __init__(self, chip, bssid, ssid, channel, log, beacon_tu=100, wmm=None,
                 brcm=None):
        self.chip, self.bssid, self.ssid, self.channel = chip, bssid, ssid, channel
        self.log, self.beacon_tu, self.wmm, self.brcm = log, beacon_tu, wmm, brcm
        self.seq, self.sta, self.next_beacon = 0, None, None
        self.data, self.last_end = 0, None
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

    def send(self, mpdu, at, what):
        f = rxe.RxFrame(ofdm_plcp(mpdu) + mpdu, ra_match=mpdu[4] & 1 == 0,
                        bss_match=self.sta is not None)
        self.chip.rxe.rx_frame(f, at=at)
        self.log(f"AP {what} {len(mpdu)} bytes")

    def elements(self, ssid=True):
        rates = ie(1, bytes([0x82, 0x84, 0x8B, 0x96, 0x0C, 0x12, 0x18, 0x24]))
        ext = ie(50, bytes([0x30, 0x48, 0x60, 0x6C]))
        els = (ie(0, self.ssid) if ssid else b"") + rates + ie(3, bytes([self.channel])) + \
            ie(42, b"\0") + ext
        if self.wmm is not None:
            els += ie(221, wmm_params(self.wmm))
        if self.brcm is not None:
            els += ie(221, BRCM_OUI + bytes([2, 0, self.brcm, 0, 0, 0]))
        return els

    def fixed(self):
        return struct.pack("<QHH", 0, self.beacon_tu, CAP)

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
        fc = mpdu[0] | mpdu[1] << 8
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
        rsp = fcs(struct.pack("<HH", FC_CTS if rts else FC_ACK, 0) + mpdu[10:16])
        self.chip.rxe.rx_frame(rxe.RxFrame(ofdm_plcp(rsp) + rsp, ra_match=True, bss_match=True,
                                           plcp_us=10, air_us=34),
                               at=end + self.us(SIFS_US))
        if rts:
            return
        body = mpdu[24:]
        if fc == FC_AUTH:
            self.send(self.mgmt(FC_AUTH, mpdu[10:16], struct.pack("<HHH", 0, 2, 0)),
                      end + self.us(REPLY_US), "authentication")
        elif fc == FC_ASSOC_REQ:
            self.sta = mpdu[10:16]
            body = struct.pack("<HHH", CAP, 0, 0xC001) + self.elements(ssid=False)
            self.send(self.mgmt(FC_ASSOC_RESP, self.sta, body),
                      end + self.us(REPLY_US), "association response")
        elif fc >> 2 & 3 == 2:
            self.arp(mpdu, end)
            self.data += 1
            dur = mpdu[2] | mpdu[3] << 8
            self.log(f"AP data {self.data} fc {fc:#06x} {len(mpdu)} bytes, duration {dur}, "
                     f"gap {'-' if gap is None else f'{gap:.1f}'} us, fifo {fifo}")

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
