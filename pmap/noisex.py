#!/usr/bin/env python3
"""boardx.py with a responder for wl's LCN-PHY noise measurement (the
BCM4313's 832.110 microcode).

A core at the D11's backplane address answers what the replay cannot: the
microcode's answer to a request (+0x28 of the block SHM 0x008e points to,
the request's sequence with state 2), interrupt bit 18 in MACINTSTATUS
until the driver acknowledges it, and table 21's samples, made per turn by
a recipe. Everything else is boardx.py's replay.

    noisex.py --recipe FILE.json [--turn-log FILE] [boardx.py's options]
    BOARDX="noisex.py --recipe FILE.json" MPC=0 WAIT=60 boot.sh ...

The recipe: {"turns": [{"n": COUNT, "i": [mean, sd], "q": [mean, sd],
"burst": [amplitude, start, len], "spike": [k, I, Q]}...], "seed": N,
"delay_us": US}, the last entry for ever, or {"cycle": [...]} repeated. A
turn's 80 complex samples are Gaussian, a burst a complex sine added at
samples [start, start+len), a spike sample k set to (I, Q). Each turn's power
goes to --turn-log; the access log gets "# noise turn N", "# noise turn read
ENTRIES" (the entries the driver read of the turn before) and "# noise
answer SEQ".
"""

import json
import math
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "interpreter"))

import boardd  # noqa: E402
import boardx  # noqa: E402

D11 = 0x18001000
OBJ_INDEX, OBJ_LO, OBJ_HI = 0x160, 0x164, 0x166
PHY_INDEX, PHY_DATA = 0x3FC, 0x3FE
INTSTAT, INTMASK = 0x128, 0x12C
NOISE_IRQ = 1 << 18
BLOCK = 0x0702 * 2                  # SHM 0x008e's word address, as bytes
REQ, ANS = BLOCK + 2 * 0x27, BLOCK + 2 * 0x28
TABLE21 = 21 << 10


def shm_key(byte):
    """(object index, data offset) of a 16-bit SHM cell."""
    return 0x10000 | byte >> 2, OBJ_HI if byte & 2 else OBJ_LO


