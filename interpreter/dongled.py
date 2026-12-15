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
"""Serve a chip's backplane (board.py, as boardd.py builds it) to its own
CPU: QEMU's bcm-dongle machine, over a UNIX socket. One request per line,
one reply per request, numbers in hex, every reply with the chip's
interrupt lines as a mask:

    W <addr> <val> <bits>   backplane write         -> K <lines>
    R <addr> <bits>         backplane read          -> V <val> <lines>
    T <us>                  time passes             -> K <lines>
    Q                       end                     -> K <lines>

Before its reply the board may read the chip's memory as its CPU sees it, or
write it, the ROM too, which QEMU answers at once: the ROM's patches
(backplane.Sysmem; --patch-bytes, the bytes each one covers).

With --efw the D11 core at --d11 (default the chip's) answers from a trace of
the firmware's own accesses to it (efw.py), as a capture answers a host.

    M <addr> <len>          read memory             -> D <bytes>
    S <addr> <bytes>        write memory            -> A

--log writes each access as boardx.py does, a backplane address in place of
the BAR0 offset (A and a for writes and reads), and the time between
accesses as T lines; --console what the chip's CPU sends ChipCommon's UART.

    dongled.py --socket PATH --chip NAME --dump BPDUMP [--rom FILE]
               [--patch-bytes N] [--efw TRACE] [--log FILE] [--console FILE]
               [--report FILE]
"""

import argparse
import os
import socket
import sys

import backplane
import boardd
import bpdump
import efw


class ChipMemory:
    """The chip's memory, through QEMU, while a request waits for its reply."""

    def __init__(self, rx, tx):
        self.rx, self.tx = rx, tx

    def read(self, addr, n):
        self.tx.write(f"M {addr:x} {n:x}\n")
        self.tx.flush()
        reply = self.rx.readline().split()
        if reply[0] != "D":
            raise SystemExit(f"dongled: {reply!r} to M")
        return bytes.fromhex(reply[1])

    def write_rom(self, addr, data):
        self.tx.write(f"S {addr:x} {data.hex()}\n")
        self.tx.flush()
        if self.rx.readline().strip() != "A":
            raise SystemExit("dongled: no A to S")


class Console:
    """ChipCommon's UART, as it fills: whole lines to the file and to
    stderr."""

    def __init__(self, cc, path):
        self.cc = cc
        self.out = open(path, "wb") if path else None
        self.seen = 0
        self.line = bytearray()

    def poll(self):
        new = self.cc.console[self.seen:]
        if not new:
            return
        self.seen += len(new)
        if self.out:
            self.out.write(new)
            self.out.flush()
        self.line += new
        *lines, self.line = self.line.split(b"\n")
        for line in lines:
            sys.stderr.write("dongle: " + line.decode("latin1").rstrip("\r") + "\n")


def serve(b, rx, tx, log, console):
    for line in rx:
        req = line.split()
        if not req:
            continue
        op, args = req[0], [int(x, 16) for x in req[1:]]
        if op == "R":
            addr, bits = args
            val = b.backplane_read(addr, bits)
            if log:
                log.write(f"a{bits} {addr:x} {val:x}\n")
        elif op == "W":
            addr, val, bits = args
            b.backplane_write(addr, val, bits)
            if log:
                log.write(f"A{bits} {addr:x} {val:x}\n")
            console.poll()
        elif op == "T":
            b.advance(args[0])
            if log:
                log.write(f"T {args[0]:x}\n")
        elif op != "Q":
            raise SystemExit(f"dongled: bad request {line!r}")
        tx.write(f"V {val:x} 0\n" if op == "R" else "K 0\n")
        tx.flush()
        if op == "Q":
            return


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--socket", required=True)
    ap.add_argument("--dump", required=True, help="an efw-bpdump dump of the chip")
    boardd.add_options(ap)
    ap.add_argument("--patch-bytes", type=int,
                    help="the bytes a ROM patch covers (default the chip's)")
    ap.add_argument("--efw", help="the firmware's accesses to its D11 core (efw.py)")
    ap.add_argument("--log")
    ap.add_argument("--console")
    ap.add_argument("--report")
    args = ap.parse_args()
    if args.chip is None:
        ap.error("--chip is required")

    fallback = bpdump.Dump(args.dump)
    d11 = args.d11
    b = boardd.make_board(args, fallback)
    if args.efw:
        b.cores[d11 if d11 is not None else backplane.CHIPS[args.chip]["d11_core"]] = \
            efw.Core(args.efw)
    cc = b.cores[0x18000000]
    console = Console(cc, args.console)

    if os.path.exists(args.socket):
        os.unlink(args.socket)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(args.socket)
    srv.listen(1)
    conn, _ = srv.accept()
    log = open(args.log, "w") if args.log else None
    try:
        with conn.makefile("r") as rx, conn.makefile("w") as tx:
            for core in b.cores.values():
                if isinstance(core, backplane.Sysmem):
                    core.mem = ChipMemory(rx, tx)
                    if args.patch_bytes is not None:
                        core.patch_bytes = args.patch_bytes
            serve(b, rx, tx, log, console)
    except (BrokenPipeError, ConnectionResetError):
        pass
    finally:
        console.poll()
        if log:
            log.close()
    out = open(args.report, "w") if args.report else sys.stdout
    fallback.report(out)
    b.report(out)


if __name__ == "__main__":
    main()
