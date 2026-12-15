/*
 * rdpa_stub: the Runner side of the FASTGate dhd's offload, without the
 * Runner. dhd gets a CPU port and a dhd_helper object from rdpa.ko through
 * rdpa_gpl.ko's f_rdpa_* hooks; this module sets those hooks and registers
 * in bdmf a cpu and a dhd_helper type with the attributes of the FASTGate's
 * rdpa.ko, in its order (its descriptor tables, read as data). Attributes
 * keep what dhd writes, read it back and log it; the hooks log their
 * arguments and answer that there is nothing to do: no packets, no
 * completions.
 *
 * bdmf's structures come from its GPL headers (ASUS 63138 GPL, bdmf/impl1);
 * bdmf_type and bdmf_aggr_type end in the framework's own fields, which a
 * kernel's lock sizes, so they are padded.
 *
 * Copyright (C) 2026  b43-tools contributors
 *
 * This program is free software; you can redistribute it and/or modify
 * it under the terms of the GNU General Public License version 2
 * as published by the Free Software Foundation.
 */

#include <bdmf_dev.h>

/* The layout of the FASTGate rdpa.ko's descriptor tables. */
_Static_assert(sizeof(struct bdmf_attr) == 136, "struct bdmf_attr");
_Static_assert(__builtin_offsetof(struct bdmf_attr, read) == 72, "bdmf_attr.read");

#define RADIOS		3
#define INIT_CFG_SIZE	72
#define FLOW_RINGS	542
#define CPU_PORTS	8
#define CPU_QUEUES	14
#define RXQ_CFG_SIZE	32
#define CPU_INTS	8

int printk(const char *fmt, ...);
void *memset(void *s, int c, size_t n);
void *memcpy(void *d, const void *s, size_t n);

extern bdmf_type_handle (*f_rdpa_cpu_drv)(void);
extern int (*f_rdpa_cpu_get)(int index, bdmf_object_handle *pmo);
extern void *f_rdpa_cpu_int_clear;
extern void *f_rdpa_cpu_int_disable;
extern void *f_rdpa_cpu_int_enable;
extern void *f_rdpa_cpu_packet_get;
extern bdmf_type_handle (*f_rdpa_dhd_helper_drv)(void);
extern int (*f_rdpa_dhd_helper_get)(bdmf_number radio_idx, bdmf_object_handle *pmo);
extern void *f_rdpa_dhd_helper_complete_wakeup;
extern void *f_rdpa_dhd_helper_dhd_complete_message_get;
extern void *f_rdpa_dhd_helper_dhd_complete_ring_create;
extern void *f_rdpa_dhd_helper_dhd_complete_ring_destroy;
extern void *f_rdpa_dhd_helper_doorbell_interrupt_clear;
extern void *f_rdpa_dhd_helper_send_packet_to_dongle;
extern void *f_rdpa_dhd_helper_wakeup_information_get;

#define HOOK(name, ret)							\
static int name(long a, long b, long c, long d)				\
{									\
	printk("rdpa_stub: " #name "(%lx, %lx, %lx, %lx) = %d\n",	\
	       a, b, c, d, ret);					\
	return ret;							\
}

HOOK(cpu_int_clear, 0)
HOOK(cpu_int_disable, 0)
HOOK(cpu_int_enable, 0)
HOOK(cpu_packet_get, BDMF_ERR_NO_MORE)
HOOK(complete_wakeup, 0)
HOOK(dhd_complete_message_get, BDMF_ERR_NO_MORE)
HOOK(dhd_complete_ring_create, 0)
HOOK(dhd_complete_ring_destroy, 0)
HOOK(doorbell_interrupt_clear, 0)
HOOK(send_packet_to_dongle, BDMF_ERR_NOT_SUPPORTED)

/* rdpa_dhd_wakeup_info_t: radio_idx, then two register/value pairs that
 * nothing here will write. */
static int wakeup_information_get(uint32_t *info)
{
	printk("rdpa_stub: wakeup_information_get(radio %u)\n", info[0]);
	memset(info + 1, 0, 4 * sizeof(*info));
	return 0;
}

