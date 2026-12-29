/*
 * wljoin IFNAME SSID: has wl join SSID (WLC_SET_SSID on wl's private
 * ioctl), an open network, and waits up to 30 s for the association.
 */
#include <net/if.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <unistd.h>
#include <linux/sockios.h>

#define WLC_GET_BSSID	23
#define WLC_SET_SSID	26

struct wl_ioctl {
	unsigned int cmd;
	void *buf;
	unsigned int len;
	uint8_t set;
	unsigned int used;
	unsigned int needed;
};

struct wlc_ssid {
	uint32_t len;
	unsigned char ssid[32];
};

/* WLC_GET_BSSID fails until wl is associated. */
static int associated(int fd, struct ifreq *ifr)
{
	unsigned char bssid[6];
	struct wl_ioctl io = { .cmd = WLC_GET_BSSID, .buf = bssid,
			       .len = sizeof(bssid) };

	ifr->ifr_data = (void *)&io;
	return ioctl(fd, SIOCDEVPRIVATE, ifr) == 0;
}

int main(int argc, char **argv)
{
	struct wlc_ssid ssid = { 0 };
	struct wl_ioctl io = { .cmd = WLC_SET_SSID, .buf = &ssid,
			       .len = sizeof(ssid), .set = 1 };
	struct ifreq ifr;
	int fd, i;

	if (argc != 3 || strlen(argv[2]) > sizeof(ssid.ssid)) {
		fprintf(stderr, "usage: wljoin IFNAME SSID\n");
		return 2;
	}
	ssid.len = strlen(argv[2]);
	memcpy(ssid.ssid, argv[2], ssid.len);
	memset(&ifr, 0, sizeof(ifr));
	strncpy(ifr.ifr_name, argv[1], IFNAMSIZ - 1);
	ifr.ifr_data = (void *)&io;
	fd = socket(AF_INET, SOCK_DGRAM, 0);
	if (fd < 0 || ioctl(fd, SIOCDEVPRIVATE, &ifr) < 0) {
		perror("wljoin");
		return 1;
	}
	for (i = 0; i < 300; i++) {
		if (associated(fd, &ifr)) {
			printf("wljoin: %s joined %s\n", argv[1], argv[2]);
			return 0;
		}
		usleep(100000);
	}
	printf("wljoin: %s did not join %s\n", argv[1], argv[2]);
	return 1;
}
