#!/usr/bin/env python3
"""What a variant changes in the writes against a base (wlops.py events):
per step, the events aligned (difflib), changed values grouped by kind and
address, insertions and deletions counted. Step 7, which a run stops in, is
compared over the length both have of it. Shared 0x14f0 is left out: it
changes with the guest's timing alone (an nvram one byte longer).

    wldiff.py BASE/events VARIANT/events [--max N]
"""

import argparse
import collections
import difflib

NOISE = {("S", "14f0")}
STEPS = {0: "attach", 4: "up", 5: "ssid", 6: "bss", 7: "beacon"}


def load(path):
    by = collections.defaultdict(list)
    for line in open(path):
        s, k, a, v = line.split()
        if (k, a) not in NOISE:
            by[int(s)].append((k, a, v))
    return by


def diff(a, b):
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    changed = collections.OrderedDict()
    ins = collections.Counter()
    dele = collections.Counter()
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            continue
        if op == "replace" and i2 - i1 == j2 - j1:
            for x, y in zip(a[i1:i2], b[j1:j2]):
                if x[:2] == y[:2]:
                    changed.setdefault(x[:2], []).append((x[2], y[2]))
                else:
                    dele[x[:2]] += 1
                    ins[y[:2]] += 1
            continue
        for x in a[i1:i2]:
            dele[x[:2]] += 1
        for y in b[j1:j2]:
            ins[y[:2]] += 1
    return changed, ins, dele


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("base")
    ap.add_argument("variant")
    ap.add_argument("--max", type=int, default=12)
    a = ap.parse_args()
    base, var = load(a.base), load(a.variant)
    total = 0
    for s, name in STEPS.items():
        x, y = base.get(s, []), var.get(s, [])
        if s == 7:
            n = min(len(x), len(y))
            x, y = x[:n], y[:n]
        changed, ins, dele = diff(x, y)
        n = sum(len(v) for v in changed.values()) + sum(ins.values()) + sum(dele.values())
        total += n
        if not n:
            continue
        print(f"  {name}: {sum(len(v) for v in changed.values())} changed, "
              f"{sum(ins.values())} added, {sum(dele.values())} gone")
        for (k, addr), pairs in list(changed.items())[:a.max]:
            uniq = list(dict.fromkeys(pairs))
            shown = " ".join(f"{p}->{q}" for p, q in uniq[:4])
            more = f" (+{len(uniq) - 4})" if len(uniq) > 4 else ""
            print(f"    {k} {addr}: {len(pairs)}x {shown}{more}")
        if len(changed) > a.max:
            print(f"    ... {len(changed) - a.max} more addresses")
        for label, cnt in (("+", ins), ("-", dele)):
            if cnt:
                top = ", ".join(f"{k} {ad}:{c}" for (k, ad), c in cnt.most_common(6))
                print(f"    {label} {top}")
    if not total:
        print("  no change")


if __name__ == "__main__":
    main()
