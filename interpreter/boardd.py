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
"""Serve a board (board.py) to QEMU's bcm-board device over a UNIX socket.

The device forwards BAR0, a dongle's BAR2, the vendor part of the
configuration space and the passing of time; one request per line, one reply
per request, numbers in hex, every reply with the level of the board's
interrupt line:

    W <off> <val> <bits>    BAR0 write              -> K <irq>
    R <off> <bits>          BAR0 read               -> V <val> <irq>
    B <off> <val> <bits>    BAR2 write              -> K <irq>
    b <off> <bits>          BAR2 read               -> V <val> <irq>
    P <off> <val> <bits>    configuration write     -> K <irq>
    p <off> <bits>          configuration read      -> V <val> <irq>
    T <us>                  time passes             -> K <irq>
    Q                       end                     -> K <irq>

Before its reply the board may master the bus with requests of its own,
which the device answers at once, bytes as two hex digits each:

    M <addr> <len>          read guest memory       -> D <bytes>
    S <addr> <bytes>        write guest memory      -> A

The reads are a capture's, replayed (replay.py), or with --dump an
efw-bpdump dump's (bpdump.py), which also gives the configuration space's
vendor part, with --d11-efw the D11 core's from the chip's own firmware's
trace of it (efw.py), but those of the cores the options model: with --d11 the D11
core at that backplane address, the virtual chip (vchip.py) of core revision --corerev with its DMA engines,
PHY_VER and MACCONTROL as the capture first reads them; its PHY and radio
(devices.py) answer from the capture where it shows the hardware changing
what was written, and what they do not model. --host-core is the backplane address of the host core behind
BAR0 0x2000. With --chip the board has that chip's backplane (backplane.py):
its EROM, ChipCommon and PMU, wrappers and PCIe core, its memories (--rom:
the ROM's contents), the chip's host core, PCIe generation and D11 where the
options give none and the chip has one, and the PHY and radio registers the
chip gives (backplane.CHIPS), or with --bus those of a bus file
(busfile.py). With --station a station
(station.py) joins the driver's AP on the virtual chip and uploads to it;
with --wps one (wps.py) takes the credential of the AP whose WPS button is
pressed;
with --ap an AP (accesspoint.py) answers the driver's station, an HT one
with --ap-ht; with --air
the chip is a node on Revèrbd's air (airport.py). With
--ssb-ids an SSB chip's cores identify themselves and reset (ssbagent.py).

    boardd.py --socket PATH (--trace MMIOTRACE | --dump BPDUMP [--rom FILE])
              [--chip NAME | --bus FILE] [--srom FILE] [--host-core ADDR]
              [--bar-size N] [--pcie-gen 1|2] [--d11 ADDR --corerev N [--d11-efw TRACE]]
              [--station MARK [--station-mcs N --station-bw 20|40 ...]]
              [--wps PCAP]
              [--ap [--ap-ssid SSID --ap-wmm [TXOPS] --ap-brcm FLAGS ...]]
              [--air SOCKET --node NAME] [--no-rfcheck]
              [--report FILE]

Before corerev 40 rfcheck.py judges the tuning and the frames: what it says
is in the log, and what a board would not receive or be heard with is lost.
"""

import argparse
import os
import socket
import sys

import accesspoint
import airport
import backplane
import board
import bpdump
import busfile
import core
import devices
import efw
import replay
import rfcheck
import ssbagent
import station
import vchip
import wpa
import wps

PHY_VER, MACCONTROL = 0x3E0, 0x120
# The bit the driver sets in the radio's address to read it, by PHY type:
# brcmsmac's RADIO_2064_READ_OFF on the LCN, the HP 2230's capture on the LCN40.
RADIO_READ_FLAG = {0x08: 0x200, 0x0A: 0x200}
# The N-PHY's: 0x200 on its radio 0x2057 (rev 7 on), 0x100 before (b43's
# b43_nphy_op_radio_read())
NPHY_RADIO_READ_FLAG = (0x100, 0x200)
# An N-PHY past rev 15 reports type 9, its rev less 16 (the BCM43217's 0x9901)
PHY_TYPE_LCNXN = 0x09
TX_ENGINE = (20, 10, 30)        # vchip's TX engine delays, as vchipd's tests
NAP_US = 100.0
DMA_FIFOS = 6


