/*
 * Broadcom BCM63xx peripheral UART, as bcm63xx_cons.c drives it:
 * characters leave at once, so the TX FIFO is always empty; received ones
 * wait in a FIFO.
 *
 * The registers are 32-bit words, the same on the MIPS and the ARM chips;
 * the bus's byte order ("big-endian") decides which bytes a narrower access
 * reaches. Only an access that reaches the data word's low byte moves a
 * character.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qemu/module.h"
#include "hw/irq.h"
#include "hw/qdev-properties.h"
#include "hw/qdev-properties-system.h"
#include "hw/char/bcm63xx_uart.h"

#define UART_FIFO           0x08    /* rxf_levl 23:16, txf_levl 31:24 */
#define UART_INT            0x10    /* intStatus 15:0, intMask 31:16 */
#define UART_DATA           0x14
#define UART_TXFIFOTHOLD    0x0008
#define UART_TXFIFOEMT      0x0020
#define UART_RXFIFONE       0x0800
#define UART_RX_FIFO        16

static uint16_t bcm_uart_status(BcmUartState *s)
{
    return UART_TXFIFOEMT | UART_TXFIFOTHOLD |
        (fifo8_is_empty(&s->rx) ? 0 : UART_RXFIFONE);
}

static void bcm_uart_update(BcmUartState *s)
{
    qemu_set_irq(s->irq, bcm_uart_status(s) & (s->regs[UART_INT / 4] >> 16));
}

static uint32_t bcm_uart_word(BcmUartState *s, hwaddr off)
{
    uint32_t val = s->regs[off / 4];

    switch (off) {
    case UART_FIFO:
        return (val & 0xffff) | fifo8_num_used(&s->rx) << 16;
    case UART_INT:
        return (val & 0xffff0000) | bcm_uart_status(s);
    case UART_DATA:
        return 0;
    }
    return val;
}

static unsigned bcm_uart_shift(BcmUartState *s, hwaddr addr, unsigned size)
{
    return (s->big_endian ? 4 - size - (addr & 3) : addr & 3) * 8;
}

static uint64_t bcm_uart_read(void *opaque, hwaddr addr, unsigned size)
{
    BcmUartState *s = opaque;
    hwaddr off = addr & ~3;
    unsigned shift = bcm_uart_shift(s, addr, size);
    uint32_t word = bcm_uart_word(s, off);

    if (off == UART_DATA && shift == 0 && !fifo8_is_empty(&s->rx)) {
        word = fifo8_pop(&s->rx);
        qemu_chr_fe_accept_input(&s->chr);
        bcm_uart_update(s);
    }
    return extract32(word, shift, size * 8);
}

static void bcm_uart_write(void *opaque, hwaddr addr, uint64_t val,
                           unsigned size)
{
    BcmUartState *s = opaque;
    hwaddr off = addr & ~3;
    unsigned shift = bcm_uart_shift(s, addr, size);
    uint32_t word = deposit32(bcm_uart_word(s, off), shift, size * 8, val);
    uint8_t c = word;

    if (off == UART_DATA) {
        if (shift == 0) {
            qemu_chr_fe_write_all(&s->chr, &c, 1);
        }
    } else {
        s->regs[off / 4] = word;
    }
    bcm_uart_update(s);
}

static const MemoryRegionOps bcm_uart_ops[2] = {
    {
        .read = bcm_uart_read,
        .write = bcm_uart_write,
        .endianness = DEVICE_LITTLE_ENDIAN,
        .valid.min_access_size = 1,
        .valid.max_access_size = 4,
    }, {
        .read = bcm_uart_read,
        .write = bcm_uart_write,
        .endianness = DEVICE_BIG_ENDIAN,
        .valid.min_access_size = 1,
        .valid.max_access_size = 4,
    },
};

static int bcm_uart_can_receive(void *opaque)
{
    BcmUartState *s = opaque;

    return fifo8_num_free(&s->rx);
}

static void bcm_uart_receive(void *opaque, const uint8_t *buf, int size)
{
    BcmUartState *s = opaque;

    fifo8_push_all(&s->rx, buf, size);
    bcm_uart_update(s);
}

static void bcm_uart_realize(DeviceState *dev, Error **errp)
{
    BcmUartState *s = BCM63XX_UART(dev);

    memory_region_init_io(&s->iomem, OBJECT(s), &bcm_uart_ops[s->big_endian],
                          s, TYPE_BCM63XX_UART, sizeof(s->regs));
    sysbus_init_mmio(SYS_BUS_DEVICE(s), &s->iomem);
    fifo8_create(&s->rx, UART_RX_FIFO);
    qemu_chr_fe_set_handlers(&s->chr, bcm_uart_can_receive,
                             bcm_uart_receive, NULL, NULL, s, NULL, true);
}

static void bcm_uart_init(Object *obj)
{
    BcmUartState *s = BCM63XX_UART(obj);

    sysbus_init_irq(SYS_BUS_DEVICE(obj), &s->irq);
}

static Property bcm_uart_props[] = {
    DEFINE_PROP_CHR("chardev", BcmUartState, chr),
    DEFINE_PROP_BOOL("big-endian", BcmUartState, big_endian, false),
    DEFINE_PROP_END_OF_LIST(),
};

static void bcm_uart_class_init(ObjectClass *klass, void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);

    dc->realize = bcm_uart_realize;
    device_class_set_props(dc, bcm_uart_props);
}

static const TypeInfo bcm_uart_info = {
    .name = TYPE_BCM63XX_UART,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(BcmUartState),
    .instance_init = bcm_uart_init,
    .class_init = bcm_uart_class_init,
};

static void bcm_uart_register_types(void)
{
    type_register_static(&bcm_uart_info);
}

type_init(bcm_uart_register_types)
