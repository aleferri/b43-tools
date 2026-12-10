/*
 * Broadcom Silicon Backplane PCI core (0x804) in host mode, as the BCM947xx
 * kernel's hndpci.c drives it.
 *
 * The core's registers (sbpciregs_t, below its sbconfig ones) keep what is
 * written; intstatus has INTA and INTB as the bus drives them, and the
 * core's interrupt is (intstatus & intmask). The host bridge's own
 * configuration space is pcicfg[0] at 0x400 (corerev >= 8): a header with
 * its IDs and class, BAR0 8 KiB and BAR1 128 MiB, as the kernel sizes them;
 * the other functions read all ones.
 *
 * Three windows reach the bus, each through its sbtopci register:
 * - 0x0c000000, configuration (sbtopci1): type 0 when the type is CFG0, the
 *   device by its IDSEL, AD[16 + slot], which the register's high bits and
 *   the window offset make; slot n is devfn n.0 of the root bus. Slot 0 is
 *   the host bridge itself, reached through pcicfg, not here. Type 1 cycles
 *   find no bus behind this one. Nothing there reads all ones.
 * - 0x08000000, sbtopci0: I/O space when its type is IO, else memory.
 * - 0x40000000, 1 GiB, sbtopci2: memory, at the register's top two bits.
 * Inbound DMA reaches system memory 1:1.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/log.h"
#include "qemu/module.h"
#include "qemu/units.h"
#include "qemu/bswap.h"
#include "hw/irq.h"
#include "hw/pci/pci_device.h"
#include "hw/pci/pci_bus.h"
#include "hw/sysbus.h"
#include "hw/pci-host/bcm47xx_pci.h"

#define PCI_INTSTATUS       0x20
#define PCI_INTMASK         0x24
#define PCI_SBTOPCI0        0x100
#define PCI_SBTOPCI1        0x104
#define PCI_SBTOPCI2        0x108
#define PCI_PCICFG          0x400
#define PCI_PCICFG_SIZE     0x400

#define SBTOPCI_TYPE_MASK   3
#define SBTOPCI_IO          1
#define SBTOPCI_CFG0        2
#define SBTOPCI01_MASK      0xfc000000
#define SBTOPCI2_MASK       0xc0000000

#define HB_VENDOR_ID        0x14e4
#define HB_DEVICE_ID        0x0804
#define HB_BAR0_SIZE        (8 * KiB)
#define HB_BAR1_SIZE        (128 * MiB)

static uint32_t bcm_pci_intstatus(BCM47xxPCIHostState *s)
{
    return (s->intx | s->intx >> 2) & 3;
}

static void bcm_pci_update_irq(BCM47xxPCIHostState *s)
{
    qemu_set_irq(s->irq, bcm_pci_intstatus(s) & s->reg[PCI_INTMASK / 4]);
}

static uint32_t bcm_pci_hb_wmask(hwaddr off)
{
    switch (off) {
    case PCI_VENDOR_ID:
    case PCI_CLASS_REVISION:
        return 0;
    case PCI_COMMAND:
        return 0x0000ffff;
    case PCI_BASE_ADDRESS_0:
        return ~(uint32_t)(HB_BAR0_SIZE - 1);
    case PCI_BASE_ADDRESS_1:
        return ~(uint32_t)(HB_BAR1_SIZE - 1);
    case PCI_BASE_ADDRESS_2 ... PCI_BASE_ADDRESS_5:
    case PCI_SUBSYSTEM_VENDOR_ID:
    case PCI_ROM_ADDRESS:
        return 0;
    }
    return 0xffffffff;
}

static uint64_t bcm_pci_reg_read(void *opaque, hwaddr addr, unsigned size)
{
    BCM47xxPCIHostState *s = opaque;
    hwaddr off = addr & ~3;
    uint32_t val;

    if (off == PCI_INTSTATUS) {
        val = bcm_pci_intstatus(s);
    } else if (off >= PCI_PCICFG + 0x100 && off < PCI_PCICFG + PCI_PCICFG_SIZE) {
        val = 0xffffffff;
    } else {
        val = s->reg[off / 4];
    }
    return extract32(val, (addr & 3) * 8, size * 8);
}

static void bcm_pci_reg_write(void *opaque, hwaddr addr, uint64_t val,
                              unsigned size)
{
    BCM47xxPCIHostState *s = opaque;
    hwaddr off = addr & ~3;
    uint32_t *r = &s->reg[off / 4];
    uint32_t word = deposit32(*r, (addr & 3) * 8, size * 8, val);

    if (off == PCI_INTSTATUS) {
        return;
    }
    if (off >= PCI_PCICFG && off < PCI_PCICFG + PCI_PCICFG_SIZE) {
        uint32_t m;

        if (off >= PCI_PCICFG + 0x100) {
            return;
        }
        m = bcm_pci_hb_wmask(off - PCI_PCICFG);
        word = (*r & ~m) | (word & m);
    }
    *r = word;
    if (off == PCI_INTMASK) {
        bcm_pci_update_irq(s);
    }
}

static const MemoryRegionOps bcm_pci_reg_ops = {
    .read = bcm_pci_reg_read,
    .write = bcm_pci_reg_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 1,
    .valid.max_access_size = 4,
};

/* The device a configuration cycle through the window selects, and its register */
static PCIDevice *bcm_pci_cfg_dev(BCM47xxPCIHostState *s, hwaddr addr,
                                  uint32_t *reg)
{
    uint32_t sbtopci1 = s->reg[PCI_SBTOPCI1 / 4];
    uint32_t pciaddr = (sbtopci1 & SBTOPCI01_MASK) | addr;
    uint32_t idsel = pciaddr >> 16;
    int slot;

    if ((sbtopci1 & SBTOPCI_TYPE_MASK) != SBTOPCI_CFG0 || !idsel ||
        (idsel & (idsel - 1))) {
        return NULL;
    }
    slot = ctz32(idsel);
    if (slot == 0) {
        return NULL;
    }
    *reg = pciaddr & 0xff;
    return pci_find_device(PCI_HOST_BRIDGE(s)->bus, 0,
                           PCI_DEVFN(slot, extract32(pciaddr, 8, 3)));
}

