/*
 * A FullMAC Broadcom chip's own CPU for QEMU: the dongle's side of a
 * bcm-board, served by interpreter/dongled.py.
 *
 * A Cortex-A7 with the chip's ROM at 0 (rom-size bytes, -device loader puts
 * its contents) and its RAM, the machine's memory, at ram-base. Everything
 * from 0x18000000 up, the cores' registers and the PCIe core's window to the
 * host, goes to the board by the protocol of bcm_board_link.c, R and W at
 * backplane addresses; the board's M and S read and write the memory as
 * the CPU sees it, the ROM too (its patches).
 *
 * With gic-base the CPU's GIC (a15mpcore-priv: distributor at +0x1000, CPU
 * interface at +0x2000, the generic timer on its PPIs) is there instead,
 * and its base the CPU's CBAR; the board's lines are its first SPIs.
 * low-ram puts that many bytes of RAM over the ROM at 0, which the loader
 * fills from the ROM: the 4366c0's firmware copies its exception vectors
 * there, and takes its interrupts through them.
 *
 * reset-thumb starts the CPU in Thumb state, and takes its exceptions in
 * it (SCTLR.TE), as a core strapped for Thumb exceptions (CFGTE) does.
 *
 *   -machine bcm-dongle,socket=dongle.sock,memory-backend=ram,gic-base=...
 *   -object memory-backend-file,id=ram,size=4M,mem-path=ram.bin,share=on
 *   -device loader,file=rom.bin,addr=0,force-raw=on
 *
 * This work is licensed under the terms of the GNU GPL, version 2 or later.
 */

#include "qemu/osdep.h"
#include "qemu/error-report.h"
#include "qapi/error.h"
#include "exec/address-spaces.h"
#include "hw/boards.h"
#include "hw/cpu/a15mpcore.h"
#include "hw/irq.h"
#include "hw/misc/bcm_board_link.h"
#include "hw/qdev-properties.h"
#include "hw/sysbus.h"
#include "sysemu/reset.h"
#include "target/arm/cpu.h"

#define TYPE_BCM_DONGLE_MACHINE MACHINE_TYPE_NAME("bcm-dongle")
OBJECT_DECLARE_SIMPLE_TYPE(BcmDongleState, BCM_DONGLE_MACHINE)

#define BACKPLANE_BASE	((uint64_t)0x18000000)
#define BACKPLANE_SIZE	(((uint64_t)1 << 32) - BACKPLANE_BASE)
#define GIC_SPIS	256
#define GIC_INTERNAL	32
#define LINES		32

struct BcmDongleState {
    MachineState parent_obj;
    ARMCPU *cpu;
    MemoryRegion rom;
    MemoryRegion low_ram;
    MemoryRegion backplane;
    BcmBoardLink link;
    qemu_irq spi[LINES];
    uint32_t lines;

    char *socket;
    uint64_t rom_size;
    uint64_t low_ram_size;
    uint64_t ram_base;
    uint64_t gic_base;
    bool reset_thumb;
};

static void dongle_mem_read(void *opaque, uint64_t addr, void *buf,
                            uint64_t len)
{
    address_space_read(&address_space_memory, addr, MEMTXATTRS_UNSPECIFIED,
                       buf, len);
}

static void dongle_mem_write(void *opaque, uint64_t addr, const void *buf,
                             uint64_t len)
{
    address_space_write_rom(&address_space_memory, addr,
                            MEMTXATTRS_UNSPECIFIED, buf, len);
}

static void dongle_set_lines(void *opaque, uint32_t lines)
{
    BcmDongleState *s = opaque;
    uint32_t changed = lines ^ s->lines;
    int i;

    s->lines = lines;
    for (i = 0; i < LINES; i++) {
        if ((changed >> i & 1) && s->spi[i]) {
            qemu_set_irq(s->spi[i], lines >> i & 1);
        }
    }
}

static const BcmBoardLinkOps dongle_link_ops = {
    .dma_read = dongle_mem_read,
    .dma_write = dongle_mem_write,
    .set_irq = dongle_set_lines,
};

static uint64_t backplane_read(void *opaque, hwaddr addr, unsigned size)
{
    BcmDongleState *s = opaque;

    return bcm_board_link_read(&s->link, BACKPLANE_BASE + addr, size);
}

static void backplane_write(void *opaque, hwaddr addr, uint64_t val,
                            unsigned size)
{
    BcmDongleState *s = opaque;

    bcm_board_link_write(&s->link, BACKPLANE_BASE + addr, val, size);
}

static const MemoryRegionOps backplane_ops = {
    .read = backplane_read,
    .write = backplane_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 4 },
    .impl = { .min_access_size = 1, .max_access_size = 4 },
};

static void dongle_reset(void *opaque)
{
    BcmDongleState *s = opaque;

    cpu_reset(CPU(s->cpu));
    s->cpu->env.thumb = s->reset_thumb;
    if (s->reset_thumb) {
        s->cpu->env.cp15.sctlr_ns |= SCTLR_TE;
        s->cpu->env.cp15.sctlr_s |= SCTLR_TE;
    }
    s->cpu->env.regs[15] = 0;
}

