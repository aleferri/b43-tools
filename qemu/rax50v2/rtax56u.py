#!/usr/bin/env python3
"""One slice of the RT-AX56U's capture as an mmiotrace, for boardx.py's
--trace: the guest then reads what the RT-AX56U's BCM6755 answered.

usage: rtax56u.py CAPTURE SLICE OUT

CAPTURE: the RT-AX56U's binary capture (wl 17.10.157), 28-byte big-endian
records: seconds, nanoseconds, a sequence number, the address, the value,
the width in bytes in the low byte, the operation in the top byte of the
last word (60 a read, 61 a write, 62 a mark, its name in bytes 12 to 23).
SLICE: 0, WLAN0 at 0x85000000, 2.4 GHz (eth0); 1, WLAN1 at 0x86000000,
5 GHz (eth1). The marks are kept.
"""
import struct
import sys

WINDOWS = (0x85, 0x86)


def main():
    cap, slice_, out = sys.argv[1], int(sys.argv[2]), sys.argv[3]
    win = WINDOWS[slice_]
    data = open(cap, "rb").read()
    n = 0
    with open(out, "w") as f:
        f.write("VERSION 20070824\n")
        f.write(f"MAP 0.000000 1 {win << 24:#x} 0x0 0x1000000 0x0 0\n")
        for i in range(len(data) // 28):
            s, ns, _, addr, val, aux, op = struct.unpack_from(">7I", data, i * 28)
            op >>= 24
            t = s + ns / 1e9
            if op == 62:
                name = data[i * 28 + 12:i * 28 + 24].rstrip(b"\0").decode()
                f.write(f"MARK {t:.6f} {name}\n")
            elif op in (60, 61) and addr >> 24 == win:
                n += 1
                f.write(f"{'R' if op == 60 else 'W'} {aux & 0xff} {n} {t:.6f} "
                        f"{addr:#x} {val:#x} 0x0 0\n")
    print(f"{out}: {n} accesses")


if __name__ == "__main__":
    main()