static void log_write(const char *type, uint32_t obj, struct bdmf_attr *ad,
		      bdmf_index index, const void *val, uint32_t size)
{
	const uint8_t *b = val;

	printk("rdpa_stub: %s %u %s[%ld] =", type, obj, ad->name, (long)index);
	for (uint32_t i = 0; i < size && i < 72; i += 4)
		printk(size - i >= 4 ? " %08x" : " %02x",
		       size - i >= 4 ? *(const uint32_t *)(b + i) : b[i]);
	printk("\n");
}

static int array_index(struct bdmf_attr *ad, bdmf_index index, long max)
{
	return ad->array_size && index >= 0 && index < max;
}

/* The CPU ports dhd asks for, by rdpa_cpu_port */

enum {
	C_INDEX, C_NUM_QUEUES, C_RXQ_CFG, C_RXQ_FLUSH, C_RXQ_STAT, C_METER_CFG,
	C_METER_STAT, C_REASON_CFG, C_REASON_STAT, C_REASON_STAT_EXTERNAL_CB,
	C_INT_CONNECT, C_INT_ENABLED, C_SEND_PACKET, C_READ_PACKET, C_TX_DUMP,
	C_TX_STAT,
};

struct cpu_port {
	bdmf_object_handle mo;
	uint32_t num_queues;
	uint8_t rxq_cfg[CPU_QUEUES][RXQ_CFG_SIZE];
	uint8_t int_enabled[CPU_INTS];
};

static struct cpu_port cpu_ports[CPU_PORTS];
static struct bdmf_attr cpu_attrs[];
static uint32_t cpu_creating = ~0u;

static struct cpu_port *cpu_port_of(struct bdmf_object *mo, uint32_t *port)
{
	for (uint32_t i = 0; i < CPU_PORTS; i++) {
		if (cpu_ports[i].mo == mo) {
			*port = i;
			return &cpu_ports[i];
		}
	}
	if (cpu_creating < CPU_PORTS) {
		*port = cpu_creating;
		cpu_ports[cpu_creating].mo = mo;
		return &cpu_ports[cpu_creating];
	}
	return NULL;
}

static int cpu_write(struct bdmf_object *mo, struct bdmf_attr *ad,
		     bdmf_index index, const void *val, uint32_t size)
{
	uint32_t port;
	struct cpu_port *c = cpu_port_of(mo, &port);

	if (!c)
		return BDMF_ERR_STATE;
	log_write("cpu", port, ad, index, val, size);
	switch (ad - cpu_attrs) {
	case C_NUM_QUEUES:
		c->num_queues = *(const uint32_t *)val;
		break;
	case C_RXQ_CFG:
		if (!array_index(ad, index, CPU_QUEUES))
			return BDMF_ERR_RANGE;
		memcpy(c->rxq_cfg[index], val, size < RXQ_CFG_SIZE ? size : RXQ_CFG_SIZE);
		break;
	case C_INT_ENABLED:
		if (!array_index(ad, index, CPU_INTS))
			return BDMF_ERR_RANGE;
		c->int_enabled[index] = *(const uint8_t *)val;
		break;
	}
	return 0;
}

static int cpu_read(struct bdmf_object *mo, struct bdmf_attr *ad,
		    bdmf_index index, void *val, uint32_t size)
{
	uint32_t port;
	struct cpu_port *c = cpu_port_of(mo, &port);

	if (!c)
		return BDMF_ERR_STATE;
	memset(val, 0, size);
	switch (ad - cpu_attrs) {
	case C_INDEX:
		*(uint32_t *)val = port;
		break;
	case C_NUM_QUEUES:
		*(uint32_t *)val = c->num_queues;
		break;
	case C_RXQ_CFG:
		if (!array_index(ad, index, CPU_QUEUES))
			return BDMF_ERR_RANGE;
		memcpy(val, c->rxq_cfg[index], size < RXQ_CFG_SIZE ? size : RXQ_CFG_SIZE);
		break;
	case C_INT_ENABLED:
		if (!array_index(ad, index, CPU_INTS))
			return BDMF_ERR_RANGE;
		*(uint8_t *)val = c->int_enabled[index];
		break;
	}
	printk("rdpa_stub: cpu %u %s[%ld] read\n", port, ad->name, (long)index);
	return size;
}

