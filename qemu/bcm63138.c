/*
 * Broadcom BCM63138 board, enough of it for a BCA 4.16 kernel (linux-3.4rt,
 * MACH_BCM963138) to boot and drive a board on its PCIe ports.
 *
 * The MPCore, the PL310, the UART, the peripheral timers, ARMCFG's clock
 * policy, PROC_MON's bus masters and the PCIe hosts are models; other
 * registers are pages that read back what was written, initialised with
 * the values the kernel's clock and flash code reads; the rest of the
 * peripheral spaces reads 0 (unimplemented-device).
 *
 * The straps say NAND: the kernel reads the NVRAM, with the board id, from
 * the NAND's first block through the boot window at 0xffe00000,
 * a page for an image (-device loader); the NAND controller is not there.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/error-report.h"
#include "qemu/units.h"
#include "qemu/timer.h"
#include "hw/boards.h"
#include "hw/arm/boot.h"
#include "hw/char/bcm63xx_uart.h"
#include "hw/cpu/a9mpcore.h"
#include "hw/irq.h"
#include "hw/misc/unimp.h"
#include "hw/pci-host/bcm63138_pcie.h"
#include "hw/qdev-properties.h"
#include "hw/qdev-properties-system.h"
#include "hw/sysbus.h"
#include "sysemu/sysemu.h"
#include "exec/address-spaces.h"
#include "qemu/bswap.h"
#include "cpu.h"

#define B_PERF_BASE         0xfffe8000
#define B_TIMR_BASE         0xfffe8080
#define B_GPIO_BASE         0xfffe8100
#define B_MISC_BASE         0xfffe8180
#define B_UART0_BASE        0xfffe8600
#define B_NAND_BOOT_BASE    0xffe00000
#define B_BOOTLUT_BASE      0xffff0000
#define B_MEMC_BASE         0x80002000
#define B_L2C_BASE          0x8001d000
#define B_SCU_BASE          0x8001e000
#define B_ARMCFG_BASE       0x80020000
#define B_PCIE_BASE(n)      (0x80060000 + (n) * 0x10000)
#define B_PCIE_WINDOW(n)    (0x90000000 + (n) * 0x10000000)
#define B_PMC_BASE          0x80400000
#define B_PROC_MON_BASE     0x80480000

#define B_GIC_IRQS          256
#define B_IRQ_UART0         64
#define B_IRQ_PCIE(n)       (92 + (n))
#define B_IRQ_TIMER(n)      (96 + (n))

#define B_CHIP_REV          0x631380b0

/* miscStrapBus: NAND boot, not from the boot ROM, PMC_ROM_BOOT clear */
#define B_STRAP_BUS         (1 << 24)

/* ARM PLL at 1 GHz (50 MHz * ndiv 40 / pdiv 1 / mdiv 2), on ARMPLL_SLOW */
#define ARMCFG_POLICY_FREQ  0x008
#define ARMCFG_POLICY_CTL   0x00c
#define ARMCFG_POLICY_GO    0x7
#define ARMCFG_PLLARMA      0xc00
#define ARMCFG_PLLARMC      0xc08
#define ARMCFG_SIZE         0x1000
#define B_PLLARMA           (1 << 28 | 1 << 24 | 40 << 8)
#define B_PLLARMC           2
#define B_POLICY_FREQ       0x06060606

#define B_MACH_BCM963138    9994

static struct arm_boot_info b_binfo;

static void *b_regs(MemoryRegion *sysmem, const char *name, hwaddr base,
                    uint64_t size)
{
    MemoryRegion *mr = g_new(MemoryRegion, 1);
    g_autofree char *id = g_strdup_printf("%s@%08" HWADDR_PRIx, name, base);

    memory_region_init_ram(mr, NULL, id, size, &error_fatal);
    memory_region_add_subregion(sysmem, base, mr);
    return memory_region_get_ram_ptr(mr);
}

static void b_wr(void *page, hwaddr off, uint32_t val)
{
    stl_le_p((uint8_t *)page + off, val);
}

/* ARMCFG: a policy change (policy_ctl GO) takes effect at once */
static uint64_t b_armcfg_read(void *opaque, hwaddr off, unsigned size)
{
    return ((uint32_t *)opaque)[off / 4];
}

