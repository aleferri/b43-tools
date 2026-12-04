/*
 * wlvar IFNAME NAME VALUE: sets wl's integer iovar NAME (WLC_SET_VAR on
 * wl's private ioctl), mpc 0 to keep the core up without an association.
 */
#include <net/if.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <unistd.h>
#include <linux/sockios.h>

#define WLC_SET_VAR	263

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
	char buf[64];
	struct wl_ioctl io = { .cmd = WLC_SET_VAR, .buf = buf, .set = 1 };
	struct ifreq ifr;
	uint32_t val;
	size_t n;
	int fd;

	if (argc != 4 || (n = strlen(argv[2]) + 1) + sizeof(val) > sizeof(buf)) {
		fprintf(stderr, "usage: wlvar IFNAME NAME VALUE\n");
		return 2;
	}
	val = strtoul(argv[3], NULL, 0);
	memcpy(buf, argv[2], n);
	memcpy(buf + n, &val, sizeof(val));
	io.len = n + sizeof(val);
	memset(&ifr, 0, sizeof(ifr));
	strncpy(ifr.ifr_name, argv[1], IFNAMSIZ - 1);
	ifr.ifr_data = (void *)&io;
	fd = socket(AF_INET, SOCK_DGRAM, 0);
	if (fd < 0 || ioctl(fd, SIOCDEVPRIVATE, &ifr) < 0) {
		perror("wlvar");
		return 1;
	}
	close(fd);
	return 0;
}
