/*
 * Broadcom BCM63268 PCIe root complex
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#ifndef HW_PCI_HOST_BCM63268_PCIE_H
#define HW_PCI_HOST_BCM63268_PCIE_H

#include "hw/pci/pci_host.h"
#include "qom/object.h"

#define TYPE_BCM63268_PCIE_HOST "bcm63268-pcie-host"
OBJECT_DECLARE_SIMPLE_TYPE(BCM63268PCIeHostState, BCM63268_PCIE_HOST)

#define BCM63268_PCIE_REGS_SIZE     0x10000
#define BCM63268_PCIE_WINDOW_BASE   0x11000000
#define BCM63268_PCIE_WINDOW_SIZE   0x00f00000

struct BCM63268PCIeHostState {
    PCIHostState parent_obj;

    MemoryRegion regs;
    MemoryRegion mem;
    MemoryRegion window;
    AddressSpace mem_as;
    qemu_irq irq;

    uint32_t reg[0x3000 / 4];
    uint32_t rc_wmask[0x400 / 4];
    uint8_t intx;
};

#endif
