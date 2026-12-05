#!/usr/bin/env python3
"""A chip's SROM variables as the D6220's wl reads them from
/etc/wlan/bcmCHIP_vars.bin when the chip has no SROM or OTP: name=value
strings, each ending in a NUL, and a NUL at the end. The variables come
from a router's nvram (PREFIX, pci/1/1/ by default, taken off) and from
key=value arguments, which win:

    vars.py NVRAM.txt OUT [--prefix pci/1/1/] [key=value ...]

Entries whose value has an x in place of a digit (a redacted macaddr) are
left out.
"""

import argparse
import re


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("nvram")
    ap.add_argument("out")
    ap.add_argument("--prefix", default="pci/1/1/")
    ap.add_argument("set", nargs="*")
    a = ap.parse_args()
    v = {}
    for line in open(a.nvram):
        name, sep, value = line.rstrip("\n").partition("=")
        if sep and name.startswith(a.prefix) and not re.search(r"\bxx\b", value):
            v[name[len(a.prefix):]] = value
    for kv in a.set:
        name, _, value = kv.partition("=")
        v[name] = value
    out = b"".join(f"{k}={x}".encode() + b"\0" for k, x in v.items()) + b"\0"
    open(a.out, "wb").write(out)


main()
