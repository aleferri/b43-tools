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
"""A WPS enrollee on the air of the virtual chip (vchip.py), push button
(boardd.py --wps PCAP), for a driver whose AP has a WPS registrar: it waits
for a beacon with an active registrar and takes the AP's credential.

  beacon                    whose WPS element has Selected Registrar and the
                            push button's Device Password ID: Probe Request
  the next beacon           Authentication, open system
  Authentication from AP    Association Request with the WPS element, no RSN
  Association Response      EAPOL-Start
  EAP Identity request      "WFA-SimpleConfig-Enrollee-1-0"
  WSC_Start                 M1
  M2, M4, M6                M3, M5, M7
  M8                        WSC_Done; the credential goes to the log

Each message's Authenticator, the registrar's hashes and the encrypted
settings' Key Wrap Authenticator are checked, a bad one answered with a
WSC_NACK. The enrollee's key pair and nonces come of a seeded generator, so
that a run repeats. Every frame of the AP's and of the enrollee's, the ACKs
too, goes to the capture, from that beacon to the first one without an active
registrar after the exchange, without the FCS and as the TX engine has it: a
beacon's timestamp, the hardware's to fill, reads 0.

The names and numbers are the Wi-Fi Simple Configuration specification's.
"""

import hashlib
import hmac
import random
import struct

from station import BROADCAST, FC_AUTH, FC_SUBTYPE_QOS, PLCP_LEN, REPLY_US, Station, fcs, ie

FC_PROBE_REQ, FC_BEACON, FC_DATA_TODS = 0x0040, 0x0080, 0x0108
BEACON_IES = 36
SNAP_EAPOL = bytes.fromhex("aaaa03000000888e")
WPS_OUI = bytes.fromhex("0050f204")
EAPOL_EAP, EAPOL_START = 0, 1
EAP_REQUEST, EAP_RESPONSE, EAP_FAILURE = 1, 2, 4
EAP_IDENTITY, EAP_EXPANDED = 1, 254
WSC = bytes.fromhex("00372a00000001")       # the WFA's vendor ID, SimpleConfig
OP_START, OP_NACK, OP_MSG, OP_DONE, OP_FRAG_ACK = 1, 3, 4, 5, 6
FLAG_MORE, FLAG_LENGTH = 0x01, 0x02
IDENTITY = b"WFA-SimpleConfig-Enrollee-1-0"
PBC, PBC_PASSWORD = 4, b"00000000"
CONFIG_PUSH_BUTTON = 0x0080

M1, M2, M2D, M3, M4, M5, M6, M7, M8, NACK, DONE = 4, 5, 6, 7, 8, 9, 10, 11, 12, 14, 15
ASSOC_STATE, AUTH_FLAGS, AUTHENTICATOR = 0x1002, 0x1004, 0x1005
CONFIG_METHODS, CONFIG_ERROR, CONN_FLAGS = 0x1008, 0x1009, 0x100D
CREDENTIAL, ENCR_FLAGS, DEVICE_NAME, PASSWORD_ID = 0x100E, 0x1010, 0x1011, 0x1012
E_HASH1, E_HASH2, E_SNONCE1, E_SNONCE2, ENCR_SETTINGS = 0x1014, 0x1015, 0x1016, 0x1017, 0x1018
ENROLLEE_NONCE, KEY_WRAP_AUTH, MAC_ADDRESS, MANUFACTURER = 0x101A, 0x101E, 0x1020, 0x1021
MESSAGE_TYPE, MODEL_NAME, MODEL_NUMBER, NETWORK_KEY = 0x1022, 0x1023, 0x1024, 0x1027
OS_VERSION, PUBLIC_KEY, REGISTRAR_NONCE, REQUEST_TYPE = 0x102D, 0x1032, 0x1039, 0x103A
RF_BANDS, R_HASH1, R_HASH2, R_SNONCE1, R_SNONCE2 = 0x103C, 0x103D, 0x103E, 0x103F, 0x1040
SELECTED_REGISTRAR, SERIAL, WPS_STATE, SSID = 0x1041, 0x1042, 0x1044, 0x1045
UUID_E, VERSION, DEVICE_TYPE = 0x1047, 0x104A, 0x1054
AUTH_TYPE, ENCR_TYPE = 0x1003, 0x100F
CONFIG_ERROR_CRC = 2                        # Decryption CRC Failure
CONFIG_ERROR_AUTH = 18                      # Device Password Auth Failure

