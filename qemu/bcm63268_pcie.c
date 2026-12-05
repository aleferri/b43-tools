/*
 * Broadcom BCM63268 PCIe root complex, as the D6220's kernel drives it
 * (arch/mips/pci/pci-bcm963xx.c and ops-bcm963xx.c, UBUS1 PCIe).
 *
 * The root complex's own configuration space is the first KiB of the
 * registers, a type 1 header whose class code is idVal3's (0x43c); the
 * link's is at 0x8000, for the bus, device and function bridgeOptReg2
 * (0x2824) selects: the device behind the link is at devfn 0..7 of the root
 * bus. The window at 0x11000000 maps 1:1 onto PCI memory and swaps the byte
 * lanes when Ubus2PcieBar0BaseMask (0x2828) has swap_enable, as the kernel
 * sets it: the big-endian CPU's 32-bit accesses keep their value, and wl's
 * 16-bit ones, at the offset XOR 2, reach the register at the offset.
 * Inbound DMA reaches system memory 1:1, unswapped. INTA-D are one interrupt.
 *
 * Registers are 32-bit values; 8 and 16-bit accesses reach their bytes in
 * the CPU's order.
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
#include "hw/sysbus.h"
#include "hw/pci-host/bcm63268_pcie.h"

#define RC_CFG_SIZE         0x400
#define PCIE_BLK_428_IDVAL3 0x43c
#define PCIE_DL_STATUS      0x1048
#define PCIE_DL_PHYLINKUP   0x00002000
#define PCIE_BRIDGE_OPT2    0x2824
#define PCIE_BRIDGE_BAR0    0x2828
#define PCIE_BAR0_SWAP      (1 << 1)
#define PCIE_DEV_CFG        0x8000
#define PCIE_DEV_CFG_SIZE   0x1000

#define RC_VENDOR_ID        0x14e4
#define RC_DEVICE_ID        0x6328

static bool bcm_pcie_link_up(BCM63268PCIeHostState *s)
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

/* bridgeOptReg2: function 31:29, device 28:24, bus 23:16 */
static PCIDevice *bcm_pcie_cfg_dev(BCM63268PCIeHostState *s)
{
    uint32_t sel = s->reg[PCIE_BRIDGE_OPT2 / 4];
    uint8_t secondary = s->reg[PCI_PRIMARY_BUS / 4] >> 8;

    if (extract32(sel, 16, 8) != secondary || extract32(sel, 24, 5) != 0) {
        return NULL;
    }
    return pci_find_device(PCI_HOST_BRIDGE(s)->bus, 0,
                           PCI_DEVFN(0, extract32(sel, 29, 3)));
}

static uint32_t bcm_pcie_reg(BCM63268PCIeHostState *s, hwaddr off)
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
    if (off >= sizeof(s->reg)) {
        return 0;
    }
    val = s->reg[off / 4];
    switch (off) {
    case PCI_CLASS_REVISION:
        return s->reg[PCIE_BLK_428_IDVAL3 / 4] << 8 | (val & 0xff);
    case PCIE_DL_STATUS:
        return bcm_pcie_link_up(s) ? val | PCIE_DL_PHYLINKUP : val;
    }
    return val;
}

