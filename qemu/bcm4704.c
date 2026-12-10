/*
 * A Broadcom BCM47xx router SoC on the Silicon Backplane, enough of it for
 * a BCM947xx kernel (linux-2.4, the Linksys E1200's) to boot and drive a
 * board behind its PCI core.
 *
 * The chip: id 0x4704, three cores on the backplane at 0x18000000, each a
 * 4 KiB page with its sbconfig registers in the top 256 bytes:
 * - ChipCommon rev 9: one UART (16550 at 0x300), a type 6 PLL in m = 1
 *   (backplane 100 MHz, CPU 200 MHz), no flash, the watchdog;
 * - MIPS 3302: the CPU is a MIPS32 R1 with the BCM3302's PRId, its counter
 *   at half the CPU clock;
 * - PCI rev 8 in host mode (bcm47xx_pci.c), its bus `pci0`.
 * A core's own registers keep what is written, but for ChipCommon's ids;
 * its sbconfig registers are its ids, its address match, its backplane
 * flag, and storage that answers the kernel's reset handshakes at once.
 *
 * Interrupts: each core raises its backplane flag (ChipCommon 0, MIPS 1,
 * PCI 2), sbflagst has them; the MIPS core's sbintvec routes flags to MIPS
 * IRQ0 (cause IP2), its sbipsflag one flag each to IRQ1-4 (IP3-IP6).
 *
 * The boot flash window at 0x1fc00000 is erased: the kernel looks there
 * for the CFE's NVRAM (sdram_init) and finds none.
 *
 * The kernel is loaded from its ELF and started at its entry. -initrd is
 * put in RAM after the kernel inside a TRX header, where init_ramdisk()
 * finds the root filesystem as on the router's flash image. NVRAM is the
 * top 64 KiB of RAM (-device loader), where prom_init() takes it from as
 * the CFE leaves it.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/error-report.h"
#include "qemu/units.h"
#include "qemu/bswap.h"
#include "qemu/timer.h"
#include "hw/boards.h"
#include "hw/char/serial.h"
#include "hw/clock.h"
#include "hw/irq.h"
#include "hw/loader.h"
#include "elf.h"
#include "hw/mips/mips.h"
#include "hw/misc/unimp.h"
#include "hw/pci-host/bcm47xx_pci.h"
#include "hw/sysbus.h"
#include "sysemu/reset.h"
#include "sysemu/runstate.h"
#include "sysemu/sysemu.h"
#include "exec/address-spaces.h"
#include "cpu.h"

#define SB_ENUM_BASE        0x18000000
#define FLASH1_BASE         0x1fc00000
#define FLASH1_SIZE         (4 * MiB)
#define SB_CORE_SIZE        0x1000
#define SB_CONFIG_OFF       0xf00

#define BCM3302_PRID        0x00029008
#define BCM_CPU_HZ          200000000
#define BCM_SB_HZ           100000000

#define CHIP_ID             0x4704
#define CHIP_REV            0
#define CC_REV              9
#define CC_UART0            0x300
/* one UART on the internal divided clock, PLL type 6, no flash */
#define CC_CAPS             (0x00028000 | 0x8 | 1)
#define CC_WATCHDOG         0x80
#define CC_CLOCK_N          0x90
#define CC_CLOCK_SB         0x94
#define CC_CLOCK_PCI        0x98
#define CC_CLOCK_M2         0x9c
#define CC_CLOCK_M3         0xa0

#define SBIPSFLAG           0x08
#define SBTPSFLAG           0x18
#define SBIMSTATE           0x90
#define SBINTVEC            0x94
#define SBTMSTATELOW        0x98
#define SBTMSTATEHIGH       0x9c
#define SBADMATCH0          0xb0
#define SBFLAGST            0xe8
#define SBIDLOW             0xf8
#define SBIDHIGH            0xfc

#define SBIM_BY             0x01800000
#define SBTMH_BUSY          0x0004
#define SBTML_CLK           (1 << 16)
#define SBIDL_INIT          0x80
#define SB_VEND_BCM         0x4243
/* type 0, 4 KiB (1 << (11 + 1)) */
#define SBAM_4K             (11 << 3)

#define TRX_MAGIC           0x30524448
#define TRX_HEADER          28
#define NVRAM_SPACE         (64 * KiB)

enum { SB_CC, SB_MIPS, SB_PCI, SB_NCORES };

typedef struct SbCore {
    struct BcmSb *sb;
    uint16_t id;
    uint8_t rev;
    uint8_t flag;
    bool initiator;
    uint32_t cfg[0x100 / 4];
} SbCore;

