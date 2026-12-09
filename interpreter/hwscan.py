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
"""
Scan a D11 ucode blob for the hardware it waits on, and say what of the
virtual chip answers each wait.

A wait is a conditional jump on an SPR or on an external condition that goes
at most 8 instructions back: the ucode polling a strobe, a busy bit or an
event. For an SPR, the answer is the profile's bus or handshake on it
(core.py), else the module of the chip that names the register (it may act on
it or only read it), else nothing: the register reads as written and a wait
for the hardware to change it does not end. For a condition, the same; every
condition the blob tests is listed, with its tests, those with an EOI and
the waits.

    hwscan.py BLOB [--corerev N] [--cond-inc FILE]
"""
import argparse
import collections
import os
import re

import core
import crypto
import psmlib
import rxe
import txe
import vchip
from cond import CondMap

REACH = 8
SPR_INC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "debug", "include", "spr.inc")


def spr_names():
    names = {}
    for m in re.finditer(r"#define\s+(SPR_\w+)\s+spr([0-9a-fA-F]{3})\b", open(SPR_INC).read()):
        names.setdefault(int(m.group(2), 16), m.group(1))
    return names


def named(prefix, hw):
    """number -> module, for the chip's constants called prefix...; those of
    the corerev 40+ engines (...40...) only from corerev 40."""
    who = {}
    for mod in (vchip, rxe, txe, crypto):
        for name, value in vars(mod).items():
            if name.startswith(prefix) and isinstance(value, int) and (hw.corerev >= 40 or "40" not in name):
                who.setdefault(value, mod.__name__)
    return who


def spr_answers(hw):
    who = named("SPR_", hw)
    who.update({n: "vchip" for n in (*vchip.TSF_SPRS, *(n for gpt in vchip.GPTS for n in gpt))})
    who.update({hs.spr: "handshake" for hs in hw.handshakes})
    for bus in hw.buses:
        who.update({n: f"bus {bus.name}" for n in (bus.addr_spr, *bus.data_sprs)})
    return who


def cond_answers(hw):
    who = named("COND_", hw)
    who.update({sel: "MACCONTROL" for sel, _bits in hw.macctl_conds})
    who.update({sel: "SPR_BRC" for sel in range(vchip.CONDREG_BRC, vchip.CONDREG_BRC + 16)})
    who.update({sel: "SPR_PSM_COND" for sel in range(vchip.CONDREG_PSM, vchip.CONDREG_PSM + 16)})
    who[psmlib.COND_TRUE] = "true"
    return who


def scan(prog):
    """({(spr, test): [pc]} of the waits on SPRs, {selector: [tests, with EOI,
    [pc of waits]]} of the conditions)."""
    waits, conds = collections.defaultdict(list), collections.defaultdict(lambda: [0, 0, []])
    for ins in prog:
        label = ins.extra.get("label")
        back = label is not None and 0 <= ins.addr - label <= REACH
        if ins.mnem in ("jext", "jnext"):
            c = conds[ins.extra["imm"] & 0x7F]
            c[0] += 1
            c[1] += ins.extra["imm"] >> 7
            if back:
                c[2].append(ins.addr)
        elif back and ins.op0 is not None:
            for op, other in ((ins.op0, ins.op1), (ins.op1, ins.op0)):
                if op is None or op.kind != "spr":
                    continue
                if ins.mnem in ("jzx", "jnzx"):
                    if op is not ins.op0:
                        continue
                    test = f"{ins.mnem} {(1 << ins.extra['a'] + 1) - 1 << ins.extra['b']:#06x}"
                else:
                    test = f"{ins.mnem} {other!r}"
                waits[(op.value, test)].append(ins.addr)
    return waits, conds


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("blob")
    ap.add_argument("--corerev", type=int, help="D11 core revision (default: from a ucodeNN name, else 42)")
    ap.add_argument("--cond-inc", help="OpenFWWF cond.inc, to name the conditions")
    args = ap.parse_args()

    m = re.match(r"ucode(\d+)", os.path.basename(args.blob))
    try:
        hw = core.for_corerev(args.corerev or (int(m.group(1)) if m else 42))
        prog = hw.isa.load_program(args.blob)
    except ValueError as e:
        raise SystemExit(str(e))
    try:
        label = CondMap.load(args.cond_inc).label
    except FileNotFoundError:
        label = lambda sel: ""
    names, sprs, conds_by = spr_names(), spr_answers(hw), cond_answers(hw)
    waits, conds = scan(prog)

    pcs = lambda at: " ".join(f"{pc:04x}" for pc in at[:4]) + (" ..." if len(at) > 4 else "")
    print(f"{args.blob}: corerev {hw.corerev}{' (assumed profile)' if hw.assumed else ''}")
    print("waits on SPRs (register, test, at, answered by):")
    for (spr, test), at in sorted(waits.items()):
        if spr not in range(psmlib.SPR_OFFSET0, psmlib.SPR_OFFSET0 + 7):
            print(f"  spr{spr:03X} {names.get(spr, ''):30s} {test:14s} {pcs(at):24s} {sprs.get(spr, '-')}")
    print("conditions (selector, tests / with EOI / waits, at, answered by):")
    for sel, (tests, eoi, at) in sorted(conds.items()):
        if conds_by.get(sel) not in ("SPR_BRC", "SPR_PSM_COND", "true"):
            print(f"  0x{sel:02X} {label(sel):22s} {tests:3d} / {eoi:2d} / {len(at):2d}  {pcs(at):20s} {conds_by.get(sel, '-')}")


if __name__ == "__main__":
    main()
