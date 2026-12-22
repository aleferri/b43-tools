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
"""A WPA2-PSK station on the air of the virtual chip (boardd.py --wps PCAP
--join): wps.py's enrollee, which then joins with the credential it got.

  the exchange over         Deauthentication
  the next beacon           Authentication, open system
  Authentication from AP    Association Request, RSN: CCMP, PSK, the AP's
                            group cipher
  EAPOL-Key 1 and 3         EAPOL-Key 2 and 4, message 3's MIC and nonce
                            checked, the group key unwrapped
  the keys in place         DHCP DISCOVER, REQUEST; an ARP request for the
                            router; `PINGS` ICMP echo requests, CCMP frames

A request without its answer for `RETRY_BEACONS` goes out again. An ARP
request for the station's address gets its reply. The AP's CCMP frames are
decrypted with their MIC checked; those under the group key, TKIP on a
WPA/WPA2 AP, are left. The chip's crypto engine is on (vchip's
enable_crypto()).
"""

import hashlib
import hmac
import struct

import crypto
import ipflow
from station import BROADCAST, FC_AUTH, FC_SUBTYPE_QOS, REPLY_US, fcs, ie
from wps import BEACON_IES, FC_DATA_TODS, NETWORK_KEY, SNAP_EAPOL, Enrollee

FC_DEAUTH = 0x00C0
FC_PROTECTED = 0x4000
EAPOL_KEY, KEY_RSN = 3, 2
INFO_PAIRWISE, INFO_ACK = 0x0008, 0x0080
INFO_MIC, INFO_SECURE, INFO_ENCRYPTED = 0x0100, 0x0200, 0x1000
VERSION_AES = 2                     # HMAC-SHA1-128 and AES Key Wrap
KEY_HEAD = ">BHHQ32s16s8s8s16sH"
MIC_AT = 4 + 77                     # from the EAPOL header on
RSN = bytes.fromhex("000fac")
CAPABILITY = 0x0431
PINGS, RETRY_BEACONS = 4, 10
DHCP_COOKIE = bytes.fromhex("63825363")
DISCOVER, OFFER, REQUEST, ACK = 1, 2, 3, 5
SNAP_IP = bytes.fromhex("aaaa030000000800")