typedef struct BcmSb {
    MIPSCPU *cpu;
    SbCore core[SB_NCORES];
    uint32_t cc[SB_CONFIG_OFF / 4];
    uint32_t mips[SB_CONFIG_OFF / 4];
    uint32_t flags;
    QEMUTimer *watchdog;
} BcmSb;

static void bcm_sb_update_irq(BcmSb *sb)
{
    SbCore *mips = &sb->core[SB_MIPS];
    uint32_t ipsflag = mips->cfg[SBIPSFLAG / 4];
    int n;

    qemu_set_irq(sb->cpu->env.irq[2],
                 sb->flags & mips->cfg[SBINTVEC / 4]);
    for (n = 1; n <= 4; n++) {
        unsigned flag = extract32(ipsflag, (n - 1) * 8, 6);

        qemu_set_irq(sb->cpu->env.irq[2 + n],
                     flag < 32 && extract32(sb->flags, flag, 1));
    }
}

static void bcm_sb_set_flag(void *opaque, int flag, int level)
{
    BcmSb *sb = opaque;

    sb->flags = deposit32(sb->flags, flag, 1, level != 0);
    bcm_sb_update_irq(sb);
}

static uint32_t bcm_sb_cfg_reg(SbCore *c, hwaddr off)
{
    switch (off) {
    case SBTPSFLAG:
        return c->flag;
    case SBIMSTATE:
        return c->cfg[off / 4] & ~SBIM_BY;
    case SBTMSTATEHIGH:
        return c->cfg[off / 4] & ~SBTMH_BUSY;
    case SBADMATCH0:
        return (SB_ENUM_BASE + (c - c->sb->core) * SB_CORE_SIZE) | SBAM_4K;
    case SBFLAGST:
        return c->sb->flags;
    case SBIDLOW:
        return c->initiator ? SBIDL_INIT : 0;
    case SBIDHIGH:
        return SB_VEND_BCM << 16 | (c->rev & 0x70) << 8 | c->id << 4 |
            (c->rev & 0xf);
    }
    return c->cfg[off / 4];
}

static uint64_t bcm_sb_cfg_read(void *opaque, hwaddr addr, unsigned size)
{
    return extract32(bcm_sb_cfg_reg(opaque, addr & ~3), (addr & 3) * 8,
                     size * 8);
}

static void bcm_sb_cfg_write(void *opaque, hwaddr addr, uint64_t val,
                             unsigned size)
{
    SbCore *c = opaque;
    uint32_t *r = &c->cfg[addr / 4];

    *r = deposit32(*r, (addr & 3) * 8, size * 8, val);
    if (c == &c->sb->core[SB_MIPS]) {
        bcm_sb_update_irq(c->sb);
    }
}

static const MemoryRegionOps bcm_sb_cfg_ops = {
    .read = bcm_sb_cfg_read,
    .write = bcm_sb_cfg_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 1,
    .valid.max_access_size = 4,
};

static uint64_t bcm_cc_read(void *opaque, hwaddr addr, unsigned size)
{
    BcmSb *sb = opaque;
    uint32_t val;

    switch (addr & ~3) {
    case 0:
        val = SB_NCORES << 24 | CHIP_REV << 16 | CHIP_ID;
        break;
    case 4:
        val = CC_CAPS;
        break;
    default:
        val = sb->cc[addr / 4];
    }
    return extract32(val, (addr & 3) * 8, size * 8);
}

/* The watchdog counts backplane clocks to a reset */
static void bcm_cc_write(void *opaque, hwaddr addr, uint64_t val,
                         unsigned size)
{
    BcmSb *sb = opaque;
    uint32_t *r = &sb->cc[addr / 4];

    *r = deposit32(*r, (addr & 3) * 8, size * 8, val);
    if ((addr & ~3) != CC_WATCHDOG) {
        return;
    }
    if (*r) {
        timer_mod(sb->watchdog, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) +
                  muldiv64(*r, NANOSECONDS_PER_SECOND, BCM_SB_HZ));
    } else {
        timer_del(sb->watchdog);
    }
}

static const MemoryRegionOps bcm_cc_ops = {
    .read = bcm_cc_read,
    .write = bcm_cc_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 1,
    .valid.max_access_size = 4,
};

static void bcm_cc_watchdog(void *opaque)
{
    qemu_system_reset_request(SHUTDOWN_CAUSE_GUEST_RESET);
}

static uint64_t bcm_regs_read(void *opaque, hwaddr addr, unsigned size)
{
    uint32_t *regs = opaque;

    return extract32(regs[addr / 4], (addr & 3) * 8, size * 8);
}

static void bcm_regs_write(void *opaque, hwaddr addr, uint64_t val,
                           unsigned size)
{
    uint32_t *r = (uint32_t *)opaque + addr / 4;

    *r = deposit32(*r, (addr & 3) * 8, size * 8, val);
}

