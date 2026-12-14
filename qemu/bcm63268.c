/*
 * Broadcom BCM63268 board, enough of it for the Netgear D6220's kernel
 * (linux-3.4rt, BCM963268) to boot and drive a board on its PCIe port.
 *
 * The CPU is TP0 of the BMIPS4350 as a MIPS32 R1 with its PRId; kseg3 is
 * unmapped onto 0x00000000-0x1fffffff (SegCtl), as the BMIPS leaves its
 * CBR at 0xff400000. The interrupt controller, the UART and the PCIe host
 * are models; the peripherals' other registers are a page that reads back
 * what was written, with the values the kernel's clock, memory and boot
 * code reads; the rest of the peripheral space reads 0
 * (unimplemented-device). The NAND's boot window at 0x18000000 is a page
 * for the image with the board's NVRAM at 0x580 (-device loader).
 *
 * The kernel is loaded from its ELF and started as CFE starts it: a0 argc,
 * a1 argv, argv[1] the command line, which gets the initrd's rd_start and
 * rd_size.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/error-report.h"
#include "qemu/units.h"
#include "qemu/bswap.h"
#include "hw/boards.h"
#include "hw/char/bcm63xx_uart.h"
#include "hw/clock.h"
#include "hw/irq.h"
#include "hw/loader.h"
#include "elf.h"
#include "hw/mips/mips.h"
#include "hw/misc/unimp.h"
#include "hw/pci-host/bcm63268_pcie.h"
#include "hw/qdev-properties.h"
#include "hw/qdev-properties-system.h"
#include "hw/sysbus.h"
#include "sysemu/reset.h"
#include "sysemu/sysemu.h"
#include "exec/address-spaces.h"
#include "cpu.h"

#define BCM_PERIPH_BASE     0x10000000
#define BCM_PERF_IRQ        0x10000020
#define BCM_RING_OSC        0x10000108
#define BCM_UART0           0x10000180
#define BCM_MISC            0x10001800
#define BCM_MEMC            0x10003000
#define BCM_PCIE_REGS       0x106e0000
#define BCM_NAND_WINDOW     0x18000000
#define BCM_CBR             0x1f400000

#define BMIPS4350_PRID      0x0002a080
#define BCM63268_REV_ID     (0x63268 << 12 | 0xd0)
/* MIPS PLL 400 MHz (cpu_speed_table[11]), NAND boot */
#define BCM_STRAP_BUS       (11 << 21)
#define BCM_CPU_HZ          400000000

/* Internal interrupts, the kernel's numbers less INTERNAL_ISR_TABLE_OFFSET */
#define BCM_IRQ_UART        5
#define BCM_IRQ_PCIE_RC     40
#define BCM_IRQS            128

#define TYPE_BCM63268_INTC "bcm63268-intc"
OBJECT_DECLARE_SIMPLE_TYPE(BcmIntcState, BCM63268_INTC)

/*
 * PERF IrqControl[0..2] at 0x20, 0x40, 0x60: ExtIrqMask, IrqMask,
 * ExtIrqStatus, IrqStatus, 64 bits each, high word first. Inputs 0-63 are
 * IrqStatus, 64-127 ExtIrqStatus; output n is IrqControl[n] pending.
 */
struct BcmIntcState {
    SysBusDevice parent_obj;

    MemoryRegion iomem;
    qemu_irq out[3];
    uint64_t status;
    uint64_t ext_status;
    uint64_t mask[3];
    uint64_t ext_mask[3];
};

static void bcm_intc_update(BcmIntcState *s)
{
    int n;

    for (n = 0; n < 3; n++) {
        qemu_set_irq(s->out[n], (s->status & s->mask[n]) ||
                     (s->ext_status & s->ext_mask[n]));
    }
}

static void bcm_intc_set_irq(void *opaque, int irq, int level)
{
    BcmIntcState *s = opaque;
    uint64_t *reg = irq < 64 ? &s->status : &s->ext_status;

    *reg = deposit64(*reg, irq % 64, 1, level != 0);
    bcm_intc_update(s);
}

