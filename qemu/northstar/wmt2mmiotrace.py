#!/usr/bin/env python3
"""wl-mmio-trap records (28 bytes, big-endian: ts_ns, seq, addr, val, aux,
op, cpu, pad; aux's low byte the width in bytes) as a Linux mmiotrace of a
window at BASE, the format interpreter/replay.py reads. Marks become MARK
lines.

    wmt2mmiotrace.py capture.bin[.gz] BASE LEN > capture.mmiotrace
"""

import gzip
import struct
import sys

REC = struct.Struct(">QIIIIBBH")
MMIO_RD, MMIO_WR, MARK = 60, 61, 62


def main():
    path, base, length = sys.argv[1], int(sys.argv[2], 0), int(sys.argv[3], 0)
    data = (gzip.open if path.endswith(".gz") else open)(path, "rb").read()
    out = sys.stdout
    out.write(f"MAP 0.000000 1 {base:#x} 0x0 {length:#x} 0x0 0\n")
    for i in range(0, len(data) - REC.size + 1, REC.size):
        ts, _, addr, val, aux, op, _, _ = REC.unpack_from(data, i)
        t = ts / 1e9
        if op in (MMIO_RD, MMIO_WR):
            kind = "R" if op == MMIO_RD else "W"
            out.write(f"{kind} {aux & 0xff} {t:.6f} 1 {base + addr:#x} {val:#x} 0x0 0\n")
        elif op == MARK:
            label = struct.pack(">III", addr, val, aux).rstrip(b"\0").decode(errors="replace")
            out.write(f"MARK {t:.6f} {label}\n")


main()
