# SPDX-License-Identifier: GPL-2.0-only
"""rfcheck.py on a chip without a ucode: a tuning of the BCM43228 (corerev
30, N-PHY rev 16, radio 2057 rev 9) as wl makes it, then each error b43 made
on the board."""
import unittest

import core
import rfcheck
import rxe
import txe
import vchip

PHY_VERSION = 0x9900
RADIO_ID = (0x0019, 0x0057, 0x0020)
SISO, CDD = 0x0002, 0x000A
BEACON_FC = b"\x80\0"
OFDM_6M = bytes((0x0B, 0, 0, 0, 0, 0))
CCK_1M = bytes((0x0A, 0x04, 0, 0, 0, 0))


class Wrapper:
    def write(self, off, val):
        pass


class Board:
    """The host's side, with b43's register helpers."""

    def __init__(self, port=(vchip.RADIO24_CONTROL, vchip.RADIO24_DATA)):
        radio = vchip.RegisterFile("radio")
        for reg, value in enumerate(RADIO_ID):
            radio.seed(reg, value)
        self.said = []
        self.chip = vchip.Chip([], core.for_corerev(30), {"radio": radio}, tx=(20, 10, 30),
                               mhz=30, phy_version=PHY_VERSION, radio_read_flag=0x200)
        self.wrapper = Wrapper()
        self.rf = rfcheck.attach(self.chip, self.said.append, self.wrapper)
        self.port = port
        for reg in range(3):
            self.chip.mmio_write(vchip.RADIO24_CONTROL, reg, 16)
            self.chip.mmio_read(vchip.RADIO24_DATA, 16)

    def phy(self, reg, val):
        self.chip.mmio_write(vchip.PHY_CONTROL, reg, 16)
        self.chip.mmio_write(vchip.PHY_DATA, val, 16)

    def radio(self, reg, val):
        self.chip.mmio_write(self.port[0], reg, 16)
        self.chip.mmio_write(self.port[1], val, 16)

    def cell(self, table, offset, val):
        self.phy(0x072, table << 10 | offset)
        self.phy(0x073, val)

    def enable(self, extra=0):
        self.chip.mmio_write(vchip.MACCTL, 0x44020402, 32)
        self.chip.mmio_write(vchip.MACCTL, 0x44020403 | extra, 32)

    def tune(self, centre, channel, ref, mmd, wide, upper=False):
        ghz5 = centre > 5000
        self.wrapper.write(0x408, (0x80 if wide else 0x40) | (0 if ghz5 else 0x2000) | 5)
        self.chip.m.shm[0xA0 // 2] = channel | (0x100 if ghz5 else 0) | (0x200 if wide else 0)
        self.chip.mmio_write(0x684, 0x207 if ghz5 else 0x212, 16)
        self.phy(0x009, int(ghz5))
        self.phy(0x310, 0x80C0 if upper else 0x00C0)
        self.phy(0x1CF, round(centre * 2 / 5))
        self.cell(9, 0x10 if ghz5 else 0x00, 0x12)
        self.radio(0x022, ref)
        self.radio(0x02C, mmd & 0xFF)
        self.radio(0x02D, mmd >> 8)

    def ch36(self, **kw):
        self.tune(5190, 38, 0x10, 519, True, **kw)

    def names(self):
        return {text.split()[1].rstrip(":") for text in self.said}

    def sends(self, plcp, word0, word1, fc=b"\x08\0"):
        spr = self.chip.m.spr
        spr[txe.SPR_TXE0_PHY_CTL], spr[rfcheck.SPR_PHYCTL1] = word0, word1
        return self.rf.sends(plcp + fc + bytes(28))

    def receives(self, frame):
        before = len(self.chip.rxe.queue)
        self.chip.rxe.rx_frame(frame)
        return len(self.chip.rxe.queue) > before


BEACON = rxe.RxFrame(OFDM_6M + bytes(60))


class TuningTest(unittest.TestCase):
    def test_as_wl(self):
        for args in ((5190, 38, 0x10, 519, True), (5180, 36, 0x10, 518, False),
                     (5550, 110, 0x10, 555, True), (5755, 151, 0x20, 1151, True),
                     (2412, 1, 0x30, 2412, False), (2484, 14, 0x30, 2484, False)):
            b = Board()
            b.tune(*args)
            b.enable()
            self.assertEqual(b.said, [], args)
            self.assertTrue(b.receives(BEACON))
            self.assertTrue(b.sends(OFDM_6M, 0x0041, SISO))

    def test_old_radio_port(self):
        b = Board(port=(vchip.RADIO_CONTROL, vchip.RADIO_DATA_LOW))
        b.ch36()
        b.enable()
        self.assertEqual(b.names(), {"synthesizer", "radio-port"})
        self.assertIn("519 MHz", b.said[0])
        self.assertFalse(b.receives(BEACON))
        self.assertFalse(b.sends(OFDM_6M, 0x0041, SISO))
        self.assertEqual(b.chip.radio.read(0x022), 0x30)

    def test_wrong_channel(self):
        b = Board()
        b.ch36()
        b.radio(0x02C, 0x05)
        b.enable()
        self.assertEqual(b.names(), {"synthesizer"})

    def test_again_only_when_back(self):
        b = Board()
        b.ch36()
        b.phy(0x009, 0)
        b.enable()
        b.enable()
        self.assertEqual(len(b.said), 1)
        b.phy(0x009, 1)
        b.enable()
        b.phy(0x009, 0)
        b.enable()
        self.assertEqual(b.names(), {"phy-band"})
        self.assertEqual(len(b.said), 2)
        self.assertTrue(b.receives(BEACON))

    def test_complaints(self):
        def io(val):
            return lambda b: b.wrapper.write(0x408, val)
        for name, spoil in (("resampler", lambda b: b.phy(0x1CF, 2412 * 2 // 5)),
                            ("core-gmode", io(0x2085)), ("core-width", io(0x45)),
                            ("slot", lambda b: b.chip.mmio_write(0x684, 0x212, 16)),
                            ("cascode", lambda b: b.radio(0x0FE, 0xFF))):
            b = Board()
            b.ch36()
            spoil(b)
            b.enable()
            self.assertEqual(b.names(), {name})

    def test_gmode_in_macctl(self):
        b = Board()
        b.ch36()
        b.enable(rfcheck.MACCTL_GMODE)
        self.assertEqual(b.names(), {"macctl-gmode"})

    def test_antenna_switch(self):
        b = Board()
        b.ch36()
        b.wrapper.write(0x408, 0x8D)
        b.wrapper.write(0x408, 0x85)
        b.cell(9, 0x00, 0x12)
        b.enable()
        self.assertEqual(b.names(), {"antenna-switch"})

    def test_papd(self):
        b = Board()
        b.phy(0x2BE, 1)
        self.assertEqual(b.names(), {"papd"})
        b = Board()
        b.phy(0x358, 0)
        b.phy(0x2BE, 1)
        self.assertEqual(b.said, [])


class FrameTest(unittest.TestCase):
    def setUp(self):
        self.b = Board()

    def lost(self, name, *frame, **kw):
        self.assertFalse(self.b.sends(*frame, **kw))
        self.assertEqual(self.b.names(), {name})

    def test_cck(self):
        self.b.ch36()
        self.lost("cck", CCK_1M, 0x00C0, SISO)
        self.assertFalse(self.b.receives(rxe.RxFrame(CCK_1M + bytes(60), ofdm=False)))

    def test_cck_at_2ghz(self):
        self.b.tune(2412, 1, 0x30, 2412, False)
        self.assertTrue(self.b.sends(CCK_1M, 0x00C0, SISO))
        self.assertTrue(self.b.receives(rxe.RxFrame(CCK_1M + bytes(60), ofdm=False)))

    def test_chains(self):
        self.b.ch36()
        self.assertTrue(self.b.sends(OFDM_6M, 0x00C1, CDD))
        self.assertTrue(self.b.sends(OFDM_6M, 0x0041, SISO))
        self.assertEqual(self.b.said, [])
        self.assertTrue(self.b.sends(OFDM_6M, 0x00C1, SISO))
        self.assertEqual(self.b.names(), {"chains"})

    def test_secondary_channel(self):
        self.b.ch36(upper=True)
        self.assertTrue(self.b.sends(OFDM_6M, 0x0041, SISO))
        self.assertTrue(self.b.sends(OFDM_6M, 0x0041, SISO | 1, BEACON_FC))
        self.lost("half", OFDM_6M, 0x0041, SISO, BEACON_FC)

    def test_too_wide(self):
        self.b.tune(5180, 36, 0x10, 518, False)
        self.lost("wide", txe.htsig(7, 100, bw40=True), 0x00C2, 0x0004)

    def test_short_gi(self):
        self.b.ch36()
        self.assertTrue(self.b.sends(txe.htsig(15, 100, 0x86, bw40=True), 0x00C2, 0x001C))
        self.assertEqual(self.b.names(), {"sgi40"})

    def test_member_spacing(self):
        self.b.ch36()
        chip = self.b.chip
        chip.m.spr[txe.SPR_TXE0_PHY_CTL] = 0x00C2
        chip.m.spr[txe.SPR_TXE0_AMPDU] = txe.AMPDU_MORE
        member = txe.htsig(15, 1000, 0x0E, bw40=True) + bytes(78)
        chip.txe.launch_member(1, member, 14)
        self.assertEqual(self.b.said, [])
        chip.txe.launch_member(1, member, 3)
        self.assertEqual(self.b.names(), {"spacing"})


if __name__ == "__main__":
    unittest.main()