static void b_armcfg_write(void *opaque, hwaddr off, uint64_t val,
                           unsigned size)
{
    if (off == ARMCFG_POLICY_CTL) {
        val &= ~ARMCFG_POLICY_GO;
    }
    ((uint32_t *)opaque)[off / 4] = val;
}

static const MemoryRegionOps b_armcfg_ops = {
    .read = b_armcfg_read,
    .write = b_armcfg_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 4,
    .valid.max_access_size = 4,
};

static void b_armcfg_init(MemoryRegion *sysmem)
{
    MemoryRegion *mr = g_new(MemoryRegion, 1);
    uint32_t *regs = g_new0(uint32_t, ARMCFG_SIZE / 4);

    regs[ARMCFG_POLICY_FREQ / 4] = B_POLICY_FREQ;
    regs[ARMCFG_PLLARMA / 4] = B_PLLARMA;
    regs[ARMCFG_PLLARMC / 4] = B_PLLARMC;
    memory_region_init_io(mr, NULL, &b_armcfg_ops, regs, "bcm63138.armcfg",
                          ARMCFG_SIZE);
    memory_region_add_subregion(sysmem, B_ARMCFG_BASE, mr);
}

/*
 * Peripheral timers: TimerCtl n has the enable (31), one-shot (30) and the
 * terminal count (29:0); TimerCnt n counts up at 50 MHz from 0 to it, then
 * raises TimerInts n and wraps, or stops if one-shot. A disabled timer
 * reads 0. Each has its interrupt, TimerInts n while TimerMask n.
 */
#define TIMR_CTL(n)         ((n) * 4)
#define TIMR_CNT(n)         (0x10 + (n) * 4)
#define TIMR_MASK           0x20
#define TIMR_INTS           0x24
#define TIMR_SIZE           0x40
#define TIMR_ENABLE         (1u << 31)
#define TIMR_ONESHOT        (1u << 30)
#define TIMR_COUNT          0x3fffffff
#define TIMR_NS             20

typedef struct BTimers BTimers;

typedef struct BTimer {
    BTimers *t;
    uint32_t ctl;
    int64_t start;
    QEMUTimer *timer;
    qemu_irq irq;
} BTimer;

struct BTimers {
    MemoryRegion iomem;
    BTimer tm[4];
    uint32_t mask;
    uint32_t ints;
    uint32_t regs[TIMR_SIZE / 4];
};

static void b_timers_update(BTimers *t)
{
    int n;

    for (n = 0; n < 4; n++) {
        qemu_set_irq(t->tm[n].irq, (t->ints & t->mask) >> n & 1);
    }
}

static uint64_t b_timer_period(BTimer *tm)
{
    return (uint64_t)(tm->ctl & TIMR_COUNT) + 1;
}

static uint32_t b_timer_count(BTimer *tm)
{
    uint64_t ticks;

    if (!(tm->ctl & TIMR_ENABLE)) {
        return 0;
    }
    ticks = (qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) - tm->start) / TIMR_NS;
    return ticks % b_timer_period(tm);
}

static void b_timer_arm(BTimer *tm)
{
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    uint64_t span = b_timer_period(tm) * TIMR_NS;

    if (!(tm->ctl & TIMR_ENABLE)) {
        timer_del(tm->timer);
        return;
    }
    timer_mod(tm->timer, tm->start + ((now - tm->start) / span + 1) * span);
}

static void b_timer_expire(void *opaque)
{
    BTimer *tm = opaque;
    int n = tm - tm->t->tm;

    tm->t->ints |= 1 << n;
    if (tm->ctl & TIMR_ONESHOT) {
        tm->ctl &= ~TIMR_ENABLE;
    }
    b_timer_arm(tm);
    b_timers_update(tm->t);
}

static uint64_t b_timers_read(void *opaque, hwaddr off, unsigned size)
{
    BTimers *t = opaque;

    switch (off) {
    case TIMR_CTL(0) ... TIMR_CTL(3):
        return t->tm[off / 4].ctl;
    case TIMR_CNT(0) ... TIMR_CNT(3):
        return b_timer_count(&t->tm[(off - TIMR_CNT(0)) / 4]);
    case TIMR_MASK:
        return t->mask;
    case TIMR_INTS:
        return t->ints;
    }
    return t->regs[off / 4];
}