static uint64_t *bcm_intc_reg(BcmIntcState *s, hwaddr off)
{
    int n = off / 0x20;

    switch (off % 0x20 / 8) {
    case 0:
        return &s->ext_mask[n];
    case 1:
        return &s->mask[n];
    case 2:
        return &s->ext_status;
    default:
        return &s->status;
    }
}

static uint64_t bcm_intc_read(void *opaque, hwaddr off, unsigned size)
{
    uint64_t v = *bcm_intc_reg(opaque, off);

    return off & 4 ? (uint32_t)v : v >> 32;
}

static void bcm_intc_write(void *opaque, hwaddr off, uint64_t val,
                           unsigned size)
{
    BcmIntcState *s = opaque;
    uint64_t *reg = bcm_intc_reg(s, off);

    if (reg == &s->status || reg == &s->ext_status) {
        return;
    }
    *reg = deposit64(*reg, off & 4 ? 0 : 32, 32, val);
    bcm_intc_update(s);
}

static const MemoryRegionOps bcm_intc_ops = {
    .read = bcm_intc_read,
    .write = bcm_intc_write,
    .endianness = DEVICE_BIG_ENDIAN,
    .valid.min_access_size = 4,
    .valid.max_access_size = 4,
};

static void bcm_intc_init(Object *obj)
{
    BcmIntcState *s = BCM63268_INTC(obj);
    SysBusDevice *sbd = SYS_BUS_DEVICE(obj);
    int n;

    memory_region_init_io(&s->iomem, obj, &bcm_intc_ops, s,
                          TYPE_BCM63268_INTC, 0x60);
    sysbus_init_mmio(sbd, &s->iomem);
    for (n = 0; n < 3; n++) {
        sysbus_init_irq(sbd, &s->out[n]);
    }
    qdev_init_gpio_in(DEVICE(obj), bcm_intc_set_irq, BCM_IRQS);
}

static const TypeInfo bcm_intc_info = {
    .name = TYPE_BCM63268_INTC,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(BcmIntcState),
    .instance_init = bcm_intc_init,
};

static void bcm63268_register_types(void)
{
    type_register_static(&bcm_intc_info);
}

type_init(bcm63268_register_types)

/*
 * GPIO RingOscCtrl0/1: a measurement ends as soon as it starts, with the
 * same count every time (the 1V2 regulator check finds no difference)
 */
#define RING_OSC_IRQ        (1 << 18)
#define RING_OSC_COUNT      0x1000

static uint64_t bcm_ring_osc_read(void *opaque, hwaddr off, unsigned size)
{
    uint32_t *reg = opaque;

    return off ? (reg[1] & ~0xffff) | RING_OSC_IRQ | RING_OSC_COUNT : reg[0];
}

static void bcm_ring_osc_write(void *opaque, hwaddr off, uint64_t val,
                               unsigned size)
{
    uint32_t *reg = opaque;

    reg[off / 4] = val;
}

static const MemoryRegionOps bcm_ring_osc_ops = {
    .read = bcm_ring_osc_read,
    .write = bcm_ring_osc_write,
    .endianness = DEVICE_BIG_ENDIAN,
    .valid.min_access_size = 4,
    .valid.max_access_size = 4,
};

static void bcm_io(MemoryRegion *sysmem, const MemoryRegionOps *ops,
                   void *opaque, const char *name, hwaddr base, uint64_t size)
{
    MemoryRegion *mr = g_new(MemoryRegion, 1);

    memory_region_init_io(mr, NULL, ops, opaque, name, size);
    memory_region_add_subregion_overlap(sysmem, base, mr, 1);
}

typedef struct BcmBoot {
    MIPSCPU *cpu;
    uint32_t entry;
    uint32_t argv;
} BcmBoot;