class Host:
    """The guest's memory, through the device that forwards the board."""

    def __init__(self, rx, tx):
        self.rx, self.tx = rx, tx

    def read(self, addr, n):
        self.tx.write(f"M {addr:x} {n:x}\n")
        self.tx.flush()
        reply = self.rx.readline().split()
        if not reply or reply[0] != "D":
            raise SystemExit(f"boardd: bad reply to a memory read: {reply!r}")
        return bytes.fromhex(reply[1]) if len(reply) > 1 else b""

    def write(self, addr, data):
        self.tx.write(f"S {addr:x} {bytes(data).hex()}\n")
        self.tx.flush()
        reply = self.rx.readline().split()
        if reply != ["A"]:
            raise SystemExit(f"boardd: bad reply to a memory write: {reply!r}")


# MACCONTROL after a core reset: none of the bits b43 checks once it has set
# IHR_ENABLED and GMODE itself (b43_validate_chipaccess()); wl writes it whole
MACCONTROL_RESET = 0


def first_read(rp, off, bits):
    """The capture's first read of a register outside the data ports."""
    q = rp.queues.get((bits, off, None))
    return q[0] if q else 0


def read_words(path):
    with open(path) as f:
        return [int(w, 16) for line in f for w in line.split("#")[0].split()]


def dump_fallback(args):
    """The dump of --dump, with --d11-efw the firmware's trace of its D11
    core in place of that core's registers."""
    fallback = bpdump.Dump(args.dump)
    if args.d11_efw is None:
        return fallback
    if args.d11 is None:
        raise SystemExit("boardd: --d11-efw needs --d11")
    return bpdump.WithCore(fallback, args.d11, replay.Replay(efw.accesses(args.d11_efw)))


def make_board(args, fallback):
    """The board of the options. The D11 core is the virtual chip, with DMA,
    its PHY and radio answering the host from the capture for what they do
    not model."""
    radio_id, radio_regs, phy_regs = None, None, None
    if args.bus is not None:
        busfile.apply(args, busfile.load(args.bus))
    if args.chip is not None:
        chip = backplane.CHIPS[args.chip]
        if args.srom is not None:
            chip = backplane.CHIPS[args.chip] = dict(chip, srom_words=read_words(args.srom))
        radio_id, radio_regs = chip.get("radio", (None, None))
        phy_regs = chip.get("phy")
        if args.host_core is None:
            args.host_core = chip["host"]
        if args.d11 is None and "d11" in chip:
            args.d11, args.corerev = chip["d11"]
        if args.pcie_gen is None:
            args.pcie_gen = chip.get("pcie_gen", 1)
    b = board.Board(fallback, args.host_core, args.pcie_gen or 1, window=args.window)
    if hasattr(fallback, "locate"):
        fallback.locate = b.backplane
        b.config[0x40:0x100] = fallback.config[0x40:0x100]
    if args.chip is not None:
        b.cores.update(backplane.cores(args.chip))
        rom = open(args.rom, "rb").read() if args.rom else b""
        b.regions = backplane.memories(args.chip, rom)
    if args.d11 is None:
        return b
    phy_ver = first_read(fallback, args.d11_offset + PHY_VER, 16)
    phy_type, phy_rev = phy_ver >> 8 & 0xF, phy_ver & 0xFF
    if phy_type == PHY_TYPE_LCNXN:
        phy_type, phy_rev = 0x04, phy_rev + 16
    read_flag = RADIO_READ_FLAG.get(phy_type, 0)
    if phy_type == 0x04:
        read_flag = NPHY_RADIO_READ_FLAG[phy_rev >= 7]
    phy = devices.calibrated(lambda: devices.phy_device(phy_type, phy_regs),
                             fallback.port_accesses("phy"))
    radio = devices.calibrated(lambda: devices.radio_device(radio_id, radio_regs),
                               fallback.port_accesses("radio", read_flag))
    phy.source = radio.source = b.source
    chip = vchip.Chip([], core.for_corerev(args.corerev), {"phy": phy, "radio": radio},
                      tx=TX_ENGINE, mhz=args.psm_mhz or core.psm_mhz(args.corerev),
                      phy_version=phy_ver, d11_ac=args.d11_ac or args.station_vht or args.vht_offload,
                      skip_time_waits=True, nap_us=NAP_US, access_us=args.access_us,
                      dma_fifos=DMA_FIFOS, event=b.event, radio_read_flag=read_flag)
    chip.macctl = first_read(fallback, args.d11_offset + MACCONTROL, 32)
    if args.chip is not None:
        b.cores[backplane.wrapper(args.chip, args.d11)].on_reset = \
            lambda: setattr(chip, "macctl", MACCONTROL_RESET)
    chip.txe.txs.depth = args.txs_depth
    if args.txs_hold:
        if args.corerev < 40:
            raise SystemExit("--txs-hold: the BMC of corerev 40+")
        chip.txe.bmc_hold = args.txs_hold
    chip.tx_chains = args.tx_chains
    if args.cross_epoch:
        if args.corerev != 40:
            raise SystemExit("--cross-epoch: the AQM of corerev 40")
        chip.txe.cross_epoch = True
    b.cores[args.d11] = chip if args.chip is None else backplane.ClockControl(chip)
    if args.chip is not None:
        def bp_read(addr):
            c, rel = b.core(addr)
            return c.mmio_read(rel, 32) if c is not None and c is not chip else 0
        chip.bp_read = bp_read
    if chip.hw.corerev < 40 and not args.no_rfcheck:
        rfcheck.attach(chip, b.event, b.cores[backplane.wrapper(args.chip, args.d11)]
                       if args.chip is not None else None)
    if args.ampdu_lead is not None:
        chip.txe.ampdu_lead_us = args.ampdu_lead
    if args.vht_offload and chip.hw.corerev in (40, 42):
        chip.txe.vht_offload = True
    if args.station is not None:
        station.Station(chip, args.station_ap, args.station_me, args.station_ssid.encode(),
                        args.station, b.event, mcs=args.station_mcs, bw40=args.station_bw == 40,
                        ppdus=args.station_ppdus, members=args.station_members,
                        tcp=args.station_tcp, density=args.station_density,
                        arp=args.station_arp, vht=args.station_vht, loss=args.station_loss,
                        nss=args.station_nss).attach(b)
    if args.wps:
        (wpa.Client if args.join else wps.Enrollee)(chip, args.station_me, b.event, args.wps)
    if args.ssb_ids:
        ssbagent.wrap(b.cores, args.ssb_ids)
    if args.air:
        airport.AirPort(chip, args.air, args.node, b.event, board=b)
    if args.ap:
        accesspoint.AccessPoint(chip, args.ap_bssid, args.ap_ssid.encode(), args.ap_channel,
                                b.event, wmm=args.ap_wmm, brcm=args.ap_brcm,
                                ht=accesspoint.HT_SECONDARY.get(args.ap_ht),
                                ht_cap=args.ap_ht_cap,
                                density=args.ap_ht_density,
                                air=accesspoint.Channel(*args.ap_fade) if args.ap_fade else None)
    return b