static const MemoryRegionOps bcm_regs_ops = {
    .read = bcm_regs_read,
    .write = bcm_regs_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 1,
    .valid.max_access_size = 4,
};

static void bcm_io(MemoryRegion *sysmem, const MemoryRegionOps *ops,
                   void *opaque, const char *name, hwaddr base, uint64_t size)
{
    MemoryRegion *mr = g_new(MemoryRegion, 1);

    memory_region_init_io(mr, NULL, ops, opaque, name, size);
    memory_region_add_subregion_overlap(sysmem, base, mr, 1);
}

static void bcm_sb_reset(void *opaque)
{
    BcmSb *sb = opaque;
    int i;

    for (i = 0; i < SB_NCORES; i++) {
        memset(sb->core[i].cfg, 0, sizeof(sb->core[i].cfg));
        sb->core[i].cfg[SBTMSTATELOW / 4] = SBTML_CLK;
    }
    sb->core[SB_MIPS].cfg[SBIPSFLAG / 4] = 0x3f3f3f3f;
    sb->core[SB_MIPS].cfg[SBINTVEC / 4] =
        1 << sb->core[SB_CC].flag | 1 << sb->core[SB_PCI].flag;

    memset(sb->cc, 0, sizeof(sb->cc));
    sb->cc[CC_CLOCK_SB / 4] = 1;
    sb->cc[CC_CLOCK_PCI / 4] = 1;
    sb->cc[CC_CLOCK_M2 / 4] = 1;
    sb->cc[CC_CLOCK_M3 / 4] = 1;
    memset(sb->mips, 0, sizeof(sb->mips));
    timer_del(sb->watchdog);
    bcm_sb_update_irq(sb);
}

typedef struct BcmBoot {
    MIPSCPU *cpu;
    uint32_t entry;
} BcmBoot;

static void bcm4704_cpu_reset(void *opaque)
{
    BcmBoot *boot = opaque;
    CPUMIPSState *env = &boot->cpu->env;

    cpu_reset(CPU(boot->cpu));
    env->CP0_PRid = BCM3302_PRID;
    env->active_tc.PC = (int32_t)boot->entry;
}

/* The initrd in a TRX header, at the first 64 KiB after the kernel */
static void bcm4704_load_trx(MachineState *machine, uint64_t high)
{
    hwaddr trx = QEMU_ALIGN_UP(cpu_mips_kseg0_to_phys(NULL, high), 64 * KiB);
    g_autofree uint8_t *blob = NULL;
    gsize size;

    if (!g_file_get_contents(machine->initrd_filename, (char **)&blob, &size,
                             NULL)) {
        error_report("bcm4704: could not load '%s'",
                     machine->initrd_filename);
        exit(1);
    }
    if (trx + TRX_HEADER + size > machine->ram_size - NVRAM_SPACE) {
        error_report("bcm4704: '%s' does not fit in RAM",
                     machine->initrd_filename);
        exit(1);
    }
    blob = g_realloc(blob, TRX_HEADER + size);
    memmove(blob + TRX_HEADER, blob, size);
    memset(blob, 0, TRX_HEADER);
    stl_le_p(blob, TRX_MAGIC);
    stl_le_p(blob + 4, TRX_HEADER + size);
    stl_le_p(blob + 16, TRX_HEADER);
    stl_le_p(blob + 20, TRX_HEADER);
    rom_add_blob_fixed("bcm4704.trx", blob, TRX_HEADER + size, trx);
}

static uint32_t bcm4704_load(MachineState *machine)
{
    uint64_t entry, high;

    if (!machine->kernel_filename) {
        error_report("bcm4704: -kernel vmlinux is needed");
        exit(1);
    }
    if (load_elf(machine->kernel_filename, NULL, cpu_mips_kseg0_to_phys,
                 NULL, &entry, NULL, &high, NULL, 0, EM_MIPS, 1, 0) < 0) {
        error_report("bcm4704: could not load '%s'",
                     machine->kernel_filename);
        exit(1);
    }
    if (machine->initrd_filename) {
        bcm4704_load_trx(machine, high);
    }
    return entry;
}

