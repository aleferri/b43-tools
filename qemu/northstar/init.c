/*
 * init for the BCM4708 QEMU board: the steps of the R6400 captures
 * (cold-attach.sh) on wl's ioctls: insmod wl.ko, ap 1, bw_cap 2g 3 for a
 * 40 MHz chanspec, chanspec, up, ssid, bss up, then 10 s of beaconing.
 *
 * The chanspec is the nvram's qemu_chanspec, as wl takes it (6, 6l, 11u;
 * channels above 14 on 5 GHz, which needs run.sh's DEVID=0x4331; 36/80 to
 * 48/80, an 80 MHz block on 5 GHz by its primary 20 MHz channel, 36/80 is
 * 0xe02a), 6 without it. bw_cap is 3 (20/40) for a 40 MHz chanspec and 7
 * (20/40/80) for an 80 MHz one, on the chanspec's band. Ten seconds after
 * up it prints the chanspec wl is on. qemu_iovars, name:value pairs separated by commas, sets those integer
 * iovars before up (pktc:0 for a guest without the router's bridge). Before each step after insmod, once wl has enabled the device, init
 * reads BAR0 0x3f00 + 4 * N (ChipCommon's ID space), which marks step N in
 * the board's access log:
 *   1 ap, 2 bw_cap, 3 chanspec, 4 up, 5 ssid, 6 bss up, 7 beaconing, 8 done.
 */
#include <errno.h>
#include <fcntl.h>
#include <net/if.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/mount.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/sysmacros.h>
#include <unistd.h>
#include <linux/sockios.h>

#define BAR0		"/sys/bus/pci/devices/0001:01:00.0/resource0"
#define MARK_BASE	0x3f00
#define IFNAME		"eth0"

#define WLC_UP		2
#define WLC_SET_SSID	26
#define WLC_SET_AP	118
#define WLC_GET_VAR	262
#define WLC_SET_VAR	263
#define WLC_BAND_5G	1
#define WLC_BAND_2G	2
#define WL_CHANSPEC_BAND_5G	0xc000
#define WL_CHANSPEC_BW_20	0x1000
#define WL_CHANSPEC_BW_40	0x1800
#define WL_CHANSPEC_BW_80	0x2000
#define WL_CHANSPEC_CTL_SB_U	0x0100
#define WL_CHANSPEC_CTL_SB_SHIFT	8

enum { M_AP = 1, M_BWCAP, M_CHANSPEC, M_UP, M_SSID, M_BSS, M_BEACON,
       M_DONE };

struct wl_ioctl {
	unsigned int cmd;
	void *buf;
	unsigned int len;
	uint8_t set;
	unsigned int used;
	unsigned int needed;
};

static volatile uint32_t *bar0;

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

static void mark(int step)
{
	if (bar0)
		(void)bar0[(MARK_BASE + 4 * step) / 4];
}

