/*
 * Broadcom BCM4708 (Northstar) board, enough of it for the DD-WRT kernel
 * (linux-4.4, MACH_BRCM_NS) to boot and drive a board on its PCIe ports.
 *
 * The MPCore, the PL310, the UART and the three PCIe hosts are models;
 * other registers are pages that read back what was written, initialised
 * with the values the kernel's clock and EROM code needs; the rest of the
 * AXI space reads 0 (unimplemented-device).
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/error-report.h"
#include "qemu/units.h"
#include "hw/boards.h"
#include "hw/arm/boot.h"
#include "hw/cpu/a9mpcore.h"
#include "hw/char/serial.h"
#include "hw/misc/unimp.h"
#include "hw/pci-host/bcm4708_pcie.h"
#include "hw/qdev-properties.h"
#include "hw/sysbus.h"
#include "sysemu/sysemu.h"
#include "exec/address-spaces.h"
#include "qemu/bswap.h"
#include "cpu.h"

#define NS_AXI_BASE         0x18000000
#define NS_CCA_BASE         0x18000000
#define NS_CCA_UART1        0x18000300
#define NS_CCB_MII_BASE     0x18003000
#define NS_DMU_BASE         0x1800c000
#define NS_PCIE_BASE(n)     (0x18012000 + (n) * 0x1000)
#define NS_IDM_BASE         0x18100000
#define NS_EROM_BASE        0x18130000
#define NS_IHOST_BASE       0x19000000
#define NS_MPCORE_BASE      0x19020000
#define NS_L2CC_BASE        0x19022000
#define NS_ROM_BASE         0xffff0000

#define NS_GIC_IRQS         256
#define NS_IRQ_CCA          117
#define NS_IRQ_PCIE_INTX(n) (163 + (n) * 6)

#define NS_REF_CLK          25000000

#define BCM4707_CHIP_ID     53010
#define BCM4708_PKG_ID      2

#define MFGID_BRCM          0x4bf
#define CC_CORE_ID          0x800
#define NS_PCIEG2_CORE_ID   0x501
#define ARMCA9_CORE_ID      0x510

/* EROM entries (brcm aidmp.h) */
#define ER_VALID            1
#define ER_CI               0
#define ER_ADD              4
#define ER_END              0xe
#define AD_ST_SLAVE         0x00
#define AD_ST_SWRAP         0x80

typedef struct NsCore {
    uint16_t id;
    uint8_t rev;
    hwaddr base;
    hwaddr wrap;
} NsCore;

static const NsCore ns_cores[] = {
    { CC_CORE_ID,        0x2a, NS_CCA_BASE,      NS_IDM_BASE },
    { NS_PCIEG2_CORE_ID, 0x04, NS_PCIE_BASE(0),  NS_IDM_BASE + 0x12000 },
    { NS_PCIEG2_CORE_ID, 0x04, NS_PCIE_BASE(1),  NS_IDM_BASE + 0x13000 },
    { NS_PCIEG2_CORE_ID, 0x04, NS_PCIE_BASE(2),  NS_IDM_BASE + 0x14000 },
    { ARMCA9_CORE_ID,    0x07, NS_IHOST_BASE,    NS_IDM_BASE + 0x20000 },
};

/* Outbound windows for PCIe core revisions before NS-B0 (rev 7) */
static const uint32_t ns_pcie_window[] = {
    0x08000000, 0x40000000, 0x48000000,
};

static struct arm_boot_info ns_binfo;

static void *ns_regs(MemoryRegion *sysmem, const char *name, hwaddr base,
                     uint64_t size, int prio)
{
    MemoryRegion *mr = g_new(MemoryRegion, 1);
    g_autofree char *id = g_strdup_printf("%s@%08" HWADDR_PRIx, name, base);

    memory_region_init_ram(mr, NULL, id, size, &error_fatal);
    memory_region_add_subregion_overlap(sysmem, base, mr, prio);
    return memory_region_get_ram_ptr(mr);
}

static void ns_wr(void *page, hwaddr off, uint32_t val)
{
    stl_le_p((uint8_t *)page + off, val);
}

