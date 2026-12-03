#!/usr/bin/env python3
"""The writes that matter in a boardx.py log of init.c's run, by step
(init.c's marks, reads of BAR0 0x3f00 + 4 * N): PHY registers (P), radio
(R), HT-PHY tables (T id:offset), shared memory (S, routing 1, by byte
address), other D11 registers below 0x1000 (M), not the DMA, template and
indirect ports. Step 0 is the attach.

    wlops.py LOG                 one event per line: step kind addr value
    wlops.py LOG --steps 0,4     only those steps
"""

import argparse
import sys

MARK_BASE, MARK_END = 0x3F00, 0x3F40
SKIP_M = set(range(0x200, 0x300)) | {0x160, 0x164, 0x166, 0x3FC, 0x3FE,
                                     0x3D8, 0x3DA, 0x130, 0x134, 0x120}


def events(path):
    step = 0
    phy = radio = 0
    tab = None
    shm = None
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
            if off == 0x3FE and phy == 0x073 and tab is not None:
                tab[1] += 1
            continue
        if off == 0x3FC:
            phy = val & 0xFFFF
            if bits == 32:
                off, val = 0x3FE, val >> 16
            else:
                continue
        if off == 0x3FE:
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
    a = ap.parse_args()
    keep = {int(x) for x in a.steps.split(",")} if a.steps else None
    out = sys.stdout
    for step, kind, addr, val in events(a.log):
        if keep is None or step in keep:
            out.write(f"{step} {kind} {addr} {val:x}\n")


if __name__ == "__main__":
    main()
