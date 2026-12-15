/*
 * Broadcom BCM63138 PCIe root complex (UBUS2), as the BCA 4.16 kernel's
 * arch/arm/plat-bcm63xx/pcie-bcm63xx.c drives it.
 *
 * The root complex's own configuration space is the first KiB of the
 * registers, a type 1 header whose class code is idVal3's (0x43c); the
 * link's is at 0x8000, for the bus, device and function in the external
 * configuration index (0x9000): the kernel goes there for any bus but the
 * root complex's, and only for device 0, the functions of which are devfn
 * 0..7 of the root bus. The window maps 1:1 onto PCI memory, inbound DMA
 * reaches system memory 1:1.
 * INTA-D are bits 1-4 of the level 1 interrupt (0x9400), one interrupt.
 * MDIO accesses to the PHY complete at once.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/module.h"
#include "hw/irq.h"
#include "hw/pci/pci_device.h"
#include "hw/pci/pci_bus.h"
#include "hw/qdev-properties.h"
#include "hw/sysbus.h"
#include "hw/pci-host/bcm63138_pcie.h"

#define RC_CFG_SIZE         0x400
#define PCIE_BLK_428_IDVAL3 0x43c
#define PCIE_DL_STATUS      0x1048
#define PCIE_DL_PHYLINKUP   0x00002000
#define PCIE_MDIO_WR_DATA   0x1104
#define PCIE_MDIO_RD_DATA   0x1108
#define PCIE_MDIO_DONE      0x80000000
#define PCIE_DEV_CFG        0x8000
#define PCIE_DEV_CFG_SIZE   0x1000
#define PCIE_EXT_CFG_INDEX  0x9000
#define PCIE_INTR1_STATUS   0x9400
#define PCIE_INTR1_MASK     0x9404
#define PCIE_INTR1_MASK_SET 0x9408
#define PCIE_INTR1_MASK_CLR 0x940c
#define PCIE_INTR1_INTA     1               /* INTA-D: bits 1-4 */

#define RC_VENDOR_ID        0x14e4
#define RC_DEVICE_ID        0x6313

static bool bcm_pcie_link_up(BCM63138PCIeHostState *s)
{
    PCIBus *bus = PCI_HOST_BRIDGE(s)->bus;
    int devfn;

    for (devfn = 0; devfn < PCI_FUNC_MAX; devfn++) {
        if (bus->devices[devfn]) {
            return true;
        }
    }
    return false;
}

/* The index: bus 27:20, device 19:15, function 14:12 */
static PCIDevice *bcm_pcie_cfg_dev(BCM63138PCIeHostState *s)
{
    uint32_t sel = s->reg[PCIE_EXT_CFG_INDEX / 4];

    if (extract32(sel, 15, 5) != 0) {
        return NULL;
    }
    return pci_find_device(PCI_HOST_BRIDGE(s)->bus, 0,
                           PCI_DEVFN(0, extract32(sel, 12, 3)));
}

static void bcm_pcie_update_irq(BCM63138PCIeHostState *s)
{
    uint32_t status = (uint32_t)s->intx << PCIE_INTR1_INTA;

    qemu_set_irq(s->irq, (status & ~s->intr_mask) != 0);
}

static uint32_t bcm_pcie_reg(BCM63138PCIeHostState *s, hwaddr off)
{
    PCIDevice *d;
    uint32_t val;

    if (off >= PCIE_DEV_CFG && off < PCIE_DEV_CFG + PCIE_DEV_CFG_SIZE) {
        d = bcm_pcie_cfg_dev(s);
        if (!d) {
            return 0xffffffff;
        }
        return pci_host_config_read_common(d, off - PCIE_DEV_CFG,
                                           pci_config_size(d), 4);
    }
    val = s->reg[off / 4];
    switch (off) {
    case PCI_CLASS_REVISION:
        return s->reg[PCIE_BLK_428_IDVAL3 / 4] << 8 | (val & 0xff);
    case PCIE_DL_STATUS:
        return bcm_pcie_link_up(s) ? val | PCIE_DL_PHYLINKUP : val;
    case PCIE_MDIO_WR_DATA:
        return val & ~PCIE_MDIO_DONE;
    case PCIE_MDIO_RD_DATA:
        return PCIE_MDIO_DONE;
    case PCIE_INTR1_STATUS:
        return (uint32_t)s->intx << PCIE_INTR1_INTA;
    case PCIE_INTR1_MASK:
        return s->intr_mask;
    }
    return val;
}

static void bcm_pcie_set_reg(BCM63138PCIeHostState *s, hwaddr off,
                             uint32_t val)
{
    PCIDevice *d;

    if (off >= PCIE_DEV_CFG && off < PCIE_DEV_CFG + PCIE_DEV_CFG_SIZE) {
        d = bcm_pcie_cfg_dev(s);
        if (d) {
            pci_host_config_write_common(d, off - PCIE_DEV_CFG,
                                         pci_config_size(d), val, 4);
        }
        return;
    }
    switch (off) {
    case PCIE_INTR1_MASK_SET:
        s->intr_mask |= val;
        bcm_pcie_update_irq(s);
        return;
    case PCIE_INTR1_MASK_CLR:
        s->intr_mask &= ~val;
        bcm_pcie_update_irq(s);
        return;
    }
    if (off < RC_CFG_SIZE) {
        uint32_t m = s->rc_wmask[off / 4];

        val = (s->reg[off / 4] & ~m) | (val & m);
    }
    s->reg[off / 4] = val;
}

