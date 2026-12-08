#!/usr/bin/env python3
"""The writes that matter in a boardx.py log of init.c's run, by step
(init.c's marks, reads of BAR0 0x3f00 + 4 * N): PHY registers (P), radio
(R), HT-PHY tables (T id:offset), shared memory (S, routing 1, by byte
address), other D11 registers below 0x1000 (M), not the DMA, template and
indirect ports. Step 0 is the attach.

With --ac the tables are the AC-PHY's: id 0x00d, offset 0x00e, a 16-bit
entry written to 0x00f, a 32-bit one to 0x010 (high) then 0x00f, a 48-bit
one as three writes to 0x011, low word first; the offset steps once per
entry, and once per read of 0x00f or of the third word of 0x011.

    wlops.py LOG                 one event per line: step kind addr value
    wlops.py LOG --steps 0,4     only those steps
    wlops.py LOG --ac            an AC-PHY's tables
"""

import argparse
import sys

MARK_BASE, MARK_END = 0x3F00, 0x3F40
SKIP_M = set(range(0x200, 0x300)) | {0x160, 0x164, 0x166, 0x3FC, 0x3FE,
                                     0x3D8, 0x3DA, 0x130, 0x134, 0x120}


def events(path, ac=False):
    step = 0
    phy = radio = 0
    tab = None
    shm = None
    hi = None
    w48 = []
    nread48 = 0
    for line in open(path):
        f = line.split()
        if len(f) != 3 or f[0][:1] not in "RW" or not f[0][1:].isdigit():
            continue
        kind, bits = f[0][0], int(f[0][1:])
        off, val = int(f[1], 16), int(f[2], 16)
        if kind == "R" and MARK_BASE <= off < MARK_END:
            step = (off - MARK_BASE) // 4
            continue
        if off >= 0x1000:
            continue
        if kind != "W":
            if off == 0x3FE and tab is not None:
                if not ac and phy == 0x073:
                    tab[1] += 1
                elif ac and phy == 0x00F:
                    tab[1] += 1
                elif ac and phy == 0x011:
                    nread48 += 1
                    if nread48 == 3:
                        tab[1] += 1
                        nread48 = 0
            continue
        if off == 0x3FC:
            phy = val & 0xFFFF
            if bits == 32:
                off, val = 0x3FE, val >> 16
            else:
                continue
        if off == 0x3FE and ac:
            if phy == 0x00D:
                tab = [val, 0]
                hi, w48, nread48 = None, [], 0
            elif phy == 0x00E and tab is not None:
                tab[1] = val
                hi, w48, nread48 = None, [], 0
            elif phy == 0x010 and tab is not None:
                hi = val
            elif phy == 0x00F and tab is not None:
                v = val if hi is None else hi << 16 | val
                hi = None
                yield step, "T", f"{tab[0]:02x}:{tab[1]:03x}", v
                tab[1] += 1
            elif phy == 0x011 and tab is not None:
                w48.append(val)
                if len(w48) == 3:
                    yield step, "T", f"{tab[0]:02x}:{tab[1]:03x}", \
                        w48[2] << 32 | w48[1] << 16 | w48[0]
                    tab[1] += 1
                    w48 = []
            else:
                yield step, "P", f"{phy:03x}", val
        elif off == 0x3FE:
            if phy == 0x072:
                tab = [val >> 10, val & 0x3FF]
            elif phy in (0x073, 0x074) and tab is not None:
                if phy == 0x073:
                    yield step, "T", f"{tab[0]:02x}:{tab[1]:03x}", val
                    tab[1] += 1
            else:
                yield step, "P", f"{phy:03x}", val
        elif off == 0x3D8:
            radio = val
        elif off == 0x3DA:
            yield step, "R", f"{radio:03x}", val
        elif off == 0x160:
            shm = val
        elif off in (0x164, 0x166) and shm is not None:
            if shm >> 16 == 1:
                addr = (shm & 0xFFFF) * 4 + (off - 0x164)
                yield step, "S", f"{addr:04x}", val
            if shm & 0x80000000 and bits == 32:
                shm = (shm & 0xFFFF0000) | ((shm + 1) & 0xFFFF)
        elif off not in SKIP_M:
            yield step, "M", f"{off:03x}", val


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("log")
    ap.add_argument("--steps")
    ap.add_argument("--ac", action="store_true", help="AC-PHY tables")
    a = ap.parse_args()
    keep = {int(x) for x in a.steps.split(",")} if a.steps else None
    out = sys.stdout
    for step, kind, addr, val in events(a.log, a.ac):
        if keep is None or step in keep:
            out.write(f"{step} {kind} {addr} {val:x}\n")


if __name__ == "__main__":
    main()
