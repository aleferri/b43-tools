/*
 * A Broadcom wireless board for QEMU, served by interpreter/boardd.py.
 *
 * The PCI function has the board's IDs and a BAR0 of its size, and knows
 * nothing of the chip: BAR0 accesses, accesses to the vendor part of the
 * configuration space (0x40-0xff: the BAR0 windows, SPROM control, GPIO...)
 * and the passing of the virtual clock go to the board, by the protocol of
 * bcm_board_link.c. With bar2-size a 64-bit BAR2 of that size, a FullMAC
 * dongle's memory window, goes too.
 *
 * On a PCI Express bus (q35's pcie-root-port) the function is an endpoint
 * with a version 1 PCI Express capability at 0xd0, as Broadcom's PCIe
 * chips have it, kept here with the extended configuration space: bcma
 * takes no card without it.
 *
 *   -device bcm-board,socket=board.sock,device-id=0x4365,
 *           subsys-vendor=0x103c,subsys-id=0x2230,revision=1,bar-size=0x8000
 *           [,bar2-size=0x800000]
 *
 * This work is licensed under the terms of the GNU GPL, version 2 or later.
 */

#include "qemu/osdep.h"
#include "hw/pci/pci_device.h"
#include "hw/pci/pcie.h"
#include "hw/qdev-properties.h"
#include "qapi/error.h"
#include "qemu/error-report.h"
#include "qemu/module.h"
#include "qom/object.h"
#include "hw/misc/bcm_board_link.h"

#define TYPE_BCM_BOARD "bcm-board"
OBJECT_DECLARE_SIMPLE_TYPE(BcmBoardState, BCM_BOARD)

#define VENDOR_CONFIG	0x40
#define EXP_CAP		0xd0

struct BcmBoardState {
    PCIDevice parent_obj;
    MemoryRegion bar0;
    MemoryRegion bar2;
    BcmBoardLink link;

    char *socket;
    uint16_t device_id;
    uint16_t subsys_vendor;
    uint16_t subsys_id;
    uint8_t revision;
    uint32_t bar_size;
    uint32_t bar2_size;
};

static void board_dma_read(void *opaque, uint64_t addr, void *buf,
                           uint64_t len)
{
    pci_dma_read(PCI_DEVICE(opaque), addr, buf, len);
}

static void board_dma_write(void *opaque, uint64_t addr, const void *buf,
                            uint64_t len)
{
    pci_dma_write(PCI_DEVICE(opaque), addr, buf, len);
}

static void board_set_irq(void *opaque, uint32_t lines)
{
    pci_set_irq(PCI_DEVICE(opaque), lines != 0);
}

static const BcmBoardLinkOps board_link_ops = {
    .dma_read = board_dma_read,
    .dma_write = board_dma_write,
    .set_irq = board_set_irq,
};

static uint64_t bar0_read(void *opaque, hwaddr addr, unsigned size)
{
    BcmBoardState *s = opaque;

    return bcm_board_link_read(&s->link, addr, size);
}

static void bar0_write(void *opaque, hwaddr addr, uint64_t val, unsigned size)
{
    BcmBoardState *s = opaque;

    bcm_board_link_write(&s->link, addr, val, size);
}

static const MemoryRegionOps bar0_ops = {
    .read = bar0_read,
    .write = bar0_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 4 },
    .impl = { .min_access_size = 1, .max_access_size = 4 },
};

static uint64_t bar2_read(void *opaque, hwaddr addr, unsigned size)
{
    BcmBoardState *s = opaque;

    return bcm_board_link_read_as(&s->link, 'b', addr, size);
}

static void bar2_write(void *opaque, hwaddr addr, uint64_t val, unsigned size)
{
    BcmBoardState *s = opaque;

    bcm_board_link_write_as(&s->link, 'B', addr, val, size);
}

static const MemoryRegionOps bar2_ops = {
    .read = bar2_read,
    .write = bar2_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 4 },
    .impl = { .min_access_size = 1, .max_access_size = 4 },
};

static DeviceRealize board_parent_realize;

static bool board_config_local(PCIDevice *pdev, uint32_t addr)
{
    return addr < VENDOR_CONFIG ||
           (pci_is_express(pdev) &&
            (addr >= PCI_CONFIG_SPACE_SIZE ||
             (addr >= EXP_CAP && addr < EXP_CAP + PCI_EXP_VER1_SIZEOF)));
}

static uint32_t board_config_read(PCIDevice *pdev, uint32_t addr, int len)
{
    BcmBoardState *s = BCM_BOARD(pdev);

    if (board_config_local(pdev, addr)) {
        return pci_default_read_config(pdev, addr, len);
    }
    return bcm_board_link_request(&s->link, "p %x %x\n", addr, len * 8);
}

