/*
 * Broadcom BCM4708 (Northstar) PCIe root complex
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#ifndef HW_PCI_HOST_BCM4708_PCIE_H
#define HW_PCI_HOST_BCM4708_PCIE_H

#include "hw/pci/pci_host.h"
#include "qom/object.h"

#define TYPE_BCM4708_PCIE_HOST "bcm4708-pcie-host"
OBJECT_DECLARE_SIMPLE_TYPE(BCM4708PCIeHostState, BCM4708_PCIE_HOST)

#define BCM4708_PCIE_REGS_SIZE  0x1000
#define BCM4708_PCIE_RC_CFG_SIZE 0x2000

struct BCM4708PCIeHostState {
    PCIHostState parent_obj;

    MemoryRegion regs;
    MemoryRegion mem;
    MemoryRegion window;
    qemu_irq irq;

    uint8_t port;
    uint32_t window_base;
    uint32_t window_size;

    uint32_t reg[BCM4708_PCIE_REGS_SIZE / 4];
    uint8_t rc[BCM4708_PCIE_RC_CFG_SIZE];
    uint8_t rc_wmask[BCM4708_PCIE_RC_CFG_SIZE];
    uint8_t intx;
};

#endif
