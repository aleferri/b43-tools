Where the interpreter stands
============================

The vendor ucode of every core revision in the DSL-3580_EU driver boots from
PC 0 to its main loop and sends beacons, in both instruction sets.


Blobs
-----

`bcmdrivers/broadcom/net/wl/impl14_v07/wlDSL-3580_EU.o_save` of the DSL-3580_EU
GPL release (the `gpl-release` asset of github.com/aleferri/dsl-3580l-sources;
md5 74fc13626ed4a592a94b235787a9f6aa, ucode 784.2). `b43-fwcutter -w fw`
extracts 14 ucode with code in them and their initvals; all report UCODEREV
0x0310, PATCH 2. `ucode16_sslpn`, `ucode16_sslpn_nobt`, `ucode22_sslpn` and
`ucode24_lcn` are packed in 7 bytes per instruction (the driver's
`wlc_ucode_write_byte` writes bytes 3..6, then 0..2); fwcutter wrote them out
as they are when the table below was taken, and now unpacks them to the
8-byte words b43 uploads.

`wlD6220.o_save` of the D6220 driver (md5 ca7d51a97cb0228bb099d15bb20b6704,
ucode 0x3A0, PATCH 0x2715) is not in `b43-fwcutter`'s list: its ucode and
initvals are the `d11ucode*` and `d11*initvals*` symbols of the ELF object.

OpenFWWF, built with this fork's `b43-asm` (`jand`/`jnand` swapped in the
source), is the arch5 ucode for corerev 5.


Results
-------

`fwmatrix.py fw/b43 --dasm ../disassembler/b43-dasm`, TSF at 80 instructions
per microsecond, PHY register 0 as the PHY type of the ucode's name
(revision 0):

  boot    PSM_RUN, MAC enable, valid beacon templates: the ucode suspends
          (IRQ 0x1), gets its initvals and answers with IRQ 0x2.
  beacon  AP mode, beacon interval 102400 us, 393 ms of TSF, TX engine
          model on: each beacon is a TBTT, COND_TX_NOW, the launch,
          COND_TX_POWER, COND_TX_DONE.

    ucode               corerev  isa    bytes  instr  vs dasm  initvals          boot  beacons
    ucode11             11       arch5  8      3843   0        n0initvals11      yes   3 of 3
    ucode16_lp          16       arch15 8      4221   0        lp0initvals16     yes*  3 of 3
    ucode16_mimo        16       arch15 8      4920   0        n0initvals16      yes   3 of 3
    ucode16_sslpn       16       arch15 7      4949   0        sslpn0initvals16  yes   3 of 3
    ucode16_sslpn_nobt  16       arch15 7      4100   0        sslpn0initvals16  yes   3 of 3
    ucode22_mimo        22       arch15 8      4793   0        n0initvals22      yes   3 of 3
    ucode22_sslpn       22       arch15 7      4754   0        sslpn4initvals22  yes   3 of 3
    ucode24_lcn         24       arch15 7      5014   0        lcn0..2initvals24 yes*  3 of 3
    ucode24_mimo        24       arch15 8      4996   0        n0initvals24      yes   3 of 3
    ucode26_mimo        26       arch15 8      4962   0        ht0initvals26     yes   3 of 3
    ucode29_mimo        29       arch15 8      5402   0        ht0initvals29     yes   3 of 3
    ucode30_mimo        30       arch15 8      5009   0        n16initvals30     yes   3 of 3
    ucode40             40       arch15 8      5072   0        ac0initvals40     yes   3 of 3
    ucode42             42       arch15 8      5002   0        ac1initvals42     yes   3 of 3

    * The main loop of ucode16_lp and ucode24_lcn reads the TSF on every
      pass: ucode24_lcn to compute a value it does not use, and to compare
      TSF word 1 with a deadline; the LP ucode compares word 0 with one. A
      cycle whose decisions on the TSF hold until a known clock (vchip.py's
      time_bound()) lets the clock jump there, so `lockstep.py --settle`
      runs such a host operation to its limit in time rather than in
      instructions; the ucode still answers as the others do.

