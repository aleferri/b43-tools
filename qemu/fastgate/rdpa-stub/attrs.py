#!/usr/bin/env python3
"""A bdmf type's attribute descriptors, and those of the aggregates they
name, as an ARM module holds them: its data and relocations, not its code.

    attrs.py MODULE NAME HELP [AGGREGATE]...

NAME and HELP are the first attribute's name and help string, which find the
descriptor array (struct bdmf_attr, 136 bytes on ARM); each AGGREGATE is an
aggregate type's name (struct bdmf_aggr_type). rdpa_stub.c's types are the
FASTGate rdpa.ko's:

    attrs.py rdpa.ko index 'CPU interface' cpu_rxq_cfg
    attrs.py rdpa.ko radio_idx 'Radio Index' dhd_init_config
"""

import struct
import sys

from elftools.elf.elffile import ELFFile

ATTR_SIZE = 136


class Module:
    def __init__(self, path):
        self.elf = ELFFile(open(path, "rb"))
        self.secs = list(self.elf.iter_sections())
        symtab = self.elf.get_section_by_name(".symtab")
        self.rel = {}
        for s in self.secs:
            if s.header.sh_type == "SHT_REL":
                for r in s.iter_relocations():
                    self.rel[(s.header.sh_info, r["r_offset"])] = \
                        symtab.get_symbol(r["r_info_sym"])

    def word(self, si, off):
        return struct.unpack_from("<I", self.secs[si].data(), off)[0]

    def target(self, si, off):
        """What the pointer at (si, off) points to: (section, offset), or
        the name of a symbol outside the module."""
        sym = self.rel.get((si, off))
        if sym is None:
            return None
        if sym["st_shndx"] == "SHN_UNDEF":
            return sym.name
        addend = self.word(si, off)
        if sym["st_info"]["type"] == "STT_SECTION":
            return (sym["st_shndx"], addend)
        return (sym["st_shndx"], sym["st_value"] + addend, sym.name)

    def string(self, si, off):
        t = self.target(si, off)
        if not isinstance(t, tuple):
            return None
        data = self.secs[t[0]].data()
        end = data.find(b"\0", t[1])
        try:
            return data[t[1]:end].decode()
        except UnicodeDecodeError:
            return None

    def label(self, si, off):
        t = self.target(si, off)
        if t is None or isinstance(t, str):
            return t
        if len(t) == 3:
            return t[2]
        s = self.string(si, off)
        return repr(s) if s is not None else f"{self.secs[t[0]].name}+{t[1]:#x}"

    def find(self, first, second, at):
        for (si, off) in self.rel:
            if self.string(si, off) == first and self.string(si, off + at) == second:
                return si, off
        return None

    def attrs(self, si, off):
        i = 0
        while self.string(si, off + ATTR_SIZE * i) is not None:
            o = off + ATTR_SIZE * i
            data = self.secs[si].data()
            typ, ityp, _seg, offset, _bit, size, array, _isz, flags = \
                struct.unpack_from("<IIBxHHHIHxxI", data, o + 12)
            lo, hi = struct.unpack_from("<qq", data, o + 40)
            cbs = " ".join(f"{k}={self.label(si, o + at)}" for k, at in
                           (("read", 72), ("write", 76), ("get_next", 96))
                           if self.target(si, o + at))
            ts = self.label(si, o + 64)
            print(f"  {i}: {self.string(si, o)} type {typ} index_type {ityp} "
                  f"offset {offset} size {size} array {array} flags {flags:#x}"
                  f"{f' range {lo}..{hi}' if lo or hi else ''}"
                  f"{f' ts {ts}' if ts else ''} {cbs}".rstrip())
            i += 1

    def aggregate(self, name):
        for (si, off) in self.rel:
            if self.string(si, off) == name and (si, off + 12) in self.rel:
                size = struct.unpack_from("<i", self.secs[si].data(), off + 16)[0]
                print(f"{name}: {self.string(si, off + 8)}, size {size}")
                t = self.target(si, off + 12)
                self.attrs(t[0], t[1])
                return
        print(f"{name}: not found")


def main():
    if len(sys.argv) < 4:
        sys.exit(__doc__)
    m = Module(sys.argv[1])
    at = m.find(sys.argv[2], sys.argv[3], 4)
    if at is None:
        sys.exit(f"{sys.argv[2]}: not found")
    print(f"{sys.argv[2]}: {m.secs[at[0]].name}+{at[1]:#x}")
    m.attrs(*at)
    for name in sys.argv[4:]:
        m.aggregate(name)


main()
