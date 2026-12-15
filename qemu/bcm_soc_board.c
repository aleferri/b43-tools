/*
 * A Broadcom SoC's integrated wireless, served by interpreter/boardd.py.
 *
 * The SoC maps the WLAN's backplane whole (the BCM63178's 16 MiB at
 * 0x84000000): one MMIO region of size bytes and one interrupt line, which
 * know nothing of the chip. Accesses, by their offset in the region, and
 * the passing of the virtual clock go to the board by the protocol of
 * bcm_board_link.c; the board's DMA reaches the system's memory. A machine
 * maps it and wires its line (bcm63178.c).
 *
 * This work is licensed under the terms of the GNU GPL, version 2 or later.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "hw/irq.h"
#include "hw/qdev-properties.h"
#include "hw/sysbus.h"
#include "qemu/module.h"
#include "qom/object.h"
#include "sysemu/dma.h"
#include "hw/misc/bcm_board_link.h"
#include "hw/misc/bcm_soc_board.h"

static void soc_board_dma_read(void *opaque, uint64_t addr, void *buf,
                               uint64_t len)
{
    dma_memory_read(&address_space_memory, addr, buf, len,
                    MEMTXATTRS_UNSPECIFIED);
}

static void soc_board_dma_write(void *opaque, uint64_t addr, const void *buf,
                                uint64_t len)
{
    dma_memory_write(&address_space_memory, addr, buf, len,
                     MEMTXATTRS_UNSPECIFIED);
}

static void soc_board_set_irq(void *opaque, uint32_t lines)
{
    BcmSocBoardState *s = opaque;

    qemu_set_irq(s->irq, lines != 0);
}

static const BcmBoardLinkOps soc_board_link_ops = {
    .dma_read = soc_board_dma_read,
    .dma_write = soc_board_dma_write,
    .set_irq = soc_board_set_irq,
};

static uint64_t soc_board_read(void *opaque, hwaddr addr, unsigned size)
{
    BcmSocBoardState *s = opaque;

    return bcm_board_link_read(&s->link, addr, size);
}

static void soc_board_write(void *opaque, hwaddr addr, uint64_t val,
                            unsigned size)
{
    BcmSocBoardState *s = opaque;

    bcm_board_link_write(&s->link, addr, val, size);
}

static const MemoryRegionOps soc_board_ops = {
    .read = soc_board_read,
    .write = soc_board_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 4 },
    .impl = { .min_access_size = 1, .max_access_size = 4 },
};

static void soc_board_realize(DeviceState *dev, Error **errp)
{
    BcmSocBoardState *s = BCM_SOC_BOARD(dev);

    if (!s->socket) {
        error_setg(errp, "bcm-soc-board: socket= is required");
        return;
    }
    if (!bcm_board_link_connect(&s->link, s->socket, &soc_board_link_ops, s,
                                errp)) {
        return;
    }
    memory_region_init_io(&s->iomem, OBJECT(s), &soc_board_ops, s,
                          "bcm-soc-board", s->size);
    sysbus_init_mmio(SYS_BUS_DEVICE(s), &s->iomem);
    sysbus_init_irq(SYS_BUS_DEVICE(s), &s->irq);
}

static void soc_board_unrealize(DeviceState *dev)
{
    BcmSocBoardState *s = BCM_SOC_BOARD(dev);

    bcm_board_link_close(&s->link);
}

static Property soc_board_props[] = {
    DEFINE_PROP_STRING("socket", BcmSocBoardState, socket),
    DEFINE_PROP_UINT32("size", BcmSocBoardState, size, 16 * 1024 * 1024),
    DEFINE_PROP_UINT32("tick-us", BcmSocBoardState, link.tick_us, 1000),
    DEFINE_PROP_UINT32("sync-us", BcmSocBoardState, link.sync_us, 1),
    DEFINE_PROP_END_OF_LIST(),
};

static void soc_board_class_init(ObjectClass *klass, void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);

    dc->realize = soc_board_realize;
    dc->unrealize = soc_board_unrealize;
    dc->desc = "Broadcom SoC wireless served by boardd.py";
    device_class_set_props(dc, soc_board_props);
    set_bit(DEVICE_CATEGORY_NETWORK, dc->categories);
}

static const TypeInfo soc_board_info = {
    .name = TYPE_BCM_SOC_BOARD,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(BcmSocBoardState),
    .class_init = soc_board_class_init,
};

static void soc_board_register_types(void)
{
    type_register_static(&soc_board_info);
}

type_init(soc_board_register_types)