static void b_timers_write(void *opaque, hwaddr off, uint64_t val,
                           unsigned size)
{
    BTimers *t = opaque;
    BTimer *tm;

    switch (off) {
    case TIMR_CTL(0) ... TIMR_CTL(3):
        tm = &t->tm[off / 4];
        if ((val & TIMR_ENABLE) &&
            (!(tm->ctl & TIMR_ENABLE) || (val ^ tm->ctl) & TIMR_COUNT)) {
            tm->start = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
        }
        tm->ctl = val;
        b_timer_arm(tm);
        return;
    case TIMR_CNT(0) ... TIMR_CNT(3):
        return;
    case TIMR_MASK:
        t->mask = val & 0xf;
        break;
    case TIMR_INTS:
        t->ints &= ~val;
        break;
    default:
        t->regs[off / 4] = val;
        return;
    }
    b_timers_update(t);
}

static const MemoryRegionOps b_timers_ops = {
    .read = b_timers_read,
    .write = b_timers_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 4,
    .valid.max_access_size = 4,
};

static void b_timers_init(MemoryRegion *sysmem, DeviceState *gic)
{
    BTimers *t = g_new0(BTimers, 1);
    int n;

    for (n = 0; n < 4; n++) {
        t->tm[n].t = t;
        t->tm[n].timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, b_timer_expire,
                                      &t->tm[n]);
        t->tm[n].irq = qdev_get_gpio_in(gic, B_IRQ_TIMER(n) - 32);
    }
    memory_region_init_io(&t->iomem, NULL, &b_timers_ops, t, "bcm63138.timr",
                          TIMR_SIZE);
    memory_region_add_subregion(sysmem, B_TIMR_BASE, &t->iomem);
}

/*
 * PROC_MON's bus masters: a command completes at once on a register file
 * of what is behind. The SSB master's (START 15, command 11:10, address
 * 9:0) reaches registers that read back what was written. The PMB
 * masters' (START, write 20, device 19:12, word 11:0) reach the BPCMs: a zone's
 * control (word 16 + 4n) reports the state a power request asks for, the
 * AIP's ARM power controls (words 13-15) their power and clamp requests in
 * the status bits; a PLL's status (word 15) reads locked and its loop1
 * (word 10) in SSC mode, what the kernel waits for after a reset.
 */
#define SSBM_CTRL           0x60
#define SSBM_WR_DATA        0x64
#define SSBM_RD_DATA        0x68
#define SSBM_START          (1u << 15)
#define SSBM_WRITE          1
#define SSBM_KEY            (1u << 31)
#define PMBM_BASE           0xc0
#define PMBM_STRIDE         0x20
#define PMBM_CTRL           0x00
#define PMBM_WR_DATA        0x04
#define PMBM_RD_DATA        0x0c
#define PMBM_START          (1u << 31)
#define PMBM_WRITE          (1u << 20)
#define PMB_ADDR_AIP        4
#define PMB_PLL_LOOP1       10
#define PMB_PLL_STAT        15
#define PMB_PLL_READY       (1u << 31)

/* SYSPLL, RDPPLL, SYSPLL2-4, the VDSL's AFE PLL */
static const uint16_t pmb_plls[] = {
    0x10a, 0x10b, 0x00c, 0x00d, 0x00e, 0x017,
};

#define ZONE_PWR_DN_REQ     (1u << 9)
#define ZONE_PWR_UP_REQ     (1u << 10)
#define ZONE_PWR_OFF_STATE  (1u << 25)
#define ZONE_PWR_ON_STATE   (1u << 26)
#define ZONE_PWR_GOOD       (1u << 27)
#define ZONE_MEM_PWR_STATE  (1u << 29)

typedef struct BProcMon {
    MemoryRegion iomem;
    GHashTable *bus;
    uint32_t regs[0x100 / 4];
} BProcMon;

static uint32_t b_bpcm_get(BProcMon *p, uint32_t dev, uint32_t word)
{
    uint32_t val = GPOINTER_TO_UINT(g_hash_table_lookup(p->bus,
                                    GUINT_TO_POINTER(dev << 12 | word)));
    int n;

    if (word != PMB_PLL_STAT && word != PMB_PLL_LOOP1) {
        return val;
    }
    for (n = 0; n < ARRAY_SIZE(pmb_plls); n++) {
        if (dev == pmb_plls[n]) {
            return val | PMB_PLL_READY;
        }
    }
    return val;
}

