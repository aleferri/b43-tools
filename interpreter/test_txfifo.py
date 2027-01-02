#!/usr/bin/env python3
"""The TX FIFO model of TxEngine40 (fifo_lead_us): an A-MPDU member whose
send read comes too late for the PHY ends the PPDU in a TX underflow, and
with the model on COND_TX_POWER comes as each MPDU starts to stream."""
import struct
import unittest

import core
import txe
import vchip
from test_vht import frame as vht_frame

HT_PHY_CTL = 0x01C6         # HT, two cores (a BCM4360 aggregate, b43-next's TX header)


def frame(sn, pad=1400):
    """An HT aggregate member: test_vht's frame with an MCS 14 HT-SIG."""
    f = bytearray(vht_frame(sn)) + bytes(pad)
    n = len(f) - txe.AC_TXH_LEN + 4
    struct.pack_into("<H", f, 14, n)
    f[24:26] = HT_PHY_CTL.to_bytes(2, "little")
    f[txe.TXH40_PLCP:txe.TXH40_PLCP + 6] = bytes([0x0E]) + struct.pack("<H", n) + bytes([0x47, 0, 0])
    return bytes(f)


def start(lead=None):
    c = vchip.Chip([], core.for_corerev(42), tx=(20, 10, 30), mhz=8, d11_ac=False)
    t = c.txe
    t.fifo_lead_us = lead
    c.m.spr[txe.SPR_AQM_AGGPARAMS] = 63 << 6 | 63
    for sn in (1, 2):
        t.tx_frame(1, frame(sn))
    t.service(txe.SPR_TXE40_FIFO, txe.BMC_AGGREGATE | 1)
    c.m.spr[txe.SPR_TXE0_PHY_CTL] = HT_PHY_CTL
    c.pending.clear()
    return c, t


def read(t, k):
    t.service(txe.SPR_TXE40_CMD, txe.TXE40_GO | txe.TXE40_SENDING | k)


def at(t, us):
    t.chip.clock = int(us * t.chip.mhz)
    t.tick()


def underflows(t):
    return [e for _c, e in t.log if "TX FIFO underflow" in e]


class TxFifoTest(unittest.TestCase):
    def test_off_by_default(self):
        """Without fifo_lead_us nothing is checked and COND_TX_POWER stays at
        the MPDU's end."""
        c, t = start()
        self.assertTrue(t.launch_mpdu())
        self.assertEqual(t.fifo_needs, [])
        power = [s for s, sel in c.pending if sel == txe.COND_TX_POWER]
        done = [s for s, sel in c.pending if sel == txe.COND_TX_DONE]
        self.assertEqual(power[0] - done[0], c.tx[1] - c.tx[2])
        at(t, 1000)
        self.assertEqual(underflows(t), [])

    def test_power_at_stream_start(self):
        """With the model on, COND_TX_POWER as the first MPDU starts to stream,
        after the preamble and well before its end."""
        c, t = start(10.0)
        t.launch_mpdu()
        first, k, length, last = t.fifo_plan[0]
        self.assertEqual(k, 0)
        self.assertLess(first, last)
        power = [s for s, sel in c.pending if sel == txe.COND_TX_POWER]
        self.assertEqual(power[0] - c.steps, first - c.clock + c.tx[1])

    def test_reads_in_time(self):
        """Each member read at least the lead before its first byte: no
        underflow."""
        c, t = start(10.0)
        t.launch_mpdu()
        read(t, 0)
        member1 = t.fifo_plan[1][0] / c.mhz
        at(t, member1 - 30)
        read(t, 1)
        at(t, t.fifo_plan[1][3] / c.mhz + 1)
        self.assertEqual(underflows(t), [])

    def test_late_read_underflows(self):
        """Member 1 read less than the lead before its first byte: a TX
        underflow ends the PPDU."""
        c, t = start(10.0)
        t.launch_mpdu()
        read(t, 0)
        member1 = t.fifo_plan[1][0] / c.mhz
        at(t, member1 - 5)
        read(t, 1)
        at(t, member1 + 1)
        self.assertEqual(len(underflows(t)), 1)
        self.assertIn("MPDU 1", underflows(t)[0])
        self.assertEqual(t.fifo_needs, [])

    def test_never_read_underflows(self):
        c, t = start(10.0)
        t.launch_mpdu()
        at(t, t.fifo_plan[0][0] / c.mhz + 1)
        self.assertIn("never read", underflows(t)[0])


class EmptyReadTest(unittest.TestCase):
    def test_empty_fifo_read_done_at_once(self):
        """A read of a FIFO with nothing queued (the open ucode writes 0x8581
        while idle) is done at once: bit 15 of SPR 0x093 reads back clear, as
        MMIO 0x526 does on the RT-AC66U B1 and the RT-AC56U (0x0581 / 0x0580)."""
        c = vchip.Chip([], core.for_corerev(42), tx=(20, 10, 30), mhz=8, d11_ac=False)
        c.txe.service(txe.SPR_TXE40_CMD, 0x8581)
        self.assertEqual(c.m.spr.get(txe.SPR_TXE40_CMD, 0), 0x0581)


if __name__ == "__main__":
    unittest.main()
