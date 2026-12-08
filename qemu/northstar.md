# A BCM4708 (Northstar) board for `bcm-board`

DD-WRT's own kernel and `wl` 7.14.164.18, the driver the R6400 captures come
from, on a QEMU model of the BCM4708 with the virtual 4331 behind PCIe 0:
`wl` attaches, loads its ucode into the virtual chip and starts an AP as
the captures do, and what it writes can be read off `boardx.py`'s log.

Sources read: DD-WRT `src/linux/universal/linux-4.4` (GitHub `mirror/dd-wrt`,
2026-12-03), `.config_northstar_smp`, `arch/arm/mach-brcm-hnd`,
`arch/arm/plat-brcm` (`bcm5301x_pcie.c`, `nvram_linux.c`), `brcm/arm/shared`
(`aiutils.c`, `aidmp.h`, `sbchipc.h`, `pcie_core.h`); QEMU v8.2.2.

## Where it is

- The kernel boots to its initramfs on the UART, one CPU. The clocks it
  prints are the R6300 v2's (`MPCORE Global Timer Clock 400000000Hz`,
  `CCA UART Clock Config: Sel=1 Ovr=1 Div=48`). NAND and serial flash find
  no device and the boot goes on.
- PCIe as on the R6400: `PCIE1 link=1`, the 4331 at 0001:01:00.0, BAR0
  0x08000000-0x08003fff, IRQ 163; PCIe 1 and 2 `link=0`.
- `insmod wl.ko`: the attach scans the 4331's EROM, measures the ILP clock
  on the PMU timer, reads SROM and OTP (zeros, as on the v2) and the SROM
  variables from the nvram, and makes `eth0`.
- The captures' steps (`cold-attach.sh`) on wl's ioctls, from `init.c`:
  `ap 1`, `bw_cap 2g 3` for 40 MHz, `chanspec`, `up`, `ssid`, `bss up`, 10 s
  of beaconing. `up` uploads ucode 0x03a0/0x2716, which the virtual chip
  runs, the R6400's `ucoderev 0x3a02716`; the HT-PHY init, its
  calibrations and the TX power control setup.
- On the R6400 v2's nvram it writes table 8's TSSI vmid 0x32 and TXPCTL_N
  0x0496 -> 0x0396, the v2 capture's values.

Not there yet: the board's interrupt during traffic.

## Pieces

| What | Physical | Model |
|---|---|---|
| Cortex-A9 MPCore: SCU, GIC, global timer, private timer | 0x19020000 (CBAR) | `a9mpcore_priv`; `reset-cbar` on the CPU |
| PL310 | 0x19022000 | `l2x0` |
| ChipCommon A, EROM, wrappers | 0x18000000, 0x18130000, 0x18100000- | pages with initial values: chip id 53010, caps, EROM of ChipCommon, three PCIe and the ARM core |
| UART | 0x18000300 | `serial_mm`, IRQ 117 |
| DMU, CRU / IHOST clocks, ChipCommon B MII | 0x1800c000, 0x19000000, 0x18003000 | pages with the values that give the logged clocks |
| PCIe 0, 1, 2 | 0x18012000-0x18014fff; windows 0x08000000, 0x40000000, 0x48000000 | `bcm4708-pcie-host` (`bcm4708_pcie.c`), one root bus each: `pcie0`, `pcie1`, `pcie2` |
| Mask ROM | 0xffff0000 | RAM page |

The PCIe host, as `soc_pcie_init()` drives it:

- the root complex's own configuration space through EXT_CFG_ADDR/DATA
  (0x120/0x124, 8 KiB): a type 1 header, class 0x0280 as the hardware's (the
  kernel fixes it up to a bridge), a root port's PCIe capability at 0xac, the
  link status read-only: data link active, x1, 2.5 GT/s with a device on the
  bus, 0 without;
- the link's configuration space through CFG_ADDR/DATA (0x1f8/0x1fc): bus 0
  or 1, slot 0, the device at that function of the root bus;