static void map_bar0(void)
{
	int fd = open(BAR0, O_RDWR | O_SYNC);
	void *p;

	if (fd < 0) {
		printf("%s: %s\n", BAR0, strerror(errno));
		return;
	}
	p = mmap(NULL, 0x4000, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
	if (p == MAP_FAILED)
		printf("mmap BAR0: %s\n", strerror(errno));
	else
		bar0 = p;
	close(fd);
}

static int insmod(const char *path)
{
	int fd = open(path, O_RDONLY);
	int ret;

	if (fd < 0) {
		printf("insmod %s: %s\n", path, strerror(errno));
		return -1;
	}
	ret = syscall(SYS_finit_module, fd, "", 0);
	printf("insmod %s: %s\n", path, ret ? strerror(errno) : "ok");
	close(fd);
	return ret;
}

static int wl_io(const char *what, unsigned int cmd, void *buf, unsigned int len,
		 int set)
{
	struct wl_ioctl io = { .cmd = cmd, .buf = buf, .len = len, .set = set };
	struct ifreq ifr;
	int s = socket(AF_INET, SOCK_DGRAM, 0);
	int ret;

	memset(&ifr, 0, sizeof(ifr));
	strncpy(ifr.ifr_name, IFNAME, IFNAMSIZ - 1);
	ifr.ifr_data = (void *)&io;
	ret = ioctl(s, SIOCDEVPRIVATE, &ifr);
	printf("wl %s: %s\n", what, ret < 0 ? strerror(errno) : "ok");
	close(s);
	return ret;
}

static int wl(const char *what, unsigned int cmd, void *buf, unsigned int len)
{
	return wl_io(what, cmd, buf, len, 1);
}

/* An integer iovar as wl has it, printed */
static void wl_get_int(const char *name)
{
	union { char buf[64]; uint32_t val; } u;

	memset(&u, 0, sizeof(u));
	strncpy(u.buf, name, sizeof(u.buf) - 1);
	if (!wl_io(name, WLC_GET_VAR, u.buf, sizeof(u.buf), 0))
		printf("%s %#x\n", name, u.val);
}

static int wl_var(const char *name, const void *val, unsigned int len)
{
	char buf[64];
	unsigned int n = strlen(name) + 1;

	memcpy(buf, name, n);
	memcpy(buf + n, val, len);
	return wl(name, WLC_SET_VAR, buf, n + len);
}

static int wl_int(const char *what, unsigned int cmd, uint32_t val)
{
	return wl(what, cmd, &val, sizeof(val));
}

/* A variable of the nvram, from the nvram driver's dump of every variable */
static const char *nvram_get(const char *key)
{
	static char all[0x10000];
	static int read_once;
	char line[64];
	const char *p;
	size_t n = strlen(key);

	if (!read_once) {
		FILE *f = fopen("/proc/devices", "r");
		int major = -1, fd;

		read_once = 1;
		while (f && fgets(line, sizeof(line), f))
			if (strstr(line, " nvram"))
				major = atoi(line);
		if (f)
			fclose(f);
		if (major < 0 || mknod("/dev/nvram", S_IFCHR | 0600, makedev(major, 0)))
			return NULL;
		fd = open("/dev/nvram", O_RDONLY);
		if (fd < 0)
			return NULL;
		if (read(fd, all, sizeof(all) - 1) <= 0)
			all[0] = '\0';
		close(fd);
	}
	for (p = all; *p; p += strlen(p) + 1)
		if (!strncmp(p, key, n) && p[n] == '=')
			return p + n + 1;
	return NULL;
}

/* qemu_iovars: name:value,... integer iovars, set before up */
static void wl_iovars(const char *list)
{
	char buf[256], *tok, *save, *colon;
	uint32_t val;

	snprintf(buf, sizeof(buf), "%s", list);
	for (tok = strtok_r(buf, ",", &save); tok; tok = strtok_r(NULL, ",", &save)) {
		colon = strchr(tok, ':');
		if (!colon)
			continue;
		*colon = '\0';
		val = strtoul(colon + 1, NULL, 0);
		wl_var(tok, &val, sizeof(val));
	}
}

/* The chanspec and its bandwidth in MHz */
static uint32_t chanspec(const char *s, int *bw)
{
	char *end;
	unsigned int ch = strtoul(s, &end, 10), first;
	uint32_t band = ch > 14 ? WL_CHANSPEC_BAND_5G : 0;

	*bw = 20;
	if (!strcmp(end, "/80")) {
		/* the 80 MHz blocks: 36-48, 52-64, 100-112, ..., 149-161 */
		first = ch >= 149 ? 149 + (ch - 149) / 16 * 16 : 36 + (ch - 36) / 16 * 16;
		*bw = 80;
		return band | WL_CHANSPEC_BW_80 |
		       (ch - first) / 4 << WL_CHANSPEC_CTL_SB_SHIFT | (first + 6);
	}
	if (*end == 'l' || *end == 'u')
		*bw = 40;
	if (*end == 'l')
		return band | WL_CHANSPEC_BW_40 | (ch + 2);
	if (*end == 'u')
		return band | WL_CHANSPEC_BW_40 | WL_CHANSPEC_CTL_SB_U | (ch - 2);
	return band | WL_CHANSPEC_BW_20 | ch;
}

int main(void)
{
	const char *cs, *iovars;
	uint32_t spec, bwcap[2] = { WLC_BAND_2G, 3 }, bss[2] = { 0, 1 };
	struct { uint32_t len; char ssid[32]; } ssid = { 7, "b43test" };
	int bw;

	mkdir("/proc", 0555);
	mkdir("/sys", 0555);
	mkdir("/dev", 0755);
	mount("proc", "/proc", "proc", 0, NULL);
	mount("sysfs", "/sys", "sysfs", 0, NULL);
	setvbuf(stdout, NULL, _IOLBF, 0);

	cs = nvram_get("qemu_chanspec");
	if (!cs)
		cs = "6";
	spec = chanspec(cs, &bw);
	if (spec & WL_CHANSPEC_BAND_5G)
		bwcap[0] = WLC_BAND_5G;
	if (bw == 80)
		bwcap[1] = 7;
	printf("chanspec %s (%#x)\n", cs, spec);

	cat("/proc/bus/pci/devices");
	if (insmod("/wl.ko"))
		goto done;
	map_bar0();
	mark(M_AP);
	wl_int("ap", WLC_SET_AP, 1);
	if (bw > 20) {
		mark(M_BWCAP);
		wl_var("bw_cap", bwcap, sizeof(bwcap));
	}
	mark(M_CHANSPEC);
	wl_var("chanspec", &spec, sizeof(spec));
	iovars = nvram_get("qemu_iovars");
	if (iovars)
		wl_iovars(iovars);
	mark(M_UP);
	wl_int("up", WLC_UP, 0);
	sleep(10);
	wl_get_int("chanspec");
	mark(M_SSID);
	wl("ssid", WLC_SET_SSID, &ssid, sizeof(ssid));
	mark(M_BSS);
	wl_var("bss", bss, sizeof(bss));
	mark(M_BEACON);
	sleep(10);
	cat("/proc/interrupts");
done:
	mark(M_DONE);
	printf("init: done\n");
	for (;;)
		pause();
}