The same on the D6220 driver:

    ucode               corerev  isa    bytes  instr  vs dasm  initvals          boot  beacons
    ucode16_lp          16       arch15 8      4217   0        lp0initvals16     yes*  3 of 3
    ucode16_mimo        16       arch15 8      4920   0        n0initvals16      yes   3 of 3
    ucode22_mimo        22       arch15 8      4795   0        n0initvals22      yes   3 of 3
    ucode24_lcn         24       arch15 7      5034   0        lcn0..2initvals24 yes*  3 of 3
    ucode24_mimo        24       arch15 8      5047   0        n0initvals24      yes   3 of 3
    ucode26_mimo        26       arch15 8      5012   0        ht0initvals26     yes   3 of 3
    ucode29_mimo        29       arch15 8      5469   0        ht0initvals29     yes   3 of 3
    ucode30_mimo        30       arch15 8      5086   0        n16initvals30     yes   3 of 3
    ucode40             40       arch15 8      5898   0        ac0initvals40     yes   3 of 3
    ucode42             42       arch15 8      5976   0        ac1initvals42     yes   3 of 3
    ucode49             49       arch15 8      5968   0        ac9initvals49     yes   3 of 3

The LCN and LCN40 ucode of the HP 2230's and Compaq CQ57's wl, rebuilt from
bus captures of the stock `up` (b43-next-trace-tools' `fw-from-capture`);
the hybrid wl 6.30.223.271's `wlc_hybrid.o_shipped` (x86_64) gives the same
832.127 `ucode33_lcn40` through fwcutter, and its five `lcn40Ninitvals33`
sets, all equal, three writes more than the capture's at its start:

    ucode               corerev  wl     UCODEREV  instr  vs dasm  boot  beacons  rxframe
    ucode24_lcn         24       6.30   832.110   4981   0        yes   3 of 3   pushed
    ucode33_lcn40       33       6.30   832.127   5333   0        yes   3 of 3   pushed
    ucode33_lcn40       33       7.14   986.137   5321   0        yes   3 of 3   pushed

On the LCN40 the frame starts a word into the copy, as on corerev 26, 29,
32, 34 and 40+ (core.py's copy_lead()), and 986.137 waits on the address lookup of SPR
0x01D (core.py's ADDR_LOOKUP). 832.127 replaces the high byte of PHY RX
status 1 in the RX header with (3 * (PHY 0x66E - PHY 0x66F)) >> 5; 986.137
copies the status words as the PHY gives them.

OpenFWWF: 0 mismatches against `b43-dasm` on 1190 instructions; boots to its
idle `nap`; `condfuzz.py` finds COND_RX_COMPLETE as the condition that
reaches `rx_complete`.


wl 6.30.223.271 (hybrid-v35_64-nodebug-pcoem, `lib/wlc_hybrid.o_shipped`, md5
6889dbd24abf8006de5cc6eddd138518, ucode 832.127; also in
github.com/antoineco/broadcom-wl), b43-fwcutter's output: every ucode with
code in it decodes as `b43-dasm` does (0 mismatches), boots with each of its
initvals sets, sends 3 beacons in 3 TBTTs, pushes a data frame for the
station and acknowledges it, drops one with a bad FCS or for another
station, pushes a 1000-byte one behind the RX buffer of its generation, and
sends a queued data frame (`txframe.py` without a capture) and reports its
TX status once the ACK came:

    corerev  ucode                                      initvals
    5        ucode5                                     a0g0, a0g1, b0g0
    11       ucode11                                    n0
    13..15   ucode13, ucode14, ucode15                  a0g1, b0g0, lp0 (13), lp0
    16       ucode16_lp, _mimo, _sslpn, _sslpn_nobt     lp0, n0, sslpn0
    17       ucode17_mimo                               n0
    19..21   ucode19..21_sslpn, _sslpn_nobt             sslpn2, sslpn1, sslpn3
    22       ucode22_mimo, ucode22_sslpn                n0, sslpn4
    24, 25   ucode24/25_lcn, ucode24/25_mimo            lcn0..2, n0
    26, 29   ucode26_mimo, ucode29_mimo                 ht0
    27       ucode27_sslpn                              sslpn1
    30, 32   ucode30_mimo, ucode32_mimo                 n16, n18
    33       ucode33_lcn40                              lcn400..404
    34       ucode34_mimo                               n19
    40..46   ucode40, 41, 42, 43, 46                    ac0, ac2, ac1, ac3, ac6

The A-MPDU of `rxframe.py --ampdu 3` is pushed member by member and answered
on ucode24_lcn, ucode25_lcn, ucode33_lcn40 and ucode30_mimo. ucode9 and
ucode35..38 are empty in this driver; ucode4 is of an instruction set
before arch5, which neither `b43-dasm` nor the interpreter decodes. All of
`fwmatrix.py` on it runs in about 10 seconds.

A frame no ACK answers, at 54 Mb/s with a 6 Mb/s fallback (`txframe.py`
without a capture or `--ack`): every one of these ucode before corerev 40
sends it 4 times (b43's long retry limit; b43 sets LONGFRAME for its frames),
the first 2 at 54 Mb/s and the others at the fallback (SHM 0x46, the long
fallback limit 2), the Retry bit set from the second on, the same sequence
number, then reports frame_count 4, not acked. Between tries it writes a
backoff to SPR_IFS_BKOFFDELAY, SPR_RNG masked by a contention window that
doubles from 0x1F to 0x7F.

Every one of them, and the corerev 40+ ones, launches the ACK of a frame for
the station 4.6 to 6.9 us after its end: before SIFS, which the hardware must
then hold it to. The model holds a frame launched before SIFS (10 us, 16 us
on a 5 GHz channel: B43_SHM_SH_CHAN, the chanspec from corerev 40) after the
end of the frame received last: the ACK goes on the air 10.0 us after it;
on 40+, where the air time is not known, COND_TX_POWER comes 16 us after
it.

SPRs these ucode read that neither they, the host, the initvals nor a model
write during boot, beacons, a received and a sent frame: SPR_IFS_if_tx_duration
(0x14A, brcmsmac d11.h's iftxdur at 0x694, added to SHM 0x360/0x370 after a
frame, corerev 15+; its unit is not known), 0x005 (OpenFWWF's
SPR_Received_Frame_Count, against SHM 0x37F, 16..34), SPR_TSF_0x40 (0x120,
5..34), SPR_TSF_0x0e (0x107), SPR_PMQ_control_high (0x1F1), SPR_WEP_0x52 and
0x5a (0x1E9, 0x1ED), 0x0BC, SPR_IFS_0x32 (0x159, 30 and 40+), SPR_IFS_0x0e
(0x147, 5..14); on 40+ 0x021, 0x087, 0x244, 0x250..0x252. They read 0.

What the ucode of these revisions showed:

- The frame starts a word into the RX copy by core revision, not by PHY:
  each ucode's off1 against its initvals' SPR_RXE_COPY_OFFSET is +1 on 26,
  29, 32, 33, 34 and 40..46 (ucode32 and ucode34 have an N-PHY), 0 on 24,
  25, 27, 30 and before. Without it ucode32 and ucode34 counted every frame
  in rxinvmachdr.
- ucode25_mimo goes back to crypto RX mode before COND_TX_DONE of its
  ACK, as ucode24_lcn does: corerev 25 has corerev 24's crypto profile.
- COND_TX_POWER comes at the frame's end on the air: OpenFWWF reports a
  frame that wants no ACK as sent there, and it and 832.127's ucode30_mimo,
  ucode33_lcn40 and ucode43 go back to crypto RX mode there (txe.py). With
  the ACK held to SIFS, ucode43 does so 10 instructions after
  COND_TX_POWER, before COND_TX_DONE: crypto RX mode underflows a frame of
  unknown air time from its start on the air to COND_TX_POWER, no longer
  to COND_TX_DONE.


Core revision 65
----------------

The BCM4366c0's ucode65 (1128.13905, b67-fwcutter's of the FASTGate's
image) is arch15 but for opcodes (psm64.py): its two-operand jumps and its
add and sub families 0x40 under arch15's, two new instructions that start a
PHY or radio transaction, a nap at 0x002 (an inference) and the offset
registers at SPR 0x350. core.py's profile from corerev 64 is corerev 42's
with those, its buses (SPR 0x02F and 0x034, bit 15 busy, data SPRs 0x019
and 0x031), the enable's condition, 0x38, and ucode65's numbers of the TX
conditions and the TBTT (COND_MAP64). Its TX engine is txe.TxEngine65.

`fwmatrix.py` with ac33initvals65: the boot reaches the main loop with
UCODEREV 0x0468.13905 and the IRQ 0x1 of the suspend; enabled, a beacon at
each of 3 TBTTs, on the primary, with the IRQs 0x2, 0x4 and 0x8. A probe
request of the firmware's scan queued in FIFO 3 goes out: the ucode copies
its TX header and first bytes, hands it over, starts it at TX_NOW and at
TX_DONE consumes it and writes its TX status (frame ID 0x0003, one attempt).
16 MPDUs of a block ack session queued as b67 queues them (its TX header and
cache info, one epoch, MCS 7, FIFO 1) go out as one A-MPDU: the ucode sets
the limits from the cache info (48 MPDUs, a window of 64, 43940 bytes from
5408 us at 65 Mbit/s), hands the 16 over at once, starts each, and with no
block ack after the response timeout consumes them and writes one TX
status: frame ID 0x0001, SSN 100, 16 MPDUs sent at the first rate, none
acknowledged. Each MPDU's TX_DONE comes at its end on the air (the PPDU of
24128 bytes at MCS 7 lasts 2.97 ms), the response timeout after the last.
Its receive conditions are not corerev 42's (COND_MAP64): a PLCP raises
0x07, whose handler (0x0AA0) reads the RSSI and sets the reception up, the
frame's end 0x02, a good FCS 0x31 (else rxbadfcs counts it); 0x06 and 0x0F
go to its error handler (0x0E93), which drops the frame. The RXE looks the
addresses up itself (0x0B34 writes no command, 0x0B49 waits for SPR 0x271),
the RA's AMT row in bits 7:0 of SPR 0x274, the TA's in 15:8, addr1 and
addr2 in SPR 0x247..0x252, and SPR 0x02B reads 0x8000 at a single frame's
end. The push (0x104E) takes 0x12 words from SHM 0x7EE, waiting for SPR
0x008 to reach 0; the header's first word is SPR 0x2A3 or 0x2A4, the PHY's
status words follow from byte 4 (rxe.rssi_status() fills their RSSI from a
frame's power on the air), and SPR 0x290 bit 0 does not gate the DMA.
rxframe.py on ucode65: a unicast data or management frame to the chip is
pushed and acknowledged, a broadcast one pushed and not, one to another
station or with a bad FCS dropped and counted; an HT A-MPDU of three MPDUs
is pushed member by member and answered with a compressed block ack of
SSN 1 and bitmap 0x7, from the RXE's record (rxe.BlockAckRecord, SPRs
0x265..0x267).

Responses and beacons go to the PHY from SPR 0x320 = 0x8000 after a send
command in SPR 0x093 (bit 10, with bit 8 from template RAM): a beacon from
its template, past its 12 bytes, its PLCP in SPR 0x323..0x325; an ACK, CTS
or block ack from SPR 0x0E0 on (TxEngine65.launch_ppdu()). Without a send
command, SPR 0x320's bit 3 sends from shared memory (TXE65_SEND_SHM): an
RTS, from the copy of the frame's header, before a frame whose rate block
asks for one. A frame handed over and not sent, as after an RTS no CTS
answered, the ucode takes back by stopping the FIFOs (SPR 0x3E5, SPR 0x384,
TxEngine65.stop()) before it contends again: unmodelled, it polled SPR 0x384
forever and the host's next suspend failed. ucode65 leaves TXE0_CTL bit 0
set after a frame that wants no response, as ucode30_mimo, but sets the
next frame up only when it starts a contention, with the bit clear
(0x0094): here a COND_TX_NOW clears it (TxEngine65.due()). With the bit
kept, a broadcast held the frames behind it until the next beacon, and
vchip's tx_rearm() had the ucode launch again a frame it had not handed
over. A TXOP holds condition 0x15
only for its limit (SPR 0x115 us from SPR 0x112's TSF): without that end the
ucode never contends for a queued frame again.

ucode65 takes some 110 instructions from a PLCP to setting the RX mark: at
boardd.py's 8 per microsecond an HT frame of 50 us ends before it and is
dropped (the board askey-rtv1907-pcie runs it at 80). It naps before it
tests a frame's end (0x0C33), which a short one has reached by then: vchip
does not nap while a frame whose end has come is held, else an RTS's CTS
left a nap's 100 us later. An HT PPDU with the aggregation bit and one MPDU
is an A-MPDU's (RxFrame.eof False): its bytes count as a member's. A
frame's end is a level for ucode65 (Core.rx_end_level): when it drops what
it receives to send a response, an end left raised had its main loop wait
for good for a frame no longer there.

b67 on the virtual chip (boardd.py --dump after-dhd.txt --chip 43664 --d11
0x18001000 --corerev 65 --d11-efw full.txt.gz, the D11's DMA dma65.py: the
queues behind INDQSEL, the AQM descriptors that name the transmit ones, the
receive FIFOs with a 48-byte header, management frames to FIFO 2), in
pmap's x86 guest (build-guest-b43.sh with b67's firmware): the up on 36/20,
hostapd's AP with beacons every 102.4 ms, and with boardd.py --station a
station's open system authentication, association, ADDBA and 20 A-MPDUs of
8 MPDUs at MCS 7 received, each answered with a block ack, 164 frames to
mac80211, no restart. Two such guests on Revèrbd's air (its
examples/b67-ap-sta.lua, the board askey-rtv1907-pcie): the station
associates with the AP, both set up block ack agreements, RTS/CTS and
A-MPDUs go both ways, the AP's 5 pings are answered and 5 of the
station's 10 (the first wait for ARP), no restart; the oracle finds nothing
malformed, late or mistimed (an earlier run had two block acks 1.4 and
3.1 us past SIFS, not looked into). Its only findings are retransmissions
without the Retry bit: the TME's words (the Retry bit among them) are not
applied to the MPDUs of a FIFO's frame.

In the dongle (`dongled.py --efw ... --psm 65`, efwpsm.py) the firmware
uploads the ucode, which runs: the firmware reads its revision, its MAC
suspends and resumes, `WLC_UP` ends and a scan posts its probe requests.
The PHY's and the radio's reads come from efw-full where the capture shows
the hardware's values: past it the PHY's RX IQ estimate stays in progress.
With `--host` the frames of the TX rings go to the chip's TX engine and the
firmware reads the statuses the ucode writes: a scan's probe requests go
out. Then the PSMx's suspend fails, the PSMx not modelled.


Core revision 130
-----------------

The BCM63178's ucode_mu130_1 and ucodex_mu130_1 (b67's firmware files, the
RAX50v2's wl's uploads) are a wider instruction set, decoded by psm130.py:
54-bit words, psm64.py's opcodes in 11 bits, 14-bit operands, the offset
registers at SPR 0x220 and COND_TRUE at 0x5F. `psm130.py
ucode_mu130_1.fw` from PC 0 runs 24597 instructions with no unknown one: it
clears shared memory 0x0000-0x1FFF and halts at its first bus instruction,
to SPR 0x0C2 after waiting on its bit 15.

