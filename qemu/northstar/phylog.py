#!/usr/bin/env python3
"""PHY registers and HT-PHY tables in a boardx.py access log: the accesses
through the PHY's address/data ports (0x3FC/0x3FE, a 32-bit write of 0x3FC
carrying the data in its high half) and, behind PHY 0x072 = table id << 10 |
offset, the table words at 0x073, the offset advancing by one per word.

    phylog.py LOG [--tables ID,...] [--regs ADDR,...]

One line per access: its line in the log, PHYR/PHYW ADDR VAL or TABR/TABW
ID:OFFSET VAL.
"""

import argparse

PHY_ADDR, PHY_DATA = 0x3FC, 0x3FE
TAB_ADDR, TAB_DATA = 0x072, 0x073


def accesses(path):
    """(line, R or W, bits, BAR0 offset, value) of each access."""
    for n, line in enumerate(open(path), 1):
        f = line.split()
        if len(f) == 3 and f[0][:1] in "RW" and f[0][1:].isdigit():
            yield n, f[0][0], int(f[0][1:]), int(f[1], 16), int(f[2], 16)


def phy(path):
    """(line, R or W, PHY register, value) of each PHY access."""
    addr = 0
    for n, kind, bits, off, val in accesses(path):
        if kind == "W" and off == PHY_ADDR:
            addr = val & 0xFFFF
            if bits == 32:
                yield n, "W", addr, val >> 16
        elif off == PHY_DATA:
            yield n, kind, addr, val


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("log")
    ap.add_argument("--tables", default="")
    ap.add_argument("--regs", default="")
    a = ap.parse_args()
    tables = {int(x, 0) for x in a.tables.split(",") if x}
    regs = {int(x, 0) for x in a.regs.split(",") if x}
    tab = None
    for n, kind, addr, val in phy(a.log):
        if addr == TAB_ADDR and kind == "W":
            tab = [val >> 10, val & 0x3FF]
        elif addr == TAB_DATA and tab is not None:
            if tab[0] in tables:
                print(f"{n} TAB{kind} {tab[0]:#04x}:{tab[1]:#05x} {val:#06x}")
            tab[1] += 1
        elif addr in regs:
            print(f"{n} PHY{kind} {addr:#05x} {val:#06x}")


if __name__ == "__main__":
    main()