static uint64_t bcm_pcie_read(void *opaque, hwaddr addr, unsigned size)
{
    BCM63138PCIeHostState *s = opaque;

    return extract32(bcm_pcie_reg(s, addr & ~3), (addr & 3) * 8, size * 8);
}

static void bcm_pcie_write(void *opaque, hwaddr addr, uint64_t val,
                           unsigned size)
{
    BCM63138PCIeHostState *s = opaque;
    hwaddr off = addr & ~3;
    uint32_t word = size == 4 ? val :
        deposit32(bcm_pcie_reg(s, off), (addr & 3) * 8, size * 8, val);

    bcm_pcie_set_reg(s, off, word);
}

static const MemoryRegionOps bcm_pcie_ops = {
    .read = bcm_pcie_read,
    .write = bcm_pcie_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 1,
    .valid.max_access_size = 4,
};

static void bcm_pcie_set_irq(void *opaque, int pin, int level)
{
    BCM63138PCIeHostState *s = opaque;

    s->intx = deposit32(s->intx, pin, 1, level != 0);
    bcm_pcie_update_irq(s);
}

static int bcm_pcie_map_irq(PCIDevice *d, int pin)
{
    return pin;
}

/* A type 1 header: IDs, class, header type and BARs read-only */
static void bcm_pcie_reset(DeviceState *dev)
{
    BCM63138PCIeHostState *s = BCM63138_PCIE_HOST(dev);

    memset(s->reg, 0, sizeof(s->reg));
    memset(s->rc_wmask, 0xff, sizeof(s->rc_wmask));
    s->intx = 0;
    s->intr_mask = 0xffffffff;
    s->reg[PCI_VENDOR_ID / 4] = RC_DEVICE_ID << 16 | RC_VENDOR_ID;
    s->reg[PCI_CACHE_LINE_SIZE / 4] = PCI_HEADER_TYPE_BRIDGE << 16;
    s->reg[PCI_CLASS_REVISION / 4] = 1;
    s->reg[PCIE_BLK_428_IDVAL3 / 4] = PCI_CLASS_NETWORK_OTHER << 8;
    s->rc_wmask[PCI_VENDOR_ID / 4] = 0;
    s->rc_wmask[PCI_COMMAND / 4] = 0xffff;
    s->rc_wmask[PCI_CLASS_REVISION / 4] = 0;
    s->rc_wmask[PCI_CACHE_LINE_SIZE / 4] = 0x0000ffff;
    s->rc_wmask[PCI_BASE_ADDRESS_0 / 4] = 0;
    s->rc_wmask[PCI_BASE_ADDRESS_1 / 4] = 0;
}

static void bcm_pcie_realize(DeviceState *dev, Error **errp)
{
    BCM63138PCIeHostState *s = BCM63138_PCIE_HOST(dev);
    PCIHostState *phb = PCI_HOST_BRIDGE(dev);
    SysBusDevice *sbd = SYS_BUS_DEVICE(dev);
    g_autofree char *name = g_strdup_printf("pcie%u", s->index);

    memory_region_init_io(&s->regs, OBJECT(s), &bcm_pcie_ops, s,
                          "bcm63138-pcie.regs", BCM63138_PCIE_REGS_SIZE);
    sysbus_init_mmio(sbd, &s->regs);

    memory_region_init(&s->mem, OBJECT(s), "bcm63138-pcie.mem", UINT64_MAX);
    address_space_init(&s->mem_as, &s->mem, "bcm63138-pcie.mem");
    memory_region_init_alias(&s->window, OBJECT(s), "bcm63138-pcie.window",
                             &s->mem, s->window_base,
                             BCM63138_PCIE_WINDOW_SIZE);
    sysbus_init_mmio(sbd, &s->window);
    sysbus_init_irq(sbd, &s->irq);

    phb->bus = pci_register_root_bus(dev, name, bcm_pcie_set_irq,
                                     bcm_pcie_map_irq, s, &s->mem,
                                     get_system_io(), 0, PCI_NUM_PINS,
                                     TYPE_PCIE_BUS);
}

static Property bcm_pcie_props[] = {
    DEFINE_PROP_UINT32("window-base", BCM63138PCIeHostState, window_base,
                       0x90000000),
    DEFINE_PROP_UINT8("index", BCM63138PCIeHostState, index, 0),
    DEFINE_PROP_END_OF_LIST(),
};

static void bcm_pcie_class_init(ObjectClass *klass, void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);

    dc->realize = bcm_pcie_realize;
    dc->reset = bcm_pcie_reset;
    dc->desc = "BCM63138 PCIe root complex";
    device_class_set_props(dc, bcm_pcie_props);
    set_bit(DEVICE_CATEGORY_BRIDGE, dc->categories);
    dc->user_creatable = false;
}

static const TypeInfo bcm_pcie_info = {
    .name = TYPE_BCM63138_PCIE_HOST,
    .parent = TYPE_PCI_HOST_BRIDGE,
    .instance_size = sizeof(BCM63138PCIeHostState),
    .class_init = bcm_pcie_class_init,
};

static void bcm_pcie_register_types(void)
{
    type_register_static(&bcm_pcie_info);
}

type_init(bcm_pcie_register_types)