# RFC 3526's 1536-bit MODP group, the one of WPS
DH_P = int("FFFFFFFFFFFFFFFFC90FDAA22168C234C4C6628B80DC1CD129024E088A67CC74"
           "020BBEA63B139B22514A08798E3404DDEF9519B3CD3A431B302B0A6DF25F1437"
           "4FE1356D6D51C245E485B576625E7EC6F44C42E9A637ED6B0BFF5CB6F406B7ED"
           "EE386BFB5A899FA5AE9F24117C4B1FE649286651ECE45B3DC2007CB8A163BF05"
           "98DA48361C55D39A69163FA8FD24CF5F83655D23DCA3AD961C62F356208552BB"
           "9ED529077096966D670C354E4ABC9804F1746C08CA237327FFFFFFFFFFFFFFFF", 16)
DH_LEN = 192


def attr(kind, value):
    if isinstance(value, int):
        value = bytes([value])
    return struct.pack(">HH", kind, len(value)) + value


def u16(value):
    return struct.pack(">H", value)


def attrs(data):
    out, i = {}, 0
    while i + 4 <= len(data):
        kind, n = struct.unpack_from(">HH", data, i)
        out[kind] = data[i + 4:i + 4 + n]
        i += 4 + n
    return out


def wps_element(ies):
    """The WPS element's attributes among a frame's elements, or None."""
    i, found = 0, b""
    while i + 2 <= len(ies):
        n = ies[i + 1]
        if ies[i] == 221 and ies[i + 2:i + 6] == WPS_OUI:
            found += ies[i + 6:i + 2 + n]
        i += 2 + n
    return attrs(found) if found else None


def mac256(key, data):
    return hmac.new(key, data, hashlib.sha256).digest()