def prf(key, label, data, n):
    """802.11's PRF over HMAC-SHA1."""
    out = b""
    while len(out) < n:
        out += hmac.new(key, label + b"\0" + data + bytes([len(out) // 20]), hashlib.sha1).digest()
    return out[:n]


def psk(key, ssid):
    """The PMK of a credential's network key: 64 hex digits, or a
    passphrase."""
    if len(key) == 64:
        return bytes.fromhex(key.decode())
    return hashlib.pbkdf2_hmac("sha1", key, ssid, 4096, 32)


def element(ies, eid):
    i = 0
    while i + 2 <= len(ies):
        if ies[i] == eid:
            return ies[i + 2:i + 2 + ies[i + 1]]
        i += 2 + ies[i + 1]
    return None


def dotted(ip):
    return ".".join(map(str, ip))


class Client(Enrollee):
    def __init__(self, chip, me, log, pcap, seed=0):
        super().__init__(chip, me, log, pcap, seed)
        chip.enable_crypto()
        self.joining = False
        self.pmk = self.rsn = self.anonce = self.kck = self.kek = self.tk = None
        self.snonce_key = self.rng.randbytes(32)
        self.xid = self.rng.randbytes(4)
        self.pn, self.pings = 0, 0
        self.ip = self.router = self.router_mac = None
        self.again, self.waited = None, 0

    def on_beacon(self, mpdu):
        if self.joining and self.state == "done":
            self.state = "over"
        elif self.joining:
            self.tick()
        elif self.state == "done" and self.credential:
            self.rsn = element(mpdu[BEACON_IES:], 48)
            super().on_beacon(mpdu)
            if self.state == "over":
                self.join()
        else:
            super().on_beacon(mpdu)

    def join(self):
        self.joining, self.state = True, "leave"
        self.pmk = psk(self.credential[NETWORK_KEY], self.ssid)
        self.send(self.mgmt(FC_DEAUTH, struct.pack("<H", 3)), REPLY_US, "deauth")

    def tick(self):
        """A beacon: the join goes on, or a request without an answer."""
        if self.state == "leave":
            self.state = "auth"
            self.send(self.mgmt(FC_AUTH, struct.pack("<HHH", 0, 1, 0)), REPLY_US, "auth")
        elif self.again is not None:
            self.waited += 1
            if self.waited >= RETRY_BEACONS:
                self.ask(self.again)

    def ask(self, request):
        """Send a request, and again until answered()."""
        self.again, self.waited = request, 0
        request()

    def answered(self):
        self.again = None

    def security(self):
        """The RSN element's body: the AP's group cipher, CCMP, PSK."""
        return struct.pack("<H", 1) + self.rsn[2:6] + struct.pack("<H", 1) + RSN + b"\4" + \
            struct.pack("<H", 1) + RSN + b"\2" + bytes(2)

    def assoc_body(self):
        if not self.joining:
            return super().assoc_body()
        return struct.pack("<HH", CAPABILITY, 10) + ie(0, self.ssid) + self.rates() + ie(48, self.security())

    def associated(self, status):
        if not self.joining:
            super().associated(status)
        elif status:
            self.finish(f"association with the key refused, status {status}")
        else:
            self.state = "keys"

    # ---- the 4-way handshake ----
    def key_frame(self, info, replay, nonce, data, what):
        body = struct.pack(KEY_HEAD, KEY_RSN, info | VERSION_AES, 0, replay, nonce,
                           bytes(16), bytes(8), bytes(8), bytes(16), len(data)) + data
        packet = struct.pack(">BBH", 1, EAPOL_KEY, len(body)) + body
        mic = hmac.new(self.kck, packet, hashlib.sha1).digest()[:16]
        self.eapol(EAPOL_KEY, packet[4:MIC_AT] + mic + packet[MIC_AT + 16:], what)

    def on_key(self, packet):
        kind, info, _len, replay, nonce, _iv, _rsc, _rsv, mic, n = struct.unpack_from(KEY_HEAD, packet, 4)
        data = packet[4 + struct.calcsize(KEY_HEAD):][:n]
        if kind != KEY_RSN or not info & INFO_ACK or not info & INFO_PAIRWISE:
            return
        if not info & INFO_MIC:
            self.anonce = nonce
            pair = b"".join(sorted((self.ap, self.me))) + b"".join(sorted((nonce, self.snonce_key)))
            ptk = prf(self.pmk, b"Pairwise key expansion", pair, 48)
            self.kck, self.kek, self.tk = ptk[:16], ptk[16:32], ptk[32:]
            self.key_frame(INFO_PAIRWISE | INFO_MIC, replay, self.snonce_key,
                           ie(48, self.security()), "EAPOL-Key 2 of 4")
            return
        bare = packet[:MIC_AT] + bytes(16) + packet[MIC_AT + 16:]
        if nonce != self.anonce or hmac.new(self.kck, bare, hashlib.sha1).digest()[:16] != mic:
            self.log("WPA EAPOL-Key 3 of 4 with a bad MIC or nonce")
            return
        if info & INFO_ENCRYPTED:
            from cryptography.hazmat.primitives.keywrap import aes_key_unwrap
            data = aes_key_unwrap(self.kek, data)
        at = data.find(RSN + b"\1")
        self.log(f"WPA message 3 good, group key {data[at + 4] & 3}, {data[at - 1] - 6} bytes")
        self.key_frame(INFO_PAIRWISE | INFO_MIC | INFO_SECURE, replay, bytes(32), b"", "EAPOL-Key 4 of 4")
        if self.state == "keys":
            self.state = "dhcp"
            self.ask(lambda: self.dhcp(DISCOVER))

    # ---- data ----
    def protected(self, da, body, what):
        self.pn += 1
        mpdu = struct.pack("<HH", FC_DATA_TODS, 0) + self.ap + self.me + da + \
            struct.pack("<H", self.next_seq()) + body
        self.send(fcs(crypto.ccmp_encrypt(self.tk, mpdu, self.pn)), REPLY_US, what)

    def on_data(self, mpdu):
        if not self.joining:
            super().on_data(mpdu)
            return
        fc = mpdu[0] | mpdu[1] << 8
        hdr = 26 if fc & FC_SUBTYPE_QOS else 24
        if mpdu[22:24] == self.received_seq:
            return
        self.received_seq = mpdu[22:24]
        body = mpdu[hdr:]
        if fc & FC_PROTECTED:
            body = crypto.ccmp_open(self.tk, mpdu, hdr) if self.tk else None
            if body is None:
                self.log("WPA a frame of the AP does not decrypt")
                return
        if body[:8] == SNAP_EAPOL:
            if body[9] == EAPOL_KEY:
                self.on_key(body[8:])
        elif body[:8] == SNAP_IP:
            self.on_ip(body[8:])
        else:
            self.on_arp(body)

    def dhcp(self, kind):
        options = bytes([53, 1, kind])
        if kind == REQUEST:
            options += bytes([50, 4]) + self.ip + bytes([54, 4]) + self.router
        options += bytes([55, 3, 1, 3, 6, 255])
        boot = struct.pack(">BBBB4sHH", 1, 1, 6, 0, self.xid, 0, 0) + bytes(16) + self.me + \
            bytes(10 + 64 + 128) + DHCP_COOKIE + options
        udp = struct.pack(">HHHH", 68, 67, 8 + len(boot), 0) + boot
        self.protected(BROADCAST, ipflow.ipv4(bytes(4), b"\xff" * 4, 17, udp),
                       {DISCOVER: "DHCP DISCOVER", REQUEST: "DHCP REQUEST"}[kind])

    def on_ip(self, packet):
        head = (packet[0] & 15) * 4
        proto, src = packet[9], packet[12:16]
        payload = packet[head:struct.unpack_from(">H", packet, 2)[0]]
        if proto == 17 and payload[2:4] == b"\0\x44":
            self.on_dhcp(payload[8:])
        elif proto == 1 and payload[0] == 0 and self.state == "ping" and src == self.router:
            self.pings += 1
            self.log(f"WPA echo reply {self.pings} from {dotted(src)}, {len(payload) - 8} bytes")
            self.answered()
            if self.pings < PINGS:
                self.ask(self.ping)
            else:
                self.finish(f"{PINGS} echo replies to {dotted(self.ip)}")

    def on_dhcp(self, boot):
        if boot[4:8] != self.xid or boot[236:240] != DHCP_COOKIE:
            return
        options, i = {}, 240
        while i < len(boot) and boot[i] != 255:
            if boot[i] == 0:
                i += 1
                continue
            options[boot[i]] = boot[i + 2:i + 2 + boot[i + 1]]
            i += 2 + boot[i + 1]
        kind = options.get(53, b"\0")[0]
        if kind == OFFER and self.state == "dhcp":
            self.ip, self.router = boot[16:20], options[54]
            self.log(f"WPA DHCP offers {dotted(self.ip)}, server {dotted(self.router)}")
            self.state = "lease"
            self.ask(lambda: self.dhcp(REQUEST))
        elif kind == ACK and self.state == "lease":
            self.router = options.get(3, self.router)[:4]
            self.log(f"WPA DHCP lease of {dotted(self.ip)}, router {dotted(self.router)}")
            self.state = "arp"
            self.ask(lambda: self.protected(BROADCAST, ipflow.arp(
                ipflow.ARP_REQUEST, self.me, self.ip, bytes(6), self.router), "ARP request"))

    def on_arp(self, body):
        pkt = ipflow.parse(body)
        if not pkt or pkt[0] != "arp":
            return
        _k, op, sha, spa, _tha, tpa = pkt
        if op == ipflow.ARP_REQUEST and tpa == self.ip:
            self.protected(sha, ipflow.arp(ipflow.ARP_REPLY, self.me, self.ip, sha, spa), "ARP reply")
        elif op == ipflow.ARP_REPLY and spa == self.router and self.state == "arp":
            self.router_mac = sha
            self.state = "ping"
            self.ask(self.ping)

    def ping(self):
        echo = struct.pack(">BBHHH", 8, 0, 0, 0x5742, self.pings + 1) + bytes(range(56))
        echo = echo[:2] + struct.pack(">H", ipflow.checksum(echo)) + echo[4:]
        self.protected(self.router_mac, ipflow.ipv4(self.ip, self.router, 1, echo), "ICMP echo request")