- the outbound window 1:1 onto PCI memory, inbound DMA 1:1 onto RAM, as the
  kernel programs OMAP/OARR and IMAP/IARR;
- INTA-D on one interrupt (163, 169, 175), gated by RC_INTX_EN (0x330).

Interrupt numbers are GIC hardware numbers: 117 is SPI 85, 163 SPI 131.

## The kernel

- `CONFIG_MACH_BRCM_NS`, no device tree. ATAGS are ignored
  (`__mach_head_fixup` returns r2 = 0 and its own machine number).
- `CONFIG_CMDLINE_FORCE` with `init=/bin/sh`: with an initramfs this kernel
  runs `init=` (`kernel_init()` tries `execute_command` where it means
  `ramdisk_execute_command`), so the initramfs has `/bin/sh` -> `/init`.
- `# CONFIG_MODVERSIONS`; `wl.ko` is built from `brcm/arm/wl` with the
  kernel (`make M=drivers/net/wl modules`), 7.14.164.18 (r692288).
- In-tree build: `drivers/net/hnd` takes its sources by paths relative to the
  build directory, so `O=` does not work. The Kconfig files the tree takes
  from `router/` through links (`rt3352`, `rt5592`, `rt7612`, `rt7620`) are
  empty files in a sparse checkout of `mirror/dd-wrt`, and `arch/x86/ras`
  has to be in it.

## Memory and nvram

RAM 128 MB at 0 and at 0x80000000, every 128 MB up to 1 GB, so that
`__mach_head_fixup`'s aliasing probe finds 128 MB; `PAGE_OFFSET` 0x80000000.

`early_nvram_init()` takes the nvram from `ram_nvram_buf` before any flash
when the buffer holds a header with a good CRC. The buffer is `__initdata`,
part of the image the decompressor writes, so it cannot be loaded beside the
kernel: `nvram-image.py` writes the header and the `name=value` strings into
the uncompressed `Image` at the symbol's offset, and `zimage.sh` compresses
that into a `zImage` with the tree's decompressor, which `build.sh` keeps in
`OUT/zimage`: no tree and no `make`, about a second (`xz` with the tree's
filters at its lowest preset instead of `-9e`). `wl` takes the 4331's variables from
`pci/1/1/` (domain 1, bus 1) and the board's `boardrev` and `boardtype` from
the global ones: without `boardrev` the attach stops after the D11's MACCONTROL
check.

## Time

The guest runs with `-icount shift=1,sleep=off`. With QEMU's virtual clock
on the host's, the time the guest waits for the board's answer counts as
guest time, which the board then has to run, which takes longer: the time
asked for doubles at every step and the guest stops making progress. On
instructions no time passes while the guest waits, and an idle guest jumps to
its next timer.

## The 4331

`interpreter/backplane.py` (`boardd.py --chip 4331`): the EROM as FreeBSD's
bhnd(4) enumerates a BCM4331, chip revision 2, package 8 and PMU rev 10
capabilities as bcma reports them on routers' 4331s, the D11's iostatus
(DMA64) as the v2 attach capture reads it; ChipCommon's identification, the
PMU timer and the clocks as models; the rest from the capture. Chip id bits
27:24 (cores) and ChipCommon's capabilities beyond the PMU are not from a
source.

## The 4360

`boardd.py --chip 4360`: the R7000's 2.4 GHz radio, a BCM4360 rev 3 behind a
PCIe gen2 core, D11 corerev 42, AC-PHY, radio 2069 rev 4. The R7000 runs the
same `wl` 7.14.164.18, but none of its captures holds the attach: the
`mmio-*` ones start after `insmod`, with the MAC already enabled. So the
board answers the whole attach from the models (`backplane.py` says where
each value comes from), and the capture only the PHY and radio after it.

    northstar/nvram.sh OUT r7000 r7000-pci-1-1.txt qemu_chanspec=6 \
        boardnum=32 boardrev=0x1301 boardtype=0x0665 \
        pci/1/1/macaddr=02:00:00:43:60:01
    northstar/wmt2mmiotrace.py cold-2g6-full.bin.gz 0x08000000 0x4000 > cold-2g6.mmiotrace
    DEVID=0x43a1 SUBSYS=0x0661 REVISION=3 northstar/run.sh OUT/zImage.r7000 RUN \
        cold-2g6.mmiotrace --chip 4360