#define ATTR(_rd, _wr, _name, _type, _size, _array, _flags, ...)	\
	{ .name = _name, .help = _name, .type = _type, .size = _size,	\
	  .array_size = _array, .flags = _flags, .read = _rd,		\
	  .write = _wr, __VA_ARGS__ }

#define FIELD(_name, _type, _offset, _size)				\
	{ .name = _name, .help = _name, .type = _type,			\
	  .offset = _offset, .size = _size }

#define CPU(...)	ATTR(cpu_read, cpu_write, __VA_ARGS__)
#define ANY_INDEX	BDMF_ATTR_NO_RANGE_CHECK

static struct bdmf_attr rxq_cfg_fields[] = {
	FIELD("rx_isr", bdmf_attr_pointer, 0, 4),
	FIELD("ring_head", bdmf_attr_pointer, 4, 4),
	FIELD("size", bdmf_attr_number, 8, 4),
	FIELD("dump_data", bdmf_attr_boolean, 12, 1),
	FIELD("isr_priv", bdmf_attr_number, 16, 4),
	FIELD("rx_dump_data_cb", bdmf_attr_pointer, 24, 4),
	FIELD("rxq_stat", bdmf_attr_pointer, 28, 4),
	BDMF_ATTR_LAST
};

static union {
	struct bdmf_aggr_type t;
	char pad[512];
} rxq_cfg_type = { .t = {
	.name = "cpu_rxq_cfg",
	.struct_name = "rdpa_cpu_rxq_cfg_t",
	.help = "CPU receive configuration",
	.fields = rxq_cfg_fields,
	.size = RXQ_CFG_SIZE,
} };

static struct bdmf_attr cpu_attrs[] = {
	CPU("index", bdmf_attr_number, 4, 0, 0x101e),
	CPU("num_queues", bdmf_attr_number, 4, 0, 0x1006, .max_val = 7),
	CPU("rxq_cfg", bdmf_attr_aggregate, 0, CPU_QUEUES, 0x1005,
	    .ts.aggr_type_name = "cpu_rxq_cfg"),
	CPU("rxq_flush", bdmf_attr_boolean, 1, CPU_QUEUES, 0x1001),
	CPU("rxq_stat", bdmf_attr_buffer, 16, CPU_QUEUES, 0x42004),
	CPU("meter_cfg", bdmf_attr_buffer, 4, 32, 0x1005 | ANY_INDEX),
	CPU("meter_stat", bdmf_attr_number, 4, 32, 0x2004 | ANY_INDEX),
	CPU("reason_cfg", bdmf_attr_buffer, 16, 128, 0x1005 | ANY_INDEX),
	CPU("reason_stat", bdmf_attr_number, 4, 128, 0x2004 | ANY_INDEX),
	CPU("reason_stat_external_cb", bdmf_attr_pointer, 4, 0, 0x1005),
	CPU("int_connect", bdmf_attr_boolean, 1, 0, 0x41001),
	CPU("int_enabled", bdmf_attr_boolean, 1, CPU_INTS, 0x100005),
	CPU("send_packet", bdmf_attr_buffer, 256, 1, 0x100001 | ANY_INDEX),
	CPU("read_packet", bdmf_attr_number, 4, CPU_QUEUES, 0x100001),
	CPU("tx_dump", bdmf_attr_buffer, 1, 0, 0x100005),
	CPU("tx_stat", bdmf_attr_buffer, 20, 0, 0x100004),
	BDMF_ATTR_LAST
};

static void cpu_destroy(struct bdmf_object *mo)
{
	uint32_t port;
	struct cpu_port *c = cpu_port_of(mo, &port);

	if (c)
		memset(c, 0, sizeof(*c));
}

static union {
	struct bdmf_type t;
	char pad[1024];
} cpu_type = { .t = {
	.name = "cpu",
	.description = "CPU Interface",
	.max_objs = CPU_PORTS,
	.aattr = cpu_attrs,
	.destroy = cpu_destroy,
} };

