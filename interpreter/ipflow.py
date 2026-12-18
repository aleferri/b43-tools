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
"""ARP, IPv4 and TCP as station.py carries them in 802.11 data frames
(RFC 1042 encapsulation): a TCP flow from the station to a sink on the AP's
host, as iperf3's client sends one.

  TcpFlow       the sender: SYN, then MSS-sized segments while the bytes in
                flight stay under the window (the sink's, capped at
                `window`), cumulative ACKs, go-back-N after `rto_us` without
                progress. No congestion control: iperf3 over one hop
                without loss keeps its window open.
"""

import struct

LLC_SNAP = bytes([0xAA, 0xAA, 0x03, 0, 0, 0])
ETH_IP, ETH_ARP = 0x0800, 0x0806
ARP_REQUEST, ARP_REPLY = 1, 2
IP_TCP = 6
TCP_FIN, TCP_SYN, TCP_RST, TCP_PSH, TCP_ACK = 0x01, 0x02, 0x04, 0x08, 0x10
IP_HDR, TCP_HDR = 20, 20


def checksum(data):
    if len(data) % 2:
        data += b"\0"
    s = sum(struct.unpack(f"!{len(data) // 2}H", data))
    while s >> 16:
        s = (s & 0xFFFF) + (s >> 16)
    return ~s & 0xFFFF


def arp(op, sha, spa, tha, tpa):
    """An ARP packet for Ethernet and IPv4, behind its LLC/SNAP header."""
    return LLC_SNAP + struct.pack("!HHHBBH6s4s6s4s", ETH_ARP, 1, ETH_IP, 6, 4, op,
                                  sha, spa, tha, tpa)


def ipv4(src, dst, proto, payload, ident=0):
    head = struct.pack("!BBHHHBBH4s4s", 0x45, 0, IP_HDR + len(payload), ident, 0x4000,
                       64, proto, 0, src, dst)
    head = head[:10] + struct.pack("!H", checksum(head)) + head[12:]
    return LLC_SNAP + struct.pack("!H", ETH_IP) + head + payload


def tcp(src, dst, sport, dport, seq, ack, flags, window, payload=b"", mss=None):
    opts = struct.pack("!BBH", 2, 4, mss) if mss else b""
    off = (TCP_HDR + len(opts)) // 4
    head = struct.pack("!HHIIBBHHH", sport, dport, seq & 0xFFFFFFFF, ack & 0xFFFFFFFF,
                       off << 4, flags, min(window, 0xFFFF), 0, 0) + opts
    pseudo = struct.pack("!4s4sBBH", src, dst, 0, IP_TCP, len(head) + len(payload))
    csum = checksum(pseudo + head + payload)
    return head[:16] + struct.pack("!H", csum) + head[18:] + payload


def parse(body):
    """The packet in a data frame's body: ("arp", op, sha, spa, tha, tpa),
    ("tcp", src, dst, sport, dport, seq, ack, flags, window, length), or
    None for anything else."""
    if body[:6] != LLC_SNAP or len(body) < 8:
        return None
    ethertype = struct.unpack_from("!H", body, 6)[0]
    pkt = body[8:]
    if ethertype == ETH_ARP and len(pkt) >= 28:
        _ht, _pt, _hl, _pl, op, sha, spa, tha, tpa = struct.unpack_from("!HHBBH6s4s6s4s", pkt)
        return ("arp", op, sha, spa, tha, tpa)
    if ethertype != ETH_IP or len(pkt) < IP_HDR or pkt[9] != IP_TCP:
        return None
    ihl = (pkt[0] & 0xF) * 4
    total = struct.unpack_from("!H", pkt, 2)[0]
    src, dst = pkt[12:16], pkt[16:20]
    seg = pkt[ihl:total]
    sport, dport, seq, ack, off, flags, window = struct.unpack_from("!HHIIBBH", seg)
    return ("tcp", src, dst, sport, dport, seq, ack, flags, window, len(seg) - (off >> 4) * 4)


class TcpFlow:
    def __init__(self, src, dst, sport, dport, mss=1448, window=65535, rto_us=200000):
        self.src, self.dst, self.sport, self.dport = src, dst, sport, dport
        self.mss, self.window, self.rto_us = mss, window, rto_us
        self.iss = 0x1000
        self.state = "closed"
        self.una = self.nxt = self.iss
        self.rcv = 0
        self.peer_window = 0
        self.progress_us = 0
        self.ident = 0
        self.sent_bytes = 0

    def packet(self, flags, seq, payload=b"", mss=None):
        self.ident = (self.ident + 1) & 0xFFFF
        seg = tcp(self.src, self.dst, self.sport, self.dport, seq, self.rcv, flags, 65535,
                  payload, mss)
        return ipv4(self.src, self.dst, IP_TCP, seg, self.ident)

    def syn(self, now_us):
        self.state, self.progress_us = "syn-sent", now_us
        self.nxt = self.iss + 1
        return self.packet(TCP_SYN, self.iss, mss=self.mss)

    def acked(self):
        return (self.una - self.iss - 1) & 0xFFFFFFFF

    def on_segment(self, seg, now_us):
        """A segment of the sink to us: the packets to answer it with."""
        _k, _src, _dst, _sport, _dport, seq, ack, flags, window, length = seg
        out = []
        if flags & TCP_RST:
            self.state = "reset"
            return out
        if self.state == "syn-sent" and flags & TCP_SYN and flags & TCP_ACK:
            self.rcv = seq + 1
            self.una, self.peer_window = ack, window
            self.state, self.progress_us = "established", now_us
            out.append(self.packet(TCP_ACK, self.nxt))
            return out
        if flags & TCP_ACK and 0 < (ack - self.una) & 0xFFFFFFFF <= (self.nxt - self.una) & 0xFFFFFFFF:
            self.una, self.progress_us = ack, now_us
        self.peer_window = window
        if length:
            self.rcv = seq + length
            out.append(self.packet(TCP_ACK, self.nxt))
        return out

    def can_send(self, now_us):
        """Whether the window lets a segment out now; after `rto_us` without
        progress the bytes in flight go again (go-back-N)."""
        if self.state != "established":
            return False
        if (self.nxt - self.una) & 0xFFFFFFFF and now_us - self.progress_us > self.rto_us:
            self.nxt, self.progress_us = self.una, now_us
        in_flight = (self.nxt - self.una) & 0xFFFFFFFF
        return in_flight + self.mss <= min(self.window, self.peer_window or self.window)

    def next_data(self, now_us):
        """The next segment the window lets out, or None."""
        if not self.can_send(now_us):
            return None
        pkt = self.packet(TCP_ACK | TCP_PSH, self.nxt, bytes(self.mss))
        self.nxt = (self.nxt + self.mss) & 0xFFFFFFFF
        self.sent_bytes += self.mss
        return pkt