static uint32_t b_bpcm_put(uint32_t dev, uint32_t word, uint32_t val)
{
    if (word >= 16 && (word - 16) % 4 == 0) {
        if (val & ZONE_PWR_UP_REQ) {
            val &= ~(ZONE_PWR_UP_REQ | ZONE_PWR_OFF_STATE);
            val |= ZONE_PWR_ON_STATE | ZONE_PWR_GOOD | ZONE_MEM_PWR_STATE;
        }
        if (val & ZONE_PWR_DN_REQ) {
            val &= ~(ZONE_PWR_DN_REQ | ZONE_PWR_ON_STATE | ZONE_PWR_GOOD |
                     ZONE_MEM_PWR_STATE);
            val |= ZONE_PWR_OFF_STATE;
        }
    } else if (dev == PMB_ADDR_AIP && word >= 13 && word <= 15) {
        val = deposit32(val, 4, 2, extract32(val, 0, 2));
        val = deposit32(val, 24, 4, extract32(val, 16, 4));
        val = deposit32(val, 28, 4, extract32(val, 20, 4));
    }
    return val;
}

static uint64_t b_procmon_read(void *opaque, hwaddr off, unsigned size)
{
    BProcMon *p = opaque;

    return p->regs[off / 4];
}

static void b_procmon_write(void *opaque, hwaddr off, uint64_t val,
                        unsigned size)
{
    BProcMon *p = opaque;
    hwaddr m = off & ~(hwaddr)(PMBM_STRIDE - 1);
    uint32_t dev, word;

    p->regs[off / 4] = val;
    if (off == SSBM_CTRL && (val & SSBM_START)) {
        word = SSBM_KEY | extract32(val, 0, 10);
        if (extract32(val, 10, 2) == SSBM_WRITE) {
            g_hash_table_insert(p->bus, GUINT_TO_POINTER(word),
                GUINT_TO_POINTER(p->regs[SSBM_WR_DATA / 4]));
        } else {
            p->regs[SSBM_RD_DATA / 4] = GPOINTER_TO_UINT(
                g_hash_table_lookup(p->bus, GUINT_TO_POINTER(word)));
        }
        p->regs[off / 4] = val & ~SSBM_START;
        return;
    }
    if (off < PMBM_BASE || off >= PMBM_BASE + 2 * PMBM_STRIDE ||
        off != m + PMBM_CTRL || !(val & PMBM_START)) {
        return;
    }
    dev = (m - PMBM_BASE) / PMBM_STRIDE << 8 | extract32(val, 12, 8);
    word = extract32(val, 0, 12);
    if (val & PMBM_WRITE) {
        g_hash_table_insert(p->bus, GUINT_TO_POINTER(dev << 12 | word),
            GUINT_TO_POINTER(b_bpcm_put(dev, word,
                                        p->regs[(m + PMBM_WR_DATA) / 4])));
    } else {
        p->regs[(m + PMBM_RD_DATA) / 4] = b_bpcm_get(p, dev, word);
    }
    p->regs[off / 4] = val & ~PMBM_START;
}

static const MemoryRegionOps b_procmon_ops = {
    .read = b_procmon_read,
    .write = b_procmon_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 4,
    .valid.max_access_size = 4,
};

static void b_procmon_init(MemoryRegion *sysmem)
{
    BProcMon *p = g_new0(BProcMon, 1);

    p->bus = g_hash_table_new(NULL, NULL);
    memory_region_init_io(&p->iomem, NULL, &b_procmon_ops, p, "bcm63138.proc-mon",
                          sizeof(p->regs));
    memory_region_add_subregion(sysmem, B_PROC_MON_BASE, &p->iomem);
}