static bdmf_type_handle cpu_drv(void)
{
	return &cpu_type.t;
}

static int cpu_get(int port, bdmf_object_handle *pmo)
{
	struct cpu_port *c;
	int rc = 0;

	if (port < 0 || port >= CPU_PORTS)
		return BDMF_ERR_RANGE;
	c = &cpu_ports[port];
	if (!c->mo) {
		struct {
			bdmf_mattr_t hdr;
			bdmf_mattr_entry_t entries[C_TX_STAT + 1];
		} m;
		bdmf_mattr_handle mattr = (bdmf_mattr_handle)bdmf_mattr_init(&m.hdr, &cpu_type.t);
		bdmf_object_handle mo;

		cpu_creating = port;
		rc = bdmf_attr_set_as_num(mattr, C_INDEX, port);
		rc = rc ? rc : bdmf_new_and_set(&cpu_type.t, NULL, mattr, &mo);
		cpu_creating = ~0u;
		if (!rc)
			c->mo = mo;
	}
	printk("rdpa_stub: cpu_get(%d) = %d\n", port, rc);
	if (rc)
		return rc;
	bdmf_get(c->mo);
	*pmo = c->mo;
	return 0;
}

/* The dhd_helper objects, one a radio */

enum {
	H_RADIO_IDX, H_INIT_CFG, H_FLUSH, H_FLOW_RING_ENABLE, H_RX_POST_INIT,
	H_SSID_TX_DROPPED, H_INT_CONNECT, H_TX_COMPLETE_SEND2HOST,
};

struct helper {
	bdmf_object_handle mo;
	uint32_t radio;
	uint8_t init_cfg[INIT_CFG_SIZE];
	uint8_t send2host;
	uint8_t ring_enable[FLOW_RINGS];
};

static struct helper helpers[RADIOS];
static struct bdmf_attr helper_attrs[];

static struct helper *helper_of(bdmf_object_handle mo)
{
	struct helper *free = NULL;

	for (int i = 0; i < RADIOS; i++) {
		if (helpers[i].mo == mo)
			return &helpers[i];
		if (!helpers[i].mo && !free)
			free = &helpers[i];
	}
	if (free)
		free->mo = mo;
	return free;
}

static int helper_write(struct bdmf_object *mo, struct bdmf_attr *ad,
			bdmf_index index, const void *val, uint32_t size)
{
	struct helper *h = helper_of(mo);

	if (!h)
		return BDMF_ERR_TOO_MANY;
	switch (ad - helper_attrs) {
	case H_RADIO_IDX:
		h->radio = *(const uint32_t *)val;
		break;
	case H_INIT_CFG:
		memcpy(h->init_cfg, val, size < INIT_CFG_SIZE ? size : INIT_CFG_SIZE);
		break;
	case H_FLOW_RING_ENABLE:
		if (!array_index(ad, index, FLOW_RINGS))
			return BDMF_ERR_RANGE;
		h->ring_enable[index] = *(const uint8_t *)val;
		break;
	case H_TX_COMPLETE_SEND2HOST:
		h->send2host = *(const uint8_t *)val;
		break;
	}
	log_write("dhd_helper", h->radio, ad, index, val, size);
	return 0;
}

static int helper_read(struct bdmf_object *mo, struct bdmf_attr *ad,
		       bdmf_index index, void *val, uint32_t size)
{
	struct helper *h = helper_of(mo);

	if (!h)
		return BDMF_ERR_TOO_MANY;
	memset(val, 0, size);
	switch (ad - helper_attrs) {
	case H_RADIO_IDX:
		*(uint32_t *)val = h->radio;
		break;
	case H_INIT_CFG:
		memcpy(val, h->init_cfg, size < INIT_CFG_SIZE ? size : INIT_CFG_SIZE);
		break;
	case H_FLOW_RING_ENABLE:
		if (!array_index(ad, index, FLOW_RINGS))
			return BDMF_ERR_RANGE;
		*(uint8_t *)val = h->ring_enable[index];
		break;
	case H_TX_COMPLETE_SEND2HOST:
		*(uint8_t *)val = h->send2host;
		break;
	}
	printk("rdpa_stub: dhd_helper %u %s[%ld] read\n", h->radio, ad->name, (long)index);
	return size;
}