`r7000-pci-1-1.txt` is the `pci/1/1/` lines of the R7000's `nvram.txt`. The
global `boardnum`, `boardtype` and `boardrev` are those DD-WRT's `detect.c`
takes for an R7000. `wl` attaches, makes `eth0`, and the steps go through to
`bss up` on ucode 0x03a0/0x2716, the R7000's `ucoderev`. The ucode raises
TBTT and beacon interrupts, but `vchip` has no TX engine for corerev 40+, so
no beacon reaches the PHY (`sent 0` in the report).

## Running it

    # QEMU with the board: README.md
    export QEMU=.../qemu-system-arm
    DDWRT=.../src/linux/universal/linux-4.4 northstar/build.sh OUT
    northstar/nvram.sh OUT v2 r6400v2-nvram-radios.txt qemu_chanspec=6 \
        boardrev=0x1601 boardtype=0x0646 pci/1/1/macaddr=02:00:00:43:31:01
    northstar/wmt2mmiotrace.py attach-2g6-20.bin 0x08000000 0x4000 > attach.mmiotrace
    northstar/run.sh OUT/zImage.v2 RUN attach.mmiotrace --chip 4331
    northstar/phylog.py RUN/access.log --tables 8 --regs 0x1e8

`run.sh` serves the board with `pmap/boardx.py`, so `--set` overrides reads
as there. `init.c` takes the chanspec from the nvram's `qemu_chanspec` (6,
6l, 11u; 6 without it) and marks each step in the log with a read of BAR0
0x3f00 + 4 * step (1 `ap` to 8 done). A run to the end of `bss up` takes
under a minute.

The capture gives what the models leave: the R6400 v2's attach captures
(`cold-attach.sh`) start with the trap armed, after the EROM scan, which the
models answer. `replay`'s cursor does not follow them for that reason: its
"capture N of M" says nothing here.

`pmap.py --northstar OUT` maps `wl` on this board, its reads of the board
or the nvram's numbers (`../pmap/README.md`).

## What it has given

Table 8's TSSI vmid and gain per core (0x0b/0x0f + 0x10 per core) as `wl`
writes them for each `pdetrange2g`, every other variable the v2's
(`nvram.sh` with `pci/1/1/pdetrange2g=N`, N from 0 to 31):

| pdetrange2g | vmid | gain |
|---|---|---|
| 5 | 0x96 0x5a 0x96 | 0 2 0 |
| 9 | 0x68 0x70 0x68 | 3 2 3 |
| 10 | 0x68 0x68 0x68 | 3 3 3 |
| 13 | 0x32 0x32 0x32 | 0 0 0 |
| any other | 0x96 0x96 0x96 | 0 0 0 |

TXPCTL_N is 0x0496 then 0x0396 for all of them. 3 and 13 are the R6400 v1's
and v2's, as their captures show. `extpagain2g` 1 (the v1's; the v2 has 0)
with range 13 does not change them.

## What changes wl's writes

`variants.sh` runs `init.c` once per nvram variant, `wlops.py` takes the
PHY, radio, table, shared memory and D11 writes of each step and
`wldiff.py` compares them with a base run. Two runs of the same nvram give
the same writes; the same nvram one byte longer changes shared 0x14f0 only,
which `wldiff.py` leaves out. On the R6400 v2's nvram, channel 6, 20 MHz,
one variable changed at a time (2026-12-04):

