/*
 * Broadcom BCM63138 PCIe root complex (UBUS2), as the BCA 4.16 kernel's
 * arch/arm/plat-bcm63xx/pcie-bcm63xx.c drives it.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#ifndef HW_PCI_HOST_BCM63138_PCIE_H
#define HW_PCI_HOST_BCM63138_PCIE_H

#include "hw/pci/pci_host.h"
#include "qom/object.h"

#define TYPE_BCM63138_PCIE_HOST "bcm63138-pcie-host"
OBJECT_DECLARE_SIMPLE_TYPE(BCM63138PCIeHostState, BCM63138_PCIE_HOST)

#define BCM63138_PCIE_REGS_SIZE     0x10000
#define BCM63138_PCIE_WINDOW_SIZE   0x10000000

struct BCM63138PCIeHostState {
    PCIHostState parent_obj;

    MemoryRegion regs;
    MemoryRegion mem;
    MemoryRegion window;
    AddressSpace mem_as;
    qemu_irq irq;

    uint32_t window_base;
    uint8_t index;
    uint32_t reg[BCM63138_PCIE_REGS_SIZE / 4];
    uint32_t rc_wmask[0x400 / 4];
    uint32_t intr_mask;
    uint8_t intx;
};

#endif
