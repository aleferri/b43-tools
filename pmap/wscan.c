/*
 * wscan IFNAME: asks the interface for a scan (wireless extensions'
 * SIOCSIWSCAN, which cfg80211 serves for wl), for a guest without iw.
 */
#include <linux/wireless.h>
#include <stdio.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <unistd.h>

int main(int argc, char **argv)
{
	struct iwreq req;
	int fd;

	if (argc != 2) {
		fprintf(stderr, "usage: wscan IFNAME\n");
		return 2;
	}
	fd = socket(AF_INET, SOCK_DGRAM, 0);
	if (fd < 0) {
		perror("wscan: socket");
		return 1;
	}
	memset(&req, 0, sizeof(req));
	strncpy(req.ifr_name, argv[1], IFNAMSIZ - 1);
	if (ioctl(fd, SIOCSIWSCAN, &req) < 0) {
		perror("wscan: SIOCSIWSCAN");
		return 1;
	}
	close(fd);
	return 0;
}
