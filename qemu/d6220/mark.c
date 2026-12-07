/*
 * mark N: reads BAR0 0x3f00 + 4 * N of the board at 0000:02:00.0
 * (ChipCommon's ID space), which marks step N in its access log as
 * northstar/init.c's marks do, and starts boardd's --station N. For the
 * D6220's shell (rc.ap): MIPS32 R1 for the BMIPS4350, no C library, N
 * from 0 to 9.
 *
 *   mips-linux-gnu-gcc -march=mips32 -mno-abicalls -fno-pic -static -nostdlib \
 *     -Os -o mark mark.c
 */
#define SYS_exit	4001
#define SYS_open	4005
#define SYS_mmap2	4210
#define O_RDWR		2
#define O_SYNC		0x4010
#define PROT_RW		3
#define MAP_SHARED	1
#define MARK_BASE	0x3f00

static long sys(long n, long a, long b, long c, long d, long e, long f)
{
	register long v0 asm("$2") = n;
	register long a0 asm("$4") = a, a1 asm("$5") = b;
	register long a2 asm("$6") = c, a3 asm("$7") = d;

	asm volatile("addiu $sp, $sp, -32\n\t"
		     "sw %6, 16($sp)\n\t"
		     "sw %7, 20($sp)\n\t"
		     "syscall\n\t"
		     "addiu $sp, $sp, 32"
		     : "+r"(v0), "+r"(a3)
		     : "r"(a0), "r"(a1), "r"(a2), "r"(v0), "r"(e), "r"(f)
		     : "$1", "$3", "$8", "$9", "$10", "$11", "$12", "$13",
		       "$14", "$15", "$24", "$25", "hi", "lo", "memory");
	return a3 ? -v0 : v0;
}

/* The entry: argc and argv on the stack, to mark() in a0 */
asm(".globl __start\n"
    "__start:\n\t"
    "move $4, $sp\n\t"
    "addiu $sp, $sp, -32\n\t"
    "jal mark\n\t"
    "nop");

void mark(long *sp)
{
	char **argv = (char **)(sp + 1);
	volatile unsigned int *bar0;
	long fd;

	if (*sp != 2 || argv[1][0] < '0' || argv[1][0] > '9' || argv[1][1])
		sys(SYS_exit, 2, 0, 0, 0, 0, 0);
	fd = sys(SYS_open, (long)"/sys/bus/pci/devices/0000:02:00.0/resource0",
		 O_RDWR | O_SYNC, 0, 0, 0, 0);
	if (fd < 0)
		sys(SYS_exit, 1, 0, 0, 0, 0, 0);
	bar0 = (volatile unsigned int *)sys(SYS_mmap2, 0, 0x4000, PROT_RW,
					    MAP_SHARED, fd, 0);
	if ((unsigned long)bar0 >= -4095UL)
		sys(SYS_exit, 1, 0, 0, 0, 0, 0);
	(void)bar0[(MARK_BASE + 4 * (argv[1][0] - '0')) / 4];
	sys(SYS_exit, 0, 0, 0, 0, 0, 0);
}
