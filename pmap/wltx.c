/*
 * wltx IFNAME DST COUNT LEN [PRIO]: COUNT UDP datagrams of LEN bytes to the
 * IPv4 address DST, port 9, queued at once with the socket priority PRIO
 * (0..7, mac80211's and wl's user priority), then a second for them to go out.
 */
#include <arpa/inet.h>
#include <netinet/in.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

int main(int argc, char **argv)
{
	static char payload[1472];
	struct sockaddr_in to = { .sin_family = AF_INET, .sin_port = htons(9) };
	int fd, i, n, len, prio = 0, sndbuf = 16 << 20;

	if ((argc != 5 && argc != 6) || inet_pton(AF_INET, argv[2], &to.sin_addr) != 1) {
		fprintf(stderr, "usage: wltx IFNAME DST COUNT LEN [PRIO]\n");
		return 2;
	}
	n = atoi(argv[3]);
	len = atoi(argv[4]);
	if (argc == 6)
		prio = atoi(argv[5]);
	if (len < 1 || len > (int)sizeof(payload))
		len = sizeof(payload);
	fd = socket(AF_INET, SOCK_DGRAM, 0);
	if (fd < 0 || setsockopt(fd, SOL_SOCKET, SO_SNDBUFFORCE, &sndbuf,
				 sizeof(sndbuf)) < 0 ||
	    setsockopt(fd, SOL_SOCKET, SO_BINDTODEVICE, argv[1],
		       strlen(argv[1]) + 1) < 0 ||
	    setsockopt(fd, SOL_SOCKET, SO_PRIORITY, &prio, sizeof(prio)) < 0) {
		perror("wltx");
		return 1;
	}
	for (i = 0; i < n; i++) {
		memset(payload, i, len);
		if (sendto(fd, payload, len, 0, (struct sockaddr *)&to, sizeof(to)) < 0) {
			perror("wltx");
			return 1;
		}
	}
	sleep(1);
	printf("wltx: %d datagrams of %d bytes to %s\n", n, len, argv[2]);
	return 0;
}