/* One component per core: CIA, CIB, slave port 0, slave wrapper */
static void ns_erom(void *erom)
{
    hwaddr off = 0;
    int i;

    for (i = 0; i < ARRAY_SIZE(ns_cores); i++) {
        const NsCore *c = &ns_cores[i];

        ns_wr(erom, off, MFGID_BRCM << 20 | c->id << 8 | ER_CI | ER_VALID);
        ns_wr(erom, off + 4, (uint32_t)c->rev << 24 | 1 << 19 | 1 << 9 |
              ER_CI | ER_VALID);
        ns_wr(erom, off + 8, c->base | AD_ST_SLAVE | ER_ADD | ER_VALID);
        ns_wr(erom, off + 12, c->wrap | AD_ST_SWRAP | ER_ADD | ER_VALID);
        off += 16;
    }
    ns_wr(erom, off, ER_END | ER_VALID);
}

static void ns_chipcommon(void *cc)
{
    ns_wr(cc, 0x00, 1u << 28 | ARRAY_SIZE(ns_cores) << 24 |
          BCM4708_PKG_ID << 20 | BCM4707_CHIP_ID);
    /* Two UARTs, UARTClkSel 1, no PMU */
    ns_wr(cc, 0x04, 1 << 3 | 2);
    /* UARTClkOvr: the UART runs on iproc_slow_clk */
    ns_wr(cc, 0x08, 1);
    ns_wr(cc, 0xa4, 48);
    ns_wr(cc, 0xfc, NS_EROM_BASE);
}

/* GENPLL 25 MHz x 80, channel 5 / 20: iproc_slow_clk 100 MHz */
static void ns_dmu(void *dmu)
{
    ns_wr(dmu, 0x110, 1 << 12);                 /* LCPLL locked */
    ns_wr(dmu, 0x104, 1 << 28 | 0x40 << 20);
    ns_wr(dmu, 0x108, 0x08080808);
    ns_wr(dmu, 0x160, 1 << 12);                 /* GENPLL locked */
    ns_wr(dmu, 0x154, 0x50 << 20);
    ns_wr(dmu, 0x158, 1 << 24 | 8 << 16 | 10 << 8 | 10);
    ns_wr(dmu, 0x15c, 20 << 16 | 20 << 8 | 20);
}

/* PLLARM 25 MHz x 64 / 2, frequency id 6: arm_clk 800, periph_clk 400 MHz */
static void ns_ihost(void *ihost)
{
    ns_wr(ihost, 0x008, 6);
    ns_wr(ihost, 0xc00, 1 << 28 | 1 << 24 | 64 << 8);
    ns_wr(ihost, 0xc08, 2);
    ns_wr(ihost, 0xec0, 6 << 12);
}

