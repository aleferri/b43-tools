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
"""A chip's backplane as a text file, Revèrbd's bus.txt: what backplane.py's
CHIPS holds for an AI chip, or the cores of an SSB one. One entry a line,
`#` to the end of the line a comment, numbers in any base Python reads:

    name NAME                   the name boardd's --chip takes
    bus axi|ssb
    KEY VALUE                   a number: chipid, caps, erom, host, ...
    KEY INDEX VALUE             an entry of a table: pllctl, iostatus, phy, ...
    d11 ADDR COREREV
    radio ID [REG=VAL ...]
    erom-words WORD ...         the EROM as read, over as many lines as needed
    memory BASE SIZE ro|rw
    core MFG ID REV [master=N] [mwrap=ADDR] [swrap=ADDR] [slave=REGIONS ...]
    ssb-idhigh WORD             an SSB core's IDHIGH, from the first core on

CHIPS' keys are written with dashes (caps-ext for caps_ext). MFG is brcm,
arm or a number; each slave= is a slave port, its regions ADDR+SIZE, with
:bridge for a bridge, separated by commas. A chip with erom-words has no
core lines: its components are the reading's (backplane.components_of).
"""

import backplane

TABLES = ("pllctl", "chipctl", "regctl", "resdep", "resupdn", "pmu_regs",
          "sysmem_banks", "iostatus", "phy")
MFG = {"brcm": backplane.MFG_BRCM, "arm": backplane.MFG_ARM}


class Bus:
    def __init__(self, name, kind, chip, ssb_ids=()):
        self.name, self.kind, self.chip, self.ssb_ids = name, kind, chip, list(ssb_ids)


def num(text):
    return int(text, 0)


def regions(text):
    out = []
    for r in text.split(","):
        r, _, flag = r.partition(":")
        addr, size = r.split("+")
        out.append((num(addr), num(size), flag == "bridge"))
    return out


def component(words):
    mfg, cid, rev = MFG.get(words[0]) or num(words[0]), num(words[1]), num(words[2])
    slaves, masters, mwraps, swraps = [], [], [], []
    for opt in words[3:]:
        key, _, val = opt.partition("=")
        if key == "slave":
            slaves.append(regions(val))
        elif key == "master":
            masters.append(num(val))
        elif key == "mwrap":
            mwraps.append(num(val))
        elif key == "swrap":
            swraps.append(num(val))
        else:
            raise ValueError(f"core: unknown option {opt!r}")
    return backplane.Component(mfg, cid, rev, slaves, tuple(masters), tuple(mwraps),
                               tuple(swraps))


def parse(text):
    """The file's entries as (key, words), keys with underscores."""
    for line in text.splitlines():
        words = line.split("#", 1)[0].split()
        if words:
            yield words[0].replace("-", "_"), words[1:]


def loads(text, where="bus.txt"):
    name, kind, chip, ssb_ids, erom_words = None, None, {}, [], []
    components, memories = [], []
    for key, v in parse(text):
        try:
            if key == "name":
                name = v[0]
            elif key == "bus":
                kind = v[0]
            elif key == "d11":
                chip["d11"] = (num(v[0]), num(v[1]))
            elif key == "radio":
                chip["radio"] = (num(v[0]), {num(r): num(x) for r, x in
                                             (w.split("=") for w in v[1:])})
            elif key == "erom_words":
                erom_words += map(num, v)
            elif key == "memory":
                memories.append((num(v[0]), num(v[1]), v[2] == "rw"))
            elif key == "core":
                components.append(component(v))
            elif key == "ssb_idhigh":
                ssb_ids.append(num(v[0]))
            elif key in TABLES:
                chip.setdefault(key, {})[num(v[0])] = num(v[1])
            elif len(v) == 1:
                chip[key] = num(v[0])
            else:
                raise ValueError(f"{len(v)} values")
        except (ValueError, IndexError) as e:
            raise SystemExit(f"{where}: {key.replace('_', '-')} {' '.join(v)}: {e}")
    if kind not in ("axi", "ssb") or name is None:
        raise SystemExit(f"{where}: needs a name and bus axi or ssb")
    if erom_words:
        chip["erom_words"] = erom_words
        components = backplane.components_of(erom_words)
    if memories:
        chip["memories"] = memories
    if kind == "axi":
        chip["components"] = components
    return Bus(name, kind, chip, ssb_ids)


def load(path):
    with open(path) as f:
        return loads(f.read(), path)


def mfg_name(mfg):
    return next((k for k, v in MFG.items() if v == mfg), f"{mfg:#x}")


def dumps(name, chip):
    """bus.txt of a CHIPS entry."""
    out = [f"name {name}", "bus axi"]
    for key, val in chip.items():
        k = key.replace("_", "-")
        if key in ("components", "erom_words", "memories", "d11", "radio"):
            continue
        if key in TABLES:
            out += [f"{k} {i:#x} {x:#x}" for i, x in sorted(val.items())]
        else:
            out.append(f"{k} {val:#x}")
    if "d11" in chip:
        out.append(f"d11 {chip['d11'][0]:#x} {chip['d11'][1]}")
    if "radio" in chip:
        rid, regs = chip["radio"]
        out.append(" ".join([f"radio {rid:#x}"] + [f"{r:#x}={x:#x}" for r, x in sorted(regs.items())]))
    for base, size, rw in chip.get("memories", ()):
        out.append(f"memory {base:#x} {size:#x} {'rw' if rw else 'ro'}")
    words = chip.get("erom_words")
    if words:
        out += ["erom-words " + " ".join(f"{w:#010x}" for w in words[i:i + 6])
                for i in range(0, len(words), 6)]
        return "\n".join(out) + "\n"
    for c in chip["components"]:
        opts = [f"master={m}" for m in c.masters] + [f"mwrap={a:#x}" for a in c.mwraps] + \
            [f"swrap={a:#x}" for a in c.swraps] + \
            ["slave=" + ",".join(f"{a:#x}+{s:#x}" + (":bridge" if b else "") for a, s, b in port)
             for port in c.slaves]
        out.append(" ".join([f"core {mfg_name(c.mfg)} {c.cid:#x} {c.rev:#x}"] + opts))
    return "\n".join(out) + "\n"


def same(a, b):
    """Whether two CHIPS entries give the same backplane: every key but the
    components equal, and the same EROM."""
    keys = set(a) | set(b)
    for k in keys - {"components"}:
        if a.get(k) != b.get(k):
            return False
    rom = lambda c: c.get("erom_words") or backplane.erom(c["components"])
    return rom(a) == rom(b)


def apply(args, bus):
    """boardd's options from a bus file: an AI chip becomes CHIPS[name] and
    --chip, an SSB one --ssb-ids and its D11 --d11 and --corerev unless
    given."""
    if bus.kind == "axi":
        backplane.CHIPS[bus.name] = bus.chip
        args.chip = bus.name
        return
    args.ssb_ids = args.ssb_ids or bus.ssb_ids
    if "d11" in bus.chip and args.d11 is None:
        args.d11, args.corerev = bus.chip["d11"]
