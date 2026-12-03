/*
 * Broadcom BCM4708 (Northstar) PCIe root complex, as the vendor kernel's
 * arch/arm/plat-brcm/bcm5301x_pcie.c drives it.
 *
 * The root complex's own configuration space is reached through
 * EXT_CFG_ADDR/DATA, the link's through CFG_ADDR/DATA; the device behind
 * the link sits at devfn 0..7 of the root bus, answering bus numbers 0 and
 * 1. The outbound window maps 1:1 onto PCI memory, as the kernel programs
 * OMAP/OARR; inbound DMA reaches system memory 1:1, as it programs IARR.
 * All INTx are wired to one interrupt, gated by RC_INTX_EN.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/log.h"
#include "qemu/module.h"
#include "qemu/bswap.h"
#include "hw/irq.h"
#include "hw/pci/pci_device.h"
#include "hw/pci/pci_bus.h"
#include "hw/pci/pcie_regs.h"
#include "hw/qdev-properties.h"
#include "hw/sysbus.h"
#include "hw/pci-host/bcm4708_pcie.h"

#define PCIE_EXT_CFG_ADDR   0x120
#define PCIE_EXT_CFG_DATA   0x124
#define PCIE_CFG_ADDR       0x1f8
#define PCIE_CFG_DATA       0x1fc
#define PCIE_RC_INTX_EN     0x330
#define PCIE_RC_INTX_CSR    0x334

#define RC_VENDOR_ID        0x14e4
#define RC_DEVICE_ID        0x8011
#define RC_EXP_CAP          0xac

static PCIDevice *ns_pcie_link_dev(BCM4708PCIeHostState *s, uint8_t devfn)
{
    return pci_find_device(PCI_HOST_BRIDGE(s)->bus, 0, devfn);
}

static bool ns_pcie_link_up(BCM4708PCIeHostState *s)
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

static void ns_pcie_rc_ro(BCM4708PCIeHostState *s, unsigned off, unsigned len)
{
    memset(s->rc_wmask + off, 0, len);
}

/* A type 1 header, a PCIe capability of a root port, link status RO */
static void ns_pcie_rc_init(BCM4708PCIeHostState *s)
{
    uint8_t *c = s->rc;
    uint8_t *cap = c + RC_EXP_CAP;

    memset(s->rc, 0, sizeof(s->rc));
    memset(s->rc_wmask, 0xff, sizeof(s->rc_wmask));

    pci_set_word(c + PCI_VENDOR_ID, RC_VENDOR_ID);
    pci_set_word(c + PCI_DEVICE_ID, RC_DEVICE_ID);
    pci_set_word(c + PCI_STATUS, PCI_STATUS_CAP_LIST);
    pci_set_word(c + PCI_CLASS_DEVICE, PCI_CLASS_NETWORK_OTHER);
    c[PCI_HEADER_TYPE] = PCI_HEADER_TYPE_BRIDGE;
    c[PCI_CAPABILITY_LIST] = RC_EXP_CAP;
    ns_pcie_rc_ro(s, PCI_VENDOR_ID, 4);
    ns_pcie_rc_ro(s, PCI_STATUS, 2);
    ns_pcie_rc_ro(s, PCI_REVISION_ID, 4);
    ns_pcie_rc_ro(s, PCI_HEADER_TYPE, 1);
    ns_pcie_rc_ro(s, PCI_BASE_ADDRESS_0, 8);
    ns_pcie_rc_ro(s, PCI_CAPABILITY_LIST, 1);
    ns_pcie_rc_ro(s, PCI_ROM_ADDRESS1, 4);

    cap[PCI_CAP_LIST_ID] = PCI_CAP_ID_EXP;
    pci_set_word(cap + PCI_EXP_FLAGS, PCI_EXP_TYPE_ROOT_PORT << 4 | 2);
    pci_set_long(cap + PCI_EXP_LNKCAP, PCI_EXP_LNKCAP_DLLLARC |
                 1 << 4 | QEMU_PCI_EXP_LNKCAP_MLS(QEMU_PCI_EXP_LNK_5GT));
    ns_pcie_rc_ro(s, RC_EXP_CAP, PCI_EXP_DEVCAP);
    ns_pcie_rc_ro(s, RC_EXP_CAP + PCI_EXP_LNKCAP, 4);
    ns_pcie_rc_ro(s, RC_EXP_CAP + PCI_EXP_LNKSTA, 2);
}

static uint32_t ns_pcie_rc_read(BCM4708PCIeHostState *s, uint32_t addr)
{
    uint32_t where = addr & (BCM4708_PCIE_RC_CFG_SIZE - 4);
    uint32_t val = ldl_le_p(s->rc + where);

    if (where == ((RC_EXP_CAP + PCI_EXP_LNKSTA) & ~3) &&
        ns_pcie_link_up(s)) {
        val |= (uint32_t)(PCI_EXP_LNKSTA_DLLLA | 1 << 4 |
                          QEMU_PCI_EXP_LNK_2_5GT) << 16;
    }
    return val;
}

static void ns_pcie_rc_write(BCM4708PCIeHostState *s, uint32_t addr,
                             uint32_t val)
{
    uint32_t where = addr & (BCM4708_PCIE_RC_CFG_SIZE - 4);
    int i;

    for (i = 0; i < 4; i++, val >>= 8) {
        uint8_t m = s->rc_wmask[where + i];

        s->rc[where + i] = (s->rc[where + i] & ~m) | (val & m);
    }
}

