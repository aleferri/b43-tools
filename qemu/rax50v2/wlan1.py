#!/usr/bin/env python3
"""The RAX50v2 guest's NVRAM for a WLAN1, the 5 GHz core of a two-core BCA
SoC (BCM6755: devid 0x4492): the RAX50v2.nvm with another board's sb/1/
keys as sb/0/, in place of or beside its own, devid 0x4492 and the locale
ALL (ccode ALL, regrev 0), the RAX50v2's. With devid 0x4492 wl attaches the
core for 5 GHz and comes up on 36/20, wlshim's chanspec= (initramfs.py
--chanspec) choosing another; the capture it replays is the 2.4 GHz one.
The RAX50v2's sb/0/ keys stay: without them the attach fails.

usage: wlan1.py RAX50V2_NVM BOARD_NVRAM OUT

BOARD_NVRAM: key=value lines or NUL-terminated entries, e.g. an RT-AX56U's
nvram show.
"""
import sys

SET = {"devid": "0x4492", "ccode": "ALL", "regrev": "0"}


def entries(data):
    for e in data.replace(b"\n", b"\0").split(b"\0"):
        k, eq, v = e.decode(errors="replace").strip().partition("=")
        if eq:
            yield k, v


def main():
    rax, board, out = sys.argv[1:]
    kv = dict(entries(open(rax, "rb").read()))
    for k, v in entries(open(board, "rb").read()):
        if k.startswith("sb/1/"):
            kv["sb/0/" + k[5:]] = v
    for k, v in SET.items():
        kv["sb/0/" + k] = v
    with open(out, "wb") as f:
        f.write(b"".join(f"{k}={v}".encode() + b"\0" for k, v in kv.items()))


if __name__ == "__main__":
    main()
