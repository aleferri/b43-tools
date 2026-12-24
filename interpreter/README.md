PSM interpreter
================

`psm15.py` and `psm5.py` interpret the D11 PSM microcode in the two
instruction sets `disassembler/` knows: `arch15` (core revisions 15 and
later) and `arch5` (5..14). What they share, the opcode table and the
executor, is `psmlib.py`. They load a `d11ucodeNN` blob, raw (`raw-be32`, as
used with `b43-dasm`) or a b43 `.fw` image as `b43-fwcutter` writes it, in
8-byte words or packed in 7 bytes per instruction, as the vendor driver stores
its sslpn and lcn ucode (`wlc_ucode_write_byte`), and execute it instruction
by instruction, tracking GPR/SPR/SHM state.

They do not target one specific ucode build: the decoder works on the
bit-level instruction encoding, not on anything file-specific, and has been
run unmodified against four different corerev 42 blobs spanning two
distinct ucode families (bommajor 0x310 and 0x3A0), the arch15 ucode of
seven other core revisions and OpenFWWF (see Validation).


About this software
--------------------

The D11 PSM is the small in-chip microcontroller that runs the vendor's
closed-source MAC microcode (`d11ucodeNN.fw`, extracted by `b43-fwcutter`
and loaded by the driver at runtime; this project does not, and does not
aim to, replace it). `interpreter/` is a dynamic-analysis complement to
`disassembler/`: instead of only producing a static listing, it lets you
single-step execution from an arbitrary address with a chosen initial
state and inspect exactly what each instruction read and wrote.

It is split into two parts with very different confidence levels, both
documented at the top of `psmlib.py`, `psm15.py` and `psm5.py`:

- **Decoder** (bytes -> instructions): a from-scratch Python re-derivation
  of `disassembler/main.c`'s bit-level logic (instruction word layout,
  opcode table, operand field decoding). Validated instruction-by-
  instruction against `b43-dasm`'s own output -- see Validation below.
