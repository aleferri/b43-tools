/*
 * A Broadcom SoC's integrated wireless, served by interpreter/boardd.py:
 * see bcm_soc_board.c.
 *
 * This work is licensed under the terms of the GNU GPL, version 2 or later.
 */

#ifndef HW_MISC_BCM_SOC_BOARD_H
#define HW_MISC_BCM_SOC_BOARD_H

#include "hw/sysbus.h"
#include "hw/misc/bcm_board_link.h"
#include "qom/object.h"

#define TYPE_BCM_SOC_BOARD "bcm-soc-board"
OBJECT_DECLARE_SIMPLE_TYPE(BcmSocBoardState, BCM_SOC_BOARD)

struct BcmSocBoardState {
    SysBusDevice parent_obj;
    MemoryRegion iomem;
    qemu_irq irq;
    BcmBoardLink link;

    char *socket;
    uint32_t size;
};

#endif
