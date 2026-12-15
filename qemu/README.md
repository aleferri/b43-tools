qemu: a Broadcom board as a PCI device
=======================================

`bcm_board.c` is a QEMU PCI device with a board's IDs and BAR0 size that
knows nothing of the chip: BAR0, the vendor part of the configuration space
and the passing of the virtual clock go to a board served on a UNIX socket
(`interpreter/boardd.py`), and the board's interrupt line comes back with
every reply. Before its reply the board may read and write the guest's
memory, as the chip's DMA engines do. A driver in the guest, b43 or wl, runs
on the board as on the card. The protocol is at the head of `bcm_board.c`.

It is for QEMU 8.2.2, Ubuntu's source (`qemu_8.2.2+ds.orig.tar.xz`):

    tar xf qemu_8.2.2+ds.orig.tar.xz && cd qemu-8.2.2
    patch -p1 < qemu-8.2.2.patch
    cp bcm_board_link.c bcm_board.c bcm_soc_board.c hw/misc/
    cp bcm_board_link.h bcm_soc_board.h include/hw/misc/
    cp bcm63178.c bcm_dongle.c hw/arm/
    cp bcm4708.c hw/arm/
    cp bcm4708_pcie.c hw/pci-host/
    cp bcm4708_pcie.h include/hw/pci-host/
    cp bcm63138.c hw/arm/
    cp bcm63138_pcie.c hw/pci-host/
    cp bcm63138_pcie.h include/hw/pci-host/
    cp bcm63xx_uart.c hw/char/
    cp bcm63xx_uart.h include/hw/char/
    cp bcm63268.c hw/mips/
    cp bcm63268_pcie.c hw/pci-host/
    cp bcm63268_pcie.h include/hw/pci-host/
    cp bcm4704.c hw/mips/
    cp bcm47xx_pci.c hw/pci-host/
    cp bcm47xx_pci.h include/hw/pci-host/
    mkdir build && cd build
    ../configure --target-list=x86_64-softmmu,arm-softmmu,mips-softmmu,mipsel-softmmu \
        --enable-fdt=system --disable-install-blobs
    ninja qemu-system-x86_64 qemu-system-arm qemu-system-mips qemu-system-mipsel

The patch adds the Kconfig and meson entries of the devices and of the
`bcm4708`, `bcm63138`, `bcm63178`, `bcm63268`, `bcm4704` and `bcm-dongle`
machines, and keeps the build from unpacking the
EDK2 images, which the `+ds` tarball does not have. `bcm4708` is a Broadcom Northstar SoC with
its three PCIe hosts, on which DD-WRT's kernel and `wl` drive a board behind
PCIe 0 (`bus=pcie0`): `northstar.md` and `northstar/`. `bcm63268` is the
Netgear D6220's SoC with its PCIe host, on which the D6220's own kernel and
`wl` drive a board behind it (`bus=pcie0`): `d6220.md` and `d6220/`.
`bcm63138` is the SoC of the Fastweb FASTGate (Askey RTV1907), on which a
BCA 4.16 kernel boots and the FASTGate's `dhd` drives its 4366c0 behind
PCIe 0, with BAR2, the dongle's memory (`bar2-size`): `fastgate.md` and
`fastgate/`. Both BCM63xx machines share the
peripheral UART, `bcm63xx_uart.c`.
`bcm-dongle` is a FullMAC chip's own CPU, a Cortex-A7 with the chip's ROM
and RAM, whose backplane is served on a UNIX socket as the board's is
(`interpreter/dongled.py`, `bcm_board_link.c`'s protocol at backplane
addresses): the 4366c0's firmware boots on it, `fastgate.md`.
`bcm4704` is a Silicon Backplane router SoC with its PCI core in host mode,
on which the Linksys E1200's linux-2.4 kernel and `wl` 5.60.120.19 drive a
board behind it (`bus=pci0`): `e1200.md` and `e1200/`.
`bcm63178` is the BCM6755 family's SoC with its integrated WLAN, the
RAX50v2's 2.4 GHz: Cortex-A7 cores, their GIC-400, PSCI and the PL011 of
mainline's `bcm63178.dtsi`, for a mainline kernel, and the WLAN's backplane
(16 MiB at 0x84000000) as `bcm_soc_board.c`'s region, served by the board
over `wlan-socket=` (`-M bcm63178,wlan-socket=S,wlan-irq=SPI`). `bcm63178/smoke.sh`
makes wl's first reads through it against a capture.
`rax50v2.md` boots the RAX50v2's own kernel and wlshim on it, for pmap's
`--rax50v2`.

`bcm_board_link.c` is the protocol below, which `bcm_board.c` (PCI) and
`bcm_soc_board.c` (a SoC's MMIO region and line) share.

    ./boardd.py --socket /tmp/board.sock --trace attach.txt --bar-size 0x8000 &
    qemu-system-x86_64 ... -device bcm-board,socket=/tmp/board.sock,\
        device-id=0x4365,subsys-vendor=0x103c,subsys-id=0x2230,revision=1,\
        bar-size=0x8000

The board is told how much virtual time has passed before an access, once
it is `sync-us` or more (default 1), and on a timer every `tick-us` (default
1000) while the guest waits.
