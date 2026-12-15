/*
 * The link to a board served by interpreter/boardd.py: the protocol of
 * bcm_board.c, for a device on any bus. See bcm_board_link.c.
 *
 * This work is licensed under the terms of the GNU GPL, version 2 or later.
 */

#ifndef HW_MISC_BCM_BOARD_LINK_H
#define HW_MISC_BCM_BOARD_LINK_H

#include "exec/hwaddr.h"
#include "qemu/timer.h"

typedef struct BcmBoardLinkOps {
    /* The board reads and writes guest memory, as the chip's DMA */
    void (*dma_read)(void *opaque, uint64_t addr, void *buf, uint64_t len);
    void (*dma_write)(void *opaque, uint64_t addr, const void *buf,
                      uint64_t len);
    /* The board's interrupt lines, a mask, after every reply */
    void (*set_irq)(void *opaque, uint32_t lines);
} BcmBoardLinkOps;

typedef struct BcmBoardLink {
    const BcmBoardLinkOps *ops;
    void *opaque;
    uint32_t tick_us;
    uint32_t sync_us;

    FILE *rx, *tx;
    char *line;
    size_t line_size;
    int64_t last_us;
    QEMUTimer *tick;
} BcmBoardLink;

bool bcm_board_link_connect(BcmBoardLink *l, const char *socket,
                            const BcmBoardLinkOps *ops, void *opaque,
                            Error **errp);
uint32_t bcm_board_link_request(BcmBoardLink *l, const char *fmt, ...)
    G_GNUC_PRINTF(2, 3);
uint64_t bcm_board_link_read(BcmBoardLink *l, hwaddr addr, unsigned size);
void bcm_board_link_write(BcmBoardLink *l, hwaddr addr, uint64_t val,
                          unsigned size);
uint64_t bcm_board_link_read_as(BcmBoardLink *l, char op, hwaddr addr,
                                unsigned size);
void bcm_board_link_write_as(BcmBoardLink *l, char op, hwaddr addr,
                             uint64_t val, unsigned size);
void bcm_board_link_close(BcmBoardLink *l);

#endif
