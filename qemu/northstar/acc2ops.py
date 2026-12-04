#!/usr/bin/env python3
"""A boardx.py access log as mmio2ops-style ops, the format b43-next's
test/phy_ht/ht-trace takes as its read oracle, so that b43 runs on the
reads wl got: PHY (tables through 0x72-0x74 as plain PHY ops), RAD (the
address as written to 0x3d8, read flag included), OBJ (shared memory by
byte address), WRAP (BAR0 0x1000-0x1fff), REG (the rest below 0x1000);
init.c's marks as MARK 'stepN'.

    acc2ops.py ACCESS.LOG[.gz] > OPS
"""
import gzip
import sys

MARK_BASE, MARK_END = 0x3F00, 0x3F40


def main():
    path = sys.argv[1]
    f = gzip.open(path, "rt") if path.endswith(".gz") else open(path)
    out = sys.stdout
    n = 0
    phy = radio = shm = 0

    def op(cls, args):
        nonlocal n
        n += 1
        out.write(f"     0.000000 #{n:<9} cpu0 {cls} {args}\n")

    for line in f:
        p = line.split()
        if len(p) != 3 or p[0][:1] not in "RW" or not p[0][1:].isdigit():
            continue
        rw, bits = p[0][0], int(p[0][1:])
        off, val = int(p[1], 16), int(p[2], 16)
        kind = "RD" if rw == "R" else "WR"
        if MARK_BASE <= off < MARK_END:
            if rw == "R":
                op("MARK", f"'step{(off - MARK_BASE) // 4}'")
            continue
        if 0x1000 <= off < 0x2000:
            op(f"WRAP.{kind}", f"off={off - 0x1000:#06x} val={val:#010x}")
            continue
        if off >= 0x1000:
            continue
        if off == 0x3FC:
            if rw == "W":
                phy = val & 0xFFFF
                if bits == 32:
                    op("PHY.WR", f"addr={phy:#06x} val={val >> 16:#06x}")
            continue
        if off == 0x3FE:
            op(f"PHY.{kind}", f"addr={phy:#06x} val={val & 0xFFFF:#06x}")
            continue
        if off == 0x3D8:
            if rw == "W":
                radio = val & 0xFFFF
            continue
        if off == 0x3DA:
            op(f"RAD.{kind}", f"addr={radio:#06x} val={val & 0xFFFF:#06x}")
            continue
        if off == 0x160:
            if rw == "W":
                shm = val
            continue
        if off in (0x164, 0x166):
            addr = (shm & 0xFFFF) * 4 + (off - 0x164)
            if bits == 32:
                op(f"OBJ.{kind}", f"addr={addr:#06x} val={val & 0xFFFF:#06x} "
                   f"sel={shm >> 16 << 16:#x}")
                op(f"OBJ.{kind}", f"addr={addr + 2:#06x} val={val >> 16:#06x} "
                   f"sel={shm >> 16 << 16:#x}")
                if shm & 0x80000000:
                    shm = (shm & 0xFFFF0000) | ((shm + 1) & 0xFFFF)
            else:
                op(f"OBJ.{kind}", f"addr={addr:#06x} val={val:#06x} "
                   f"sel={shm >> 16 << 16:#x}")
            continue
        width = 10 if bits == 32 else 6
        op(f"REG.{kind}", f"off={off:#06x} val={val:#0{width}x}")


main()
