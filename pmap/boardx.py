#!/usr/bin/env python3
"""b43-tools' boardd.py with an access log and reads overridden.

    boardx.py --socket S (--trace MMIOTRACE | --dump BPDUMP [--rom FILE])
              --log FILE [--report FILE] [--set INPUT=VAL[@READS] ...]
              [--rand INPUT | --rand-kind KIND [--rand-skip INPUT] ...]
              [--rand-after REG=VAL] [--seed N] [boardd.py's board options]

The log has a line per access, R or W, its bits, BAR0 offset and value, in
hex (b and B for BAR2's, P for the configuration space's writes, T for the
time that passes), and what the board's cores report: a descriptor the DMA takes or is
given (DMA tx|rx FIFO INDEX CTRL1 CTRL2 BYTES), a frame handed to the PHY
(AIR FIFO BYTES).

INPUT is a register as replay.py keys its reads: phy:IDX, radio:IDX, obj:IDX
(the data port's index) or mmio8|16|32:OFF (any other BAR0 offset). @N
overrides only its N-th read, from 1, @N-M,K those reads; without it every
read. A register the board models (--d11) goes on as if the read had not
changed, or with --hold holds the value read.

A SROM the capture reads whole, found by its CRC, keeps a valid CRC: a set
of one of its words changes the CRC in its last word as well.

--rand INPUT serves every read of INPUT from a generator, --rand-kind KIND
(phy, radio, obj) every read of that data port's but those of --rand-skip;
the N-th read of an input has the value of a generator seeded by --seed, the
input and N, the same in another run. With --rand-after REG=VAL only from
the first write of VAL to PHY register REG: two runs that differ before it
then read the same values, input by input, as long as they read each input
as often.
"""
import argparse
import os
import random
import signal
import socket
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "interpreter"))

import boardd
import bpdump
import replay

# The SROM's words by its revision
SROM_WORDS = {64: (1, 2, 3), 220: (4, 5, 8, 9), 230: (10,), 234: (11,)}


def srom_crc(words):
    """The SROM's CRC-8 (polynomial 0xab, reflected) of words, the last one's
    revision byte included."""
    crc = 0xff
    data = [b for w in words[:-1] for b in (w & 0xff, w >> 8)] + [words[-1] & 0xff]
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = crc >> 1 ^ (0xab if crc & 1 else 0)
    return crc ^ 0xff


def find_srom(queues):
    """The BAR0 offset and the words of the SROM the capture reads, the first
    16-bit offset from which as many words as the revision's end in their
    CRC; None if there is none."""
    first = {off: q[0] for (bits, off, idx), q in queues.items()
             if bits == 16 and idx is None}
    for base in sorted(first):
        for n, revs in SROM_WORDS.items():
            offs = [base + 2 * i for i in range(n)]
            if not all(o in first for o in offs):
                continue
            words = [first[o] for o in offs]
            if words[-1] & 0xff in revs and srom_crc(words) == words[-1] >> 8:
                return base, words
    return None


def input_key(rp, off, bits):
    kind = rp.data_port(off)
    if kind:
        return f"{kind}:{rp.index.get(kind, 0):#x}"
    return f"mmio{bits}:{off:#x}"