| Changes wl's writes | What |
|---|---|
| `boardflags` bit 5 | host flags 1 bit 10 |
| `boardflags` bit 12 (EXTLNA), `elna2g` (-6 to 15) | RX gain setup, three of them: EXTLNA with `elna2g` 2, with 1, and the rest (with EXTLNA, 0x411 and tables 0, 1, 0x28 entry 0 follow `elna2g`, signed); the RX IQ calibration's gain (0x845, 0x865, 0x885) |
| `boardflags2` bit 3 | host flags 3, GPIO control |
| `boardflags2` bit 7 | D11 0x028 |
| `boardflags2` bit 14 | host flags 4 bit 6 cleared |
| `boardflags2` bit 20 (ANAPACTRL 2G) | without it no table 7 0x010-0x01f and 0x090-0x09f, PHY 0x828 bits 2:0 set |
| `antswitch` | host flags 3, shared 0x00c6/0x00c8 |
| `cckbw202gpo`, `legofdmbw202gpo` | the rate blocks' power offsets; the CCK ones EXTNPHYCTL too (the beacon's 1 Mbit/s) |
| `maxp2ga0`-`2` | that core's target power |
| `pa2gw0a0`-`pa2gw2a2` | that core's power table (0x1a-0x1c) |
| `rxchain` | the RX cores' state (0x245, 0x801, 0x0b0, AFE overrides) |
| `txchain` | TX core table, PHY control words 0 of the ucode's frames, EXTNPHYCTL |
| `tssipos2g` | TXPCTL_IDLE_TSSI bit 14 |
| `temps_period` | when the temperature is read |
| `ccode`/`regrev` | target power and rate offsets |
| `pdetrange2g` | table 8, above |

None of the other bits of `boardflags` and of `boardflags2` 0-23 does, nor
`aa2g`, `ag0`-`ag2`, `antswctl2g`, `extpagain2g`, `triso2g`, `rpcal2g`,
`rxgainerr2ga*`, `phycal_tempdelta`, `tempoffset`, `tempthresh`,
`temps_hysteresis`, `eu_edthresh1g`, `mcs32po`, `mcsbw202gpo`, `mcsbw402gpo`,
the `*ul2gpo`, `legofdm40duppo`; nor, absent from the nvram, `itt2ga0`/`1`,
`noiselvl2ga0`, `txpid2ga0`, `tssifloor2g`, `sar2g`, `ed_thresh2g`,
`epagain2g`, `pdgain2g`, `tworangetssi2g`, `elnabypass2g`. Rate offsets show
only where the ucode's own frames carry them; a frame's own are in its TX
header, which this does not see.

A PHY register read back after a write gives what the capture's reads
allow: 0x280 and 0x283 written 0x363f read 0x363b, and wl's later
rewrites of the two write that back.

## Values from boot logs

DD-WRT's kernel prints what it derives from the clock registers; the model
has values that give the same results through its formulas:

| Kernel line | BCM4708 (R6300 v2) | BCM4709 (R7000) | Model |
|---|---|---|---|
| `MPCORE found at 19020000` | 0x19020000 | 0x19020000 | CBAR |
| `MPCORE Global Timer Clock ... on IRQ 27` | 400000000 Hz | 500000000 Hz | `periph_clk` from the CRU's PLLARM and policy registers |
| `CCA UART Clock Config: Sel=1 Ovr=1 Div=48` | same | same | ChipCommon A corecap UARTCLKSEL, corectrl UARTCLKOVR, clkdiv |
| `CCA UART Clock rate` | 100000000 Hz | 125000000 Hz | `iproc_slow_clk` (DMU LCPLL) |

Sources: DD-WRT forum, "Possible Bricked R6300v2"
(https://forum.dd-wrt.com/phpBB2/viewtopic.php?t=307823) and
"R7000 lan and wan ports not working"
(https://forum.dd-wrt.com/phpBB2/viewtopic.php?t=285119).

## Open

- The secondary CPU: the mask ROM page holds what the kernel writes, nothing
  runs a holding pen; `-smp 1` until then.
- QEMU's `guest_errors` log fills with `gic_dist_writeb: Bad offset` once
  `wl` is up: leave it off.