class Noise:
    def __init__(self, recipe, turn_log):
        self.recipe = recipe
        self.rng = random.Random(recipe.get("seed", 1))
        self.delay = recipe.get("delay_us", 2000)
        self.turn_log = turn_log
        self.obj = self.phy = self.taddr = 0
        self.now = 0
        self.due = None             # (time, answer)
        self.answer = 0
        self.irq_bits = 0
        self.mask = 0
        self.turn = 0
        self.samples = None
        self.held = {}              # PHY registers that hold what is written
        self.hi_reads = 0

    def spec(self, turn):
        if "cycle" in self.recipe:
            c = self.recipe["cycle"]
            return c[turn % len(c)]
        n = 0
        for t in self.recipe["turns"]:
            n += t.get("n", 1 << 30)
            if turn < n:
                return t
        return self.recipe["turns"][-1]

    def make_turn(self):
        t = self.spec(self.turn)
        im, isd = t.get("i", [107, 20])
        qm, qsd = t.get("q", [-86, 20])
        i = [self.rng.gauss(im, isd) for _ in range(80)]
        q = [self.rng.gauss(qm, qsd) for _ in range(80)]
        b = t.get("burst")
        if b:
            amp, start, length = b
            f = self.rng.uniform(0, 2 * math.pi)
            for k in range(start, min(80, start + length)):
                i[k] += amp * math.cos(f * k)
                q[k] += amp * math.sin(f * k)
        sp = t.get("spike")
        if sp:
            k, si, sq = sp
            i[k], q[k] = si, sq
        words = []
        for a, c in zip(i, q):
            a = max(-8192, min(8191, int(round(a))))
            c = max(-8192, min(8191, int(round(c))))
            words.append(((a & 0x3FFF) << 4) | NOISE_IRQ | 0x5)
            words.append(((c & 0x3FFF) << 4) | 0xA)
        if self.turn_log:
            ii = [x for x in i]
            qq = [x for x in q]
            mi, mq = sum(ii) / 80, sum(qq) / 80
            p_raw = sum(a * a + c * c for a, c in zip(ii, qq)) / 80
            p_ac = sum((a - mi) ** 2 + (c - mq) ** 2 for a, c in zip(ii, qq)) / 80
            self.turn_log.write(json.dumps({"turn": self.turn, "t": self.now,
                                            "p_raw": p_raw, "p_ac": p_ac,
                                            "mean": [mi, mq]}) + "\n")
            self.turn_log.flush()
        self.board.event(f"# noise turn {self.turn}")
        self.turn += 1
        self.samples = words

    def models(self, off, bits):
        if off == INTSTAT and bits == 32:
            return True
        if off == PHY_DATA and self.phy in self.held:
            return True
        if off in (OBJ_LO, OBJ_HI) and bits == 16 and (self.obj, off) == shm_key(ANS):
            return True
        if off == PHY_DATA and self.phy in (0x456, 0x457) and \
                TABLE21 <= self.taddr < TABLE21 + 0x400:
            return True
        return False

    def mmio_read(self, off, bits):
        if off == INTSTAT:
            # only the answer: the capture's other bits, which nothing here
            # clears, would keep the driver's interrupt handler going
            self.board.source()
            return self.irq_bits
        self.board.source()         # keep the replay's queue where it is
        if off == PHY_DATA and self.phy in self.held:
            return self.held[self.phy]
        if off in (OBJ_LO, OBJ_HI):
            return self.answer
        idx = self.taddr - TABLE21
        if self.samples is None:
            self.make_turn()
        w = self.samples[idx] if idx < len(self.samples) else 0
        if self.phy == 0x456:
            return w & 0xFFFF
        self.taddr += 1
        self.hi_reads += 1
        return w >> 16

    def mmio_write(self, off, val, bits):
        if off == OBJ_INDEX and bits == 32:
            self.obj = val
        elif off == PHY_INDEX:
            if bits == 32:
                self.phy = val & 0xFFFF
                if self.phy == 0x455:
                    self.set_taddr(val >> 16)
            else:
                self.phy = val
        elif off == PHY_DATA and self.phy == 0x455:
            self.set_taddr(val)
        elif off == PHY_DATA and self.phy == 0x434:
            self.held[0x434] = val
        elif off in (OBJ_LO, OBJ_HI) and bits == 16 and (self.obj, off) == shm_key(REQ):
            if val & 0xF == 1:
                self.due = (self.now + self.delay, (val & ~0xF) | 2)
            else:
                self.due = None
        elif off == INTSTAT and bits == 32:
            self.irq_bits &= ~val
        elif off == INTMASK and bits == 32:
            self.mask = val

    def set_taddr(self, a):
        if a == TABLE21 and self.hi_reads:
            # a turn's reads start at entry 0, twice (a 16-bit read of entry
            # 0, then the entries): a new turn once the last read entries
            self.samples = None
            self.board.event(f"# noise turn read {self.hi_reads}")
            self.hi_reads = 0
        self.taddr = a

    def advance(self, us):
        self.now += us
        if self.due and self.now >= self.due[0]:
            self.answer = self.due[1]
            self.due = None
            self.irq_bits |= NOISE_IRQ
            self.board.event(f"# noise answer {self.answer:#x}")

    def irq(self):
        return bool(self.irq_bits & self.mask)


def main():
    argv = sys.argv[1:]
    recipe = turn_log = None
    rest = []
    while argv:
        a = argv.pop(0)
        if a == "--recipe":
            recipe = json.load(open(argv.pop(0)))
        elif a == "--turn-log":
            turn_log = open(argv.pop(0), "w")
        else:
            rest.append(a)
    noise = Noise(recipe or {"turns": [{}]}, turn_log)
    real = boardd.make_board

    def make_board(args, fallback):
        b = real(args, fallback)
        noise.board = b
        b.cores[D11] = noise
        return b

    boardd.make_board = make_board
    boardx.boardd.make_board = make_board
    sys.argv = [sys.argv[0]] + rest
    boardx.main()


if __name__ == "__main__":
    main()
