@ wfd.ko's exports for dhd, without the Runner: wfd's own init sets up
@ RDPA objects, which need rdpa.ko and the Runner, and BUG()s in bdmf
@ without them. wfd_bind and wfd_registerdevice fail (-1), so that dhd
@ forwards without WFD; wfd_unbind and wfd_unregisterdevice do nothing.
@
@ A module of the BCA 4.16 kernel (3.4.11-rt19, ARMv7, no MODVERSIONS):
@ struct module is 0x150 bytes, the name at 0xc, init at 0xbc, exit at
@ 0x148, as in the FASTGate's own modules.
@
@   arm-none-eabi-as -o wfd.o wfd-stub.S && arm-none-eabi-ld -r -o wfd.ko wfd.o

	.syntax unified
	.arm

	.text
	.align	2
	.global	wfd_bind, wfd_registerdevice, wfd_unbind, wfd_unregisterdevice
wfd_bind:
wfd_registerdevice:
	mvn	r0, #0
	bx	lr
wfd_unregisterdevice:
init_module:
	mov	r0, #0
wfd_unbind:
cleanup_module:
	bx	lr

	.macro	export sym
	.section __ksymtab_strings, "a"
.Lname_\sym:
	.asciz	"\sym"
	.section __ksymtab, "a"
	.align	2
	.word	\sym, .Lname_\sym
	.endm

@ in the order of their names: the kernel looks them up by bisection
	export	wfd_bind
	export	wfd_registerdevice
	export	wfd_unbind
	export	wfd_unregisterdevice

	.section .modinfo, "a"
	.asciz	"license=GPL"
	.asciz	"depends="
	.asciz	"vermagic=3.4.11-rt19 SMP preempt mod_unload ARMv7 "

	.section .gnu.linkonce.this_module, "aw"
	.align	2
	.global	__this_module
__this_module:
	.space	0xc
	.asciz	"wfd"
	.space	0xbc - (. - __this_module)
	.word	init_module
	.space	0x148 - (. - __this_module)
	.word	cleanup_module
	.space	0x150 - (. - __this_module)