static void bcm63138_init(MachineState *machine)
{
    MemoryRegion *sysmem = get_system_memory();
    unsigned int smp_cpus = machine->smp.cpus;
    DeviceState *mpcore, *uart;
    SysBusDevice *busdev;
    void *page;
    int n;

    for (n = 0; n < smp_cpus; n++) {
        Object *cpuobj = object_new(machine->cpu_type);

        object_property_set_int(cpuobj, "reset-cbar", B_SCU_BASE,
                                &error_abort);
        qdev_realize(DEVICE(cpuobj), NULL, &error_fatal);
    }
    memory_region_add_subregion(sysmem, 0, machine->ram);

    mpcore = qdev_new(TYPE_A9MPCORE_PRIV);
    qdev_prop_set_uint32(mpcore, "num-cpu", smp_cpus);
    qdev_prop_set_uint32(mpcore, "num-irq", B_GIC_IRQS);
    busdev = SYS_BUS_DEVICE(mpcore);
    sysbus_realize_and_unref(busdev, &error_fatal);
    sysbus_mmio_map(busdev, 0, B_SCU_BASE);
    for (n = 0; n < smp_cpus; n++) {
        DeviceState *cpudev = DEVICE(qemu_get_cpu(n));

        sysbus_connect_irq(busdev, n, qdev_get_gpio_in(cpudev, ARM_CPU_IRQ));
        sysbus_connect_irq(busdev, n + smp_cpus,
                           qdev_get_gpio_in(cpudev, ARM_CPU_FIQ));
    }
    sysbus_create_simple("l2x0", B_L2C_BASE, NULL);

    create_unimplemented_device("bcm63138.ubus", 0x80000000, 8 * MiB);
    create_unimplemented_device("bcm63138.periph", 0xfffe8000, 32 * KiB);
    create_unimplemented_device("bcm63138.flash", 0xffd00000, 2 * MiB);

    page = b_regs(sysmem, "bcm63138.perf", B_PERF_BASE, 0x80);
    b_wr(page, 0x00, B_CHIP_REV);
    b_regs(sysmem, "bcm63138.gpio", B_GPIO_BASE, 0x80);
    page = b_regs(sysmem, "bcm63138.misc", B_MISC_BASE, 0x80);
    b_wr(page, 0x04, B_STRAP_BUS);
    b_regs(sysmem, "bcm63138.nand-boot", B_NAND_BOOT_BASE, 1 * MiB);
    b_regs(sysmem, "bcm63138.bootlut", B_BOOTLUT_BASE, 0x1000);
    b_regs(sysmem, "bcm63138.memc", B_MEMC_BASE, 0x1000);
    b_armcfg_init(sysmem);
    b_regs(sysmem, "bcm63138.pmc", B_PMC_BASE, 0x80000);
    b_procmon_init(sysmem);
    b_timers_init(sysmem, mpcore);

    uart = qdev_new(TYPE_BCM63XX_UART);
    qdev_prop_set_chr(uart, "chardev", serial_hd(0));
    busdev = SYS_BUS_DEVICE(uart);
    sysbus_realize_and_unref(busdev, &error_fatal);
    sysbus_mmio_map(busdev, 0, B_UART0_BASE);
    sysbus_connect_irq(busdev, 0, qdev_get_gpio_in(mpcore, B_IRQ_UART0 - 32));

    for (n = 0; n < 2; n++) {
        DeviceState *pcie = qdev_new(TYPE_BCM63138_PCIE_HOST);

        qdev_prop_set_uint32(pcie, "window-base", B_PCIE_WINDOW(n));
        qdev_prop_set_uint8(pcie, "index", n);
        busdev = SYS_BUS_DEVICE(pcie);
        sysbus_realize_and_unref(busdev, &error_fatal);
        sysbus_mmio_map(busdev, 0, B_PCIE_BASE(n));
        sysbus_mmio_map(busdev, 1, B_PCIE_WINDOW(n));
        sysbus_connect_irq(busdev, 0, qdev_get_gpio_in(mpcore,
                           B_IRQ_PCIE(n) - 32));
    }

    b_binfo.ram_size = machine->ram_size;
    b_binfo.loader_start = 0;
    b_binfo.board_id = B_MACH_BCM963138;
    b_binfo.secure_boot = true;
    arm_load_kernel(ARM_CPU(first_cpu), machine, &b_binfo);
}

static void bcm63138_machine_init(MachineClass *mc)
{
    mc->desc = "Broadcom BCM63138, BCA's MACH_BCM963138";
    mc->init = bcm63138_init;
    mc->max_cpus = 2;
    mc->default_cpus = 1;
    mc->default_cpu_type = ARM_CPU_TYPE_NAME("cortex-a9");
    mc->default_ram_size = 256 * MiB;
    mc->default_ram_id = "bcm63138.ddr";
    mc->ignore_memory_transaction_failures = false;
}

DEFINE_MACHINE("bcm63138", bcm63138_machine_init)
