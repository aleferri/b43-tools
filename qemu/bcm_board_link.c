/*
 * The link to a Broadcom wireless board served by interpreter/boardd.py.
 *
 * The device's MMIO, the vendor part of its configuration space where it
 * has one, and the passing of the virtual clock go to the board over a
 * UNIX socket, one request per line, one reply per request; every reply
 * carries the board's interrupt lines, a mask (a device with one line
 * takes any as its level).
 *
 *   W <off> <val> <bits>    MMIO write         -> K <irq>
 *   R <off> <bits>          MMIO read          -> V <val> <irq>
 *   B <off> <val> <bits>    BAR2 write         -> K <irq>
 *   b <off> <bits>          BAR2 read          -> V <val> <irq>
 *   P <off> <val> <bits>    config write       -> K <irq>
 *   p <off> <bits>          config read        -> V <val> <irq>
 *   T <us>                  time passes        -> K <irq>
 *   Q                       end                -> K <irq>
 *
 * Before its reply the board may master the bus, as the chip's DMA engines
 * do, with requests of its own, each answered at once:
 *
 *   M <addr> <len>          read guest memory  -> D <bytes>
 *   S <addr> <bytes>        write guest memory -> A
 *
 * Numbers in hex, bytes as two hex digits each, in memory order. Time goes
 * before an access when sync-us of virtual time have passed since the last
 * T, and on a timer every tick-us, so that the board runs while the guest
 * waits for its interrupt.
 *
 * This work is licensed under the terms of the GNU GPL, version 2 or later.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/error-report.h"
#include "qemu/sockets.h"
#include "hw/misc/bcm_board_link.h"

static void link_lost(BcmBoardLink *l)
{
    error_report("bcm-board: the board stopped answering");
    fclose(l->tx);
    fclose(l->rx);
    l->tx = l->rx = NULL;
}

/* A read of guest memory the board asked for, answered as D <bytes> */
static void link_dma_read(BcmBoardLink *l, uint64_t addr, uint64_t len)
{
    uint8_t *buf = g_malloc(len);
    uint64_t i;

    l->ops->dma_read(l->opaque, addr, buf, len);
    fputs("D ", l->tx);
    for (i = 0; i < len; i++) {
        fprintf(l->tx, "%02x", buf[i]);
    }
    fputc('\n', l->tx);
    fflush(l->tx);
    g_free(buf);
}

/* A write of guest memory the board asked for, answered as A */
static bool link_dma_write(BcmBoardLink *l, uint64_t addr, const char *hex)
{
    size_t n = strspn(hex, "0123456789abcdefABCDEF") / 2, i;
    uint8_t *buf = g_malloc(n);

    for (i = 0; i < n; i++) {
        if (sscanf(hex + 2 * i, "%2hhx", &buf[i]) != 1) {
            g_free(buf);
            return false;
        }
    }
    l->ops->dma_write(l->opaque, addr, buf, n);
    g_free(buf);
    fputs("A\n", l->tx);
    fflush(l->tx);
    return true;
}

/*
 * Sends one request and reads its reply, serving the board's DMA requests
 * that come before it; the reply's value, 0 for a K.
 */
uint32_t bcm_board_link_request(BcmBoardLink *l, const char *fmt, ...)
{
    unsigned val = 0, irq = 0;
    uint64_t addr, len;
    int pos;
    va_list ap;

    if (!l->tx) {
        return ~0u;
    }
    va_start(ap, fmt);
    vfprintf(l->tx, fmt, ap);
    va_end(ap);
    fflush(l->tx);
    for (;;) {
        if (getline(&l->line, &l->line_size, l->rx) < 0) {
            link_lost(l);
            return ~0u;
        }
        if (l->line[0] == 'M' &&
            sscanf(l->line, "M %" SCNx64 " %" SCNx64, &addr, &len) == 2) {
            link_dma_read(l, addr, len);
        } else if (l->line[0] == 'S' &&
                   sscanf(l->line, "S %" SCNx64 " %n", &addr, &pos) == 1 &&
                   link_dma_write(l, addr, l->line + pos)) {
            continue;
        } else if ((l->line[0] == 'V' &&
                    sscanf(l->line, "V %x %x", &val, &irq) == 2) ||
                   (l->line[0] == 'K' && sscanf(l->line, "K %x", &irq) == 1)) {
            break;
        } else {
            link_lost(l);
            return ~0u;
        }
    }
    l->ops->set_irq(l->opaque, irq);
    return val;
}

static void link_time(BcmBoardLink *l, uint32_t min_us)
{
    int64_t now = qemu_clock_get_us(QEMU_CLOCK_VIRTUAL);

    if (now - l->last_us >= min_us) {
        bcm_board_link_request(l, "T %" PRIx64 "\n", now - l->last_us);
        l->last_us = now;
    }
}

static void link_tick(void *opaque)
{
    BcmBoardLink *l = opaque;

    link_time(l, l->tick_us);
    timer_mod(l->tick, qemu_clock_get_us(QEMU_CLOCK_VIRTUAL) + l->tick_us);
}

/* An access with the request op names: R and W, b and B */
uint64_t bcm_board_link_read_as(BcmBoardLink *l, char op, hwaddr addr,
                                unsigned size)
{
    link_time(l, l->sync_us);
    return bcm_board_link_request(l, "%c %" HWADDR_PRIx " %x\n", op, addr,
                                  size * 8);
}

void bcm_board_link_write_as(BcmBoardLink *l, char op, hwaddr addr,
                             uint64_t val, unsigned size)
{
    link_time(l, l->sync_us);
    bcm_board_link_request(l, "%c %" HWADDR_PRIx " %" PRIx64 " %x\n", op,
                           addr, val, size * 8);
}

uint64_t bcm_board_link_read(BcmBoardLink *l, hwaddr addr, unsigned size)
{
    return bcm_board_link_read_as(l, 'R', addr, size);
}

void bcm_board_link_write(BcmBoardLink *l, hwaddr addr, uint64_t val,
                          unsigned size)
{
    bcm_board_link_write_as(l, 'W', addr, val, size);
}

/* Connects to the board and starts its clock: tick_us and sync_us set */
bool bcm_board_link_connect(BcmBoardLink *l, const char *socket,
                            const BcmBoardLinkOps *ops, void *opaque,
                            Error **errp)
{
    int fd;

    l->ops = ops;
    l->opaque = opaque;
    fd = unix_connect(socket, errp);
    if (fd < 0) {
        return false;
    }
    l->rx = fdopen(fd, "r");
    l->tx = fdopen(dup(fd), "w");
    if (!l->rx || !l->tx) {
        error_setg_errno(errp, errno, "bcm-board: %s", socket);
        return false;
    }
    l->last_us = qemu_clock_get_us(QEMU_CLOCK_VIRTUAL);
    l->tick = timer_new_us(QEMU_CLOCK_VIRTUAL, link_tick, l);
    timer_mod(l->tick, l->last_us + l->tick_us);
    return true;
}

void bcm_board_link_close(BcmBoardLink *l)
{
    if (l->tick) {
        timer_free(l->tick);
        l->tick = NULL;
    }
    bcm_board_link_request(l, "Q\n");
    if (l->tx) {
        fclose(l->tx);
        fclose(l->rx);
        l->tx = l->rx = NULL;
    }
    free(l->line);
    l->line = NULL;
}
