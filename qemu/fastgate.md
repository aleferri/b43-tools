FASTGate: a BCA 4.16 kernel and dhd on bcm63138
=================================================

The Fastweb FASTGate (Askey RTV1907) is a BCM63138 with a BCM43664 (4366c0)
behind PCIe 0, a FullMAC dongle that the host's `dhd` drives. On the
`bcm63138` machine the FASTGate's kernel boots to a shell, and its `dhd`
and the chain load and look for the dongle: the host side of the 4366c0,
how its SROM, ARM CA7 and PCIe2 core are handled, without the router.

- The kernel: the FASTGate's, its bootfs' `vmlinux.lz` (image
  4165RTV1907VW2751811, 3.4.11-rt19 #9, its configuration built in).
  Its command line is built in and extended (`CMDLINE_EXTEND`), with
  `earlyprintk` already: another one registers the early console twice and
  printk loops on its first line. The ASUS 63138 GPL's kernel
  (`targets/VR9517UAC44-A-ASU/vmlinux`) boots too, with the same vermagic,
  but is not the modules' ABI: its `struct file` has a word more before
  `f_count` (`f_mode` at +0x28, `f_pos` at +0x30, the FASTGate's at +0x24
  and +0x28), and dhd, keeping a file's position at +0x28, reads
  `rtecdc.bin` from byte 0x1d, misses `RAMSIZE` and puts the NVRAM where
  the firmware does not look.
- The modules: the FASTGate's (`lib/modules/3.4.11-rt19/extra`). `wfd.ko`
  is `fastgate/wfd-stub.S`: the real one creates RDPA objects, which need
  `rdpa.ko` and the Runner.
- Userland: the ASUS busybox 1.17.2 with uClibc and the CMS libraries it
  links; it has no `--install`, `/bin` links its applets.

## The board

| | address | |
|---|---|---|
| DDR | 0 | 256 MiB |
| Cortex-A9 MPCore, GIC | 0x8001e000 | one CPU, booted in the secure world |
| PL310 | 0x8001d000 | |
| UART0 | 0xfffe8600 | `bcm63xx_uart.c`, GIC 64 |
| peripheral timers | 0xfffe8080 | 50 MHz up-counters, GIC 96-99: the kernel's clock source and clock events |
| PERF | 0xfffe8000 | RevID 0x631380b0 |
| MISC | 0xfffe8180 | strap: NAND boot, not from the boot ROM, PMC_ROM_BOOT clear (PMB direct) |
| ARMCFG | 0x80020000 | ARM PLL at 1 GHz on ARMPLL_SLOW; a policy change (GO) takes effect at once |
| PROC_MON | 0x80480000 | the SSB and PMB masters, commands that complete at once |
| PCIe 0, 1 | 0x80060000, 0x80070000 | windows 0x90000000, 0xa0000000, GIC 92, 93 |
| NAND boot window | 0xffe00000 | a page for `nvram.py`'s image |
| the rest | 0x80000000-0x807fffff, 0xfffe8000-0xfffeffff, 0xffd00000 | read 0 (`-d unimp`) |

The kernel's clock code compares `policy & ~MASK` with the policy it
wants, which never matches: it always rewrites the policy and waits for
GO to clear.

The BPCMs behind the PMB masters are registers that read back what was
written, but for what the kernel waits on: a zone's control reports the
state its power request asks for, the AIP's ARM power controls their
power and clamp requests in their status bits, and the PLLs (SYSPLL,
RDPPLL, SYSPLL2-4, the AFE PLL) read locked (`stat`) and in SSC mode
(`loop1`).

### The PCIe hosts

`bcm63138_pcie.c` is the root complex as `pcie-bcm63xx.c` drives it:

- its configuration space in the first KiB of the registers, a type 1
  header whose class code is idVal3's (0x43c);
- the link's configuration space at 0x8000, for the bus, device and
  function in the external configuration index (0x9000), which the kernel
  sets for any bus but the root complex's, device 0 only;
- the link up (DL status 0x1048 bit 13) with a device on the bus, MDIO
  accesses that complete at once;
- INTA-D as bits 1-4 of the level 1 interrupt (0x9400, with its mask set
  and clear), one interrupt;
- the window 1:1 onto PCI memory, inbound DMA 1:1 onto RAM.

Without a device the kernel powers the port down.

## The NVRAM

`kerSysEarlyFlashInit()` on a NAND boot reads the NVRAM through the boot
window. The 63138's image starts at 64 KiB, after the PMC's: with 128 KiB
blocks the NVRAM is at 0x10580. The FASTGate's NAND's first block (its
`nvram` MTD) is that block, with board id `RTV1907VWC3`. `nvram.py` writes
an NVRAM into an erased block, in the ARM's byte order: by default version
6, the board id (`963138REF_P502`, a boardparms entry of the kernel), PSI
size 48, 11 MAC addresses, a base MAC address; with `--from` the
FASTGate's, without its boot loader, and with `--mac` another base MAC
address, a copy to share:

    fastgate/nvram.py nvram.bin --from mtd3.bin --mac a2:57:8c:41:8c:ba

On a SPI NAND strap the kernel takes the board id from the
boot loader's parameters, and later reads the NVRAM through an MTD that,
with no flash behind the HS SPI controller, has no read: a NULL call.

## Running it

    fastgate/uimage.py bootfs/vmlinux.lz uImage
    arm-none-eabi-as -o wfd.o fastgate/wfd-stub.S
    arm-none-eabi-ld -r -o wfd.ko wfd.o
    fastgate/initramfs.py .../targets/VR9517UAC44-A-ASU FASTGATE initramfs.gz \
        --ko wfd.ko --fastgate-bdmf
    QEMU=.../qemu-system-arm fastgate/run.sh uImage initramfs.gz nvram.bin RUN

FASTGATE is the FASTGate's root's WLAN tree (`lib/modules`, `etc/wlan`).
Without a board the console reaches the shell after `dhd` gives up: four
tries, `No Broadcom PCI device enumerated!`.

## The 4366c0

`interpreter/backplane.py`'s `43664` is the FASTGate's chip as trace-tools'
`efw-bpdump -u` read it after dhd let it go (b43-next-traces,
`bcm43664-rev4/askey-rtv1907/bpdump`): its EROM word for word, ChipCommon,
the PMU as a core of its own with its tables, SYSMEM's banks, its ROM and
RAM behind BAR2. The dump answers the registers no model does (`--dump`,
bpdump.py), `--rom` gives the ROM's contents:

    pmap/boardx.py --socket board.sock --chip 43664 --dump after-dhd.txt \
        --rom rom.bin --log acc.log --report report.txt &
    QEMU=... fastgate/run.sh uImage initramfs.gz nvram.bin RUN \
        -device bcm-board,bus=pcie0,socket=board.sock,device-id=0x4365,\
    subsys-vendor=0x14e4,subsys-id=0x4365,revision=4,bar-size=0x8000,\
    bar2-size=0x800000

dhd finds the chip on PCIe 0, scans the EROM, reads ChipCommon's and the
PMU's capabilities, resets SYSMEM and sizes its RAM from banks 2 to 14
(1.75 MiB at 0x200000), then stops in `dhd_prot_attach`:
`dhd_runner_attach failure`. This dhd offloads to the Runner and gets its
CPU port and helper object from `rdpa.ko`, which needs the Runner. It
tries again 20 times.

## Not there

- The Runner, and with it `rdpa.ko`: dhd goes no further than its attach.
- CPU1, the NAND and HS SPI controllers, the switch, DSL, USB.