static void bcm63268_cpu_reset(void *opaque)
{
    BcmBoot *boot = opaque;
    CPUMIPSState *env = &boot->cpu->env;

    cpu_reset(CPU(boot->cpu));
    env->CP0_PRid = BMIPS4350_PRID;
    /* kseg3 unmapped, physical 0 */
    env->CP0_SegCtl0 &= ~0xffffULL;
    env->active_tc.PC = (int32_t)boot->entry;
    env->active_tc.gpr[4] = 2;
    env->active_tc.gpr[5] = (int32_t)(0x80000000 | boot->argv);
}

static void *bcm_regs(MemoryRegion *sysmem, const char *name, hwaddr base,
                      uint64_t size, int prio)
{
    MemoryRegion *mr = g_new(MemoryRegion, 1);

    memory_region_init_ram(mr, NULL, name, size, &error_fatal);
    memory_region_add_subregion_overlap(sysmem, base, mr, prio);
    return memory_region_get_ram_ptr(mr);
}

static void bcm63268_periph(void *page)
{
    stl_be_p(page + 0x0000, BCM63268_REV_ID);
    stl_be_p(page + (BCM_MISC - BCM_PERIPH_BASE) + 0x14, BCM_STRAP_BUS);
    /* CSEND: 128 MiB */
    stl_be_p(page + (BCM_MEMC - BCM_PERIPH_BASE) + 0x08, 8);
}

/* argv[0] "vmlinux", argv[1] the command line, at the top of RAM */
static uint32_t bcm63268_argv(MachineState *machine, const char *cmdline)
{
    uint32_t argv = machine->ram_size - 4 * KiB;
    uint8_t buf[4 * KiB] = {};
    size_t len = strlen(cmdline) + 1;

    if (len > sizeof(buf) - 32) {
        error_report("bcm63268: command line too long");
        exit(1);
    }
    stl_be_p(buf, 0x80000000 | (argv + 16));
    stl_be_p(buf + 4, 0x80000000 | (argv + 32));
    strcpy((char *)buf + 16, "vmlinux");
    memcpy(buf + 32, cmdline, len);
    rom_add_blob_fixed("bcm63268.argv", buf, sizeof(buf), argv);
    return argv;
}

static uint32_t bcm63268_load(MachineState *machine, uint32_t *argv)
{
    uint64_t entry, high;
    g_autofree char *cmdline = NULL;
    long size;

    if (!machine->kernel_filename) {
        error_report("bcm63268: -kernel vmlinux is needed");
        exit(1);
    }
    size = load_elf(machine->kernel_filename, NULL, cpu_mips_kseg0_to_phys,
                    NULL, &entry, NULL, &high, NULL, 1, EM_MIPS, 1, 0);
    if (size < 0) {
        error_report("bcm63268: could not load '%s'",
                     machine->kernel_filename);
        exit(1);
    }
    cmdline = g_strdup(machine->kernel_cmdline);
    if (machine->initrd_filename) {
        hwaddr initrd = QEMU_ALIGN_UP(cpu_mips_kseg0_to_phys(NULL, high),
                                      64 * KiB);
        long isize = load_image_targphys(machine->initrd_filename, initrd,
                                         machine->ram_size - 4 * KiB -
                                         initrd);

        if (isize < 0) {
            error_report("bcm63268: could not load '%s'",
                         machine->initrd_filename);
            exit(1);
        }
        g_free(cmdline);
        cmdline = g_strdup_printf("%s rd_start=0x%" HWADDR_PRIx
                                  " rd_size=%ld", machine->kernel_cmdline,
                                  0x80000000 | initrd, isize);
    }
    *argv = bcm63268_argv(machine, cmdline);
    return entry;
}

