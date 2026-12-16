# The RAX50v2 on the bcm63178 board

The Netgear RAX50v2's 2.4 GHz is the BCM63178's integrated WLAN (D11 core
rev 130, AX-PHY rev 51, radio 20704), run on the router by wlshim, the
RAX50v2 project's module that wraps Broadcom's wl core
(github.com/negrusti/RAX50v2). Here the same kernel, DTB and wlshim boot on
the `bcm63178` machine, its WLAN's backplane served by the board over a
socket, so that `pmap.py --rax50v2` changes the NVRAM and sees what wl
writes.

## What the guest is made of

| | from |
|---|---|
| kernel, modules, DTB | the RAX50v2 project's `kernel/`: mainline at `kernel/BASE`, its patches, `rax50v2_defconfig` with `CONFIG_CMDLINE_FORCE` off; `zImage modules broadcom/bcm6750-netgear-rax50v2.dtb` |
| `wlshim.ko` | the project's `wlshim/`, built against that kernel as its README says: the wl core `wl.o_saved-63178-arm` (17.10.188.6401) and the GPL `impl87/main` of Asuswrt-Merlin's `release/src-rt-5.04axhnd.675x` |
| `RAX50v2.nvm` | the stock firmware (`RAX50v2-V1.1.7.40_2.1.36.chk`): `tools/rax50img.py split`, then `etc/wlan/nvram/RAX50v2.nvm` from the rootfs (md5 `5aa1822c9a504162ee6cea2405e4d139`) |

`rax50v2/build.sh KBUILD WLSHIM_KO NVRAM OUT` puts them in OUT with
`init` (`rax50v2/init.c`) and the DTB with the devices the machine lacks
(NAND, PCIe, Ethernet and switch, USB, LEDs, keys, SPI, RNG, watchdog,
PL081) disabled. `rax50v2/initramfs.py OUT CPIO [KEY=VALUE]...` makes an
initramfs: init, `rfkill.ko`, `cfg80211.ko` and `wlshim.ko` with wlshim's
defaults (`up=1`: attach and up at load, on channel 1, as mmio-cold-2g6's
"wlshim load"), the NVRAM as `/lib/firmware/wlshim/RAX50v2.nvm` with the
changes given. It is not compressed and is padded to a size only OUT sets,
so that every NVRAM gives the guest the same memory layout: the DMA
addresses wl writes are then the same in every run.

## Booting

    qemu-system-arm -M bcm63178,wlan-socket=S,wlan-irq=46 -m 512 \
        -icount shift=1,sleep=off -kernel OUT/zImage -dtb OUT/rax50v2.dtb \
        -initrd CPIO -nographic -no-reboot \
        -append "console=ttyAMA0,115200 earlycon keep_bootcon maxcpus=1 rdinit=/init SETTLE=1"

with `pmap/boardx.py --socket S --trace mmio-cold-2g6 --bar-size 0x1000000
--d11-offset 0x1000` serving the WLAN. SPI 46 is the D11 MAC's line in the
DTB (`d11mac`); the M2M's (45) is not wired, the board having one.

- `keep_bootcon`: once the PL011 driver takes the console over, the guest's
  output stops on this machine; the boot console keeps it.
- The DTB has no PSCI node, so the kernel cannot power off: init prints
  `rax50v2-init: done` and pmap stops QEMU there.
- With icount the attach and the up take 1 s of the guest's time
  (`wlc_up: 0 (pub->up 1)`), and a run some seconds.

## Mapping the NVRAM

    pmap.py QEMU TRACES bcm63178-rev2/rax50v2/traces/mmio-cold-2g6/mmio-redacted.txt.gz \
        --rax50v2 OUT --nvram OUT/RAX50v2.nvm --nvram-map --only '^nvram:sb/0/'

or `--sets FILE` for chosen values. The baselines repeat exactly (no noise).

## Another chanspec

wlshim comes up on the core's default chanspec. With
`rax50v2/wlshim-chanspec.patch` applied to the RAX50v2 project's tree its
`chanspec=` parameter sets another before the up (the `chanspec` iovar, a
20 MHz one tested), and `initramfs.py --chanspec CS`, pmap's `--chanspec
CS`, pass it. The capture replayed stays mmio-cold-2g6.

## WLAN1: 5 GHz

The wl core attaches the BCM6755's WLAN1, devid 0x4492, for 5 GHz: with
that devid in its sb/0/ the guest comes up on 36/20, the 2.4 GHz capture
answering its reads. `rax50v2/wlan1.py OUT/RAX50v2.nvm BOARD_NVRAM NVM`
makes the NVRAM: BOARD's sb/1/ keys as sb/0/ (an RT-AX56U's `nvram show`,
say), devid 0x4492, the locale ALL; the RAX50v2's own sb/0/ keys stay, the
attach failing without them. An OUT with that NVM as RAX50v2.nvm and the
patched wlshim.ko then maps a 5 GHz channel's NVRAM:

    pmap.py QEMU TRACES bcm63178-rev2/rax50v2/traces/mmio-cold-2g6/mmio-redacted.txt.gz \
        --rax50v2 OUT5 --nvram OUT5/RAX50v2.nvm --chanspec 0xd064 --nvram-map --only '^nvram:sb/0/'

Of the 5 GHz channels 36 to 165 at 20 MHz each comes up so.
At 40 and 80 MHz too (`--chanspec 0xd826`, `0xe02a`).

A read the capture answers is not what wl wrote before it: a bit wl reads
back to change it comes from the 2.4 GHz capture there, and is checked on
the 5 GHz capture of the RT-AX56U, below.

## The RT-AX56U's chip

The RT-AX56U's capture (wl 17.10.157, its BCM6755's two slices) answers the
guest's reads as the RAX50v2's does. `rax50v2/rtax56u.py CAPTURE SLICE OUT`
makes an mmiotrace of a slice, 0 its 2.4 GHz WLAN0, 1 its 5 GHz WLAN1, for
`pmap.py` or `boardx.py --trace`; `rax50v2/wlan1.py --slice 0` the 2.4 GHz
NVRAM of the board's sb/0/ keys, as without it the 5 GHz one of its sb/1/.
The guest comes up on both, on the RT-AX56U's NVRAM or another. Its ucode
being 17.10.157's, wl finds the rate table 8 bytes lower in SHM than on the
RAX50v2's capture.

## Reads from a generator

`boardx.py --rand-kind phy --rand-kind radio --seed N` serves the PHY's and
the radio's reads from a generator seeded by N, the input and the read's
number; `--rand-after REG=VAL` from the first write of VAL to PHY register
REG on. Two runs that differ in the NVRAM after that point then read the
same values: what they write differently does not depend on what the
capture answered. wl's `rpcal2g` step, so, writes nothing on either
capture.
