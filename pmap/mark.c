/*
 * mark N: read BAR0 0x3f00 + 4 * N of the PCI device whose resource0 is
 * given, as init.c marks its steps on the Northstar board: a board started
 * with boardd.py --station N starts its station on it.
 */
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/mman.h>

int main(int argc, char **argv)
{
	volatile unsigned int *bar;
	int fd;

	if (argc != 3) {
		fprintf(stderr, "usage: mark RESOURCE0 N\n");
		return 2;
	}
	fd = open(argv[1], O_RDWR | O_SYNC);
	if (fd < 0) {
		perror(argv[1]);
		return 1;
	}
	bar = mmap(0, 0x4000, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
	if (bar == MAP_FAILED) {
		perror("mmap");
		return 1;
	}
	printf("mark %s: %08x\n", argv[2], bar[(0x3f00 + 4 * atoi(argv[2])) / 4]);
	return 0;
}