static void bcm63268_init(MachineState *machine)
{
    MemoryRegion *sysmem = get_system_memory();
    Clock *cpuclk;
    MIPSCPU *cpu;
    BcmBoot *boot;
    DeviceState *intc, *uart, *pcie;

    if (machine->ram_size != 128 * MiB) {
        error_report("bcm63268: the board has 128 MiB of RAM");
        exit(1);
    }

    cpuclk = clock_new(OBJECT(machine), "cpu-refclk");
    clock_set_hz(cpuclk, BCM_CPU_HZ);
    cpu = mips_cpu_create_with_clock(machine->cpu_type, cpuclk);
    cpu_mips_irq_init_cpu(cpu);
    cpu_mips_clock_init(cpu);

    memory_region_add_subregion(sysmem, 0, machine->ram);

    create_unimplemented_device("bcm63268.periph", BCM_PERIPH_BASE,
                                16 * MiB);
    bcm63268_periph(bcm_regs(sysmem, "bcm63268.regs", BCM_PERIPH_BASE,
                             64 * KiB, 0));
    bcm_io(sysmem, &bcm_ring_osc_ops, g_new0(uint32_t, 2),
           "bcm63268.ring-osc", BCM_RING_OSC, 8);
    bcm_regs(sysmem, "bcm63268.nand-window", BCM_NAND_WINDOW, 1 * MiB, 0);
    bcm_regs(sysmem, "bcm63268.cbr", BCM_CBR, 64 * KiB, 0);
    bcm_regs(sysmem, "bcm63268.cbr-tp", BCM_CBR + 0x10000, 64 * KiB, 0);

    intc = qdev_new(TYPE_BCM63268_INTC);
    sysbus_realize_and_unref(SYS_BUS_DEVICE(intc), &error_fatal);
    memory_region_add_subregion_overlap(sysmem, BCM_PERF_IRQ,
        sysbus_mmio_get_region(SYS_BUS_DEVICE(intc), 0), 1);
    sysbus_connect_irq(SYS_BUS_DEVICE(intc), 0, cpu->env.irq[2]);
    sysbus_connect_irq(SYS_BUS_DEVICE(intc), 1, cpu->env.irq[3]);

    uart = qdev_new(TYPE_BCM63XX_UART);
    qdev_prop_set_chr(uart, "chardev", serial_hd(0));
    qdev_prop_set_bit(uart, "big-endian", true);
    sysbus_realize_and_unref(SYS_BUS_DEVICE(uart), &error_fatal);
    memory_region_add_subregion_overlap(sysmem, BCM_UART0,
        sysbus_mmio_get_region(SYS_BUS_DEVICE(uart), 0), 1);
    sysbus_connect_irq(SYS_BUS_DEVICE(uart), 0,
                       qdev_get_gpio_in(intc, BCM_IRQ_UART));

    pcie = qdev_new(TYPE_BCM63268_PCIE_HOST);
    sysbus_realize_and_unref(SYS_BUS_DEVICE(pcie), &error_fatal);
    memory_region_add_subregion_overlap(sysmem, BCM_PCIE_REGS,
        sysbus_mmio_get_region(SYS_BUS_DEVICE(pcie), 0), 1);
    memory_region_add_subregion_overlap(sysmem, BCM63268_PCIE_WINDOW_BASE,
        sysbus_mmio_get_region(SYS_BUS_DEVICE(pcie), 1), 1);
    sysbus_connect_irq(SYS_BUS_DEVICE(pcie), 0,
                       qdev_get_gpio_in(intc, BCM_IRQ_PCIE_RC));

    boot = g_new0(BcmBoot, 1);
    boot->cpu = cpu;
    boot->entry = bcm63268_load(machine, &boot->argv);
    qemu_register_reset(bcm63268_cpu_reset, boot);
}

static void bcm63268_machine_init(MachineClass *mc)
{
    mc->desc = "Broadcom BCM63268, the Netgear D6220's kernel";
    mc->init = bcm63268_init;
    mc->default_cpu_type = MIPS_CPU_TYPE_NAME("4KEcR1");
    mc->default_ram_size = 128 * MiB;
    mc->default_ram_id = "bcm63268.ddr";
}

DEFINE_MACHINE("bcm63268", bcm63268_machine_init)
