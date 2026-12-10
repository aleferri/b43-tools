/* wlioc IFNAME CMD VALUE: wl's private ioctl CMD set to the 32-bit VALUE. */
#include <net/if.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <unistd.h>
#include <linux/sockios.h>

struct wl_ioctl {
	unsigned int cmd;
	void *buf;
	unsigned int len;
	uint8_t set;
	unsigned int used;
	unsigned int needed;
};

int main(int argc, char **argv)
{
	uint32_t val;
	struct wl_ioctl io;
	struct ifreq ifr;
	int fd;

	if (argc != 4)
		return 2;
	val = strtoul(argv[3], NULL, 0);
	memset(&io, 0, sizeof(io));
	io.cmd = strtoul(argv[2], NULL, 0);
	io.buf = &val;
	io.len = sizeof(val);
	io.set = 1;
	memset(&ifr, 0, sizeof(ifr));
	strncpy(ifr.ifr_name, argv[1], IFNAMSIZ - 1);
	ifr.ifr_data = (void *)&io;
	fd = socket(AF_INET, SOCK_DGRAM, 0);
	if (fd < 0 || ioctl(fd, SIOCDEVPRIVATE, &ifr) < 0) {
		perror("wlioc");
		return 1;
	}
	printf("wlioc %s %u %u ok\n", argv[1], io.cmd, val);
	return 0;
}