static void dongle_gic(BcmDongleState *s)
{
    DeviceState *gic = qdev_new(TYPE_A15MPCORE_PRIV);
    DeviceState *cpu = DEVICE(s->cpu);
    SysBusDevice *bus = SYS_BUS_DEVICE(gic);
    int i;

    qdev_prop_set_uint32(gic, "num-cpu", 1);
    qdev_prop_set_uint32(gic, "num-irq", GIC_SPIS + GIC_INTERNAL);
    sysbus_realize_and_unref(bus, &error_fatal);
    sysbus_mmio_map(bus, 0, s->gic_base);
    sysbus_connect_irq(bus, 0, qdev_get_gpio_in(cpu, ARM_CPU_IRQ));
    sysbus_connect_irq(bus, 1, qdev_get_gpio_in(cpu, ARM_CPU_FIQ));
    for (i = 0; i < LINES; i++) {
        s->spi[i] = qdev_get_gpio_in(gic, i);
    }
}

static void dongle_init(MachineState *machine)
{
    BcmDongleState *s = BCM_DONGLE_MACHINE(machine);
    MemoryRegion *sysmem = get_system_memory();

    if (!s->socket) {
        error_report("bcm-dongle: socket= is required");
        exit(1);
    }

    s->cpu = ARM_CPU(object_new(machine->cpu_type));
    if (s->gic_base) {
        object_property_set_int(OBJECT(s->cpu), "reset-cbar", s->gic_base,
                                &error_fatal);
    }
    qdev_realize(DEVICE(s->cpu), NULL, &error_fatal);

    memory_region_init_rom(&s->rom, NULL, "bcm-dongle.rom", s->rom_size,
                           &error_fatal);
    memory_region_add_subregion(sysmem, 0, &s->rom);
    memory_region_add_subregion(sysmem, s->ram_base, machine->ram);
    if (s->low_ram_size) {
        memory_region_init_ram(&s->low_ram, NULL, "bcm-dongle.low-ram",
                               s->low_ram_size, &error_fatal);
        memory_region_add_subregion_overlap(sysmem, 0, &s->low_ram, 1);
    }
    memory_region_init_io(&s->backplane, NULL, &backplane_ops, s,
                          "bcm-dongle.backplane", BACKPLANE_SIZE);
    memory_region_add_subregion_overlap(sysmem, BACKPLANE_BASE, &s->backplane,
                                        -1);
    if (s->gic_base) {
        dongle_gic(s);
    }

    bcm_board_link_connect(&s->link, s->socket, &dongle_link_ops, s,
                           &error_fatal);
    qemu_register_reset(dongle_reset, s);
}

static char *dongle_get_socket(Object *obj, Error **errp)
{
    return g_strdup(BCM_DONGLE_MACHINE(obj)->socket);
}

static void dongle_set_socket(Object *obj, const char *value, Error **errp)
{
    BcmDongleState *s = BCM_DONGLE_MACHINE(obj);

    g_free(s->socket);
    s->socket = g_strdup(value);
}

static bool dongle_get_thumb(Object *obj, Error **errp)
{
    return BCM_DONGLE_MACHINE(obj)->reset_thumb;
}

static void dongle_set_thumb(Object *obj, bool value, Error **errp)
{
    BCM_DONGLE_MACHINE(obj)->reset_thumb = value;
}

static void dongle_instance_init(Object *obj)
{
    BcmDongleState *s = BCM_DONGLE_MACHINE(obj);

    s->rom_size = 0xc8000;
    s->ram_base = 0x200000;
    s->reset_thumb = true;
    s->link.tick_us = 1000;
    s->link.sync_us = 1;
    object_property_add_uint64_ptr(obj, "rom-size", &s->rom_size,
                                   OBJ_PROP_FLAG_READWRITE);
    object_property_add_uint64_ptr(obj, "low-ram", &s->low_ram_size,
                                   OBJ_PROP_FLAG_READWRITE);
    object_property_add_uint64_ptr(obj, "ram-base", &s->ram_base,
                                   OBJ_PROP_FLAG_READWRITE);
    object_property_add_uint64_ptr(obj, "gic-base", &s->gic_base,
                                   OBJ_PROP_FLAG_READWRITE);
    object_property_add_uint32_ptr(obj, "tick-us", &s->link.tick_us,
                                   OBJ_PROP_FLAG_READWRITE);
    object_property_add_uint32_ptr(obj, "sync-us", &s->link.sync_us,
                                   OBJ_PROP_FLAG_READWRITE);
}

static void dongle_class_init(ObjectClass *oc, void *data)
{
    MachineClass *mc = MACHINE_CLASS(oc);

    mc->desc = "A FullMAC Broadcom chip's CPU, served by dongled.py";
    mc->init = dongle_init;
    mc->default_cpu_type = ARM_CPU_TYPE_NAME("cortex-a7");
    mc->default_ram_id = "bcm-dongle.ram";
    mc->default_ram_size = 0x400000;
    mc->max_cpus = 1;
    object_class_property_add_str(oc, "socket", dongle_get_socket,
                                  dongle_set_socket);
    object_class_property_add_bool(oc, "reset-thumb", dongle_get_thumb,
                                   dongle_set_thumb);
}

static const TypeInfo dongle_info = {
    .name = TYPE_BCM_DONGLE_MACHINE,
    .parent = TYPE_MACHINE,
    .instance_size = sizeof(BcmDongleState),
    .instance_init = dongle_instance_init,
    .class_init = dongle_class_init,
};

static void dongle_register_types(void)
{
    type_register_static(&dongle_info);
}

type_init(dongle_register_types)