def tcp_endpoints(text):
    me, ap, port = text.split(",")
    return socket.inet_aton(me), socket.inet_aton(ap), int(port)


def add_options(ap):
    ap.add_argument("--chip", choices=sorted(backplane.CHIPS),
                    help="model the chip's backplane")
    ap.add_argument("--bus", metavar="FILE",
                    help="the chip's backplane from a bus file (busfile.py), in place of "
                    "--chip, or of --ssb-ids for an SSB chip")
    ap.add_argument("--rom", help="with --chip: the contents of the chip's ROM")
    ap.add_argument("--srom", metavar="FILE",
                    help="with --chip or --bus: the board's SROM, its 16-bit words in hex, "
                    "which ChipCommon serves from 0x800")
    ap.add_argument("--host-core", type=lambda x: int(x, 0))
    ap.add_argument("--bar-size", type=lambda x: int(x, 0), default=0x4000)
    ap.add_argument("--d11-offset", type=lambda x: int(x, 0), default=0, metavar="OFF",
                    help="the D11 core's BAR0 offset, where the replay finds its data "
                    "ports: 0 on a PCI board, 0x1000 on the BCM63178's WLAN (default 0)")
    ap.add_argument("--window", type=lambda x: int(x, 0), metavar="ADDR",
                    help="BAR0 maps the backplane flat from ADDR: 0x84000000 on the "
                    "BCM63178's WLAN")
    ap.add_argument("--pcie-gen", type=int, choices=(1, 2),
                    help="the host core's PCIe generation (default the chip's, else 1)")
    ap.add_argument("--d11", type=lambda x: int(x, 0),
                    help="the D11 core's backplane address: model it")
    ap.add_argument("--corerev", type=int, help="the D11 core's revision")
    ap.add_argument("--d11-efw", metavar="TRACE",
                    help="with --dump and --d11: the chip's own firmware's trace of its D11 "
                    "core (efw.py) answers the reads of that core no model answers")
    ap.add_argument("--psm-mhz", type=float,
                    help="PSM instructions per microsecond, a model (default the "
                    "revision's estimate, core.PSM_MHZ, else 8: the ucode's main loop "
                    "runs without a nap while the driver sets HOSTF3 bit 12, and at 80 "
                    "the interpreter cannot keep up)")
    ap.add_argument("--access-us", type=float, default=0.5,
                    help="time an access to the D11 takes, in microseconds (default 0.5)")
    ap.add_argument("--txs-depth", type=int, metavar="N",
                    help="the TX status FIFO as a ring of N entries (txe.StatusFifo; "
                    "default unbounded)")
    ap.add_argument("--txs-hold", type=lambda x: int(x, 0), default=0, metavar="BITS",
                    help="corerev 40+: the BMCCmd commands that wait while the TX status "
                    "FIFO is full, a hypothesis (0x100 Consume, 0x200 Aggregate)")
    ap.add_argument("--tx-chains", type=lambda x: int(x, 0), metavar="MASK",
                    help="corerev 40 and 42: the TX cores the PHY has on; it refuses a "
                    "frame that asks for another (default not checked)")
    ap.add_argument("--cross-epoch", action="store_true",
                    help="corerev 40: the AQM aggregates across a change of epoch, a hypothesis")
    ap.add_argument("--station", type=int, metavar="MARK",
                    help="with --d11: a station (station.py) joins the AP and uploads, "
                    "from init.c's step mark MARK on")
    ap.add_argument("--station-ap", type=bytes.fromhex, default=bytes.fromhex("020000432101"),
                    help="the AP's address, 12 hex digits")
    ap.add_argument("--station-me", type=bytes.fromhex, default=bytes.fromhex("020000000002"))
    ap.add_argument("--station-ssid", default="b43test")
    ap.add_argument("--station-mcs", type=int, default=15)
    ap.add_argument("--station-bw", type=int, choices=(20, 40), default=40)
    ap.add_argument("--station-ppdus", type=int, default=20)
    ap.add_argument("--station-members", type=int, default=16,
                    help="MPDUs of each upload PPDU; 1 sends them unaggregated")
    ap.add_argument("--station-density", type=int, choices=range(8), default=5,
                    help="the minimum MPDU start spacing the station asks for, 802.11's "
                    "code (0 none, 5 4 us, 6 8 us; default 5)")
    ap.add_argument("--wps", metavar="PCAP",
                    help="with --d11: a WPS enrollee (wps.py) at --station-me, push button; "
                    "the exchange's frames go to PCAP")
    ap.add_argument("--join", action="store_true",
                    help="with --wps: the enrollee then joins with the credential (wpa.py), "
                    "DHCP and ICMP echoes")
    ap.add_argument("--ampdu-lead", type=float, metavar="US",
                    help="how long before a member's tail ends the next member's fetch must "
                    "start, in the chip's A-MPDUs before corerev 40 (txe.py, a hypothesis; "
                    "default 0); negative: never an underflow")
    ap.add_argument("--no-rfcheck", action="store_true",
                    help="before corerev 40: do not judge what the driver programs the radio "
                    "to do, nor take from the air what a board would lose (rfcheck.py)")
    ap.add_argument("--d11-ac", action="store_true", help="R6200 D11 40/42 AC serializer")
    ap.add_argument("--vht-offload", action="store_true",
                    help="experimental D11 40/42 VHT data and status after RTS/CTS")
    ap.add_argument("--station-loss", choices=("partial", "timeout", "exhaust"),
                    help="omit member two once, suppress one BA, or suppress every BA")
    ap.add_argument("--station-vht", action="store_true",
                    help="advertise VHT to the AP, --station-nss streams")
    ap.add_argument("--station-nss", type=int, choices=(1, 2, 3), default=2,
                    help="the VHT spatial streams of --station-vht (default 2)")
    traffic = ap.add_mutually_exclusive_group()
    traffic.add_argument("--station-arp", nargs=2, metavar=("ME", "AP"), type=socket.inet_aton,
                         help="ask the AP for its IPv4 address mapping after association")
    traffic.add_argument("--station-tcp", metavar="ME,AP,PORT", type=tcp_endpoints,
                    help="the upload is a TCP flow from address ME to a sink on AP:PORT "
                    "(station.py, ipflow.py)")
    ap.add_argument("--ssb-ids", metavar="IDHIGH,...",
                    type=lambda x: [int(v, 0) for v in x.split(",")],
                    help="an SSB chip's cores answer these IDHIGH, from the first "
                    "core's address on (ssbagent.py)")
    ap.add_argument("--air", metavar="SOCKET",
                    help="with --d11: the chip transmits and receives on Revèrbd's air "
                    "(airport.py, reverbd's air.py)")
    ap.add_argument("--node", default="board", help="with --air: the node's name in the topology")
    ap.add_argument("--ap", action="store_true",
                    help="with --d11: an AP (accesspoint.py) answers the driver's station")
    ap.add_argument("--ap-bssid", type=bytes.fromhex, default=bytes.fromhex("020000432101"),
                    help="the AP's address, 12 hex digits")
    ap.add_argument("--ap-ssid", default="b43test")
    ap.add_argument("--ap-channel", type=int, default=1)
    ap.add_argument("--ap-wmm", nargs="?", const=",".join(map(str, accesspoint.WMM_TXOP)),
                    metavar="TXOPS", type=lambda x: tuple(int(t, 0) for t in x.split(",")),
                    help="announce WMM, with the TXOP limits of BE,BK,VI,VO in 32 us "
                    "(default %(const)s)")
    ap.add_argument("--ap-brcm", type=lambda x: int(x, 0), metavar="FLAGS",
                    help="announce Broadcom's vendor element with these flags")
    ap.add_argument("--ap-ht", choices=sorted(accesspoint.HT_SECONDARY),
                    help="an HT AP of two streams, at 20 MHz or at 40 with the secondary "
                    "channel above (40+) or below (40-) --ap-channel; with WMM")
    ap.add_argument("--ap-ht-cap", type=lambda x: int(x, 0), default=accesspoint.HT_CAP,
                    metavar="INFO", help="its HT capabilities info but the 40 MHz bit "
                    "(default %(default)#06x)")
    ap.add_argument("--ap-fade", metavar="SNR,FADE,INTERFERENCE,CLEAR,OVER[,SEED]",
                    type=lambda x: tuple(float(v) for v in x.split(",")),
                    help="the station's frames reach the AP through a channel that gets "
                    "worse (accesspoint.Channel): a link of SNR dB that loses FADE dB, and "
                    "bursts on a share INTERFERENCE of the PPDUs, after CLEAR bytes of data, "
                    "over the next OVER bytes")
    ap.add_argument("--ap-ht-density", type=int, choices=range(8), default=5, metavar="D",
                    help="the minimum MPDU start spacing it asks for: 2^(D - 3) us, none "
                    "for 0 (default 5, 4 us)")


