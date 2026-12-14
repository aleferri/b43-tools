/*
 * Broadcom BCM63xx peripheral UART.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#ifndef HW_CHAR_BCM63XX_UART_H
#define HW_CHAR_BCM63XX_UART_H

#include "hw/sysbus.h"
#include "chardev/char-fe.h"
#include "qemu/fifo8.h"
#include "qom/object.h"

#define TYPE_BCM63XX_UART "bcm63xx-uart"
OBJECT_DECLARE_SIMPLE_TYPE(BcmUartState, BCM63XX_UART)

struct BcmUartState {
    SysBusDevice parent_obj;

    MemoryRegion iomem;
    CharBackend chr;
    qemu_irq irq;
    Fifo8 rx;
    bool big_endian;
    uint32_t regs[8];
};

#endif
