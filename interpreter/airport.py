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
"""The virtual chip (vchip.py) on Revèrbd's air (reverbd's air.py), where
accesspoint.py and station.py give it a peer of their own: what the chip
hands to its PHY goes on the air, what the air brings reaches its receive
engine, and the chip runs in the stretches the air lets it
(boardd.py --air SOCKET --node NAME; the protocol is air.py's). The air's
time is the chip's since the port was attached.

A stretch ends at the host's time, a lookahead past the earliest time the
chip could transmit, at the air's next barrier, or where the air's go
says. No host access comes within a stretch, so a chip whose PSM does not
run cannot transmit before the host's time, and one that is idle (vchip's
quiet: no change since its last cycle, no TX condition on its way, its TX
engine not busy) not before its next event (next_event_clock(): the TBTT,
a timer, the nap's end, the receive engine's next frame); a frame the air
brings wakes it, which the air allows for. Else that time is now: a busy
ucode still leaves its loop on timers next_event_clock() does not give
(the retries of an unacknowledged frame, after their backoff).

The receive engine also needs what the address match tells the ucode.
Before corerev 40 that is COND_RX_RAMATCH and COND_RX_BSSMATCH, which here
come from the table the driver fills through 0x420 and 0x422 (brcmsmac's
rcm_ctl and rcm_mat_data, b43's MACFILTER_CONTROL and _DATA): the control
word selects a 16-bit word, its bit 5 steps it after each data write; words
0..2 the station's address, 3..5 the BSSID, as b43_macfilter_set() writes
them. A reading of the drivers, not of the hardware. From corerev 40 the
receive engine looks the frame up in the AMT itself (rxe.py).

The board also carries the guest's commands from the air (Mailbox): the
air posts them at its barriers, the guest's agent (Revèrbd's agent.c) polls
for them through BAR0 and answers there, every access at the guest's
virtual time, so that they reach the guest at the same point in every run.

An HT A-MPDU reaches the receive engine as its MPDUs, from its delimiters,
each with the PPDU's fate. The air has decided when a frame comes: the
receive engine defers none of them (RxFrame.response) while the chip
transmits.

What reaches the PHY from a FIFO or template RAM has no FCS, which the PLCP
counts (b43 and wl never write one): the TX engine's psdu() appends it,
where sent does not hold the PSDU whole (corerev 65's A-MPDUs). A frame
goes on the air when the TX engine launches it (txe.py's on_air()), as it
is then; its MPDU is final only once its preamble is out and it streams
(`sent`), the template modifications applied, and goes to the air again.
"""

import socket

import rxe
import txe

MBOX_SEQ, MBOX_DATA, MBOX_ACK, MBOX_DONE, MBOX_OUT = 0x3F40, 0x3F44, 0x3F48, 0x3F4C, 0x3F50
# The air's encodings (B43_TXH_PHY_ENC, rev 40's PHY control) as the frame
# formats the RXE gives the ucode (rxe.RxFrame.ftype): HT 2, VHT 3, not
# OFDM's bit (RxFrame.ofdm), as station.py's; OFDM and CCK by that bit
ENC_FTYPE = {"2": 2, "3": 3}
ENC_HT, HTSIG2_AGGREGATE, AMPDU_DELIM_SIG = 2, 0x08, 0x4E
RCM_CTL, RCM_DATA = 0x420, 0x422
RCM_INC, RCM_INDEX = 0x0020, 0x001F
PLCP_LEN = 6


def bssid_of(mpdu):
    fc = mpdu[0] | mpdu[1] << 8
    if fc >> 2 & 3 == 1 or len(mpdu) < 22:
        return None
    ds = fc >> 8 & 3
    return {0: mpdu[16:22], 1: mpdu[4:10], 2: mpdu[10:16]}.get(ds)


