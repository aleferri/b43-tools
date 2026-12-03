/*
 * init for the BCM4708 QEMU board: load wl, bring its interface up, show
 * what the kernel saw, then stay.
 */
#include <errno.h>
#include <fcntl.h>
#include <net/if.h>
#include <stdio.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mount.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <unistd.h>

static void cat(const char *path)
{
	char buf[4096];
	ssize_t n;
	int fd = open(path, O_RDONLY);

	printf("==== %s\n", path);
	if (fd < 0) {
		printf("open: %s\n", strerror(errno));
		return;
	}
	while ((n = read(fd, buf, sizeof(buf))) > 0)
		fwrite(buf, 1, n, stdout);
	close(fd);
	fflush(stdout);
}

static int insmod(const char *path, const char *args)
{
	int fd = open(path, O_RDONLY);
	int ret;

	if (fd < 0) {
		printf("insmod %s: %s\n", path, strerror(errno));
		return -1;
	}
	ret = syscall(SYS_finit_module, fd, args, 0);
	printf("insmod %s: %s\n", path, ret ? strerror(errno) : "ok");
	close(fd);
	return ret;
}

static void ifup(const char *name)
{
	struct ifreq ifr;
	int s = socket(AF_INET, SOCK_DGRAM, 0);

	memset(&ifr, 0, sizeof(ifr));
	strncpy(ifr.ifr_name, name, IFNAMSIZ - 1);
	if (ioctl(s, SIOCGIFFLAGS, &ifr) < 0) {
		printf("%s: %s\n", name, strerror(errno));
		close(s);
		return;
	}
	ifr.ifr_flags |= IFF_UP;
	printf("%s up: %s\n", name,
	       ioctl(s, SIOCSIFFLAGS, &ifr) < 0 ? strerror(errno) : "ok");
	close(s);
}

int main(void)
{
	mkdir("/proc", 0555);
	mkdir("/sys", 0555);
	mount("proc", "/proc", "proc", 0, NULL);
	mount("sysfs", "/sys", "sysfs", 0, NULL);
	setvbuf(stdout, NULL, _IOLBF, 0);

	cat("/proc/bus/pci/devices");
	insmod("/wl.ko", "");
	cat("/proc/net/dev");
	ifup("eth0");
	sleep(5);
	cat("/proc/interrupts");
	printf("init: done\n");
	for (;;)
		pause();
}