/* CFG_ADDR: bus 27:20, slot 19:15, function 14:12, register 11:2, type */
static PCIDevice *ns_pcie_cfg_dev(BCM4708PCIeHostState *s, uint32_t addr)
{
    uint8_t bus = extract32(addr, 20, 8);
    uint8_t slot = extract32(addr, 15, 5);
    uint8_t fn = extract32(addr, 12, 3);

    if (bus > 1 || slot != 0) {
        return NULL;
    }
    return ns_pcie_link_dev(s, PCI_DEVFN(0, fn));
}

static void ns_pcie_update_irq(BCM4708PCIeHostState *s)
{
    qemu_set_irq(s->irq, (s->intx & s->reg[PCIE_RC_INTX_EN / 4]) != 0);
}

static uint64_t ns_pcie_read(void *opaque, hwaddr off, unsigned size)
{
    BCM4708PCIeHostState *s = opaque;
    uint32_t addr;
    PCIDevice *d;

    switch (off) {
    case PCIE_EXT_CFG_DATA:
        return ns_pcie_rc_read(s, s->reg[PCIE_EXT_CFG_ADDR / 4]);
    case PCIE_CFG_DATA:
        addr = s->reg[PCIE_CFG_ADDR / 4];
        d = ns_pcie_cfg_dev(s, addr);
        if (!d) {
            return 0xffffffff;
        }
        return pci_host_config_read_common(d, addr & 0xffc,
                                           pci_config_size(d), 4);
    case PCIE_RC_INTX_CSR:
        return s->intx;
    default:
        return s->reg[off / 4];
    }
}

static void ns_pcie_write(void *opaque, hwaddr off, uint64_t val,
                          unsigned size)
{
    BCM4708PCIeHostState *s = opaque;
    uint32_t addr;
    PCIDevice *d;

    switch (off) {
    case PCIE_EXT_CFG_DATA:
        ns_pcie_rc_write(s, s->reg[PCIE_EXT_CFG_ADDR / 4], val);
        break;
    case PCIE_CFG_DATA:
        addr = s->reg[PCIE_CFG_ADDR / 4];
        d = ns_pcie_cfg_dev(s, addr);
        if (d) {
            pci_host_config_write_common(d, addr & 0xffc,
                                         pci_config_size(d), val, 4);
        }
        break;
    case PCIE_RC_INTX_CSR:
        break;
    default:
        s->reg[off / 4] = val;
        if (off == PCIE_RC_INTX_EN) {
            ns_pcie_update_irq(s);
        }
    }
}

static const MemoryRegionOps ns_pcie_ops = {
    .read = ns_pcie_read,
    .write = ns_pcie_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 4,
    .valid.max_access_size = 4,
};

static void ns_pcie_set_irq(void *opaque, int pin, int level)
{
    BCM4708PCIeHostState *s = opaque;

    s->intx = deposit32(s->intx, pin, 1, level != 0);
    ns_pcie_update_irq(s);
}

static int ns_pcie_map_irq(PCIDevice *d, int pin)
{
    return pin;
}

static void ns_pcie_reset(DeviceState *dev)
{
    BCM4708PCIeHostState *s = BCM4708_PCIE_HOST(dev);

    memset(s->reg, 0, sizeof(s->reg));
    s->intx = 0;
    ns_pcie_rc_init(s);
}

static void ns_pcie_realize(DeviceState *dev, Error **errp)
{
    BCM4708PCIeHostState *s = BCM4708_PCIE_HOST(dev);
    PCIHostState *phb = PCI_HOST_BRIDGE(dev);
    SysBusDevice *sbd = SYS_BUS_DEVICE(dev);
    g_autofree char *name = g_strdup_printf("pcie%u", s->port);

    memory_region_init_io(&s->regs, OBJECT(s), &ns_pcie_ops, s,
                          "bcm4708-pcie.regs", BCM4708_PCIE_REGS_SIZE);
    sysbus_init_mmio(sbd, &s->regs);

    memory_region_init(&s->mem, OBJECT(s), "bcm4708-pcie.mem", UINT64_MAX);
    memory_region_init_alias(&s->window, OBJECT(s), "bcm4708-pcie.window",
                             &s->mem, s->window_base, s->window_size);
    sysbus_init_mmio(sbd, &s->window);
    sysbus_init_irq(sbd, &s->irq);

    phb->bus = pci_register_root_bus(dev, name, ns_pcie_set_irq,
                                     ns_pcie_map_irq, s, &s->mem,
                                     get_system_io(), 0, PCI_NUM_PINS,
                                     TYPE_PCIE_BUS);
}

static Property ns_pcie_props[] = {
    DEFINE_PROP_UINT8("port", BCM4708PCIeHostState, port, 0),
    DEFINE_PROP_UINT32("window-base", BCM4708PCIeHostState, window_base, 0),
    DEFINE_PROP_UINT32("window-size", BCM4708PCIeHostState, window_size,
                       128 * 1024 * 1024),
    DEFINE_PROP_END_OF_LIST(),
};

static void ns_pcie_class_init(ObjectClass *klass, void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);

    dc->realize = ns_pcie_realize;
    dc->reset = ns_pcie_reset;
    dc->desc = "BCM4708 PCIe root complex";
    device_class_set_props(dc, ns_pcie_props);
    set_bit(DEVICE_CATEGORY_BRIDGE, dc->categories);
    dc->user_creatable = false;
}

static const TypeInfo ns_pcie_info = {
    .name = TYPE_BCM4708_PCIE_HOST,
    .parent = TYPE_PCI_HOST_BRIDGE,
    .instance_size = sizeof(BCM4708PCIeHostState),
    .class_init = ns_pcie_class_init,
};

static void ns_pcie_register_types(void)
{
    type_register_static(&ns_pcie_info);
}

type_init(ns_pcie_register_types)