static void bcm4704_init(MachineState *machine)
{
    static const struct { uint16_t id; uint8_t rev; bool initiator; }
        cores[SB_NCORES] = {
        [SB_CC] = { 0x800, CC_REV, false },
        [SB_MIPS] = { 0x816, 7, true },
        [SB_PCI] = { 0x804, 8, true },
    };
    MemoryRegion *sysmem = get_system_memory();
    MemoryRegion *flash, *cc;
    Clock *cpuclk;
    MIPSCPU *cpu;
    BcmBoot *boot;
    BcmSb *sb;
    DeviceState *pci;
    qemu_irq *flag;
    int i;

    if (machine->ram_size > 128 * MiB) {
        error_report("bcm4704: at most 128 MiB of RAM");
        exit(1);
    }

    cpuclk = clock_new(OBJECT(machine), "cpu-refclk");
    clock_set_hz(cpuclk, BCM_CPU_HZ);
    cpu = mips_cpu_create_with_clock(machine->cpu_type, cpuclk);
    cpu_mips_irq_init_cpu(cpu);
    cpu_mips_clock_init(cpu);

    memory_region_add_subregion(sysmem, 0, machine->ram);
    flash = g_new(MemoryRegion, 1);
    memory_region_init_rom(flash, NULL, "bcm4704.flash1", FLASH1_SIZE,
                           &error_fatal);
    memset(memory_region_get_ram_ptr(flash), 0xff, FLASH1_SIZE);
    memory_region_add_subregion(sysmem, FLASH1_BASE, flash);
    create_unimplemented_device("bcm4704.sb", SB_ENUM_BASE, 16 * MiB);

    sb = g_new0(BcmSb, 1);
    sb->cpu = cpu;
    sb->watchdog = timer_new_ns(QEMU_CLOCK_VIRTUAL, bcm_cc_watchdog, sb);
    flag = qemu_allocate_irqs(bcm_sb_set_flag, sb, 32);
    for (i = 0; i < SB_NCORES; i++) {
        SbCore *c = &sb->core[i];

        c->sb = sb;
        c->id = cores[i].id;
        c->rev = cores[i].rev;
        c->initiator = cores[i].initiator;
        c->flag = i;
        bcm_io(sysmem, &bcm_sb_cfg_ops, c, "bcm4704.sbconfig",
               SB_ENUM_BASE + i * SB_CORE_SIZE + SB_CONFIG_OFF, 0x100);
    }

    cc = g_new(MemoryRegion, 2);
    memory_region_init(&cc[0], NULL, "bcm4704.chipcommon", SB_CONFIG_OFF);
    memory_region_add_subregion_overlap(sysmem,
        SB_ENUM_BASE + SB_CC * SB_CORE_SIZE, &cc[0], 1);
    memory_region_init_io(&cc[1], NULL, &bcm_cc_ops, sb,
                          "bcm4704.chipcommon.regs", SB_CONFIG_OFF);
    memory_region_add_subregion_overlap(&cc[0], 0, &cc[1], -1);
    serial_mm_init(&cc[0], CC_UART0, 0, flag[SB_CC], 115200, serial_hd(0),
                   DEVICE_LITTLE_ENDIAN);
    bcm_io(sysmem, &bcm_regs_ops, sb->mips, "bcm4704.mips",
           SB_ENUM_BASE + SB_MIPS * SB_CORE_SIZE, SB_CONFIG_OFF);

    pci = qdev_new(TYPE_BCM47XX_PCI_HOST);
    sysbus_realize_and_unref(SYS_BUS_DEVICE(pci), &error_fatal);
    memory_region_add_subregion_overlap(sysmem,
        SB_ENUM_BASE + SB_PCI * SB_CORE_SIZE,
        sysbus_mmio_get_region(SYS_BUS_DEVICE(pci), 0), 1);
    memory_region_add_subregion_overlap(sysmem, BCM47XX_PCI_CFG_BASE,
        sysbus_mmio_get_region(SYS_BUS_DEVICE(pci), 1), 1);
    memory_region_add_subregion_overlap(sysmem, BCM47XX_PCI_IO_BASE,
        sysbus_mmio_get_region(SYS_BUS_DEVICE(pci), 2), 1);
    memory_region_add_subregion_overlap(sysmem, BCM47XX_PCI_MEM_BASE,
        sysbus_mmio_get_region(SYS_BUS_DEVICE(pci), 3), 1);
    sysbus_connect_irq(SYS_BUS_DEVICE(pci), 0, flag[SB_PCI]);

    qemu_register_reset(bcm_sb_reset, sb);

    boot = g_new0(BcmBoot, 1);
    boot->cpu = cpu;
    boot->entry = bcm4704_load(machine);
    qemu_register_reset(bcm4704_cpu_reset, boot);
}

static void bcm4704_machine_init(MachineClass *mc)
{
    mc->desc = "Broadcom BCM4704 (SB), a BCM947xx linux-2.4 kernel";
    mc->init = bcm4704_init;
    mc->default_cpu_type = MIPS_CPU_TYPE_NAME("4KEcR1");
    mc->default_ram_size = 128 * MiB;
    mc->default_ram_id = "bcm4704.sdram";
}

DEFINE_MACHINE("bcm4704", bcm4704_machine_init)