def kdf(key, label, bits):
    out = b""
    for i in range(1, -(-bits // 256) + 1):
        out += mac256(key, struct.pack(">I", i) + label + struct.pack(">I", bits))
    return out[:bits // 8]


class Settings:
    """Encrypted Settings: AES-128-CBC of the attributes and their Key Wrap
    Authenticator, the IV before it."""

    def __init__(self, auth_key, wrap_key):
        self.auth_key, self.wrap_key = auth_key, wrap_key

    def cipher(self, iv):
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        return Cipher(algorithms.AES(self.wrap_key), modes.CBC(iv))

    def seal(self, plain, iv):
        plain += attr(KEY_WRAP_AUTH, mac256(self.auth_key, plain)[:8])
        pad = 16 - len(plain) % 16
        enc = self.cipher(iv).encryptor()
        return iv + enc.update(plain + bytes([pad]) * pad) + enc.finalize()

    def open(self, sealed):
        """The attributes, or None with a bad authenticator."""
        dec = self.cipher(sealed[:16]).decryptor()
        plain = dec.update(sealed[16:]) + dec.finalize()
        plain = plain[:-plain[-1]]
        if mac256(self.auth_key, plain[:-12])[:8] != plain[-8:]:
            return None
        return attrs(plain)


class Capture:
    """A pcap file of 802.11 frames without FCS, in the order of the air."""

    def __init__(self, path, mhz):
        self.path, self.mhz, self.frames = path, mhz, []

    def add(self, clock, mpdu):
        self.frames.append((clock, mpdu))

    def write(self):
        with open(self.path, "wb") as f:
            f.write(struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 105))
            for clock, mpdu in sorted(self.frames, key=lambda x: x[0]):
                us = int(clock / self.mhz)
                f.write(struct.pack("<IIII", us // 1000000, us % 1000000, len(mpdu), len(mpdu)) + mpdu)


class Enrollee(Station):
    def __init__(self, chip, me, log, pcap, seed=0):
        super().__init__(chip, None, me, None, None, log)
        self.rng = random.Random(seed)
        self.capture = Capture(pcap, chip.mhz)
        self.secret = self.rng.getrandbits(DH_P.bit_length() - 1)
        self.public = pow(2, self.secret, DH_P).to_bytes(DH_LEN, "big")
        self.nonce, self.uuid = self.rng.randbytes(16), self.rng.randbytes(16)
        self.snonce = self.rng.randbytes(16), self.rng.randbytes(16)
        self.registrar_nonce = bytes(16)
        self.last, self.fragments, self.received_seq = b"", b"", None
        self.settings = self.peer_public = self.auth_key = self.credential = None
        self.psk, self.r_hash = (), ()
        start = chip.rxe.start

        def record(clock, frame):
            if self.recording():
                self.capture.add(clock, frame.data[PLCP_LEN:-4])
            start(clock, frame)

        chip.rxe.start = record

    def recording(self):
        return self.state not in ("idle", "over")

    def on_air(self, clock, fifo, data, wm0):
        if self.chip.rf is not None and not self.chip.rf.sends(data):
            return
        mpdu = data[PLCP_LEN:]
        before = self.recording()
        if mpdu[0] | mpdu[1] << 8 == FC_BEACON:
            self.on_beacon(mpdu)
        if before or self.recording():
            self.capture.add(clock, mpdu)
            self.capture.write()
        if self.ap:
            super().on_air(clock, fifo, data, wm0)

    def on_beacon(self, mpdu):
        wps = wps_element(mpdu[BEACON_IES:]) or {}
        active = wps.get(SELECTED_REGISTRAR) == b"\1" and wps.get(PASSWORD_ID) == u16(PBC)
        if self.state == "idle" and active:
            self.ap = mpdu[16:22]
            self.ssid = mpdu[BEACON_IES + 2:BEACON_IES + 2 + mpdu[BEACON_IES + 1]]
            self.log(f"WPS push button at {self.ap.hex(':')} {self.ssid!r}")
            self.state = "probe"
            probe = struct.pack("<HH", FC_PROBE_REQ, 0) + BROADCAST + self.me + BROADCAST + \
                struct.pack("<H", self.next_seq()) + ie(0, b"") + self.rates() + self.element(True)
            self.send(fcs(probe), REPLY_US, "probe request", group=True)
        elif self.state == "probe":
            self.state = "auth"
            self.send(self.mgmt(FC_AUTH, struct.pack("<HHH", 0, 1, 0)), REPLY_US, "auth")
        elif self.state == "done" and not active:
            self.state = "over"

    def rates(self):
        return ie(1, bytes([0x82, 0x84, 0x8B, 0x96, 0x0C, 0x12, 0x18, 0x24])) + \
            ie(50, bytes([0x30, 0x48, 0x60, 0x6C]))

    def element(self, probe):
        body = attr(VERSION, 0x10) + attr(REQUEST_TYPE, 1)
        if probe:
            body += attr(CONFIG_METHODS, u16(CONFIG_PUSH_BUTTON)) + attr(UUID_E, self.uuid) + \
                self.device_type() + attr(RF_BANDS, 1) + attr(ASSOC_STATE, u16(0)) + \
                attr(CONFIG_ERROR, u16(0)) + attr(PASSWORD_ID, u16(PBC))
        return ie(221, WPS_OUI + body)

    def device_type(self):
        """A computer, a PC."""
        return attr(DEVICE_TYPE, bytes.fromhex("00010050f2040001"))

    def assoc_body(self):
        return struct.pack("<HH", 0x0431, 10) + ie(0, self.ssid) + self.rates() + self.element(False)

    def associated(self, status):
        if status:
            self.finish(f"association refused, status {status}")
            return
        self.state = "eap"
        self.eapol(EAPOL_START, b"", "EAPOL-Start")

    def eapol(self, kind, body, what):
        mpdu = struct.pack("<HH", FC_DATA_TODS, 0) + self.ap + self.me + self.ap + \
            struct.pack("<H", self.next_seq()) + SNAP_EAPOL + struct.pack(">BBH", 1, kind, len(body)) + body
        self.send(fcs(mpdu), REPLY_US, what)

    def on_data(self, mpdu):
        """An EAP packet of the AP, once: a retry has its sequence number."""
        fc = mpdu[0] | mpdu[1] << 8
        body = mpdu[26 if fc & FC_SUBTYPE_QOS else 24:]
        seq = mpdu[22:24]
        if body[:8] != SNAP_EAPOL or body[9] != EAPOL_EAP or seq == self.received_seq:
            return
        self.received_seq = seq
        code, ident, length = struct.unpack_from(">BBH", body, 12)
        packet = body[16:12 + length]
        if code == EAP_FAILURE:
            self.finish("EAP-Failure, the exchange's end" if self.credential else "EAP-Failure")
        elif code == EAP_REQUEST and packet[0] == EAP_IDENTITY:
            self.eap(ident, bytes([EAP_IDENTITY]) + IDENTITY, "EAP Identity")
        elif code == EAP_REQUEST and packet[:8] == bytes([EAP_EXPANDED]) + WSC:
            self.on_wsc(ident, packet[8], packet[9], packet[10:])

    def eap(self, ident, packet, what):
        self.eapol(EAPOL_EAP, struct.pack(">BBH", EAP_RESPONSE, ident, 4 + len(packet)) + packet, what)

    def wsc(self, ident, op, body, what):
        self.eap(ident, bytes([EAP_EXPANDED]) + WSC + bytes([op, 0]) + body, what)

    def on_wsc(self, ident, op, flags, body):
        if flags & FLAG_LENGTH:
            body = body[2:]
        self.fragments += body
        if flags & FLAG_MORE:
            self.wsc(ident, OP_FRAG_ACK, b"", "WSC_FRAG_ACK")
            return
        body, self.fragments = self.fragments, b""
        if op == OP_START:
            self.message(ident, M1, self.m1())
            return
        a = attrs(body)
        kind = a.get(MESSAGE_TYPE, b"\0")[0]
        self.log(f"WPS from the registrar: op {op}, message type {kind}, {len(body)} bytes")
        if op == OP_NACK or kind == M2D:
            self.nack(ident, int.from_bytes(a.get(CONFIG_ERROR, b""), "big"))
        elif op == OP_MSG:
            self.on_message(ident, kind, a, body)

    def m1(self):
        return attr(UUID_E, self.uuid) + attr(MAC_ADDRESS, self.me) + \
            attr(ENROLLEE_NONCE, self.nonce) + attr(PUBLIC_KEY, self.public) + \
            attr(AUTH_FLAGS, u16(0x0023)) + attr(ENCR_FLAGS, u16(0x000D)) + \
            attr(CONN_FLAGS, 1) + attr(CONFIG_METHODS, u16(CONFIG_PUSH_BUTTON)) + \
            attr(WPS_STATE, 1) + attr(MANUFACTURER, b"b43-tools") + \
            attr(MODEL_NAME, b"wps.py") + attr(MODEL_NUMBER, b"1") + attr(SERIAL, b"1") + \
            self.device_type() + attr(DEVICE_NAME, b"enrollee") + attr(RF_BANDS, 1) + \
            attr(ASSOC_STATE, u16(0)) + attr(PASSWORD_ID, u16(PBC)) + \
            attr(CONFIG_ERROR, u16(0)) + attr(OS_VERSION, bytes.fromhex("80000000"))

    def message(self, ident, kind, body, received=None):
        """M1, or an answer to `received`: with the registrar's nonce, and
        the Authenticator over both messages."""
        out = attr(VERSION, 0x10) + attr(MESSAGE_TYPE, kind)
        if received is not None:
            out += attr(REGISTRAR_NONCE, self.registrar_nonce)
        out += body
        if received is not None:
            out += attr(AUTHENTICATOR, mac256(self.auth_key, received + out)[:8])
        self.last = out
        self.wsc(ident, OP_MSG, out, {M1: "M1", M3: "M3", M5: "M5", M7: "M7"}[kind])

    def nack(self, ident, error):
        self.log(f"WPS gives up, Configuration Error {error}")
        self.wsc(ident, OP_NACK, self.closing(NACK) + attr(CONFIG_ERROR, u16(error)), "WSC_NACK")

    def closing(self, kind):
        return attr(VERSION, 0x10) + attr(MESSAGE_TYPE, kind) + \
            attr(ENROLLEE_NONCE, self.nonce) + attr(REGISTRAR_NONCE, self.registrar_nonce)

    def derive(self, a):
        self.registrar_nonce, self.peer_public = a[REGISTRAR_NONCE], a[PUBLIC_KEY]
        shared = pow(int.from_bytes(self.peer_public, "big"), self.secret, DH_P)
        kdk = mac256(hashlib.sha256(shared.to_bytes(DH_LEN, "big")).digest(),
                     self.nonce + self.me + self.registrar_nonce)
        keys = kdf(kdk, b"Wi-Fi Easy and Secure Key Derivation", 640)
        self.auth_key = keys[:32]
        self.settings = Settings(self.auth_key, keys[32:48])
        half = len(PBC_PASSWORD) // 2
        self.psk = tuple(mac256(self.auth_key, p)[:16] for p in (PBC_PASSWORD[:half], PBC_PASSWORD[half:]))

    def proof(self, snonce, half):
        return mac256(self.auth_key, snonce + self.psk[half] + self.public + self.peer_public)

    def on_message(self, ident, kind, a, body):
        if kind == M2:
            self.derive(a)
        if self.auth_key is None or mac256(self.auth_key, self.last + body[:-12])[:8] != body[-8:]:
            self.nack(ident, CONFIG_ERROR_CRC)
            return
        inner = {}
        if ENCR_SETTINGS in a:
            inner = self.settings.open(a[ENCR_SETTINGS])
            if inner is None:
                self.nack(ident, CONFIG_ERROR_CRC)
                return
        if kind == M4:
            self.r_hash = a[R_HASH1], a[R_HASH2]
        for half, snonce in enumerate((R_SNONCE1, R_SNONCE2)):
            if snonce in inner and self.proof(inner[snonce], half) != self.r_hash[half]:
                self.nack(ident, CONFIG_ERROR_AUTH)
                return
        if kind == M2:
            self.message(ident, M3, attr(E_HASH1, self.proof(self.snonce[0], 0)) +
                         attr(E_HASH2, self.proof(self.snonce[1], 1)), body)
        elif kind == M4:
            self.message(ident, M5, self.sealed(E_SNONCE1, self.snonce[0]), body)
        elif kind == M6:
            self.message(ident, M7, self.sealed(E_SNONCE2, self.snonce[1]), body)
        elif kind == M8:
            self.credential = attrs(inner[CREDENTIAL])
            c = self.credential
            self.log(f"WPS credential: SSID {c[SSID]!r}, authentication {c[AUTH_TYPE].hex()}, "
                     f"encryption {c[ENCR_TYPE].hex()}, key {c[NETWORK_KEY]!r}")
            self.wsc(ident, OP_DONE, self.closing(DONE), "WSC_Done")

    def sealed(self, kind, snonce):
        return attr(ENCR_SETTINGS, self.settings.seal(attr(kind, snonce), self.rng.randbytes(16)))

    def finish(self, why):
        self.log(f"WPS over: {why}")
        self.state = "done"
