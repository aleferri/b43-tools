ENTRY(_start)
SECTIONS { . = 0x00010000; .text : { *(.text.start) *(.text*) *(.rodata*) } .data : { *(.data*) *(.bss*) } }
