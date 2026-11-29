#!/usr/bin/env python3
"""b43-tools' boardd.py with an access log and reads overridden.

    boardx.py --socket S --trace MMIOTRACE --log FILE [--report FILE]
              [--set INPUT=VAL[@READS] ...]

INPUT is a register as replay.py keys its reads: phy:IDX, radio:IDX, obj:IDX
(the data port's index) or mmio8|16|32:OFF (any other BAR0 offset). @N
overrides only its N-th read, from 1, @N-M,K those reads; without it every
read.
"""
import argparse
import os
import socket
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "interpreter"))

import board
import boardd
import replay


def input_key(off, bits, index):
    kind = replay.DATA.get(off)
    if kind:
        return f"{kind}:{index.get(kind, 0):#x}"
    return f"mmio{bits}:{off:#x}"


class Logged(replay.Replay):
    def __init__(self, accesses, log, sets):
        super().__init__(accesses)
        self.log = log
        self.sets = sets
        self.seen = {}

    def read(self, off, bits):
        val = super().read(off, bits)
        key = input_key(off, bits, self.index)
        n = self.seen[key] = self.seen.get(key, 0) + 1
        for k, v, at in self.sets:
            if k == key and (at is None or n in at):
                self.log.write(f"# set {key} read {n}: {val:#x} -> {v:#x}\n")
                val = v
        self.log.write(f"R{bits} {off:04x} {val:x}\n")
        return val

    def write(self, off, val, bits):
        self.log.write(f"W{bits} {off:04x} {val:x}\n")
        super().write(off, val, bits)


def parse_reads(spec):
    """1-3,5 as {1, 2, 3, 5}."""
    out = set()
    for part in spec.split(","):
        a, _, b = part.partition("-")
        out.update(range(int(a), int(b or a) + 1))
    return out


def parse_set(s):
    key, rest = s.split("=", 1)
    val, _, at = rest.partition("@")
    kind, idx = key.split(":")
    return f"{kind}:{int(idx, 0):#x}", int(val, 0), parse_reads(at) if at else None


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--socket", required=True)
    ap.add_argument("--trace", required=True)
    ap.add_argument("--log", required=True)
    ap.add_argument("--report")
    ap.add_argument("--bar-size", type=lambda x: int(x, 0), default=0x4000)
    ap.add_argument("--set", action="append", default=[], type=parse_set)
    args = ap.parse_args()

    log = open(args.log, "w", buffering=1 << 20)
    rp = Logged(replay.mmiotrace(args.trace, args.bar_size), log, args.set)
    b = board.Board(rp)
    if os.path.exists(args.socket):
        os.unlink(args.socket)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(args.socket)
    srv.listen(1)
    conn, _ = srv.accept()
    f = conn.makefile("rw")
    try:
        boardd.serve(b, f, f)
    except (BrokenPipeError, ConnectionResetError, ValueError, OSError):
        pass
    finally:
        log.close()
        if args.report:
            with open(args.report, "w") as out:
                rp.report(out)


if __name__ == "__main__":
    main()