static void board_config_write(PCIDevice *pdev, uint32_t addr, uint32_t val,
                               int len)
{
    BcmBoardState *s = BCM_BOARD(pdev);

    if (board_config_local(pdev, addr)) {
        pci_default_write_config(pdev, addr, val, len);
        return;
    }
    bcm_board_link_request(&s->link, "P %x %x %x\n", addr, val, len * 8);
}

static void board_realize(PCIDevice *pdev, Error **errp)
{
    BcmBoardState *s = BCM_BOARD(pdev);
    uint8_t *c = pdev->config;

    if (!s->socket) {
        error_setg(errp, "bcm-board: socket= is required");
        return;
    }
    if (!bcm_board_link_connect(&s->link, s->socket, &board_link_ops, s,
                                errp)) {
        return;
    }

    pci_config_set_device_id(c, s->device_id);
    pci_config_set_revision(c, s->revision);
    pci_set_word(c + PCI_SUBSYSTEM_VENDOR_ID, s->subsys_vendor);
    pci_set_word(c + PCI_SUBSYSTEM_ID, s->subsys_id);
    c[PCI_INTERRUPT_PIN] = 1;

    memory_region_init_io(&s->bar0, OBJECT(s), &bar0_ops, s,
                          "bcm-board-bar0", s->bar_size);
    pci_register_bar(pdev, 0, PCI_BASE_ADDRESS_SPACE_MEMORY |
                     PCI_BASE_ADDRESS_MEM_TYPE_64, &s->bar0);
    if (s->bar2_size) {
        memory_region_init_io(&s->bar2, OBJECT(s), &bar2_ops, s,
                              "bcm-board-bar2", s->bar2_size);
        pci_register_bar(pdev, 2, PCI_BASE_ADDRESS_SPACE_MEMORY |
                         PCI_BASE_ADDRESS_MEM_TYPE_64, &s->bar2);
    }

    if (pci_is_express(pdev) && pcie_endpoint_cap_v1_init(pdev, EXP_CAP) < 0) {
        error_setg(errp, "bcm-board: no room for the PCI Express capability");
        return;
    }
}

static void board_qdev_realize(DeviceState *dev, Error **errp)
{
    if (pci_bus_is_express(PCI_BUS(qdev_get_parent_bus(dev)))) {
        PCI_DEVICE(dev)->cap_present |= QEMU_PCI_CAP_EXPRESS;
    }
    board_parent_realize(dev, errp);
}

static void board_exit(PCIDevice *pdev)
{
    BcmBoardState *s = BCM_BOARD(pdev);

    bcm_board_link_close(&s->link);
}

static Property board_props[] = {
    DEFINE_PROP_STRING("socket", BcmBoardState, socket),
    DEFINE_PROP_UINT16("device-id", BcmBoardState, device_id, 0x4727),
    DEFINE_PROP_UINT16("subsys-vendor", BcmBoardState, subsys_vendor, 0x14e4),
    DEFINE_PROP_UINT16("subsys-id", BcmBoardState, subsys_id, 0),
    DEFINE_PROP_UINT8("revision", BcmBoardState, revision, 1),
    DEFINE_PROP_UINT32("bar-size", BcmBoardState, bar_size, 0x4000),
    DEFINE_PROP_UINT32("bar2-size", BcmBoardState, bar2_size, 0),
    DEFINE_PROP_UINT32("tick-us", BcmBoardState, link.tick_us, 1000),
    DEFINE_PROP_UINT32("sync-us", BcmBoardState, link.sync_us, 1),
    DEFINE_PROP_END_OF_LIST(),
};

static void board_class_init(ObjectClass *klass, void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);
    PCIDeviceClass *k = PCI_DEVICE_CLASS(klass);

    k->realize = board_realize;
    k->exit = board_exit;
    k->config_read = board_config_read;
    k->config_write = board_config_write;
    k->vendor_id = 0x14e4;
    k->class_id = PCI_CLASS_NETWORK_OTHER;
    device_class_set_parent_realize(dc, board_qdev_realize,
                                    &board_parent_realize);
    dc->desc = "Broadcom wireless board served by boardd.py";
    device_class_set_props(dc, board_props);
    set_bit(DEVICE_CATEGORY_NETWORK, dc->categories);
}

static const TypeInfo board_info = {
    .name = TYPE_BCM_BOARD,
    .parent = TYPE_PCI_DEVICE,
    .instance_size = sizeof(BcmBoardState),
    .class_init = board_class_init,
    .interfaces = (InterfaceInfo[]) {
        { INTERFACE_CONVENTIONAL_PCI_DEVICE },
        { INTERFACE_PCIE_DEVICE },
        { },
    },
};

static void board_register_types(void)
{
    type_register_static(&board_info);
}

type_init(board_register_types)