- **Executor** (instruction -> effect on machine state): confidence varies
  per instruction group. Plain arithmetic/logic (`add`/`sub`/`and`/`or`/
  `xor`/`sr`/`sl`/`rl`/`rr`/`nand`/`mul`), `orx 7,8` with two immediates
  (b43-asm's 16-bit `mov`), `jzx`/`jnzx` and `jand`/`jnand` are
  high-confidence: the source operand convention is structural in the
  original decoder, the `orx 7,8` concatenation is confirmed against a real
  MMIO capture (see Validation), `jzx`/`jnzx` follow b43-asm's own `jand`
  emulation, and `jand` jumps on a nonzero AND, `jnand` on a zero one, as
  measured on core revisions 22 and 42. The other jump conditions,
  `orx`/`srx` with other parameters, and `jext`/`jnext` (which test an
  implicit hardware flag the disassembler itself never needed to resolve)
  are best-effort or outright stubs. Every instruction the interpreter
  executes is tagged with its confidence level in the trace, so unverified
  territory is visible rather than silently assumed correct.


Usage
-----

    psm15.py <ucode.bin> [start_address_hex] [max_steps]
    psm5.py <ucode.bin> [start_address_hex] [max_steps]

Example (D6220's version-stamp block, see Validation):

    ./psm15.py d11ucode42.bin 0xF76 20

As a library:

```python
from psm15 import load_program, PSM

prog = load_program("d11ucode42.bin")
m = PSM(prog)
m.run(start=0xF76, max_steps=20, trace=True)
for instr, confidence, note in m.trace:
    print(instr.addr, instr.mnem, confidence, note)
print(hex(m.shm[0]))   # UCODEREV
```

`PSM.run()` raises `HardwareWaitLoop` when execution stalls without
advancing past its highest-reached PC for `stall_threshold` steps in a
row -- the expected outcome of running from the real entry point (PC 0),
where the boot waits on hardware the interpreter does not model (see Known
limitations). This is reported explicitly rather than spinning silently or
producing a misleading result.


Validation
----------

Decoder, checked against `b43-dasm -a 15 -f raw-be32`'s own output,
instruction by instruction, on D6220's 5976-instruction `d11ucode42`:

    jump-target address mismatches:  0 / 5976
    mnemonic mismatches:             0 / 5976, beyond the opcodes that
                                      b43-dasm has no mnemonic for either
                                      (0x002, 0x070, 0x071 and the 0x000
                                      end-of-code marker) -- a shared gap,
                                      not a disagreement between the two

Executor, checked against the version-stamp prologue (the block that
writes `UCODEREV`/`UCODEPATCH`/... to SHM), whose values are confirmed
independently by real MMIO captures. Running from that block's entry on
all four available corerev 42 blobs:

    board          start   SHM[0] (UCODEREV)   SHM[1] (UCODEPATCH)
    D6220          0xF76   0x3A0  (expected)    0x2715 (expected)
    TG789vac v2    0xF76   0x3A0  (expected)    0x05DE (expected)
    vd625          0xF77   0x3A0  (expected)    0x04B1 (expected)
    DSL-3580_EU    0xCED   0x310  (expected)    0x0002 (expected)

4/4 exact matches, including DSL-3580_EU's unrelated 0x310 ucode family --
not a value tuned to pass, the interpreter has no per-file special-casing.

The other instruction set and the other core revisions, decoder against
`b43-dasm` as above (mnemonics, operands and jump targets):

    blob                                         arch   instructions  mismatches
    OpenFWWF ucode5 (this fork's b43-asm)        5      1190          0
    DSL-3580_EU ucode16_mimo, ucode16_lp,        15     4221..5402    0
      ucode22_mimo, ucode24_mimo, ucode26_mimo,
      ucode29_mimo, ucode30_mimo, ucode40, ucode42

The DSL-3580_EU blobs are those `b43-fwcutter` extracts from
`impl14_v07/wlDSL-3580_EU.o_save` of the router's GPL release.


Known limitations
------------------

On its own, the interpreter run from the real entry point (PC 0) stops at the
first wait on the hardware: the PHY register interface (SPR 0x018/0x019) and
the SPR handshakes of the boot, then the main loop's external conditions.
`lockstep.py` runs the whole program against a host op stream, with the PHY
interface and the handshakes modelled as `core.py` describes them for the core
revision, and COND_MACEN and the modes (0x3D, 0x3E) taken from MACCONTROL; from PC 0 it boots both the
0x3A0 and the 0x310 builds of corerev 42, the corerev 22 `ucode22_mimo` and
OpenFWWF to their main loop. Every other `jext`/`jnext` condition stays false.

A MAC disable suspends the ucode only when nothing is pending. If the host
has just written a nonzero word to SHM byte 0x00B8 (0x7148, once in most
D6220 cold-sweep segments), the 0x3A0 builds copy it to SPR 0x0E7, start the
TX engine (SPR_TXE0_CTL = 0x4001), set bit 1 of SPR_BRC and go back to the
main loop to send a frame before suspending. That suspend completes only
with `lockstep.py --tx-engine`, a model of OpenFWWF's transmit sequence
(COND_TX_NOW, then COND_TX_POWER and COND_TX_DONE, each held until the
ucode acknowledges it) rather than a known semantic of the corerev 42 TX
engine; on the D6220 captures its outcome does not depend on the delays
given to it.

The 0x310 build (DSL-3580_EU) also waits on the TSF before that suspend: at
0x066C it goes back to the main loop until 8 microseconds have passed since
the value it saved in SHM word 0x81A. Without a running TSF it never gets
there; with `--psm-mhz` it sends its frame and suspends.

On arch15 `unk_002` (opcode 2 of the control group, beside `nap` 1, `calls`
4 and `rets` 5; arch5's `call`) has no operands and no known meaning; it is
executed as a no-op.

TKIP acceleration (`tkiph`/`tkiphs`/`tkipl`/`tkipls`) is not implemented.


Companion tools
---------------

The co-simulation tools read the host side as an op stream, one MMIO-level
operation per line, as the b43 AC-PHY port's trace and capture tools
(`test/integration`, `reverse-tools/mmio2ops.py`) write it:

    [<timestamp> #<n>] cpu<N> <CLASS> key=0x<hex> ...

with classes such as

    REG.WR     off= val=
    OBJ.WR     addr= val= sel=
    MAC.MCTRL  val= [mask=]     (vendor captures: brcms_b_mctrl's mask/val)
    MAC.MCMD   val=
    MAC.MHF    addr= val= mask=

A tool skips the classes it does not use.

`vchip.py` is the virtual chip: the PSM running the real ucode and the
hardware around it, built from the `core.py` profile of a core revision, the
protocols of `buses.py` through which the ucode reaches PHY and radio, and
the PHY and radio devices behind them. Its docstring describes what it
models.

`vchipd.py` serves the chip to a driver over stdin/stdout: the driver
forwards the D11 core's MMIO and the passing of time, the chip answers the
reads and says when an interrupt is pending. The board is given by options
(core revision, PHY version word, the radio's identity registers):

    ./vchipd.py --corerev 42 --phy-ver 0x0b01 --radio 0=0x4 --radio 1=0x2069

    W <off> <val> <bits>    an MMIO write            -> K <irq>
    R <off> <bits>          an MMIO read             -> V <val> <irq>
    T <us>                  time passes              -> K <irq>
    Q                       end                      -> K <irq>

`dma.py` is the D11's 64-bit DMA engines: the descriptor rings in the host's
memory, the transmit ones feeding the chip's TX FIFOs (`txe.py`); with
`dma_fifos`, the chip has them at 0x200 and its XMITSTAT and interrupt bits
follow them.

`devices.py` models PHY and radio as register files plus behaviours (table
ports, busy bits, status bits), chosen by PHY type and radio id; the table
ports of N, HT, LP and LCN follow b43's and brcmsmac's accesses and the
ucode's, not a capture. The LCN40's busy bits, the TX I/Q-LO calibration's
and the PAPD's, are the HP 2230's capture's; the N-PHY's (the RX I/Q
estimate, the TX I/Q-LO calibration, 0x2BE, the RF sequence's triggers,
0x2FF) and its sample player the HP BCM43228's. A device with a source answers
the host from it where it does not model a register, and `calibrated()`
learns from a capture which bits and which table cells the hardware changes
(on the HP 2230: 9 PHY registers, 196 cells of tables 0 and 24, 17 radio
registers), so that the rest reads back as written. `devcheck.py`
replays the PHY and radio accesses of a capture on them and counts the reads
they predict right; `--clock` runs the devices on the capture's time, where
its lines carry it to the microsecond (mmio2ops' of an mmiotrace):

    ./devcheck.py cold01-clean.txt --phy-type 0xb --radio-id 0x2069

`board.py` is the whole board as the host sees it through its PCI function:
BAR0 and the vendor configuration registers, routed by backplane address to
the models of the chip's cores. A read no core models goes to a fallback by
BAR0 offset, `replay.py`, which answers it from a capture: each register's
values in the capture's order, the D11's data ports keyed by the index last
written. The board counts those reads by backplane address, which is what of
the board is still to be modelled, and the replay counts how closely the
driver retraces the capture. `boardd.py` serves the board to QEMU's
`bcm-board` device (`qemu/` of reverbd, github.com/aleferri/reverbd, which
has this repository as a submodule), so that a driver in a guest runs on it, and
lets the cores reach the guest's memory, as the chip's DMA does:

    ./boardd.py --socket /tmp/board.sock --trace attach.txt --bar-size 0x8000

With `--d11 ADDR --corerev N` the D11 core is the virtual chip, with its DMA,
running the ucode the driver uploads; its PHY and radio are calibrated on the
capture and answer from it what they do not model. With wl 6.30.223.271 on
the HP 2230's BCM43142 capture (`--d11 0x18001000 --corerev 33`), wl brings
its interface up and, asked for a scan, queues 22 probe requests on FIFO 3,
which ucode33_lcn40 sends and reports; wl reclaims them on their TX status.
The capture alone ends at the interface's up: wl's first MAC suspend after
it waits on MI_MACSSPNDD, which a replay cannot give. The PSM runs at 8
instructions per microsecond (`--psm-mhz`): wl sets HOSTF3 bit 12, which
keeps the ucode's main loop from napping, and at 80 the interpreter cannot
keep up. A revision with an estimate in `core.PSM_MHZ` starts from it
instead: 35 on corerev 30, from the RT-AC56U's A-MPDU underflows, and on
corerev 42 the 160 measured on the BCM4352 and BCM4360.

The TX status FIFO (`txe.StatusFifo`) is unbounded; `--txs-depth N` makes
it a ring of N entries whose read and write positions are compared alone,
which loses N statuses each time the ucode gets N ahead of the host. On
corerev 40+ `--txs-hold BITS` holds the BMCCmd commands with those bits
(0x100 Consume, 0x200 Aggregate) while it is full, a hypothesis: 784.2 waits
for Consume in the middle of a status and for Aggregate before a send, the
open ucode for neither.

On corerev 40 and 42 the PHY refuses the frames whose cause of a TX error is
known (`txe.py`'s `refused()`): the error is in PHY register 0x007, the ucode
counts it and saves its copy, and the driver gets its PHY TX error interrupt.
`--tx-chains MASK` gives the TX cores the PHY has on, which are not checked
without it. On corerev 40 `--cross-epoch` makes the AQM aggregate across a
change of epoch, a hypothesis: ucode40 then cuts the A-MPDU there only if
the driver repeats the epoch in bit 9 of `tso_info`.

With `--wps PCAP` a WPS enrollee (`wps.py`, with python3-cryptography) waits
for the push button of a driver's AP, takes its credential (M1 to M8, each
message's authenticator checked) and writes the exchange's frames to PCAP.
With `--join` (`wpa.py`) it then joins with that credential: the 4-way
handshake, DHCP, ARP and ICMP echoes in CCMP frames, which the chip's crypto
engine (`crypto.py`'s `CryptoEngine30`) decrypts and encrypts.

With `--ap` an AP (`accesspoint.py`) answers a driver's station on the
virtual chip's air: probe responses, open authentication and association,
ARP replies, the ACKs (a CTS to an RTS, whatever its flags), and beacons;
`--ap-wmm` announces WMM with the TXOP
limits given, `--ap-brcm` Broadcom's vendor element. With `--ssb-ids` the
cores of an SSB chip answer their IDHIGH themselves and a TMSLOW reset
clears the virtual chip's MAC control (`ssbagent.py`): b43-next attaches to
the HP 550's BCM4312 (`--d11 0x18001000 --corerev 15 --ssb-ids
0x42439006,0x4243812f,0x424380da,0x42438209`, behind PCIe with pmap's
`PCIE=1`), where a replay by BAR0 offset gave the capture's order to its
scan, and with the directed frame queue valid in MACCMD, as wl, it
associates to the AP and sends its data.

With `--chip 4331` the board has the 4331's backplane (`backplane.py`): its
EROM, ChipCommon with the PMU, the wrappers and the PCIe core's indirect
ports, the D11 at 0x18001000 as the virtual chip (corerev 29), and the rest
from the capture. A driver can attach to it from the chip id on, which an
attach capture does not hold when its trap is armed after the probe's first
reads: DD-WRT's wl 7.14.164.18 on the R6400 v2's attach capture attaches and
brings its interface up on ucode29 (reverbd's `qemu/northstar.md`). `--chip 4360`
is the R7000's BCM4360, with a PCIe gen2 core (`PCIe2Core`). Since no
capture holds its attach, the chip gives what the attach reads beyond the
backplane: the OTP's PMU resource, a PLL control word, and the PHY and
radio identity registers.

`dongled.py` serves the same board to the chip's own CPU: QEMU's
`bcm-dongle` machine (reverbd's `qemu/`) runs a FullMAC chip's firmware, and its
accesses to the backplane go to the cores' models by address, the rest to an
efw-bpdump dump (`--dump`). With `--chip 43664` the board has the
4366c0's backplane, SYSMEM with its ROM patches, the GCI's commands done at
once and ChipCommon's UART; with `--efw` the D11 core answers from a trace
of the firmware's own accesses to it (`efw.py`, b43-next-traces' efw
traces), as a capture answers a host. Reverbd's `qemu/fastgate.md` boots the
FASTGate's firmware on it.

`lockstep.py` co-simulates a host op stream with the ucode as one machine:
the PSM starts at PC 0 on PSM_RUN and runs `--cycles` instructions after
every host operation, over shared memory and an IHR register file the
host's MMIO writes reach (SPR n is MMIO 0x400 + 2n). Its report lists every
assumption it had to make: the external conditions with the value used, the
SPRs read before anyone wrote them, the PHY registers the ucode read and where
their value came from.

    ./lockstep.py b43.trace d11ucode42.bin --cond-inc cond.inc

The captures do not contain the initvals: `--initvals` writes them (initvals,
then bsinitvals) when the ucode first reports MAC_SUSPENDED after PSM_RUN,
where brcms_b_coreinit writes them. A fixed `--cycles` is too short for the
boot, which clears shared memory before suspending (about 9700 instructions on
the 0x3A0 builds): host writes made meanwhile are lost. `--settle MAX` runs
the ucode until it is idle after each host operation instead, and adds a
timetable to the report: the instructions the ucode spends on each operation,
when it raises IRQ bits, and the shared-memory words it writes that the host
reads later.

    ./lockstep.py cold01-ch36-bw20.txt d11ucode42.bin --settle 200000 \
        --initvals d11ac1initvals42.bin --initvals d11ac1bsinitvals42.bin

The initvals can be brcmsmac's d11init blobs or b43's `.fw` images.

`--corerev N` (default 42) picks the instruction set and the `core.py`
profile, per generation:

    corerev  PHY (SPR 0x018/0x019)             radio                       handshakes           read from
    5..14    bit 12 read, 13 write, 14 busy    -                           RXE_FIFOCTL1         5 (OpenFWWF), 11
    15..23   bit 12 read, 13 write, 14 busy    PHY 0x00B/0x00D             RXE_FIFOCTL1, 0x078  16, 22
    24..39   bit 12 read, 13 write, 14 busy    SPR 0x030/0x031, as PHY     RXE_FIFOCTL1, 0x078  24, 26, 29, 30
    40..     bit 14 start/busy, 13 read        SPR 0x030/0x031, 12/13/14   RXE_FIFOCTL1, 0x078  40, 42, 49

Up to corerev 23 the radio is behind the PHY's four-wire registers, the
radio register in 0x00B and its data in 0x00D. A revision outside a
profile's "read from" list is reported as assumed. `--bus-latency N` makes
each PHY and radio transaction take N instructions, the busy bit set
meanwhile; nothing measured gives N, 0 (the default) completes it at once.
PHY register 0 reads as the trace's MMIO PHY_VER, or as `--phy-ver`.

Condition register 4 follows SPR_BRC bit by bit, as OpenFWWF documents it.
`--tx-engine IFS,START,DONE` adds the TX engine model described below, with
its delays in PSM instructions (START and DONE after the frame's air time
where the PLCP gives it).

On corerev 40 and 42, the TX engine model starts a frame when the ucode writes
SPR 0x320 (SPR_TX_Serial_Control) with bit 15 set: 0x8001 when it sends a
queued frame, 0x8000 when it sends the beacon (0x0462 on the 0x310 build).
The frames handed over last go on the air then (`sent`), with the PLCP of
their TX header's first rate block; the beacon from the template whose valid
bit the ucode cleared last, at the bases and lengths the drivers write
(`txe.py`'s BCN40_BASES; which template and which bytes are not read from a
chip). TX_POWER and TX_DONE come after each one's air time.
Up to corerev 30 it starts one on 0x0826 in SPR_TXE0_SELECT, TX_Count bytes
of template RAM; other values written there are not modelled.

`--psm-mhz F` makes the TSF run: SPR_TSF_WORD0..3 (0x119..0x11C) advance by
one microsecond every F instructions, as on a PSM running one instruction per
cycle at F MHz: 160 on corerev 42 (b43-next's docs/psm-clock.md); on the
others F is a model parameter, like the TX engine delays. Host writes to MMIO 0x632..0x638 or to the 32-bit TSF registers at
0x180/0x184 set the TSF, and so do ucode writes to those SPRs. A loop that
reads the TSF is not idle for `--settle`. On D6220's cold01 capture the
report is the same at 80 and at 200.

With the TSF running, the beacon interval the host programs raises
COND_TX_TBTTEXPIRE (0x2C) at every TBTT: MMIO 0x188 (tsf_cfprep) holds the
interval in microseconds shifted left by 6, MMIO 0x18C (tsf_cfpstart) the
first TBTT, as brcmsmac and b43 program them. An op line `cpuN WAIT
us=0x...` lets that much time pass; while the ucode is idle the clock jumps
to the next TBTT. Raising one condition at a time on an idle, enabled ucode
(`condfuzz.py`) finds 0x2C as the only one that reaches the beacon block on
both families, through bit 12 of SPR_BRC.

    cpu0 MAC.MCTRL val=0x04000404
    cpu0 MAC.MCTRL val=0x04060402
    cpu0 REG.WR off=0x0188 val=0x00640000
    cpu0 REG.WR off=0x018c val=0x00019000
    cpu0 MAC.MCTRL val=0x04060403
    cpu0 MAC.MCMD val=0x00000003
    cpu0 WAIT us=0x00060000

With `--settle 300000 --tx-engine 20,10,30 --psm-mhz 80` and the initvals,
this sends a beacon at each of the three TBTTs on DSL-3580_EU and on D6220,
raising TBTT_INDI and BEACON_TX_OK each time.

`cond.py` parses OpenFWWF's `cond.inc` (github.com/fullstory/openfwwf) into the
external-condition map, so the jext/jnext signals the executor stubs can be
referred to by name and turned into `ext_flags` seeds:

    ./cond.py                       # list COND_* -> selector
    python3 -c "from cond import CondMap; print(hex(CondMap.load().by_name('TX.MACEN')))"

Seeding the matching condition steers the real dispatcher: from the main loop,
with `COND_RX_COMPLETE` forced the ucode enters its RX handler where unseeded it
idles. The names are OpenFWWF's corerev-5 (arch5) names; the selector layout and
`COND_TRUE=0x7F` carry over to the arch15 cores, but a given bit is a lead for
a newer core, not a guarantee.

`condfuzz.py` brings the co-simulation to a state with an op stream, then
raises each condition in turn (on top of any given with `--with`) and lists
those that lead the ucode to a target address, or with `--blocking` those
that keep it away. Conditions stay raised until the ucode acknowledges them,
where hardware may drop them sooner: a hit is a lead to read in the listing.

    ./condfuzz.py idle.ops d11ucode42.bin 0x016B --psm-mhz 80 \
        --tx-engine 20,10,30 --initvals d11ac1initvals42.bin \
        --initvals d11ac1bsinitvals42.bin

`fwmatrix.py` runs every ucode of a `b43-fwcutter` output directory: the
decoder against `b43-dasm`, then a boot and a beacon interval in
`lockstep.py` with the profile of the ucode's corerev and the initvals of its
PHY. STATUS.md has its results on the DSL-3580_EU driver.

    ./fwmatrix.py fw/b43 --dasm ../disassembler/b43-dasm

`rxe.py` is the chip's receive engine: a frame given to `rx_frame()` reaches
shared memory and raises the receive conditions, and the ucode's push puts
its RX header and the frame in a FIFO. `rxframe.py` receives frames after
fwmatrix's beacon setup and prints the SHM counters that moved (brcmsmac's
struct macstat from word 0x70). With every 784.2 ucode (6.30.163.46 driver)
that has initvals, and with OpenFWWF, a data frame for the station is pushed
with an RX header and acknowledged; one for another station, or with a bad
FCS, is dropped, also in a sequence of frames (--then):

    ./rxframe.py fw/b43 ucode42
    ./rxframe.py openfwwf ucode5 --initvals openfwwf/b0g0initvals5.fw \
        --initvals openfwwf/b0g0bsinitvals5.fw

`--ampdu N` sends an HT A-MPDU of N such MPDUs at MCS 7 instead (rxe.py's
RxFrame `behind`: SPR 0x02B gives each member's length, the members after
the first stream without a PLCP). 784.2's ucode30_mimo pushes each member
with its RX header, as on the RT-AC56U:

    ./rxframe.py fw/b43 ucode30_mimo --fc 0x0188 --len 1400 --ampdu 3

`--rx-buffer BYTES` (or `chip`: 383 bytes on corerev 30, 1020 on corerev 42,
what the RT-AC56U shows) cuts a frame the ucode has not let stream by then
(SPR_RXE_FIFOCTL1 bit 7 while it arrives) at that size, with no
COND_RX_FCS_GOOD; `--mbps R` sets the frame's rate for its air time. 784.2's
ucode42 lets a 1000-byte frame at MCS 7 stream at the mark and pushes it whole:

    ./rxframe.py fw/b43 ucode42 --fc 0x0088 --len 1000 --mbps 72 --rx-buffer chip

`txe.py` is the chip's TX FIFOs before corerev 40: a frame given to
`tx_frame()` is what the host's DMA queues (TX header, then the frame), the
ucode moves its bytes with SPR_TXE0_SELECT and reports its TX status in
SPR_TX_STATUS0..3. `txframe.py` replays a TX header and frame b43-next
queued, taken from a capture, with b43-next's host side (rxframe.setup()),
and prints what the ucode sent and the status it gave; `--ack` answers
the frame with an ACK once it ended on the air. Without a capture (before
corerev 40) it queues a data frame with the TX header b43 would write:

    ./txframe.py fw/b43 ucode30_mimo capture.txt --index 3 --ack
    ./txframe.py fw/b43 ucode33_lcn40 --ack

A frame handed to the PHY is on the air for the time its PLCP gives, at the
encoding of SPR_TXE0_PHY_CTL: COND_TX_POWER and COND_TX_DONE come the TX
engine's delays after its end (txe.py).

`phyctl.py` shows the PHY control words a pre-AC ucode sends a frame with,
SPR 0x86 and 0x8A from the frame's start to its launch: a data frame queued
with b43-next's format 598 TX header and the words given (`tx`), or the ACK
of a frame received (`ack`, `--po` the power offset in its rate block). SHM
words go in with `--shm`; the HT ucode with the TX core table wl writes on
the R6400 v1:

    ./phyctl.py fw/b43 ucode29_mimo tx --word0 0x01c2 --word1 0x007a \
        --shm 0x374=0x0207 --shm 0x375=0x0207 --shm 0x376=0x0207 \
        --shm 0x377=0x0307 --shm 0x378=0x0007

`rfcheck.py` judges what the driver programmed the radio to do. The virtual
chip hears and is heard whatever its synthesizer runs at; a board is not.
Before corerev 40 `boardd.py` attaches it (`--no-rfcheck` leaves it out). Each
time the MAC is enabled it holds the tuning against the channel the driver
writes to the ucode, and it judges each frame that goes out. What it says is
an event in the log (`RF synthesizer: ...`), the count is in the report.

| rule | what it says | lost |
|---|---|---|
| `synthesizer` | radio 2057's frequency, from its divider and reference, is not the channel's centre | everything |
| `cck` | a CCK frame at 5 GHz, sent or received | the frame |
| `half` | N-PHY: the beacon on the secondary channel | the frame |
| `wide` | a 40 MHz frame on a 20 MHz channel | the frame |
| `radio-port` | N-PHY, corerev 24 on: the radio written through 0x3f6/0x3fa; 0x022 then reads 0x30, as on the BCM43228 | |
| `phy-band`, `core-gmode`, `core-width`, `resampler` | the PHY's band, the core's G mode and width clock, the PHY's rate word are another channel's | |
| `macctl-gmode` | G mode written to MACCONTROL from corerev 17 | |
| `antenna-switch` | table 9 has the other band's cells only | |
| `slot` | not 9 us at 5 GHz | |
| `cascode` | radio 2057 rev 9: 0x0fe written for 0x102 | |
| `papd` | radio 2057 rev 9: a PAPD run without PHY 0x358 cleared | |
| `chains` | N-PHY: a legacy OFDM frame on both chains without CDD, or on one with it | |
| `sgi40`, `spacing` | N-PHY: HT40 with the short guard interval, A-MPDU members under 4 us | |

The rules without a loss are what wl never does; what they cost on a board
is not known. On a capture, without a chip:

    ./rfcheck.py attach.ops

wl 6.30.223.248's on the HP BCM43228, 1164 tunings on 40 frequencies, gets no
complaint, nor does 7.14.89.14 as an AP on Revèrbd's `hp-182c-d6220`, on 36 and
112 at 40 MHz and on 6. `test_rfcheck.py` has a case for each rule.

`ucode_init.py` runs just the version-stamp prologue and dumps the shared
memory the ucode writes (UCODEREV/PATCH/...); `extcond_scan.py` lists, named via
`cond.py`, the jext/jnext conditions a blob tests:

    ./ucode_init.py d11ucode42.bin --out ucode.shm
    ./extcond_scan.py d11ucode42.bin

`hwscan.py` lists the hardware a blob waits on (a conditional jump a few
instructions back, on an SPR or on a condition), every condition it tests,
and what of the virtual chip answers each: a bus or handshake of the profile,
the module that names the register, or nothing.

    ./hwscan.py fw/b43/ucode42.fw

`cosim.py` runs the real ucode against a host MMIO trace, sharing one state so
the microcode reads what the host wrote and writes back, then snapshots the
complete D11 state (shared memory, scratch, RCMTA, template RAM, the MMIO/IHR
register file, and the PSM's own GPR/SPR):

    ./cosim.py host.ops d11ucode42.bin --out d11.state

The boot hand-off runs the validated version-stamp; per-command hand-offs
run the main loop, but a command the ucode picks up by reading the MAC
command register dispatches through IHR reads this interpreter does not
model, so those handlers do not run (the command is recorded, and whatever
the host routed through shared memory for it is still applied).

### BCM4360 AC, D11 revisions 40 and 42

`boardd.py --d11-ac` selects the R6200 serializer. The default engine
is unchanged. Use `--station-vht` for the two-stream peer. The R6200
guest uses an open AP on 36/80 with `--station-arp 10.1.0.2 10.1.0.1`.

`--vht-offload` is experimental. With wl 6.30.163.2002 and 802.208
the host hands off real DMA frames, the AQM selects a group and the
PSM sends RTS. After a valid CTS the model continues from the first
descriptor's VHT rate. It applies the 64-bit compressed BA to the
12-bit sequence numbers, resends missing MPDUs with Retry set, and
posts one simulated status per original group. It allows up to three
attempts at the same rate. The post-CTS launch, header refresh, timing,
retry limit and status fields need hardware confirmation.

`--station-loss partial` misses the second MPDU once. `timeout` drops
one data BA and `exhaust` drops every data BA. BAR is answered from
the receive history. Run `python3 interpreter/test_vht.py -v` without
firmware. See the companion Reverbd qemu/r6200/ampdu.sh for guest runs.
