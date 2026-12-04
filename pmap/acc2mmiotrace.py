#!/usr/bin/env python3
"""A boardx.py access log as an x86 mmiotrace of BAR0, so that the tools of
the captures (b43-next-trace-tools' mmio2ops) read it as one: BAR0 at
0xf0200000, of BAR bytes (default 0x4000), the board's time (T, in us) as
the timestamps. The configuration space's accesses are not in an mmiotrace
and are left out.

    acc2mmiotrace.py ACCESS.LOG [BAR] > TRACE
"""
import sys

BASE = 0xF0200000


def main():
    bar = int(sys.argv[2], 0) if len(sys.argv) > 2 else 0x4000
    t = 0.0
    out = sys.stdout
    out.write("VERSION 20070824\n")
    out.write(f"MAP 0.000000 1 {BASE:#x} 0x0 {bar:#x} 0x0 0\n")
    for line in open(sys.argv[1]):
        p = line.split()
        if len(p) == 2 and p[0] == "T":
            t += int(p[1], 16) / 1e6
            continue
        if len(p) != 3 or p[0][:1] not in "RW" or not p[0][1:].isdigit():
            continue
        t += 1e-6
        out.write(f"{p[0][0]} {int(p[0][1:]) // 8} {t:.6f} 1 "
                  f"{BASE + int(p[1], 16):#x} {int(p[2], 16):#x} 0x0 0\n")


main()