static uint64_t bcm_pci_cfg_read(void *opaque, hwaddr addr, unsigned size)
{
    BCM47xxPCIHostState *s = opaque;
    uint32_t reg;
    PCIDevice *d = bcm_pci_cfg_dev(s, addr, &reg);

    if (!d) {
        return MAKE_64BIT_MASK(0, size * 8);
    }
    return pci_host_config_read_common(d, reg, pci_config_size(d), size);
}

static void bcm_pci_cfg_write(void *opaque, hwaddr addr, uint64_t val,
                              unsigned size)
{
    BCM47xxPCIHostState *s = opaque;
    uint32_t reg;
    PCIDevice *d = bcm_pci_cfg_dev(s, addr, &reg);

    if (d) {
        pci_host_config_write_common(d, reg, pci_config_size(d), val, size);
    }
}

static const MemoryRegionOps bcm_pci_cfg_ops = {
    .read = bcm_pci_cfg_read,
    .write = bcm_pci_cfg_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 1,
    .valid.max_access_size = 4,
};

static AddressSpace *bcm_pci_io_window(BCM47xxPCIHostState *s, hwaddr *addr)
{
    uint32_t sbtopci0 = s->reg[PCI_SBTOPCI0 / 4];

    *addr |= sbtopci0 & SBTOPCI01_MASK;
    return (sbtopci0 & SBTOPCI_TYPE_MASK) == SBTOPCI_IO ? &s->io_as
                                                         : &s->mem_as;
}

static uint64_t bcm_pci_io_read(void *opaque, hwaddr addr, unsigned size)
{
    AddressSpace *as = bcm_pci_io_window(opaque, &addr);
    uint8_t buf[8];

    address_space_read(as, addr, MEMTXATTRS_UNSPECIFIED, buf, size);
    return ldn_le_p(buf, size);
}

static void bcm_pci_io_write(void *opaque, hwaddr addr, uint64_t val,
                             unsigned size)
{
    AddressSpace *as = bcm_pci_io_window(opaque, &addr);
    uint8_t buf[8];

    stn_le_p(buf, size, val);
    address_space_write(as, addr, MEMTXATTRS_UNSPECIFIED, buf, size);
}

static const MemoryRegionOps bcm_pci_io_ops = {
    .read = bcm_pci_io_read,
    .write = bcm_pci_io_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 1,
    .valid.max_access_size = 4,
};

static uint64_t bcm_pci_mem_read(void *opaque, hwaddr addr, unsigned size)
{
    BCM47xxPCIHostState *s = opaque;
    uint8_t buf[8];

    addr |= s->reg[PCI_SBTOPCI2 / 4] & SBTOPCI2_MASK;
    address_space_read(&s->mem_as, addr, MEMTXATTRS_UNSPECIFIED, buf, size);
    return ldn_le_p(buf, size);
}