class Mailbox:
    """The guest's commands, in BAR0's ChipCommon window past init.c's step
    marks (0x3F00-0x3F3F), where a capture has no access and the driver's
    window register does not reach:

      0x3F40 read   the number of the oldest command not taken, 0 for none;
                    the next reads of 0x3F44 start at its first byte
      0x3F44 read   four more bytes of it, NUL past its end
      0x3F48 write  that number: the guest took it
      0x3F4C write  number << 8 | exit status: it finished
      0x3F50 write  four bytes of what it printed, a line at each newline

    None of it reaches the capture's replay."""

    def __init__(self, port):
        self.port = port
        self.queue = []                 # (number, bytes) not taken
        self.at = 0
        self.out = b""

    def post(self, number, text):
        self.queue.append((number, text))

    def read(self, off):
        if off == MBOX_SEQ:
            self.at = 0
            return self.queue[0][0] if self.queue else 0
        text = self.queue[0][1] if self.queue else b""
        word = text[self.at:self.at + 4].ljust(4, b"\0")
        self.at += 4
        return int.from_bytes(word, "little")

    def write(self, off, val):
        if off == MBOX_ACK:
            if self.queue and self.queue[0][0] == val:
                self.queue.pop(0)
                self.port.guest(val, "taken", "-")
        elif off == MBOX_DONE:
            self.port.guest(val >> 8, "done", str(val & 0xFF))
        elif off == MBOX_OUT:
            self.out += val.to_bytes(4, "little").split(b"\0")[0]
            while b"\n" in self.out:
                line, self.out = self.out.split(b"\n", 1)
                self.port.guest(0, "out", line.hex() or "-")

    def attach(self, board):
        read, write = board.mmio_read, board.mmio_write
        regs = (MBOX_SEQ, MBOX_DATA, MBOX_ACK, MBOX_DONE, MBOX_OUT)

        def mmio_read(off, bits):
            return self.read(off) if off in regs else read(off, bits)

        def mmio_write(off, val, bits):
            if off in regs:
                self.write(off, val)
            else:
                write(off, val, bits)

        board.mmio_read, board.mmio_write = mmio_read, mmio_write


