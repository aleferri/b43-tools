/*
 * init for the RAX50v2 on the bcm63178 QEMU board: the steps of the
 * mmio-cold-2g6 capture's "wlshim load", which with wlshim's up=1 are the
 * attach and the up: the modules in /modules (one .ko a line, with its
 * parameters after it), then SETTLE seconds (the kernel's command line,
 * default 5), "rax50v2-init: done" and power off.
 */
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/reboot.h>
#include <sys/syscall.h>
#include <unistd.h>

static void load(const char *path, const char *params)
{
	int fd = open(path, O_RDONLY | O_CLOEXEC);

	if (fd < 0 || syscall(SYS_finit_module, fd, params, 0))
		printf("rax50v2-init: %s: %s\n", path, strerror(errno));
	else
		printf("rax50v2-init: %s loaded\n", path);
	if (fd >= 0)
		close(fd);
}

int main(void)
{
	const char *settle = getenv("SETTLE");
	char line[512], *params;
	FILE *f;

	mount("devtmpfs", "/dev", "devtmpfs", 0, NULL);
	mount("proc", "/proc", "proc", 0, NULL);
	mount("sysfs", "/sys", "sysfs", 0, NULL);
	setvbuf(stdout, NULL, _IONBF, 0);

	f = fopen("/modules", "r");
	while (f && fgets(line, sizeof(line), f)) {
		line[strcspn(line, "\n")] = '\0';
		if (!line[0] || line[0] == '#')
			continue;
		params = strchr(line, ' ');
		if (params)
			*params++ = '\0';
		load(line, params ? params : "");
	}
	if (f)
		fclose(f);
	sleep(settle ? atoi(settle) : 5);
	printf("rax50v2-init: done\n");
	sync();
	reboot(RB_POWER_OFF);
	return 0;
}