#define HELPER(...)	ATTR(helper_read, helper_write, __VA_ARGS__)

static struct bdmf_attr init_cfg_fields[] = {
	FIELD("rx_post_flow_ring_base_addr", bdmf_attr_pointer, 0, 4),
	FIELD("tx_post_flow_ring_base_addr", bdmf_attr_pointer, 4, 4),
	FIELD("rx_complete_flow_ring_base_addr", bdmf_attr_pointer, 8, 4),
	FIELD("tx_complete_flow_ring_base_addr", bdmf_attr_pointer, 12, 4),
	FIELD("r2d_wr_arr_base_addr", bdmf_attr_pointer, 16, 4),
	FIELD("d2r_rd_arr_base_addr", bdmf_attr_pointer, 20, 4),
	FIELD("r2d_rd_arr_base_addr", bdmf_attr_pointer, 24, 4),
	FIELD("d2r_wr_arr_base_addr", bdmf_attr_pointer, 28, 4),
	FIELD("tx_post_mgmt_arr_base_addr", bdmf_attr_pointer, 48, 4),
	FIELD("doorbell_isr", bdmf_attr_pointer, 56, 4),
	FIELD("doorbell_ctx", bdmf_attr_pointer, 60, 4),
	FIELD("dongle_wakeup_register", bdmf_attr_number, 64, 4),
	FIELD("add_llcsnap_header", bdmf_attr_number, 68, 1),
	BDMF_ATTR_LAST
};

static union {
	struct bdmf_aggr_type t;
	char pad[512];
} init_cfg_type = { .t = {
	.name = "dhd_init_config",
	.struct_name = "rdpa_dhd_init_cfg_t",
	.help = "Initial DHD Configuration",
	.fields = init_cfg_fields,
	.size = INIT_CFG_SIZE,
} };

static struct bdmf_attr helper_attrs[] = {
	HELPER("radio_idx", bdmf_attr_number, 4, 0, 0x1016),
	HELPER("init_cfg", bdmf_attr_aggregate, 0, 0, 0x100e,
	       .ts.aggr_type_name = "dhd_init_config"),
	HELPER("flush", bdmf_attr_number, 4, 0, 0x41001),
	HELPER("flow_ring_enable", bdmf_attr_boolean, 1, FLOW_RINGS, 0x41005),
	HELPER("rx_post_init", bdmf_attr_boolean, 1, 0, 0x201001),
	HELPER("ssid_tx_dropped_packets", bdmf_attr_number, 4, 16, 0x42004),
	HELPER("int_connect", bdmf_attr_boolean, 1, 0, 0x41001),
	HELPER("tx_complete_send2host", bdmf_attr_boolean, 1, 0, 0x1005),
	BDMF_ATTR_LAST
};

static void helper_destroy(struct bdmf_object *mo)
{
	struct helper *h = helper_of(mo);

	printk("rdpa_stub: dhd_helper %u destroyed\n", h->radio);
	memset(h, 0, sizeof(*h));
}

static int helper_post_init(struct bdmf_object *mo)
{
	struct helper *h = helper_of(mo);

	printk("rdpa_stub: dhd_helper %u created\n", h ? h->radio : ~0u);
	return h ? 0 : BDMF_ERR_TOO_MANY;
}

static union {
	struct bdmf_type t;
	char pad[1024];
} helper_type = { .t = {
	.name = "dhd_helper",
	.description = "DHD Helper channel bundle",
	.max_objs = RADIOS,
	.aattr = helper_attrs,
	.post_init = helper_post_init,
	.destroy = helper_destroy,
} };

static bdmf_type_handle helper_drv(void)
{
	return &helper_type.t;
}

