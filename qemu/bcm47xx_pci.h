/*
 * Broadcom Silicon Backplane PCI core in host mode
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#ifndef HW_PCI_HOST_BCM47XX_PCI_H
#define HW_PCI_HOST_BCM47XX_PCI_H

#include "hw/pci/pci_host.h"
#include "qom/object.h"

#define TYPE_BCM47XX_PCI_HOST "bcm47xx-pci-host"
OBJECT_DECLARE_SIMPLE_TYPE(BCM47xxPCIHostState, BCM47XX_PCI_HOST)

/* The core's registers below its sbconfig ones */
#define BCM47XX_PCI_REGS_SIZE   0xf00
#define BCM47XX_PCI_IO_BASE     0x08000000
#define BCM47XX_PCI_CFG_BASE    0x0c000000
#define BCM47XX_PCI_WIN_SIZE    0x04000000
#define BCM47XX_PCI_MEM_BASE    0x40000000
#define BCM47XX_PCI_MEM_SIZE    0x40000000

struct BCM47xxPCIHostState {
    PCIHostState parent_obj;

    MemoryRegion regs;
    MemoryRegion cfg;
    MemoryRegion io_window;
    MemoryRegion mem_window;
    MemoryRegion mem;
    MemoryRegion io;
    AddressSpace mem_as;
    AddressSpace io_as;
    qemu_irq irq;

    uint32_t reg[BCM47XX_PCI_REGS_SIZE / 4];
    uint8_t intx;
};

#endif