class AirPort:
    def __init__(self, chip, path, name, log, board=None):
        self.chip, self.log = chip, log
        self.epoch = chip.clock
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.connect(path)
        self.rx, self.tx = self.sock.makefile("r"), self.sock.makefile("w")
        self.send(f"H {name}")
        reply = self.rx.readline().split()
        if not reply or reply[0] != "L":
            raise SystemExit(f"airport: bad reply to hello: {reply!r}")
        self.lookahead, self.barrier = int(reply[1]), self.barrier_of(reply[3])
        self.pending = {}
        self.mailbox = Mailbox(self)
        if board is not None:
            self.mailbox.attach(board)
        self.rcm, self.rcm_index, self.rcm_inc = [0] * (RCM_INDEX + 1), 0, False
        self.launched = {}
        port = self
        sent, on_air = chip.txe.sent, chip.txe.on_air

        class Watched(list):
            def append(self, item):
                super().append(item)
                port.streamed(*item)

        def launch(fifo, chunk):
            streams = len(chip.txe.streams)
            on_air(fifo, chunk)
            if len(chip.txe.streams) > streams:
                _at, start, fifo, chunk, _role = chip.txe.streams[-1]
                data = chip.txe.modified(chunk)
                port.launched[(start, fifo)] = data if port.heard(data) else None
                if port.launched[(start, fifo)] is not None:
                    port.report(start, data, final=False)

        chip.txe.sent = Watched(sent)
        chip.txe.on_air = launch
        self.rxe_seen = 0
        self.advance = chip.advance
        chip.advance = self.stepped
        if chip.hw.corerev < 40:
            write = chip.mmio_write

            def mmio_write(off, val, bits):
                port.snoop(off, val)
                return write(off, val, bits)

            chip.mmio_write = mmio_write

    @staticmethod
    def barrier_of(text):
        return None if text == "-" else int(text)

    def send(self, line):
        self.tx.write(line + "\n")
        self.tx.flush()

    def ns(self, clock):
        return round((clock - self.epoch) * 1000 / self.chip.mhz)

    def clock(self, ns):
        return self.epoch + int(ns * self.chip.mhz / 1000)

    def silent_until(self, target):
        """The clock before which the chip cannot transmit, if it hears
        nothing, up to target."""
        c = self.chip
        if not c.running:
            return target
        if c.quiet and not c.pending and not c.txe.busy():
            due = c.next_event_clock()
            return target if due is None else max(c.clock, min(target, int(due)))
        return c.clock

    def stepped(self, us):
        c = self.chip
        target = c.clock + int(us * c.mhz)
        while c.clock < target:
            now, e = self.ns(c.clock), self.ns(self.silent_until(target))
            stop = min(self.ns(target), e + self.lookahead)
            if self.barrier is not None and self.barrier > now:
                stop = min(stop, self.barrier)
            self.send(f"A {now} {stop} {e}")
            stop = min(stop, self.go())
            end = min(target, self.clock(stop))
            self.advance((end - c.clock) / c.mhz + 1e-9)
            self.rxe_events()
        if us <= 0:
            self.advance(us)

    def go(self):
        """The air's lines up to the go; the stop it gives, if shorter."""
        for line in self.rx:
            req = line.split()
            if req[0] == "D":
                self.deliver(int(req[1]), int(req[2]), float(req[3]), req[4], float(req[5]),
                             float(req[6]), bytes.fromhex(req[7]))
            elif req[0] == "U":
                f = self.pending[int(req[1])]
                f.data, f.behind = bytes.fromhex(req[2]), ()
                f.ra_match, f.bss_match = self.match(f.data[PLCP_LEN:])
                self.split(f)
            elif req[0] == "C":
                f = self.pending.pop(int(req[1]))
                f.fcs_ok = req[2] == "ok"
                f.behind_ok = (f.fcs_ok,) * len(f.behind)
            elif req[0] == "K":
                self.mailbox.post(int(req[1]), bytes.fromhex(req[2]))
            elif req[0] == "G":
                self.barrier = self.barrier_of(req[1])
                return int(req[2]) if len(req) > 2 else float("inf")
            elif req[0] == "E":
                raise SystemExit("airport: the air ended the run")
        raise SystemExit("airport: the air is gone")

    def rxe_events(self):
        """The receive engine's events since the last stretch, to the log."""
        events = self.chip.rxe.log
        for clock, text in events[self.rxe_seen:]:
            self.log(f"RXE {self.ns(clock)} ns {text}")
        self.rxe_seen = len(events)

    def guest(self, number, kind, arg):
        self.send(f"O {self.ns(self.chip.clock)} {number} {kind} {arg}")

    def deliver(self, fid, at, dbm, enc, plcp_us, air_us, data):
        ra, bss = self.match(data[PLCP_LEN:])
        f = rxe.RxFrame(data, ofdm=enc not in ("0", *ENC_FTYPE), ftype=ENC_FTYPE.get(enc),
                        ra_match=ra, bss_match=bss, plcp_us=plcp_us or 20.0, air_us=air_us,
                        dbm=dbm, response=True)
        self.split(f)
        self.pending[fid] = f
        self.chip.rxe.rx_frame(f, at=self.clock(at))
        self.log(f"AIR rx {fid} at {at} ns, {len(data) - PLCP_LEN} bytes, {dbm:g} dBm {enc} "
                 f"{plcp_us:g} {air_us:g} {data.hex()}")

    @staticmethod
    def split(f):
        """Split an HT aggregate or a delimited VHT PSDU into MPDUs. The
        first after the PLCP, the others behind it (rxe.py), the first's air
        time its share of the PSDU's; a single VHT member uses its delimiter EOF."""
        if f.ftype != 3 and not (f.ftype == ENC_HT and len(f.data) > PLCP_LEN and f.data[3] & HTSIG2_AGGREGATE):
            return
        psdu, mpdus, i = f.data[PLCP_LEN:], [], 0
        while i + 4 <= len(psdu) and psdu[i + 3] == AMPDU_DELIM_SIG:
            n = psdu[i] >> 4 | psdu[i + 1] << 4 | (psdu[i] >> 2 & 3) << 12
            if n:
                mpdus.append(psdu[i + 4:i + 4 + n])
            i += 4 + -(-n // 4) * 4
        if not mpdus:
            return
        if f.air_us is not None:
            f.air_us = f.plcp_us + (f.air_us - f.plcp_us) * (4 + len(mpdus[0])) / len(psdu)
        f.data, f.behind = f.data[:PLCP_LEN] + mpdus[0], tuple(mpdus[1:])
        if not f.behind:
            f.eof = f.ftype == 3 and bool(psdu[0] & 1)

    def match(self, mpdu):
        if self.chip.hw.corerev >= 40 or len(mpdu) < 10:
            return False, False
        words = self.rcm
        me = b"".join(w.to_bytes(2, "little") for w in words[0:3])
        bssid = b"".join(w.to_bytes(2, "little") for w in words[3:6])
        return mpdu[4:10] == me, bssid_of(mpdu) == bssid

    def snoop(self, off, val):
        if off == RCM_CTL:
            self.rcm_index, self.rcm_inc = val & RCM_INDEX, bool(val & RCM_INC)
        elif off == RCM_DATA:
            self.rcm[self.rcm_index] = val & 0xFFFF
            if self.rcm_inc:
                self.rcm_index = (self.rcm_index + 1) & RCM_INDEX

    def heard(self, data):
        """Whether a peer on the channel hears it (rfcheck.py)."""
        rf = self.chip.rf
        return rf is None or isinstance(data, txe.VhtAggregate) or rf.sends(data)

    def streamed(self, clock, fifo, data, wm0):
        if (clock, fifo) not in self.launched:
            if self.heard(data):
                self.report(clock, data)
            return
        early = self.launched.pop((clock, fifo))
        if early is None:
            return
        self.send(f"U {self.ns(clock)} "
                  f"{'=' if early == data else self.chip.txe.psdu(data).hex()}")

    def report(self, clock, data, final=True):
        c = self.chip
        phy = c.txe.formats[-1] if isinstance(data, txe.VhtAggregate) else c.txe.phy_ctl()
        end = clock + c.txe.air(data)[1]
        self.send(f"X {self.ns(clock)} {self.ns(end)} {'-' if phy is None else f'{phy:x}'} "
                  f"{int(final)} {c.txe.psdu(data).hex()}")