static int helper_get(bdmf_number radio, bdmf_object_handle *pmo)
{
	for (int i = 0; i < RADIOS; i++) {
		if (helpers[i].mo && helpers[i].radio == radio) {
			bdmf_get(helpers[i].mo);
			*pmo = helpers[i].mo;
			return 0;
		}
	}
	return BDMF_ERR_NOENT;
}

/* The hooks, set while the types are registered */

struct hook {
	void **ptr;
	void *fn;
};

static const struct hook hooks[] = {
	{ (void **)&f_rdpa_cpu_drv, cpu_drv },
	{ (void **)&f_rdpa_cpu_get, cpu_get },
	{ &f_rdpa_cpu_int_clear, cpu_int_clear },
	{ &f_rdpa_cpu_int_disable, cpu_int_disable },
	{ &f_rdpa_cpu_int_enable, cpu_int_enable },
	{ &f_rdpa_cpu_packet_get, cpu_packet_get },
	{ (void **)&f_rdpa_dhd_helper_drv, helper_drv },
	{ (void **)&f_rdpa_dhd_helper_get, helper_get },
	{ &f_rdpa_dhd_helper_complete_wakeup, complete_wakeup },
	{ &f_rdpa_dhd_helper_dhd_complete_message_get, dhd_complete_message_get },
	{ &f_rdpa_dhd_helper_dhd_complete_ring_create, dhd_complete_ring_create },
	{ &f_rdpa_dhd_helper_dhd_complete_ring_destroy, dhd_complete_ring_destroy },
	{ &f_rdpa_dhd_helper_doorbell_interrupt_clear, doorbell_interrupt_clear },
	{ &f_rdpa_dhd_helper_send_packet_to_dongle, send_packet_to_dongle },
	{ &f_rdpa_dhd_helper_wakeup_information_get, wakeup_information_get },
};

#define NHOOKS	(sizeof(hooks) / sizeof(hooks[0]))

static struct bdmf_aggr_type *const aggrs[] = { &rxq_cfg_type.t, &init_cfg_type.t };
static struct bdmf_type *const types[] = { &cpu_type.t, &helper_type.t };

static void rdpa_stub_exit(void)
{
	for (unsigned i = 0; i < NHOOKS; i++)
		*hooks[i].ptr = NULL;
	for (int i = 0; i < CPU_PORTS; i++)
		if (cpu_ports[i].mo)
			bdmf_destroy(cpu_ports[i].mo);
	for (unsigned i = 0; i < 2; i++) {
		bdmf_type_unregister(types[i]);
		bdmf_attr_aggregate_type_unregister(aggrs[i]);
	}
}

static int rdpa_stub_init(void)
{
	int rc = 0;

	for (unsigned i = 0; i < 2 && !rc; i++)
		rc = bdmf_attr_aggregate_type_register(aggrs[i]);
	for (unsigned i = 0; i < 2 && !rc; i++)
		rc = bdmf_type_register(types[i]);
	if (rc) {
		printk("rdpa_stub: bdmf registration failed, %d\n", rc);
		rdpa_stub_exit();
		return rc;
	}
	for (unsigned i = 0; i < NHOOKS; i++)
		*hooks[i].ptr = hooks[i].fn;
	printk("rdpa_stub: cpu and dhd_helper registered\n");
	return 0;
}

/* struct module of the BCA 4.16 kernel (3.4.11-rt19, ARMv7, no MODVERSIONS):
 * 0x150 bytes, the name at 0xc, init at 0xbc, exit at 0x148. */
struct this_module {
	char head[0xc];
	char name[0xbc - 0xc];
	int (*init)(void);
	char middle[0x148 - 0xc0];
	void (*exit)(void);
	char tail[0x150 - 0x14c];
};

__attribute__((section(".gnu.linkonce.this_module"), used))
struct this_module __this_module = {
	.name = "rdpa_stub",
	.init = rdpa_stub_init,
	.exit = rdpa_stub_exit,
};

__attribute__((section(".modinfo"), used, aligned(1)))
static const char modinfo[] =
	"license=GPL\0"
	"depends=bdmf,rdpa_gpl\0"
	"vermagic=3.4.11-rt19 SMP preempt mod_unload ARMv7 ";
