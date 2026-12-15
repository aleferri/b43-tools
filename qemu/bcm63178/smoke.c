/* Bare-metal smoke test of the bcm63178 machine's WLAN window: the first
 * reads wl makes, through boardd.py's replay, printed on UART0. */
#include <stdint.h>

#define UART0  0xff812000u
#define WLAN   0x84000000u
#define D11    (WLAN + 0x1000u)

static inline uint32_t rd32(uint32_t a) { return *(volatile uint32_t *)a; }
static inline uint16_t rd16(uint32_t a) { return *(volatile uint16_t *)a; }
static inline void wr16(uint32_t a, uint16_t v) { *(volatile uint16_t *)a = v; }
static inline void wr32(uint32_t a, uint32_t v) { *(volatile uint32_t *)a = v; }

static void putc_(char c) { wr32(UART0, c); }
static void puts_(const char *s) { while (*s) putc_(*s++); }
static void hex(uint32_t v, int digits)
{
	while (digits--)
		putc_("0123456789abcdef"[(v >> (4 * digits)) & 0xf]);
}
static void show(const char *name, uint32_t v, int digits)
{
	puts_(name); puts_(" 0x"); hex(v, digits); putc_('\n');
}

void main(void)
{
	uint32_t erom;
	int i;

	wr32(UART0 + 0x30, 0x301);
	show("chipid", rd32(WLAN), 8);
	erom = rd32(WLAN + 0xfc);
	show("eromptr", erom, 8);
	for (i = 0; i < 4; i++)
		show("erom", rd32(erom + 4 * i), 8);
	show("phyver", rd16(D11 + 0x3e0), 4);
	wr16(D11 + 0x3d8, 0x0000);
	show("radio rev", rd16(D11 + 0x3da), 4);
	wr16(D11 + 0x3d8, 0x0001);
	show("radio id", rd16(D11 + 0x3da), 4);
	puts_("smoke: done\n");
}

void _start(void) __attribute__((naked, section(".text.start")));
void _start(void)
{
	__asm__ volatile(
		"ldr sp, =0x00800000\n"
		"bl main\n"
		"ldr r0, =0x84000008\n"	/* PSCI SYSTEM_OFF */
		"smc #0\n"
		"1: b 1b\n");
}