static void bcm4708_init(MachineState *machine)
{
    MemoryRegion *sysmem = get_system_memory();
    unsigned int smp_cpus = machine->smp.cpus;
    DeviceState *mpcore;
    SysBusDevice *busdev;
    uint64_t off;
    int n;

    if (machine->ram_size != 128 * MiB) {
        error_report("bcm4708: the board has 128 MiB of RAM");
        exit(1);
    }

    for (n = 0; n < smp_cpus; n++) {
        Object *cpuobj = object_new(machine->cpu_type);

        object_property_set_int(cpuobj, "reset-cbar", NS_MPCORE_BASE,
                                &error_abort);
        qdev_realize(DEVICE(cpuobj), NULL, &error_fatal);
    }

    /* DDR at 0 and at 0x80000000, aliased every 128 MiB up to 1 GiB */
    memory_region_add_subregion(sysmem, 0, machine->ram);
    for (off = 0; off < 1 * GiB; off += machine->ram_size) {
        MemoryRegion *alias = g_new(MemoryRegion, 1);

        memory_region_init_alias(alias, NULL, "bcm4708.ddr-hi", machine->ram,
                                 0, machine->ram_size);
        memory_region_add_subregion(sysmem, 0x80000000 + off, alias);
    }

    mpcore = qdev_new(TYPE_A9MPCORE_PRIV);
    qdev_prop_set_uint32(mpcore, "num-cpu", smp_cpus);
    qdev_prop_set_uint32(mpcore, "num-irq", NS_GIC_IRQS);
    busdev = SYS_BUS_DEVICE(mpcore);
    sysbus_realize_and_unref(busdev, &error_fatal);
    sysbus_mmio_map(busdev, 0, NS_MPCORE_BASE);
    for (n = 0; n < smp_cpus; n++) {
        DeviceState *cpudev = DEVICE(qemu_get_cpu(n));

        sysbus_connect_irq(busdev, n, qdev_get_gpio_in(cpudev, ARM_CPU_IRQ));
        sysbus_connect_irq(busdev, n + smp_cpus,
                           qdev_get_gpio_in(cpudev, ARM_CPU_FIQ));
    }

    sysbus_create_simple("l2x0", NS_L2CC_BASE, NULL);

    create_unimplemented_device("bcm4708.axi", NS_AXI_BASE, 16 * MiB);
    create_unimplemented_device("bcm4708.ihost", NS_IHOST_BASE, 0x20000);

    ns_chipcommon(ns_regs(sysmem, "bcm4708.cca", NS_CCA_BASE, 0x1000, -1));
    ns_regs(sysmem, "bcm4708.ccb-mii", NS_CCB_MII_BASE, 0x1000, 0);
    ns_dmu(ns_regs(sysmem, "bcm4708.dmu", NS_DMU_BASE, 0x1000, 0));
    for (n = 0; n < ARRAY_SIZE(ns_pcie_window); n++) {
        DeviceState *pcie = qdev_new(TYPE_BCM4708_PCIE_HOST);

        qdev_prop_set_uint8(pcie, "port", n);
        qdev_prop_set_uint32(pcie, "window-base", ns_pcie_window[n]);
        busdev = SYS_BUS_DEVICE(pcie);
        sysbus_realize_and_unref(busdev, &error_fatal);
        sysbus_mmio_map(busdev, 0, NS_PCIE_BASE(n));
        sysbus_mmio_map(busdev, 1, ns_pcie_window[n]);
        sysbus_connect_irq(busdev, 0, qdev_get_gpio_in(mpcore,
                           NS_IRQ_PCIE_INTX(n) - 32));
    }
    ns_erom(ns_regs(sysmem, "bcm4708.erom", NS_EROM_BASE, 0x1000, 0));
    for (n = 0; n < ARRAY_SIZE(ns_cores); n++) {
        void *wrap = ns_regs(sysmem, "bcm4708.idm", ns_cores[n].wrap, 0x1000,
                             0);

        ns_wr(wrap, 0x408, 1);                  /* ioctrl: clock on */
    }
    ns_ihost(ns_regs(sysmem, "bcm4708.ihost-clk", NS_IHOST_BASE, 0x1000, 0));
    ns_regs(sysmem, "bcm4708.rom", NS_ROM_BASE, 64 * KiB, 0);

    serial_mm_init(sysmem, NS_CCA_UART1, 0,
                   qdev_get_gpio_in(mpcore, NS_IRQ_CCA - 32), 115200,
                   serial_hd(0), DEVICE_LITTLE_ENDIAN);

    ns_binfo.ram_size = machine->ram_size;
    ns_binfo.loader_start = 0;
    ns_binfo.board_id = -1;
    arm_load_kernel(ARM_CPU(first_cpu), machine, &ns_binfo);
}

static void bcm4708_machine_init(MachineClass *mc)
{
    mc->desc = "Broadcom BCM4708 (Northstar), DD-WRT's MACH_BRCM_NS";
    mc->init = bcm4708_init;
    mc->max_cpus = 2;
    mc->default_cpus = 1;
    mc->default_cpu_type = ARM_CPU_TYPE_NAME("cortex-a9");
    mc->default_ram_size = 128 * MiB;
    mc->default_ram_id = "bcm4708.ddr";
    mc->ignore_memory_transaction_failures = false;
}

DEFINE_MACHINE("bcm4708", bcm4708_machine_init)