class Logged:
    """The board's tap: every access and event in the log, reads changed as
    the sets say."""

    def __init__(self, rp, log, sets, rand=(), kinds=(), skip=(), seed=0,
                 after=None):
        self.rp = rp
        self.log = log
        self.sets = sets
        self.rand = set(rand)
        self.kinds = set(kinds)
        self.skip = set(skip)
        self.seed = seed
        self.after = after
        self.armed = after is None
        self.seen = {}
        self.srom_last = self.srom_crc_sets(sets)

    def srom_crc_sets(self, sets):
        """(input key, value) of the SROM's last word with the CRC its words
        have once sets change their first read, None if they change none."""
        found = find_srom(self.rp.queues) if hasattr(self.rp, "queues") else None
        if not found:
            return None
        base, words = found
        new = list(words)
        for k, v, at in sets:
            for i in range(len(words) - 1):
                if k == f"mmio16:{base + 2 * i:#x}" and (at is None or 1 in at):
                    new[i] = v
        if new == words:
            return None
        last = (words[-1] & 0xff) | srom_crc(new) << 8
        return f"mmio16:{base + 2 * (len(words) - 1):#x}", last

    def read(self, off, bits, val):
        key = input_key(self.rp, off, bits)
        n = self.seen[key] = self.seen.get(key, 0) + 1
        if self.srom_last and key == self.srom_last[0]:
            self.log.write(f"# srom crc {key} read {n}: {val:#x} -> {self.srom_last[1]:#x}\n")
            val = self.srom_last[1]
        if self.armed and (key in self.rand or (key.split(":")[0] in self.kinds
                                                and key not in self.skip)):
            v = random.Random(f"{self.seed}:{key}:{n}").getrandbits(bits)
            self.log.write(f"# rand {key} read {n}: {val:#x} -> {v:#x}\n")
            val = v
        for k, v, at in self.sets:
            if k == key and (at is None or n in at):
                self.log.write(f"# set {key} read {n}: {val:#x} -> {v:#x}\n")
                val = v
        self.log.write(f"R{bits} {off:04x} {val:x}\n")
        return val

    def write(self, off, val, bits):
        if not self.armed:
            rel = off - getattr(self.rp, "base", 0)
            if rel == 0x3FC and bits == 32:
                armed = (val & 0xffff, val >> 16) == self.after
            else:
                armed = rel == 0x3FE and (getattr(self.rp, "index", {}).get("phy"), val) == self.after
            if armed:
                self.armed = True
                self.log.write("# rand from here\n")
        self.log.write(f"W{bits} {off:04x} {val:x}\n")

    def bar2_read(self, off, bits, val):
        self.log.write(f"b{bits} {off:06x} {val:x}\n")

    def bar2_write(self, off, val, bits):
        self.log.write(f"B{bits} {off:06x} {val:x}\n")

    def event(self, text):
        self.log.write(text + "\n")

    def config_write(self, off, val, bits):
        self.log.write(f"P{bits} {off:04x} {val:x}\n")

    def advance(self, us):
        self.log.write(f"T {us:x}\n")


def parse_reads(spec):
    """1-3,5 as {1, 2, 3, 5}."""
    out = set()
    for part in spec.split(","):
        a, _, b = part.partition("-")
        out.update(range(int(a), int(b or a) + 1))
    return out


def parse_input(s):
    kind, idx = s.split(":")
    return f"{kind}:{int(idx, 0):#x}"


def parse_after(s):
    reg, val = s.split("=")
    return int(reg, 0), int(val, 0)


def parse_set(s):
    key, rest = s.split("=", 1)
    val, _, at = rest.partition("@")
    kind, idx = key.split(":")
    return f"{kind}:{int(idx, 0):#x}", int(val, 0), parse_reads(at) if at else None


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--socket", required=True)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--trace")
    src.add_argument("--dump", help="an efw-bpdump dump of the board's chip")
    ap.add_argument("--log", required=True)
    ap.add_argument("--report")
    ap.add_argument("--set", action="append", default=[], type=parse_set)
    ap.add_argument("--rand", action="append", default=[], type=parse_input)
    ap.add_argument("--rand-kind", action="append", default=[],
                    choices=("phy", "radio", "obj"))
    ap.add_argument("--rand-skip", action="append", default=[], type=parse_input)
    ap.add_argument("--rand-after", type=parse_after)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--hold", action="store_true",
                    help="a set read is what a modelled register holds from then on "
                    "(default: only that read changes)")
    boardd.add_options(ap)
    args = ap.parse_args()
    if args.d11 is not None and args.corerev is None:
        ap.error("--d11 needs --corerev")

    log = open(args.log, "w", buffering=1 << 20)
    if args.dump:
        rp = bpdump.Dump(args.dump)
    else:
        rp = replay.Replay(replay.mmiotrace(args.trace, args.bar_size), base=args.d11_offset)
    b = boardd.make_board(args, rp)
    b.hold = args.hold
    b.tap = Logged(rp, log, args.set, args.rand, args.rand_kind, args.rand_skip,
                   args.seed, args.rand_after)
    signal.signal(signal.SIGUSR1, lambda *_: b.report(sys.stderr))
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
                b.report(out)


if __name__ == "__main__":
    main()
