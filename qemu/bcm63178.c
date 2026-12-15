/*
 * Broadcom BCM63178 board, enough of it for a mainline kernel with
 * bcm63178.dtsi's description to boot and drive the SoC's integrated
 * wireless, the 802.11ax WLAN of the BCM6755 family (the RAX50v2's 2.4 GHz).
 *
 * Cortex-A7 cores and their GIC-400 at 0x81000000 (bcm63178.dtsi's
 * distributor at 0x81001000, CPU interface at 0x81002000: the A15MPCore
 * private region's layout), the architected timer on PPIs 13, 14, 11 and
 * 10, PSCI by SMC, emulated, and the PL011 UART0 at 0xff812000 on SPI 32.
 * The rest of the peripheral and UBUS spaces reads 0 (unimplemented-device).
 *
 * The WLAN's backplane, 16 MiB at 0x84000000, is bcm_soc_board.c's region,
 * served by boardd.py over wlan-socket=; its line goes to SPI wlan-irq=,
 * left unwired when that is -1:
 *
 *   -M bcm63178,wlan-socket=board.sock,wlan-irq=N -kernel zImage -dtb dtb
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qapi/visitor.h"
#include "qemu/error-report.h"
#include "qemu/units.h"
#include "hw/boards.h"
#include "hw/arm/boot.h"
#include "hw/char/pl011.h"
#include "hw/cpu/a15mpcore.h"
#include "hw/misc/bcm_soc_board.h"
#include "hw/misc/unimp.h"
#include "hw/qdev-properties.h"
#include "hw/sysbus.h"
#include "sysemu/sysemu.h"
#include "exec/address-spaces.h"
#include "cpu.h"

#define B_PRIV_BASE         0x81000000
#define B_UBUS_BASE         0x80000000
#define B_WLAN_BASE         0x84000000
#define B_WLAN_SIZE         (16 * MiB)
#define B_PERIPH_BASE       0xff800000
#define B_UART0_BASE        0xff812000

#define B_GIC_IRQS          256
#define B_IRQ_UART0         32          /* SPI */

#define TYPE_BCM63178_MACHINE MACHINE_TYPE_NAME("bcm63178")
OBJECT_DECLARE_SIMPLE_TYPE(Bcm63178MachineState, BCM63178_MACHINE)

struct Bcm63178MachineState {
    MachineState parent_obj;
    char *wlan_socket;
    int32_t wlan_irq;
};

static struct arm_boot_info b_binfo;

static void bcm63178_wlan_init(Bcm63178MachineState *bms, DeviceState *gic)
{
    DeviceState *wlan = qdev_new(TYPE_BCM_SOC_BOARD);
    SysBusDevice *busdev = SYS_BUS_DEVICE(wlan);

    qdev_prop_set_string(wlan, "socket", bms->wlan_socket);
    qdev_prop_set_uint32(wlan, "size", B_WLAN_SIZE);
    sysbus_realize_and_unref(busdev, &error_fatal);
    sysbus_mmio_map(busdev, 0, B_WLAN_BASE);
    if (bms->wlan_irq >= 0) {
        sysbus_connect_irq(busdev, 0, qdev_get_gpio_in(gic, bms->wlan_irq));
    }
}