core.py's profile from corerev 128 is corerev 65's with psm130.py, the PHY
and radio buses at SPR 0x0C2 and 0x0C5 (data 0x0C1 and 0x0C4), the core
control's handshake in SPR 0x1F4, a go bit in SPR 0x400, the IRQs raised
through SPR 0x1C2/0x1C3 and the enable at condition 0x1C. Uploaded through
object space 0 and run, the ucode writes UCODEREV 0x067B.0x0149, raises
IRQ 0x1 with M_UCODE_DBGST 3 and, enabled, goes to its main loop with
M_UCODE_DBGST 2. The RAX50v2's wl (17.10.188.6401) under QEMU, its D11 the
virtual chip (`boardd.py --window 0x84000000 --d11 0x84001000 --corerev
130`) and the rest the capture, attaches and comes up. The PSMx, its
ucode in object space 8, is not modelled.

Hardware read from the ucode
----------------------------

- PHY at SPR 0x018/0x019: bit 12 reads, bit 13 writes up to corerev 30
  (OpenFWWF's `sel_phy_reg`/`write_phy_reg`, same sequence in the vendor
  ucode); bit 14 with bit 13 for a read on 40 and 42. `ucode22_mimo` with the
  corerev 42 commands hangs on its first PHY read. `ucode16_mimo`, `_lp` and
  `_sslpn` access the PHY alike.