def serve(b, rx, tx):
    b.set_host(Host(rx, tx))
    for line in rx:
        req = line.split()
        if not req:
            continue
        op, args = req[0], [int(x, 16) for x in req[1:]]
        if op == "R":
            val = b.mmio_read(*args)
        elif op == "W":
            b.mmio_write(*args)
        elif op == "b":
            val = b.bar2_read(*args)
        elif op == "B":
            b.bar2_write(*args)
        elif op == "p":
            val = b.config_read(*args)
        elif op == "P":
            b.config_write(*args)
        elif op == "T":
            b.advance(*args)
        elif op != "Q":
            raise SystemExit(f"boardd: bad request {line!r}")
        irq = int(b.irq())
        tx.write(f"V {val:x} {irq:x}\n" if op in "Rpb" else f"K {irq:x}\n")
        tx.flush()
        if op == "Q":
            return


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--socket", required=True)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--trace", help="the board's mmiotrace")
    src.add_argument("--dump", help="an efw-bpdump dump of the board's chip")
    add_options(ap)
    ap.add_argument("--report")
    args = ap.parse_args()
    if args.d11 is not None and args.corerev is None:
        ap.error("--d11 needs --corerev")

    if args.dump:
        fallback = dump_fallback(args)
    else:
        fallback = replay.Replay(replay.mmiotrace(args.trace, args.bar_size),
                                 base=args.d11_offset)
    b = make_board(args, fallback)

    if os.path.exists(args.socket):
        os.unlink(args.socket)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(args.socket)
    srv.listen(1)
    conn, _ = srv.accept()
    with conn.makefile("r") as rx, conn.makefile("w") as tx:
        serve(b, rx, tx)
    out = open(args.report, "w") if args.report else sys.stdout
    fallback.report(out)
    b.report(out)


if __name__ == "__main__":
    main()
