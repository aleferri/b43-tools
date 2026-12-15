#!/usr/bin/env python3
"""A dongle's memory as the host left it, from a boardx.py access log: the
BAR2 writes (B) at backplane addresses through the BAR1 window
(configuration 0x84) that fall in [BASE, BASE+SIZE), of one of the host's
attempts at the chip; an attempt starts where the host points the BAR0
window at the EROM (--erom, default the 43664's).

    acc2ram.py LOG BASE SIZE OUT [--attempt N] [--erom ADDR]
"""

import argparse

BAR0_WIN, BAR1_WIN = 0x80, 0x84


def main():
    num = lambda x: int(x, 0)
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("log")
    ap.add_argument("base", type=num)
    ap.add_argument("size", type=num)
    ap.add_argument("out")
    ap.add_argument("--attempt", type=int, default=0)
    ap.add_argument("--erom", type=num, default=0x1810A000)
    a = ap.parse_args()

    mem = bytearray(a.size)
    win, attempt = 0, -1
    for line in open(a.log):
        p = line.split()
        if len(p) != 3:
            continue
        op, off, val = p[0], int(p[1], 16), int(p[2], 16)
        if op[0] == "P":
            if off == BAR1_WIN:
                win = val
            elif off == BAR0_WIN and val == a.erom:
                attempt += 1
                if attempt > a.attempt:
                    break
        elif op[0] == "B" and attempt == a.attempt:
            n = int(op[1:]) // 8
            rel = win + off - a.base
            if 0 <= rel and rel + n <= a.size:
                mem[rel:rel + n] = val.to_bytes(n, "little")
    open(a.out, "wb").write(mem)


if __name__ == "__main__":
    main()