- Radio: up to 22 the radio routines, of every PHY, go through the PHY's
  four-wire registers 0x0B/0x0D (b43's B43_NPHY_4WI_ADDR/DATALO), register in
  r0, value in r1 (8 bits), skipped while MACCONTROL.RADIOLOCK is set; from
  24 the routines at SPR 0x030/0x031 take the same r0/r1, 16 bits. The HT
  ucode writes 0x184, 0x584, 0x984 there (b43's R2059_C1..C3 core offsets);
  the LCN one reaches 0x033, 0x112, 0x113 (registers of brcmsmac's radio
  2064).
- PHY tables: the ucode writes table entries in bursts, the address once,
  then only the data: N and HT through 0x072/0x073/0x074, AC with the table
  in 0x00D, the offset in 0x00E and the data in 0x00F/0x010, the high half
  first.
- Operating mode: conditions 0x3D and 0x3E as MACCONTROL's INFRA and AP, a
  reading of the ucode (core.py). A station sends no beacon; an AP with a
  DTIM period (SHM 0x12) patches the beacon's TIM in template RAM.
- Crypto: the key reaches the engine through a control and a data SPR,
  0x1E3/0x1E2 up to corerev 30 and 0x1E4/0x1E5 on 40 and 42 (core.py's key
  port). Only the corerev 40+ engine is modelled, for reception (crypto.py).
- Handshakes: every ucode sets bit 2 of SPR_RXE_FIFOCTL1 before a MAC
  suspend and waits for it to clear; the arch15 ones set bit 5 of SPR 0x078
  and wait for bit 13.
- RX byte count: every ucode writes 6 to SPR 0x02A at COND_RX_PLCP, waits
  for an EOI of condition 0x06, then writes bits 0..11 of SPR 0x02B there;
  0 at the frame's end.
- TX launch: 0x0826 in SPR_TXE0_SELECT after the template pointer and
  TX_COUNT up to corerev 30 (OpenFWWF: "select TX_Count bytes from template
  ram, put into serializer and generate EOF"); SPR 0x320 with bit 15 on 40
  and 42. Each generation writes only its own.
- PHY control words on the HT-PHY (wl 6.30.223.271's ucode29_mimo, 832.127;
  `phyctl.py`): the TX header's words 0 and 1 go to SPR 0x86 and 0x8A
  (0x02B8, 0x02B9). From the TX core table, SHM words 0x374-0x378 (CCK,
  OFDM, then one to three streams), the entry's bits 7:0 replace bits 13:6
  of word 0, the core mask, and its bits 12:8 bits 14:10 of word 1, the
  spatial expansion (0x0ED2-0x0ED4; ucode26_mimo 0x0E1D-0x0E1F). For its
  own frames with SHM word 0x29 at 7 (HT) word 1 is the bandwidth and, in
  bits 8:3, word 0x0A of the rate block (0x078D, 0x13AC), where the N-PHY
  branch puts the mode and the coding; word 0 takes the same value in bits
  15:10 (0x0EC8), of which the core mask leaves bits 15:14.


Not modelled, or not known
--------------------------

- Of corerev 65: the RXE's errors (SPR 0x024, conditions 0x06 and 0x0F)
  and the carrier (0x03), the classification of frames to the receive
  FIFOs, the header's last 12 bytes, a block ack's frame control, VHT
  frames on the air, opcodes 0x070, 0x071, 0x082, 0x0B0 and 0x0B1, how the
  bus instructions encode their command.

- The radio's registers read as written, else 0.
- PHY tables have no width: an entry is the low data register with the high
  one latched, as b43 and brcmsmac access them; no table holds initial
  values, and the SSLPN, LCNXN and LCN40 PHYs have no table interface. Only
  a PHY made by `devices.phy_device` (vchipd, devcheck) has them: lockstep,
  and so fwmatrix, gives the PHY a plain register file.
- How long a bus transaction takes: `--bus-latency` is a model parameter,
  and whether bit 14 also covers an N-generation write the ucode does not
  wait for is the model's reading of the ucode, not a measurement.
- PHY registers the hardware updates (e.g. 0x05B0 read by the sslpn ucode,
  0x0235 by `ucode30_mimo`) read as written, else 0.
- The PHY revision: `fwmatrix.py` gives the type only.
- Other values in SPR_TXE0_SELECT (low bits 0x05, 0x07, 0x43) do not launch
  a frame.
- External conditions other than COND_TRUE, COND_MACEN, the modes, the TX
  engine's, the TBTT and condition register 4 stay false; their names are
  OpenFWWF's.
- arch5: nothing measured on hardware.
- Revisions other than 5, 11, 16, 22, 24, 26, 29, 30, 40, 42, 49: profile of
  their generation, reported as assumed. Corerev 4 and earlier: no
  instruction set; 128 and later: corerev 130's profile, reported as
  assumed.