static void bcm63178_init(MachineState *machine)
{
    Bcm63178MachineState *bms = BCM63178_MACHINE(machine);
    MemoryRegion *sysmem = get_system_memory();
    unsigned int smp_cpus = machine->smp.cpus;
    DeviceState *mpcore;
    SysBusDevice *busdev;
    unsigned int n;

    if (bms->wlan_irq >= B_GIC_IRQS - 32) {
        error_report("bcm63178: wlan-irq is an SPI, 0 to %d", B_GIC_IRQS - 33);
        exit(1);
    }
    for (n = 0; n < smp_cpus; n++) {
        Object *cpuobj = object_new(machine->cpu_type);

        object_property_set_bool(cpuobj, "has_el3", false, &error_abort);
        object_property_set_int(cpuobj, "psci-conduit", QEMU_PSCI_CONDUIT_SMC,
                                &error_abort);
        if (n) {
            object_property_set_bool(cpuobj, "start-powered-off", true,
                                     &error_abort);
        }
        object_property_set_int(cpuobj, "reset-cbar", B_PRIV_BASE,
                                &error_abort);
        qdev_realize(DEVICE(cpuobj), NULL, &error_fatal);
        object_unref(cpuobj);
    }
    memory_region_add_subregion(sysmem, 0, machine->ram);

    mpcore = qdev_new(TYPE_A15MPCORE_PRIV);
    qdev_prop_set_uint32(mpcore, "num-cpu", smp_cpus);
    qdev_prop_set_uint32(mpcore, "num-irq", B_GIC_IRQS);
    busdev = SYS_BUS_DEVICE(mpcore);
    sysbus_realize_and_unref(busdev, &error_fatal);
    sysbus_mmio_map(busdev, 0, B_PRIV_BASE);
    for (n = 0; n < smp_cpus; n++) {
        DeviceState *cpudev = DEVICE(qemu_get_cpu(n));

        sysbus_connect_irq(busdev, n, qdev_get_gpio_in(cpudev, ARM_CPU_IRQ));
        sysbus_connect_irq(busdev, n + smp_cpus,
                           qdev_get_gpio_in(cpudev, ARM_CPU_FIQ));
    }

    create_unimplemented_device("bcm63178.ubus", B_UBUS_BASE, 128 * MiB);
    create_unimplemented_device("bcm63178.periph", B_PERIPH_BASE, 8 * MiB);

    pl011_create(B_UART0_BASE, qdev_get_gpio_in(mpcore, B_IRQ_UART0),
                 serial_hd(0));

    if (bms->wlan_socket) {
        bcm63178_wlan_init(bms, mpcore);
    }

    b_binfo.ram_size = machine->ram_size;
    b_binfo.loader_start = 0;
    b_binfo.board_id = -1;
    b_binfo.psci_conduit = QEMU_PSCI_CONDUIT_SMC;
    arm_load_kernel(ARM_CPU(first_cpu), machine, &b_binfo);
}

static char *bcm63178_get_wlan_socket(Object *obj, Error **errp)
{
    return g_strdup(BCM63178_MACHINE(obj)->wlan_socket);
}

static void bcm63178_set_wlan_socket(Object *obj, const char *value,
                                     Error **errp)
{
    Bcm63178MachineState *bms = BCM63178_MACHINE(obj);

    g_free(bms->wlan_socket);
    bms->wlan_socket = g_strdup(value);
}

static void bcm63178_get_wlan_irq(Object *obj, Visitor *v, const char *name,
                                  void *opaque, Error **errp)
{
    visit_type_int32(v, name, &BCM63178_MACHINE(obj)->wlan_irq, errp);
}

static void bcm63178_set_wlan_irq(Object *obj, Visitor *v, const char *name,
                                  void *opaque, Error **errp)
{
    visit_type_int32(v, name, &BCM63178_MACHINE(obj)->wlan_irq, errp);
}

static void bcm63178_instance_init(Object *obj)
{
    BCM63178_MACHINE(obj)->wlan_irq = -1;
}

static void bcm63178_class_init(ObjectClass *oc, void *data)
{
    MachineClass *mc = MACHINE_CLASS(oc);

    mc->desc = "Broadcom BCM63178, its integrated WLAN served by boardd.py";
    mc->init = bcm63178_init;
    mc->max_cpus = 3;
    mc->default_cpus = 1;
    mc->default_cpu_type = ARM_CPU_TYPE_NAME("cortex-a7");
    mc->default_ram_size = 256 * MiB;
    mc->default_ram_id = "bcm63178.ddr";
    mc->ignore_memory_transaction_failures = false;

    object_class_property_add_str(oc, "wlan-socket", bcm63178_get_wlan_socket,
                                  bcm63178_set_wlan_socket);
    object_class_property_set_description(oc, "wlan-socket",
        "boardd.py's socket, which serves the WLAN's backplane");
    object_class_property_add(oc, "wlan-irq", "int32", bcm63178_get_wlan_irq,
                              bcm63178_set_wlan_irq, NULL, NULL);
    object_class_property_set_description(oc, "wlan-irq",
        "the GIC SPI of the WLAN's line, -1 (default) for none");
}

static const TypeInfo bcm63178_machine_info = {
    .name = TYPE_BCM63178_MACHINE,
    .parent = TYPE_MACHINE,
    .instance_size = sizeof(Bcm63178MachineState),
    .instance_init = bcm63178_instance_init,
    .class_init = bcm63178_class_init,
};

static void bcm63178_machine_register(void)
{
    type_register_static(&bcm63178_machine_info);
}

type_init(bcm63178_machine_register)