static void bcm_pcie_set_reg(BCM63268PCIeHostState *s, hwaddr off,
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
    if (off >= sizeof(s->reg)) {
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
    BCM63268PCIeHostState *s = opaque;
    unsigned shift = (4 - size - (addr & 3)) * 8;

    return extract32(bcm_pcie_reg(s, addr & ~3), shift, size * 8);
}

static void bcm_pcie_write(void *opaque, hwaddr addr, uint64_t val,
                           unsigned size)
{
    BCM63268PCIeHostState *s = opaque;
    hwaddr off = addr & ~3;
    unsigned shift = (4 - size - (addr & 3)) * 8;
    uint32_t word = size == 4 ? val :
        deposit32(bcm_pcie_reg(s, off), shift, size * 8, val);

    bcm_pcie_set_reg(s, off, word);
}

static const MemoryRegionOps bcm_pcie_ops = {
    .read = bcm_pcie_read,
    .write = bcm_pcie_write,
    .endianness = DEVICE_BIG_ENDIAN,
    .valid.min_access_size = 1,
    .valid.max_access_size = 4,
};

/*
 * The swap reverses the byte lanes of each 32-bit word: a word keeps its
 * value, a narrower access reaches the bytes at the other end of the word.
 */
static bool bcm_pcie_swap(BCM63268PCIeHostState *s, hwaddr *addr,
                          unsigned size)
{
    if (!(s->reg[PCIE_BRIDGE_BAR0 / 4] & PCIE_BAR0_SWAP)) {
        return false;
    }
    *addr = (*addr & ~3) + 4 - size - (*addr & 3);
    return true;
}

static uint64_t bcm_pcie_window_read(void *opaque, hwaddr addr, unsigned size)
{
    BCM63268PCIeHostState *s = opaque;
    bool swap = bcm_pcie_swap(s, &addr, size);
    uint8_t buf[8];

    address_space_read(&s->mem_as, BCM63268_PCIE_WINDOW_BASE + addr,
                       MEMTXATTRS_UNSPECIFIED, buf, size);
    return swap ? ldn_le_p(buf, size) : ldn_be_p(buf, size);
}

static void bcm_pcie_window_write(void *opaque, hwaddr addr, uint64_t val,
                                  unsigned size)
{
    BCM63268PCIeHostState *s = opaque;
    uint8_t buf[8];

    if (bcm_pcie_swap(s, &addr, size)) {
        stn_le_p(buf, size, val);
    } else {
        stn_be_p(buf, size, val);
    }
    address_space_write(&s->mem_as, BCM63268_PCIE_WINDOW_BASE + addr,
                        MEMTXATTRS_UNSPECIFIED, buf, size);
}

static const MemoryRegionOps bcm_pcie_window_ops = {
    .read = bcm_pcie_window_read,
    .write = bcm_pcie_window_write,
    .endianness = DEVICE_BIG_ENDIAN,
    .valid.min_access_size = 1,
    .valid.max_access_size = 4,
};

static void bcm_pcie_set_irq(void *opaque, int pin, int level)
{
    BCM63268PCIeHostState *s = opaque;

    s->intx = deposit32(s->intx, pin, 1, level != 0);
    qemu_set_irq(s->irq, s->intx != 0);
}

static int bcm_pcie_map_irq(PCIDevice *d, int pin)
{
    return pin;
}

/* A type 1 header: IDs, class, header type and BARs read-only */
static void bcm_pcie_reset(DeviceState *dev)
{
    BCM63268PCIeHostState *s = BCM63268_PCIE_HOST(dev);

    memset(s->reg, 0, sizeof(s->reg));
    memset(s->rc_wmask, 0xff, sizeof(s->rc_wmask));
    s->intx = 0;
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
    BCM63268PCIeHostState *s = BCM63268_PCIE_HOST(dev);
    PCIHostState *phb = PCI_HOST_BRIDGE(dev);
    SysBusDevice *sbd = SYS_BUS_DEVICE(dev);

    memory_region_init_io(&s->regs, OBJECT(s), &bcm_pcie_ops, s,
                          "bcm63268-pcie.regs", BCM63268_PCIE_REGS_SIZE);
    sysbus_init_mmio(sbd, &s->regs);

    memory_region_init(&s->mem, OBJECT(s), "bcm63268-pcie.mem", UINT64_MAX);
    address_space_init(&s->mem_as, &s->mem, "bcm63268-pcie.mem");
    memory_region_init_io(&s->window, OBJECT(s), &bcm_pcie_window_ops, s,
                          "bcm63268-pcie.window", BCM63268_PCIE_WINDOW_SIZE);
    sysbus_init_mmio(sbd, &s->window);
    sysbus_init_irq(sbd, &s->irq);

    phb->bus = pci_register_root_bus(dev, "pcie0", bcm_pcie_set_irq,
                                     bcm_pcie_map_irq, s, &s->mem,
                                     get_system_io(), 0, PCI_NUM_PINS,
                                     TYPE_PCIE_BUS);
}

static void bcm_pcie_class_init(ObjectClass *klass, void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);

    dc->realize = bcm_pcie_realize;
    dc->reset = bcm_pcie_reset;
    dc->desc = "BCM63268 PCIe root complex";
    set_bit(DEVICE_CATEGORY_BRIDGE, dc->categories);
    dc->user_creatable = false;
}

static const TypeInfo bcm_pcie_info = {
    .name = TYPE_BCM63268_PCIE_HOST,
    .parent = TYPE_PCI_HOST_BRIDGE,
    .instance_size = sizeof(BCM63268PCIeHostState),
    .class_init = bcm_pcie_class_init,
};

static void bcm_pcie_register_types(void)
{
    type_register_static(&bcm_pcie_info);
}

type_init(bcm_pcie_register_types)
