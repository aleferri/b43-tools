# SPDX-License-Identifier: GPL-2.0-only
"""Exercise the experimental R6200 serializer without wl or a guest."""
import struct
import unittest
import zlib

import airport
import core
import rxe
import station
import txe
import vchip

AP = bytes.fromhex("020000436001")
STA = bytes.fromhex("020000000002")


def control(body):
    return bytes(6) + body + struct.pack("<I", zlib.crc32(body))


def ba(ssn, bitmap, tid=3, ra=AP, ta=STA):
    return control(b"\x94\0\0\0" + ra + ta + struct.pack("<HHQ", tid << 12 | 4, ssn << 4, bitmap))


def frame(sn, epoch=0, tid=3):
    m = b"\x88\x02\0\0" + STA + AP + AP + struct.pack("<HH", sn << 4, tid) + bytes(33)
    h = bytearray(txe.AC_TXH_LEN)
    h[2], h[6] = epoch, txe.AC_MAC_AMPDU
    struct.pack_into("<HHH", h, 14, len(m) + 4, 0x321, sn << 4)
    h[24:26] = bytes.fromhex("c781")
    h[30:36] = bytes.fromhex("f60780900200")
    return bytes(h) + m


def start(rev, frames, limit=64):
    c = vchip.Chip([], core.for_corerev(rev), tx=(20, 10, 30), mhz=8, d11_ac=True)
    t = c.txe
    t.vht_offload = True
    c.m.shm[0xa0 // 2] = 0xe02a
    c.m.spr[txe.SPR_AQM_AGGPARAMS] = 63 << 6 | limit - 1
    for f in frames:
        t.tx_frame(1, f)
    t.service(txe.SPR_TXE40_FIFO, txe.BMC_AGGREGATE | 1)
    t.protected(1)
    return c, t


def advance(t):
    t.chip.clock = t.deadline
    t.tick()


def cts(t):
    t.chip.clock = t.exchange.end + 1
    t.response(control(b"\xc4\0\0\0" + AP))
    advance(t)


class VhtTest(unittest.TestCase):
    def test_selective_wrap_and_airport(self):
        for rev in (40, 42):
            c, t = start(rev, [frame(sn) for sn in (4095, 0, 2)])
            cts(t)
            wire = t.sent[-1][2]
            members = list(txe.vht_members(wire))
            self.assertEqual(len(members), 3)
            self.assertEqual(len(wire) - 6, c.m.spr[txe.SPR_AQM_AGGLEN])
            f = rxe.RxFrame(wire, ftype=3)
            airport.AirPort.split(f)
            self.assertEqual([f.data[6:], *f.behind], members)
            c.clock = t.exchange.end
            t.response(ba(4095, 9))
            advance(t)
            retry, = txe.vht_members(t.sent[-1][2])
            self.assertEqual(retry[:-4], members[1][:1] + b"\x0a" + members[1][2:-4])
            self.assertEqual(zlib.crc32(retry[:-4]), int.from_bytes(retry[-4:], "little"))
            self.assertFalse(t.sent[-1][2][6] & 1)
            c.clock = t.exchange.end
            t.response(ba(0, 1))
            advance(t)
            self.assertEqual(t.status[-1].words[:7], (0x3218303, 4095, 0x304, 0, 1, 11, 0))
            self.assertFalse(t.fifos[1])

    def test_no_cts(self):
        for rev in (40, 42):
            c, t = start(rev, [frame(2)])
            t.response(control(b"\xc4\0\0\0" + AP))  # too early
            c.clock = t.exchange.end
            t.response(control(b"\xc4\0\0\0" + STA))
            advance(t)
            self.assertFalse(t.sent or t.status)
            self.assertEqual(len(t.fifos[1]), 1)

    def test_invalid_ba_and_timeout(self):
        for rev in (40, 42):
            c, t = start(rev, [frame(1), frame(2)])
            cts(t)
            t.response(ba(1, 3))  # before TX end
            c.clock = t.exchange.end
            for bad in (ba(1, 3, 0), ba(1, 3, ra=STA), ba(1, 3, ta=AP),
                        ba(64, 3), ba(1, 3)[:-1], ba(1, 3)[:-4] + bytes(4)):
                t.response(bad)
                self.assertEqual(t.exchange.state, "ba")
            for _ in range(6):
                advance(t)
            self.assertEqual(len(t.sent), 3)
            self.assertEqual(t.status[-1].words[:7], (0x3210203, 1, 6, 0, 1, 0, 0))
            self.assertFalse(t.fifos[1])

    def test_boundaries(self):
        for rev in (40, 42):
            _, t = start(rev, [frame(1), frame(2, 2)])
            self.assertEqual(t.agg_mpdus, 1)
            _, t = start(rev, [frame(1), frame(2)], 1)
            self.assertEqual(t.agg_mpdus, 1)
            for other in (frame(2, tid=4), frame(65), frame(1)):
                _, t = start(rev, [frame(1), other])
                self.assertIsNone(t.exchange)
            _, t = start(rev, [frame(0), frame(63)])
            cts(t)
            t.chip.clock = t.exchange.end
            t.response(ba(0, (1 << 63) | 1))
            advance(t)
            self.assertEqual(t.status[-1].words[5:7], (1, 1 << 31))

    def test_one_contention(self):
        """Neither a frame queued nor an MPDU's end starts a contention with
        TXE0_CTL bit 0 set."""
        c, t = start(42, [frame(1), frame(2)])
        c.pending.clear()
        c.m.spr[txe.SPR_TXE0_CTL] = 0x481D
        t.tx_frame(1, frame(3))
        c.tx_rearm()
        self.assertFalse(c.pending)
        t.due(vchip.COND_TX_NOW)
        self.assertEqual(c.m.spr[txe.SPR_TXE0_CTL], 0x481C)

    def test_ready_and_offered_again(self):
        """AQMFifoReady holds until Consume; a hand-over not sent and one with
        no response are handed over again."""
        _, t = start(42, [frame(1), frame(2)])
        spr = t.chip.m.spr
        self.assertEqual(spr[txe.SPR_TXE40_FIFO_RDY], 2)
        t.service(txe.SPR_TXE40_FIFO, txe.BMC_AGGREGATE | 1)
        self.assertEqual((t.agg_mpdus, t.fetched[1]), (2, 2))
        t.mpdus_sent = 2
        t.no_response()
        self.assertEqual(t.next_frame(1), 0)
        t.service(txe.SPR_TXE40_FIFO, txe.BMC_AGGREGATE | 1)
        self.assertEqual((t.agg_mpdus, t.fetched[1]), (2, 2))
        for i in range(4):
            spr[txe.SPR_AQM_RCVDBA + i] = 0xFFFF
        t.service(txe.SPR_TXE40_FIFO, txe.BMC_GO | txe.BMC_CONSUME | 1)
        self.assertEqual((t.fifos[1], spr[txe.SPR_TXE40_FIFO_RDY]), ([], 0))

    def test_read_for_the_phy(self):
        """The read before a send leaves the header's copy in shared memory."""
        c, t = start(42, [frame(1)])
        c.m.shm[0x674:0x676] = [0x1234, 0x5678]
        t.copy(1, 124, 4, 0xCE8, txe.TXE40_GO | txe.TXE40_FROM_OFFSET | txe.TXE40_SENDING)
        self.assertEqual(list(c.m.shm[0x674:0x676]), [0x1234, 0x5678])
        t.copy(1, 124, 4, 0xCE8, txe.TXE40_GO | txe.TXE40_FROM_OFFSET)
        self.assertEqual(c.m.shm[0x674], 0x0288)

    def test_txop(self):
        """Condition 0x28 and what is left in SPR 0x115 until the limit runs out."""
        c, t = start(42, [frame(1)])
        t.service(txe.SPR_TXOP40, 100)
        self.assertEqual(t.next_clock(), c.clock + 100 * c.mhz)
        c.clock += 40 * c.mhz
        self.assertIn(txe.COND_TXOP40, t.held())
        self.assertEqual(c.m.spr[txe.SPR_TXOP40], 60)
        c.clock += 60 * c.mhz
        t.tick()
        self.assertIsNone(t.txop_end())
        self.assertNotIn(txe.COND_TXOP40, t.held())
        self.assertEqual(c.m.spr[txe.SPR_TXOP40], 0)

    def test_airtime(self):
        """N_DBPS of 802.11ac's rate tables, short GI symbols to 4 us."""
        def sig(bw, nss, mcs, sgi=0):
            return txe.vhtsig(bw | 63 << 4 | nss - 1 << 10 | sgi << 24 | mcs << 28)
        for bw, nss, mcs, bits in ((2, 2, 9, 3120), (2, 3, 9, 4680), (1, 2, 9, 1440), (0, 1, 0, 26),
                                   (0, 1, 8, 312), (0, 3, 9, 1040)):
            pre, whole = txe.vht_us(sig(bw, nss, mcs), 1000)
            self.assertEqual((pre, whole), (36 + 4 * txe.HT_LTFS[nss], pre + 4 * -(-8054 // bits)))
        self.assertIsNone(txe.vht_us(sig(0, 1, 9), 1000))
        self.assertEqual(txe.vht_us(sig(2, 2, 9, 1), 4000), (44, 44 + 4 * 10))

    def test_mpdu_by_mpdu(self):
        """A send per MPDU, no RTS: one PPDU, the MPDUs' ends on the air."""
        c, t = start(42, [frame(1), frame(2)])
        t.exchange = t.deadline = None
        spr = c.m.spr
        signal = int.from_bytes(frame(1)[30:36], "little")
        spr.update({txe.SPR_TXE0_PHY_CTL: 0x0147, txe.SPR_TXE40_SEND: txe.TXE40_SEND_FRAME,
                    txe.SPR_TXE40_SIG_LO: signal & 0xFFFF, txe.SPR_TXE40_SIG_HI: signal >> 16 & 0xFFFF,
                    txe.SPR_TXE40_SIG_EXT: signal >> 32})
        c.pending.clear()
        for _ in range(3):
            t.launch(b"", True)
        (at, fifo, wire, _wm0), = t.sent
        self.assertEqual((fifo, len(list(txe.vht_members(wire)))), (1, 2))
        done = [steps for steps, sel in c.pending if sel == txe.COND_TX_DONE]
        self.assertEqual(len(done), 2)
        self.assertEqual(done[1] - c.steps, at + t.air(wire)[1] + c.tx[2] - c.clock)
        self.assertLessEqual(done[0], done[1])

    def test_contention(self):
        """A SIFS after the response inside a burst (an open TXOP), else the
        slots of SPR_IFS_BKOFFDELAY besides: a new access after a received
        frame or the chip's own response / beacon when no TXOP is open."""
        c, t = start(42, [frame(1), frame(2)])
        c.clock = c.rxe.ended = 1000
        c.m.spr[txe.SPR_IFS_BKOFFDELAY] = 7
        c.m.spr[txe.SPR_TXE0_CTL] = 0x4001
        self.assertEqual(t.contention(20), c.sifs_us() * c.mhz)
        c.rxe.ended_response = True
        self.assertEqual(t.contention(20), (c.sifs_us() + 7 * 9) * c.mhz)
        t.txop_until = c.clock + 1000
        self.assertEqual(t.contention(20), c.sifs_us() * c.mhz)
        t.txop_until = None
        c.rxe.ended_response = None
        c.m.spr[txe.SPR_TXE0_CTL] = 0x481D
        self.assertEqual(t.contention(20), (c.sifs_us() + 7 * 9) * c.mhz)
        t.mpdus_sent = t.agg_mpdus
        self.assertEqual(t.contention(20), 20)

    def test_awake_with_a_queue(self):
        c, t = start(42, [frame(1)])
        self.assertFalse(t.keeps_awake())       # handed over
        t.fetched[1] = 0
        self.assertTrue(t.keeps_awake())
        c.m.spr[txe.SPR_TXE0_CTL] = 0x481D
        self.assertFalse(t.keeps_awake())

    def test_station_streams(self):
        for nss, mcs_map in ((1, 0xFFFE), (2, 0xFFFA), (3, 0xFFEA)):
            c, _ = start(42, [])
            s = station.Station(c, AP, STA, b"b43", 0, None, vht=True, nss=nss)
            body = s.assoc_body()
            at = body.index(b"\xbf\x0c") + 2
            self.assertEqual(struct.unpack_from("<IHHHH", body, at), (0x03800022, mcs_map, 0, mcs_map, 0))

    def test_window_and_epoch(self):
        c, t = start(40, [frame(1), frame(2), frame(3, txe.TOE_EPOCH)])
        self.assertEqual(t.agg_mpdus, 2)
        t.cross_epoch = True
        t.aggregate(1)
        self.assertEqual(t.agg_mpdus, 3)
        c.m.spr[txe.SPR_AQM_AGGPARAMS] = 1 << 6 | 63
        t.aggregate(1)
        self.assertEqual(t.agg_mpdus, 2)

    def test_refused(self):
        """The TX errors with a cause in b43-next's 07-SUBSYSTEMS.md, and
        b43-next's and wl's beacon on 40/80 with none."""
        c, t = start(42, [])
        sig = bytes.fromhex("cb22000000 00")

        def refused(word0, word1, width=3, plcp=sig, chains=3):
            c.tx_chains = chains
            c.phy.write(txe.PHY_WIDTH, width)
            c.m.spr[txe.SPR_TXE0_PHY_CTL], c.m.spr[txe.SPR_TXE0_PHY_CTL1] = word0, word1
            return t.refused(plcp)
        self.assertEqual(refused(0x00C5, 0x0029), 0)
        self.assertEqual(refused(0x0045, 0x0031), 0)
        self.assertEqual(refused(0x01C5, 0x0029), 0x0004)
        self.assertEqual(refused(0x01C5, 0x0029, chains=None), 0)
        self.assertEqual(refused(0x00C5, 0x0004, width=2), 0x0020)
        self.assertEqual(refused(0x00C5, 0x0004, width=0), 0)
        self.assertEqual(refused(0x01C4, 0x0004), 0)
        self.assertEqual(refused(0x00C5, 0x0029, plcp=bytes(6)), 0x2000)

    def test_refused_rts(self):
        """An RTS before an A-MPDU is judged by its own SIGNAL."""
        c, t = start(42, [frame(1)])
        c.tx_chains, c.m.spr[txe.SPR_TXE0_PHY_CTL] = 3, 0x80C5
        for signal, sent in ((0x0289, 1), (0x0280, 0)):
            c.m.spr[txe.SPR_TXE40_SIG_LO], t.mpdus_sent = signal, 0
            t.sent.clear()
            txe.TxEngine40.launch_mpdu(t)
            self.assertEqual(len(t.sent), sent)

    def test_refused_serialized(self):
        """A frame the VHT engine serializes itself, and a beacon."""
        c, t = start(42, [frame(1)])
        self.assertIs(type(t), txe.TxEngine4360)
        for fifo in (1, "tpl"):
            t.serialize = lambda command: (fifo, bytes.fromhex("cb2200000000") + bytes(30))
            c.m.spr[txe.SPR_TXE0_PHY_CTL] = 0x01C5
            for chains, sent in ((3, []), (7, [fifo])):
                c.tx_chains, aired = chains, []
                t.on_air = lambda fifo, chunk: aired.append(fifo)
                t.launch(b"", fifo != "tpl")
                self.assertEqual(aired, sent)

    def test_refused_ampdu(self):
        c, t = start(42, [frame(1), frame(2)])
        c.tx_chains, c.m.spr[txe.SPR_TXE0_PHY_CTL] = 3, 0x81C7
        self.assertTrue(t.launch_mpdu())
        self.assertTrue(t.launch_mpdu())
        self.assertEqual((t.sent, t.mpdus_sent), ([], 2))

    def test_refused_beacon_words(self):
        """A frame handed over and launched while the engine still holds a
        beacon's CCK PHY control word is refused; with its own words it goes."""
        for word0, sent in ((0x0044, 0), (0x81C7, 1)):
            c, t = start(42, [frame(1)])
            c.tx_chains, c.m.spr[txe.SPR_TXE0_PHY_CTL] = 7, word0
            self.assertTrue(t.launch_mpdu())
            self.assertEqual(len(t.sent), sent)

    def test_default_engine_unchanged(self):
        for rev in (40, 42):
            self.assertIs(type(vchip.Chip([], core.for_corerev(rev)).txe), txe.TxEngine40)


if __name__ == "__main__":
    unittest.main()
