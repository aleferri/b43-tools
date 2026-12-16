#!/usr/bin/env python3
"""The RAX50v2 guest's initramfs, a newc cpio, from build.sh's DIR:
DIR/init as /init, the modules DIR/modules lists (FILE PARAMS a line) as
/lib/modules/FILE in that order, and DIR/RAX50v2.nvm as
/lib/firmware/wlshim/RAX50v2.nvm, where wlshim's default nvram= finds it,
with each KEY=VALUE given in place of KEY's value, +KEY=VALUE added at
the end if the NVRAM lacks KEY. With --chanspec,
wlshim.ko sets the chanspec before its up (wlshim-chanspec.patch). Not
compressed, and padded to a size that only DIR sets, so that every NVRAM
gives the guest the same memory layout and the same DMA addresses.

usage: initramfs.py DIR OUT [--chanspec CS] [[+]KEY=VALUE]...
"""
import io
import os
import re
import stat
import sys


def entry(out, name, mode, data=b"", rdev=(0, 0)):
    ino = entry.ino = getattr(entry, "ino", 0) + 1
    hdr = "070701" + "".join(f"{x:08x}" for x in (
        ino, mode, 0, 0, 1, 0, len(data), 0, 0, rdev[0], rdev[1],
        len(name) + 1, 0))
    out.write(hdr.encode() + name.encode() + b"\0")
    out.write(b"\0" * (-(110 + len(name) + 1) % 4))
    out.write(data)
    out.write(b"\0" * (-len(data) % 4))


def nvram(data, changes):
    """The NVRAM file with changes, KEY=VALUE or +KEY=VALUE each: its entries
    keep their separators (NUL as the stock file's, or newlines), an added
    one has a NUL."""
    for change in changes:
        key, _, val = change.partition("=")
        add = key.startswith("+")
        key = key.lstrip("+")
        rx = re.compile(rb"(^|[\0\n])" + re.escape(key.encode()) + rb"=[^\0\n]*")
        data, n = rx.subn(lambda m: m.group(1) + f"{key}={val}".encode(), data)
        if n == 0 and add:
            data += f"{key}={val}".encode() + b"\0"
        elif n != 1:
            sys.exit(f"initramfs.py: {key} is in the NVRAM {n} times")
    return data


def main():
    d, out, *changes = sys.argv[1:]
    chanspec = None
    if changes[:1] == ["--chanspec"]:
        chanspec, changes = changes[1], changes[2:]
    base = open(os.path.join(d, "RAX50v2.nvm"), "rb").read()
    with io.BytesIO() as f:
        for sub in ("dev", "proc", "sys", "lib", "lib/modules", "lib/firmware",
                    "lib/firmware/wlshim"):
            entry(f, sub, stat.S_IFDIR | 0o755)
        entry(f, "dev/console", stat.S_IFCHR | 0o600, rdev=(5, 1))
        entry(f, "init", stat.S_IFREG | 0o755, open(os.path.join(d, "init"), "rb").read())
        data = nvram(base, changes)
        entry(f, "lib/firmware/wlshim/RAX50v2.nvm", stat.S_IFREG | 0o644, data)
        lines = []
        for line in open(os.path.join(d, "modules")):
            name, _, params = line.strip().partition(" ")
            if not name:
                continue
            entry(f, "lib/modules/" + name, stat.S_IFREG | 0o644,
                  open(os.path.join(d, name), "rb").read())
            if name == "wlshim.ko" and chanspec:
                params = f"{params} chanspec={chanspec}".strip()
            lines.append(f"/lib/modules/{name} {params}".rstrip())
        entry(f, "modules", stat.S_IFREG | 0o644, ("\n".join(lines) + "\n").encode())
        entry(f, "TRAILER!!!", 0)
        size = f.tell() - len(data) + len(base) + 4096
        pad = -(-size // 0x10000) * 0x10000 - f.tell()
        if pad < 0:
            sys.exit("initramfs.py: the NVRAM grew past the padding")
        with open(out, "wb") as o:
            o.write(f.getvalue() + b"\0" * pad)


if __name__ == "__main__":
    main()