static void bcm_pci_mem_write(void *opaque, hwaddr addr, uint64_t val,
                              unsigned size)
{
    BCM47xxPCIHostState *s = opaque;
    uint8_t buf[8];

    addr |= s->reg[PCI_SBTOPCI2 / 4] & SBTOPCI2_MASK;
    stn_le_p(buf, size, val);
    address_space_write(&s->mem_as, addr, MEMTXATTRS_UNSPECIFIED, buf, size);
}

static const MemoryRegionOps bcm_pci_mem_ops = {
    .read = bcm_pci_mem_read,
    .write = bcm_pci_mem_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 1,
    .valid.max_access_size = 4,
};

static void bcm_pci_set_irq(void *opaque, int pin, int level)
{
    BCM47xxPCIHostState *s = opaque;

    s->intx = deposit32(s->intx, pin, 1, level != 0);
    bcm_pci_update_irq(s);
}

static int bcm_pci_map_irq(PCIDevice *d, int pin)
{
    return pin;
}

static void bcm_pci_reset(DeviceState *dev)
{
    BCM47xxPCIHostState *s = BCM47XX_PCI_HOST(dev);
    uint32_t *hb = &s->reg[PCI_PCICFG / 4];

    memset(s->reg, 0, sizeof(s->reg));
    s->intx = 0;
    hb[PCI_VENDOR_ID / 4] = HB_DEVICE_ID << 16 | HB_VENDOR_ID;
    hb[PCI_CLASS_REVISION / 4] = PCI_CLASS_BRIDGE_HOST << 16;
    hb[PCI_BASE_ADDRESS_1 / 4] = PCI_BASE_ADDRESS_MEM_PREFETCH;
}

static void bcm_pci_realize(DeviceState *dev, Error **errp)
{
    BCM47xxPCIHostState *s = BCM47XX_PCI_HOST(dev);
    PCIHostState *phb = PCI_HOST_BRIDGE(dev);
    SysBusDevice *sbd = SYS_BUS_DEVICE(dev);

    memory_region_init_io(&s->regs, OBJECT(s), &bcm_pci_reg_ops, s,
                          "bcm47xx-pci.regs", BCM47XX_PCI_REGS_SIZE);
    sysbus_init_mmio(sbd, &s->regs);
    memory_region_init_io(&s->cfg, OBJECT(s), &bcm_pci_cfg_ops, s,
                          "bcm47xx-pci.cfg", BCM47XX_PCI_WIN_SIZE);
    sysbus_init_mmio(sbd, &s->cfg);
    memory_region_init_io(&s->io_window, OBJECT(s), &bcm_pci_io_ops, s,
                          "bcm47xx-pci.io-window", BCM47XX_PCI_WIN_SIZE);
    sysbus_init_mmio(sbd, &s->io_window);
    memory_region_init_io(&s->mem_window, OBJECT(s), &bcm_pci_mem_ops, s,
                          "bcm47xx-pci.mem-window", BCM47XX_PCI_MEM_SIZE);
    sysbus_init_mmio(sbd, &s->mem_window);
    sysbus_init_irq(sbd, &s->irq);

    memory_region_init(&s->mem, OBJECT(s), "bcm47xx-pci.mem", UINT32_MAX);
    address_space_init(&s->mem_as, &s->mem, "bcm47xx-pci.mem");
    memory_region_init(&s->io, OBJECT(s), "bcm47xx-pci.io", 64 * KiB);
    address_space_init(&s->io_as, &s->io, "bcm47xx-pci.io");

    phb->bus = pci_register_root_bus(dev, "pci0", bcm_pci_set_irq,
                                     bcm_pci_map_irq, s, &s->mem, &s->io,
                                     PCI_DEVFN(1, 0), PCI_NUM_PINS,
                                     TYPE_PCI_BUS);
}

static void bcm_pci_class_init(ObjectClass *klass, void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);

    dc->realize = bcm_pci_realize;
    dc->reset = bcm_pci_reset;
    dc->desc = "Broadcom SB PCI core, host mode";
    set_bit(DEVICE_CATEGORY_BRIDGE, dc->categories);
    dc->user_creatable = false;
}

static const TypeInfo bcm_pci_info = {
    .name = TYPE_BCM47XX_PCI_HOST,
    .parent = TYPE_PCI_HOST_BRIDGE,
    .instance_size = sizeof(BCM47xxPCIHostState),
    .class_init = bcm_pci_class_init,
};

static void bcm_pci_register_types(void)
{
    type_register_static(&bcm_pci_info);
}

type_init(bcm_pci_register_types)
