#!/usr/bin/env python3
#
#   Copyright (C) 2026  b43-tools contributors
#
#   This program is free software; you can redistribute it and/or modify
#   it under the terms of the GNU General Public License version 2
#   as published by the Free Software Foundation.
#
#   This program is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty of
#   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#   GNU General Public License for more details.
"""A dump of trace-tools' efw-bpdump as a board's fallback (board.py), in
place of a capture: what the chip's registers held, by backplane address.

A register reads what the dump holds, then what was last written to it;
one the dump does not hold, or holds as a read the chip answered with an
error (????????), reads 0 and is counted, by backplane address, as absent
or as an error. The dump's configuration space gives the vendor part's
first values (the BAR windows). The board gives locate(off), the backplane
address of a BAR0 offset.
"""

import collections
import re

LINE = re.compile(r"^([0-9a-f]{8}):((?: (?:[0-9a-f]{8}|\?{8}))+)$")


def parse(path):
    """The words (address -> value), the addresses the chip answered with an
    error, and the configuration space, of an efw-bpdump dump."""
    words, errors, config = {}, set(), bytearray(0x1000)
    section = None
    with open(path) as f:
        for line in f:
            line = line.rstrip("\n")
            if line.startswith("== "):
                section = line.split()[1]
                continue
            m = LINE.match(line)
            if not m or section is None or section.startswith("pmu-"):
                continue
            addr = int(m.group(1), 16)
            for i, w in enumerate(m.group(2).split()):
                a = addr + 4 * i
                if section == "pci-config":
                    if w != "????????" and a < len(config):
                        config[a:a + 4] = int(w, 16).to_bytes(4, "little")
                elif w == "????????":
                    errors.add(a)
                else:
                    words[a] = int(w, 16)
    return words, errors, config


class Dump:
    def __init__(self, path):
        self.words, self.errors, self.config = parse(path)
        self.index = {}
        self.locate = None
        self.absent = collections.Counter()
        self.answered_error = collections.Counter()

    def data_port(self, off):
        """A dump has words, no data ports to read through (replay.py's)."""
        return None

    def backplane_read(self, addr, bits):
        word = addr & ~3
        if word in self.errors:
            self.answered_error[word] += 1
        elif word not in self.words:
            self.absent[word] += 1
        val = self.words.get(word, 0)
        return val >> (addr & 3) * 8 & ((1 << bits) - 1)

    def backplane_write(self, addr, val, bits):
        word, shift, mask = addr & ~3, (addr & 3) * 8, (1 << bits) - 1
        old = self.words.get(word, 0)
        self.words[word] = old & ~(mask << shift) | (val & mask) << shift
        self.errors.discard(word)

    def read(self, off, bits):
        addr = self.locate(off)
        return 0 if addr is None else self.backplane_read(addr, bits)

    def write(self, off, val, bits):
        addr = self.locate(off)
        if addr is not None:
            self.backplane_write(addr, val, bits)

    def value(self, off, bits):
        return self.read(off, bits)

    def follow(self, *_):
        pass

    def report(self, out, top=40):
        for name, counts in (("the dump holds as errors", self.answered_error),
                             ("the dump does not hold", self.absent)):
            out.write(f"dump: {sum(counts.values())} reads of {len(counts)} "
                      f"registers {name}:\n")
            for addr, n in counts.most_common(top):
                out.write(f"  {addr:#010x}: {n}\n")


class WithCore:
    """A dump, with one core's registers a replay's (replay.py): those of a
    capture of that core alone, as efw.py has the D11 core of the chip's own
    firmware. A BAR0 offset whose backplane address is in the core's 4 KiB
    goes to the replay at its offset in the core, every other to the dump;
    first_read() and the devices' calibration (boardd.py) see the replay."""

    CORE_SIZE = 0x1000

    def __init__(self, dump, base, replay):
        self.dump, self.base, self.replay = dump, base, replay
        self.config = dump.config
        self.queues = replay.queues
        self.index = replay.index

    @property
    def locate(self):
        return self.dump.locate

    @locate.setter
    def locate(self, fn):
        self.dump.locate = fn

    def rel(self, off):
        addr = self.dump.locate(off) if self.dump.locate else None
        if addr is not None and self.base <= addr < self.base + self.CORE_SIZE:
            return addr - self.base
        return None

    def data_port(self, off):
        rel = self.rel(off)
        return None if rel is None else self.replay.data_port(rel)

    def port_accesses(self, kind, read_flag=0):
        return self.replay.port_accesses(kind, read_flag)

    def read(self, off, bits):
        rel = self.rel(off)
        return self.dump.read(off, bits) if rel is None else self.replay.read(rel, bits)

    def write(self, off, val, bits):
        rel = self.rel(off)
        if rel is None:
            self.dump.write(off, val, bits)
        else:
            self.replay.write(rel, val, bits)

    def value(self, off, bits):
        rel = self.rel(off)
        return self.dump.value(off, bits) if rel is None else self.replay.value(rel, bits)

    def follow(self, write, bits, off, val):
        rel = self.rel(off)
        if rel is not None:
            self.replay.follow(write, bits, rel, val)

    def backplane_read(self, addr, bits):
        return self.dump.backplane_read(addr, bits)

    def backplane_write(self, addr, val, bits):
        self.dump.backplane_write(addr, val, bits)

    def report(self, out):
        self.dump.report(out)
        self.replay.report(out)
