#!/usr/bin/env python3
"""A perturbation map of a Broadcom driver on b43-tools' board: every read
the driver makes of the board, changed to 4 other values one at a time,
against what it writes.

The board is QEMU's bcm-board device served by boardx.py, which replays an
mmiotrace's reads; the guest loads the driver and brings its interface up.
Under TCG with -icount the runs repeat, but for what the guest kernel
randomizes (DMA addresses): the outputs that differ between the baselines
are noise and left out of every comparison.

An input is a register as replay.py keys its reads: phy:IDX, radio:IDX,
obj:IDX (the index on the data port) or mmioBITS:OFF (any other BAR0
offset, the SROM's words among them). With --per-read N each of a
register's first N reads is an input of its own, otherwise all its reads
together.

Its 4 values are distinct primes, hence pairwise coprime, none its baseline
value: the two nearest it at the same distance on either side, one from 5/2
of it and one below 2/5 of it (for 40: 37, 43, 101, 13); with --spread, near
1/8, 3/8, 5/8 and 7/8 of the register's range.

A read in a poll, a register read twice or more in a row with nothing else
in between but writes that select it again, is served as captured: what a
poll that never ends does is a map of its own, --polls, which changes those
reads only. The board serves the driver's polls from the capture's however
long they last (replay.py).

--from N and --to M change only the baseline's reads from its N-th or up to
its M-th, numbered as OUT/reads.tsv lists them.

--reads FILE changes only the reads a file names, one per line: a number as
in reads.tsv or a range of them, an input with its reads (radio:0x214@1-3,72)
or without.

--sets FILE makes the runs a file names instead of the map's: per line one
or more of boardx.py's --set, INPUT=VALUE or INPUT=VALUE@READS, each a run
of its own.

With --northstar OUT the guest is DD-WRT's wl on the bcm4708 board
(reverbd's qemu/northstar.md): build.sh's OUT with the nvram --nvram FILE names,
compressed once per nvram (zimage.sh); QEMU is then a qemu-system-arm.
With --rax50v2 DIR the guest is wlshim's wl on the bcm63178 board
(reverbd's qemu/rax50v2.md), its rax50v2/build.sh's DIR: its initramfs carries
--nvram FILE, the stock RAX50v2.nvm, built once per nvram (initramfs.py);
QEMU is a qemu-system-arm, the D11 core at 0x1000.
--nvram-map maps the nvram's numbers instead of the board's reads:
nvram:KEY, or nvram:KEY[I] for the I-th of a comma list, each a guest with
that one number changed.

An output is a register the driver writes: PHY addr, RAD addr, SHM addr
(the object window's index), MMIO off/bits, CFG off/bits. It changed when
the sequence of values written to it differs from the baseline's. With
--d11 the board models the D11 core, and the DMA's descriptors and frames
are outputs too (parse_log()); --scan has the guest ask wl for a scan, so
that it transmits.

    pmap.py QEMU TRACES BOARD [-j JOBS] [--per-read N] [--only REGEX]

QEMU is the qemu-system-x86_64 with bcm-board (with --northstar, the
qemu-system-arm with bcm4708), TRACES b43-next-traces, BOARD
a board's directory in it (bcm43142-rev1/hp-2230) or a trace. The board is
this repository's interpreter/. Of a board, the trace is its mmio-attach
capture, the PCI IDs its wl-revinfo.txt's; of a trace, BAR0's size its first
mapping's. The guest, unless --kernel and --initrd say otherwise, is
build-guest.sh's, built once into ~/.cache/b43-pmap/guest.

The results go to OUT (default map-BOARD): map.tsv, one row per run (input,
read, baseline value, value, status, outputs changed) and map.jsonl with
every change, with --diffs N each output's first N differing values as
well; outputs.tsv, for each output the inputs that change it. A
second run with the same OUT goes on from where the first stopped.
"""

import argparse
import concurrent.futures
import gzip
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time

from boardx import parse_reads
import dma
from replay import DATA, INDEX, reselects

HERE = os.path.dirname(os.path.abspath(__file__))


DMA_SOF, DMA_EOF = dma.CTRL1_SOF, dma.CTRL1_EOF


def dma_register(off):
    """The ring (BAR0 offset of its registers) and the register of a DMA
    engine's offset, or None."""
    if not dma.DMA_BASE <= off <= dma.DMA_END:
        return None
    rel = (off - dma.DMA_BASE) % dma.DMA_STRIDE
    base = off - rel % dma.RX_OFFSET
    return base, rel % dma.RX_OFFSET

CMDLINE = ("console=ttyS0 panic=-1 loglevel=4 nokaslr page_alloc.shuffle=0 "
           "randomize_kstack_offset=off")
DONE = "== done"
QEMU_HOSTS = os.environ.get("REVERBD_QEMU", os.path.join(HERE, "..", "..", "qemu"))
NORTHSTAR = os.path.join(QEMU_HOSTS, "northstar")
NORTHSTAR_DONE = "init: done"
RAX50V2 = os.path.join(QEMU_HOSTS, "rax50v2")
RAX50V2_DONE = "rax50v2-init: done"
RAX50V2_CMDLINE = "console=ttyAMA0,115200 earlycon keep_bootcon maxcpus=1 rdinit=/init SETTLE=1"


def frame_outputs(outputs, name, data):
    """A frame's bytes as outputs, one per 16-bit little-endian word:
    NAME +OFFSET."""
    for off in range(0, len(data) - 1, 2):
        outputs.setdefault(f"{name} +{off:#05x}", []).append(
            data[off] | data[off + 1] << 8)


def parse_log(path, base=0):
    """The reads (input key -> values in order), the outputs (output key ->
    values written in order) and the polls (input key -> the numbers of its
    reads in one) of a boardx.py log, and the order of the reads ((input
    key, number) of each). A poll is a register read twice or more in a
    row, with nothing in between but writes that select it again, as
    replay.py serves them. base is the D11 core's BAR0 offset, where its
    data ports are. The board's DMA and the frames it
    sends are outputs too: TXD/RXD FIFO ctrl1|ctrl2 of each descriptor, and
    each word of a frame, TX FIFO (what the driver queued, from start to
    end of frame) and AIR FIFO (what the chip sent). The DMA's ring
    addresses, the guest's, are none, and a ring's pointer is the index of
    its descriptor."""
    reads, outputs, polls, order = {}, {}, {}, []
    index = {}
    last, run = None, []
    pidx = ridx = oidx = 0
    frames = {}
    ring_lo = {}
    with open(path) as f:
        for line in f:
            if line[0] in "#T":
                continue
            if line.startswith("DMA "):
                _, way, fifo, _idx, c1, c2, data = line.split()
                c1, c2 = int(c1, 16), int(c2, 16)
                name = f"{'RXD' if way == 'rx' else 'TXD'}{fifo}"
                outputs.setdefault(f"{name} ctrl1", []).append(c1)
                outputs.setdefault(f"{name} ctrl2", []).append(c2)
                if way == "tx":
                    buf = frames.setdefault(fifo, bytearray())
                    if c1 & DMA_SOF:
                        buf.clear()
                    buf += bytes.fromhex(data) if data != "-" else b""
                    if c1 & DMA_EOF:
                        frame_outputs(outputs, f"TX{fifo}", buf)
                        buf.clear()
                last = None
                continue
            if line.startswith("AIR "):
                _, fifo, data = line.split()
                frame_outputs(outputs, f"AIR{fifo}",
                              bytes.fromhex(data) if data != "-" else b"")
                last = None
                continue
            op, off, val = line.split()
            bits, off, val = int(op[1:]), int(off, 16), int(val, 16)
            if op[0] == "P":
                outputs.setdefault(f"CFG {off:#04x}/{bits}", []).append(val)
                last = None
                continue
            rel = off - base
            if op[0] == "R":
                kind = DATA.get(rel)
                key = (f"{kind}:{index.get(kind, 0):#x}" if kind
                       else f"mmio{bits}:{off:#x}")
                reads.setdefault(key, []).append(val)
                n = len(reads[key])
                order.append((key, n))
                if key != last:
                    run = []
                run.append(n)
                if len(run) >= 2:
                    polls.setdefault(key, set()).update(run)
                last = key
                continue
            if not reselects(off, val, index, base):
                last = None
            if rel in INDEX:
                index[INDEX[rel]] = val
            ring = dma_register(rel)
            if ring and ring[1] in (dma.ADDR_LO, dma.ADDR_HI):
                if ring[1] == dma.ADDR_LO:
                    ring_lo[ring[0]] = val
                last = None
                continue
            if ring and ring[1] == dma.POINTER:
                val = ((val - ring_lo.get(ring[0], 0)) & dma.PTR_MASK) // dma.DESC_SIZE
            if rel == 0x3FC and bits == 32:
                out = f"PHY {val & 0xffff:#06x}"
                val >>= 16
            elif rel == 0x3FC:
                pidx = val
                continue
            elif rel == 0x3FE:
                out = f"PHY {pidx:#06x}"
            elif rel in (0x3F6, 0x3D8):
                ridx = val
                continue
            elif rel in (0x3FA, 0x3DA, 0x3F8):
                out = f"RAD {ridx:#06x}"
            elif rel == 0x160:
                oidx = val
                continue
            elif rel in (0x164, 0x166):
                out = f"SHM {oidx:#x}+{rel - 0x164}/{bits}"
            else:
                out = f"MMIO {off:#06x}/{bits}"
            outputs.setdefault(out, []).append(val)
            last = None
    return reads, outputs, polls, order


def read_spec(numbers):
    """1,2,3,5 as 1-3,5."""
    out, ns = [], sorted(numbers)
    i = 0
    while i < len(ns):
        j = i
        while j + 1 < len(ns) and ns[j + 1] == ns[j] + 1:
            j += 1
        out.append(f"{ns[i]}" if i == j else f"{ns[i]}-{ns[j]}")
        i = j + 1
    return ",".join(out)


def is_prime(n):
    if n < 2:
        return False
    if n % 2 == 0:
        return n == 2
    i = 3
    while i * i <= n:
        if n % i == 0:
            return False
        i += 2
    return True


def values(bits, orig, avoid, spread=False):
    """4 distinct primes, hence pairwise coprime, none of them orig or in
    avoid: the two nearest orig at the same distance on either side, else
    the two nearest it; the next one from 5/2 of it, and 16 past it; the
    one before 2/5 of it. Those the range does not have, and all 4 with
    spread, near 1/8, 3/8, 5/8 and 7/8 of the range."""
    top = 1 << bits
    out = []

    def ok(n):
        return 2 <= n < top and n != orig and n not in avoid and n not in out \
            and is_prime(n)

    if not spread:
        for d in range(1, top):
            if orig - d < 2 or orig + d >= top:
                break
            if ok(orig - d) and ok(orig + d):
                out += [orig - d, orig + d]
                break
        d = 1
        while len(out) < 2 and (orig - d >= 2 or orig + d < top):
            for n in (orig - d, orig + d):
                if len(out) < 2 and ok(n):
                    out.append(n)
            d += 1
        n = max(orig * 5 // 2, orig + 16)
        while n < top and not ok(n):
            n += 1
        if n < top:
            out.append(n)
        n = orig * 2 // 5
        while n >= 2 and not ok(n):
            n -= 1
        if n >= 2:
            out.append(n)
    for k in range(4):
        if len(out) == 4:
            break
        n = (2 * k + 1) * top // 8
        while not ok(n):
            n += 1
        out.append(n)
    return out


def input_bits(key):
    kind = key.split(":")[0]
    return int(kind[4:]) if kind.startswith("mmio") else 16


def nvram_pairs(path):
    """The key=value entries of an nvram text, one a line or NUL-terminated
    (a stock firmware's file)."""
    pairs = {}
    for line in re.split(r"[\n\0]", open(path, errors="replace").read()):
        key, eq, val = line.strip().partition("=")
        if eq:
            pairs[key] = val
    return pairs


def nvram_number(text):
    """(value, bits) of a number as an nvram writes it, or None: a hex one
    as wide as its digits, a decimal one as its value, in whole bytes."""
    if re.fullmatch(r"0[xX][0-9A-Fa-f]+", text):
        return int(text, 16), max(8, -(-4 * (len(text) - 2) // 8) * 8)
    if re.fullmatch(r"[0-9]+", text):
        v = int(text)
        return v, max(8, -(-v.bit_length() // 8) * 8)
    return None


def nvram_inputs(pairs):
    """The nvram's numbers as inputs, nvram:KEY or nvram:KEY[I] for the I-th
    of a comma list: (key, I, value, bits) of each."""
    out = {}
    for key, val in pairs.items():
        items = val.split(",")
        for i, item in enumerate(items):
            n = nvram_number(item)
            if n is not None:
                name = f"nvram:{key}" if len(items) == 1 else f"nvram:{key}[{i}]"
                out[name] = (key, i) + n
    return out


def nvram_change(pairs, inputs, name, v):
    """(key, value) of the nvram with input name changed to v, written as
    the nvram writes the number it replaces."""
    key, i = inputs[name][:2]
    items = pairs[key].split(",")
    old = items[i]
    if old[:2].lower() == "0x":
        digits = f"{v:0{len(old) - 2}x}"
        items[i] = old[:2] + (digits.upper() if re.search("[A-F]", old[2:]) else digits)
    else:
        items[i] = str(v)
    return key, ",".join(items)


def diff(base, run, noise, keep=0):
    """The outputs whose sequences differ, each as (output, first index
    that differs, base value there, run value there, base count, run
    count), and with keep the first keep differing values as [index, base
    value, run value], beyond the shorter sequence as None."""
    changed = []
    for out in sorted(set(base) | set(run)):
        if out in noise:
            continue
        a, b = base.get(out, []), run.get(out, [])
        if a == b:
            continue
        i = next((k for k in range(min(len(a), len(b))) if a[k] != b[k]),
                 min(len(a), len(b)))
        c = (out, i, a[i] if i < len(a) else None,
             b[i] if i < len(b) else None, len(a), len(b))
        if keep:
            at = lambda x, k: x[k] if k < len(x) else None
            c += ([[k, at(a, k), at(b, k)] for k in range(i, max(len(a), len(b)))
                   if at(a, k) != at(b, k)][:keep],)
        changed.append(c)
    return changed


def fmt_change(c):
    out, i, a, b, na, nb = c[:6]
    v = lambda x: "-" if x is None else f"{x:x}"
    s = f"{out} {v(a)}>{v(b)}"
    if i:
        s += f" @{i}"
    if na != nb:
        s += f" n={na}>{nb}"
    return s


def rax50v2_initrd(args, initrd, nvram=()):
    """build.sh's initramfs with the nvram's key=value changed, on
    --chanspec's chanspec."""
    chanspec = ["--chanspec", args.chanspec] if args.chanspec else []
    subprocess.run([sys.executable, os.path.join(RAX50V2, "initramfs.py"),
                    args.rax50v2, initrd, *chanspec, *nvram], check=True)


def northstar_zimage(args, d, zimage, nvram=()):
    """build.sh's Image with --nvram's nvram, key=value in nvram changed,
    compressed into zimage; d holds the Image meanwhile."""
    image = os.path.join(d, "Image.nvram")
    out = args.northstar
    with open(os.path.join(d, "zimage.err"), "w") as err:
        subprocess.run([sys.executable, os.path.join(NORTHSTAR, "nvram-image.py"),
                        os.path.join(out, "Image"), os.path.join(out, "System.map"),
                        os.path.join(out, "bcmutils.c"), args.nvram, image, *nvram],
                       stdout=subprocess.DEVNULL, stderr=err, check=True)
        subprocess.run([os.path.join(NORTHSTAR, "zimage.sh"), out, image, zimage],
                       stdout=subprocess.DEVNULL, stderr=err, check=True)
    os.unlink(image)


class Runner:
    def __init__(self, args):
        self.args = args
        self.qemu = shlex.split(args.qemu)
        self.boardx = [sys.executable, os.path.join(HERE, "boardx.py")]
        self.work = args.work or tempfile.mkdtemp(prefix="pmap-")
        os.makedirs(self.work, exist_ok=True)
        self.done = (NORTHSTAR_DONE if args.northstar else
                     RAX50V2_DONE if args.rax50v2 else DONE)
        if args.northstar:
            self.zimage = os.path.join(self.work, "zImage")
            northstar_zimage(args, self.work, self.zimage)
        if args.rax50v2:
            self.initrd = os.path.join(self.work, "initramfs.cpio")
            rax50v2_initrd(args, self.initrd)

    def run(self, name, sets=(), nvram=None):
        """One boot, with boardx.py's --set sets and the nvram's key=value
        nvram changed: (status, log path, run dir)."""
        d = os.path.join(self.work, name)
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d)
        sock, log = os.path.join(d, "s"), os.path.join(d, "access.log")
        cmd = self.boardx + ["--socket", sock, "--trace", self.args.trace_txt,
                             "--bar-size", f"{self.args.bar_size:#x}",
                             "--d11-offset", f"{self.args.d11_offset:#x}",
                             "--log", log, "--report", os.path.join(d, "report.txt")]
        for s in sets:
            cmd += ["--set", s]
        if self.args.chip:
            cmd += ["--chip", self.args.chip]
        if self.args.bus:
            cmd += ["--bus", self.args.bus]
        if self.args.d11 is not None:
            cmd += ["--d11", f"{self.args.d11:#x}", "--corerev", str(self.args.corerev)]
        if self.args.hold:
            cmd += ["--hold"]
        if self.args.northstar and nvram:
            zimage = os.path.join(d, "zImage")
            northstar_zimage(self.args, d, zimage, [f"{k}={v}" for k, v in nvram.items()])
        if self.args.rax50v2 and nvram:
            initrd = os.path.join(d, "initramfs.cpio")
            rax50v2_initrd(self.args, initrd, [f"{k}={v}" for k, v in nvram.items()])
        bd = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                              stderr=open(os.path.join(d, "boardx.err"), "w"))
        for _ in range(200):
            if os.path.exists(sock) or bd.poll() is not None:
                break
            time.sleep(0.05)
        console = os.path.join(d, "console.log")
        if self.args.northstar:
            status = self.boot_northstar(sock, console, zimage if nvram else self.zimage)
        elif self.args.rax50v2:
            status = self.boot_rax50v2(sock, console, initrd if nvram else self.initrd)
        else:
            status = self.boot_pc(sock, console)
        try:
            bd.wait(timeout=10)
        except subprocess.TimeoutExpired:
            bd.kill()
        if status == "ok":
            with open(console, errors="replace") as con:
                text = con.read()
            if self.done not in text:
                status = "panic" if "Kernel panic" in text else "nodone"
        return status, log, d

    def boot_pc(self, sock, console):
        """build-guest.sh's guest on a PC, which powers off at its end."""
        q = self.qemu + (["-L", self.args.bios] if self.args.bios else []) + [
            "-M", "pc", "-m", "512", "-nographic", "-vga", "none", "-nic", "none",
            "-no-reboot"]
        q += ["-enable-kvm"] if self.args.kvm else ["-icount", "shift=0,sleep=off"]
        q += ["-kernel", self.args.kernel, "-initrd", self.args.initrd,
              "-append", f"{CMDLINE} WAIT={self.args.wait:g} SCAN={int(self.args.scan)}",
              "-device", f"bcm-board,socket={sock},bar-size={self.args.bar_size:#x},"
              f"{self.args.device}"]
        with open(console, "w") as con:
            try:
                subprocess.run(q, stdout=con, stderr=subprocess.STDOUT,
                               stdin=subprocess.DEVNULL, timeout=self.args.timeout)
            except subprocess.TimeoutExpired:
                return "timeout"
        return "ok"

    def boot_rax50v2(self, sock, console, initrd):
        """init.c on the bcm63178 board, the WLAN's line on SPI 46, its D11
        MAC's in the RAX50v2's device tree; the board has no PSCI to power
        off with, so QEMU stops at init.c's end."""
        d = self.args.rax50v2
        q = self.qemu + ["-M", f"bcm63178,wlan-socket={sock},wlan-irq=46", "-m", "512",
                         "-nographic", "-no-reboot", "-icount", "shift=1,sleep=off",
                         "-kernel", os.path.join(d, "zImage"),
                         "-dtb", os.path.join(d, "rax50v2.dtb"), "-initrd", initrd,
                         "-append", RAX50V2_CMDLINE]
        return self.boot_until_done(q, console)

    def boot_northstar(self, sock, console, zimage):
        """init.c on the bcm4708 board, as run.sh boots it, the board on
        PCIe 0; the guest does not stop, so QEMU does at init.c's end."""
        q = self.qemu + ["-M", "bcm4708", "-m", "128M", "-nographic",
                         "-icount", "shift=1,sleep=off", "-kernel", zimage,
                         "-device", f"bcm-board,socket={sock},bus=pcie0,"
                         f"bar-size={self.args.bar_size:#x},{self.args.device}"]
        return self.boot_until_done(q, console)

    def boot_until_done(self, q, console):
        """QEMU's command q until it exits or the console has the done
        marker."""
        status = "timeout"
        with open(console, "w") as con:
            p = subprocess.Popen(q, stdout=con, stderr=subprocess.STDOUT,
                                 stdin=subprocess.DEVNULL)
            end = time.time() + self.args.timeout
            while time.time() < end:
                if p.poll() is not None:
                    status = "ok"
                    break
                with open(console, errors="replace") as f:
                    if self.done in f.read():
                        status = "ok"
                        break
                time.sleep(1)
            p.terminate()
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        return status


def enumerate_inputs(reads, polls, per_read, only, in_polls, window):
    """(input, reads, baseline value, baseline values) of the map: the
    register's reads outside its polls, or with in_polls those in them;
    reads is None for all of them, else as boardx.py's @. Only the reads
    in window, (input key, number) of each, count."""
    rx = re.compile(only) if only else None
    for key in sorted(reads):
        if rx and not rx.search(key):
            continue
        vals = reads[key]
        polled = polls.get(key, set())
        ns = [n for n in range(1, len(vals) + 1) if (n in polled) == in_polls]
        ns = [n for n in ns if (key, n) in window]
        if not ns:
            continue
        if per_read:
            for n in ns[:per_read]:
                yield key, str(n), vals[n - 1], {vals[n - 1]}
        else:
            spec = None if len(ns) == len(vals) else read_spec(ns)
            yield key, spec, vals[ns[0] - 1], {vals[n - 1] for n in ns}


def input_reads(spec, reads):
    """The input and the numbers of its reads of INPUT or INPUT@READS, as
    the baseline has them."""
    key, _, at = spec.partition("@")
    kind, idx = key.split(":")
    key = f"{kind}:{int(idx, 0):#x}"
    if key not in reads:
        raise ValueError("the baseline does not read it")
    ns = parse_reads(at) if at else range(1, len(reads[key]) + 1)
    if not 1 <= min(ns) <= max(ns) <= len(reads[key]):
        raise ValueError(f"the baseline reads it {len(reads[key])} times")
    return key, ns


def file_lines(path):
    """(number, line) of each line of a file that is not empty once its #
    comment is cut."""
    with open(path) as f:
        for i, line in enumerate(f, 1):
            line = line.split("#")[0].strip()
            if line:
                yield i, line


def reads_file(path, order, reads):
    """The reads a file names, (input key, number) of each: per line a
    baseline read's number as in reads.tsv or a range of them, 2538-2627,
    or an input with its reads, radio:0x214@1-3,72, or without, all of
    them. # starts a comment."""
    out = set()
    for i, line in file_lines(path):
        try:
            if line[0].isdigit():
                a, _, b = line.partition("-")
                a, b = int(a), int(b or a)
                if not 1 <= a <= b <= len(order):
                    raise ValueError(f"the baseline reads 1-{len(order)}")
                out.update(order[a - 1:b])
                continue
            key, ns = input_reads(line, reads)
            out.update((key, n) for n in ns)
        except ValueError as e:
            sys.exit(f"pmap: {path}:{i}: {line}: {e}")
    return out


def sets_file(path, reads, nvram):
    """The runs a file names, (input key, reads, baseline value, value) of
    each: boardx.py's --set, INPUT=VALUE or INPUT=VALUE@READS, one or more
    per line, or a number of the nvram, nvram:KEY=VALUE or
    nvram:KEY[I]=VALUE. # starts a comment."""
    runs = []
    for i, line in file_lines(path):
        for word in line.split():
            try:
                spec, _, val = word.partition("=")
                if spec.startswith("nvram:"):
                    if spec not in nvram:
                        raise ValueError("not a number of --nvram's")
                    v = int(val, 0)
                    if not 0 <= v < 1 << nvram[spec][3]:
                        raise ValueError(f"not a {nvram[spec][3]}-bit value")
                    runs.append((spec, None, nvram[spec][2], v))
                    continue
                val, _, at = val.partition("@")
                key, ns = input_reads(spec + ("@" + at if at else ""), reads)
                v = int(val, 0)
                if not 0 <= v < 1 << input_bits(key):
                    raise ValueError(f"not a {input_bits(key)}-bit value")
            except ValueError as e:
                sys.exit(f"pmap: {path}:{i}: {word}: {e}")
            runs.append((key, read_spec(ns) if at else None,
                         reads[key][min(ns) - 1], v))
    return runs


def nvram_runs(args, nvram):
    """The nvram map's runs: each number of the nvram that --only keeps,
    with its 4 values."""
    rx = re.compile(args.only) if args.only else None
    return [(name, None, orig, v)
            for name, (_, _, orig, bits) in sorted(nvram.items())
            if not rx or rx.search(name)
            for v in values(bits, orig, {orig}, args.spread)]


def mapped_runs(args, reads, polls, order):
    """The map's runs: each input of the baseline's reads that --from,
    --to, --reads, --only and --polls keep, with its 4 values."""
    first = 1 if args.first is None else args.first
    last = len(order) if args.last is None else args.last
    if not 1 <= first <= last <= len(order):
        sys.exit(f"pmap: --from {first} --to {last}: the baseline reads "
                 f"1-{len(order)}, see {args.out}/reads.tsv")
    window = set(order[first - 1:last])
    if args.reads:
        listed = reads_file(args.reads, order, reads)
        window &= listed
        other = sum((n in polls.get(k, ())) != args.polls for k, n in listed)
        if other:
            print(f"pmap: {other} of {args.reads}'s reads "
                  f"{'outside polls' if args.polls else 'in polls'} left as captured"
                  f"{'' if args.polls else ' (--polls changes them)'}", flush=True)
    if (first, last) != (1, len(order)):
        print(f"pmap: reads {first}-{last} of {len(order)}", flush=True)

    runs = []
    for key, n, orig, avoid in enumerate_inputs(reads, polls, args.per_read,
                                                args.only, args.polls, window):
        for v in values(input_bits(key), orig, avoid, args.spread):
            runs.append((key, n, orig, v))
    return runs


def write_outputs(out_dir):
    """outputs.tsv from map.jsonl: each output and the inputs that change
    it."""
    by_out = {}
    with open(os.path.join(out_dir, "map.jsonl")) as f:
        for line in f:
            r = json.loads(line)
            if r["status"] != "ok":
                continue
            inp = r["input"] + (f"@{r['read']}" if r["read"] else "")
            for c in r["changed"]:
                by_out.setdefault(c[0], {}).setdefault(inp, []).append(r["value"])
    with open(os.path.join(out_dir, "outputs.tsv"), "w") as f:
        f.write("output\tinputs\tchanged by (input: values)\n")
        for out in sorted(by_out, key=lambda o: (-len(by_out[o]), o)):
            ins = by_out[out]
            f.write(f"{out}\t{len(ins)}\t" + "; ".join(
                f"{i}: " + ",".join(f"{v:x}" for v in vs)
                for i, vs in sorted(ins.items())) + "\n")


def board_trace(traces, board):
    """The trace of BOARD, a file or a board's directory under TRACES."""
    path = board if os.path.exists(board) else os.path.join(traces, board)
    if os.path.isfile(path):
        return path
    if not os.path.isdir(path):
        sys.exit(f"pmap: no board or trace {board} in {traces}")
    found = sorted(os.path.join(r, f)
                   for r, _, fs in os.walk(os.path.join(path, "traces"))
                   for f in fs if f.endswith((".txt", ".txt.gz"))
                   and os.path.basename(r).startswith("mmio-attach"))
    if len(found) != 1:
        sys.exit(f"pmap: {path} has {len(found)} mmio-attach traces"
                 + "".join(f"\n  {f}" for f in found) + "\nname one as BOARD")
    return found[0]


def revinfo(trace):
    """wl-revinfo.txt in the trace's board directory, or None."""
    d = os.path.dirname(trace)
    while d and d != os.path.dirname(d):
        f = os.path.join(d, "wl-revinfo.txt")
        if os.path.exists(f):
            return dict(line.split()[:2] for line in open(f) if len(line.split()) >= 2)
        d = os.path.dirname(d)
    return None


def board_device(trace):
    """bcm-board's IDs from wl-revinfo.txt, the PCI revision the chip's."""
    info = revinfo(trace)
    if info is None:
        sys.exit(f"pmap: no wl-revinfo.txt above {trace}: give --device")
    return (f"device-id={info['deviceid']},subsys-vendor={info['boardvendor']},"
            f"subsys-id={info['boardid']},revision={info['chiprev']}")


def open_trace(path):
    return gzip.open(path, "rt") if path.endswith(".gz") else open(path)


def bar_size(trace):
    """The size of the trace's first mapping."""
    with open_trace(trace) as f:
        for line in f:
            if line.startswith("MAP "):
                return int(line.split()[5], 16)
    sys.exit(f"pmap: {trace} has no MAP line")


FIRMWARE = ("bios-256k.bin", "linuxboot_dma.bin", "kvmvapic.bin")
FIRMWARE_DIRS = ("/usr/share/seabios", "/usr/share/qemu", "/usr/share/qemu-kvm",
                 "/usr/local/share/qemu")


def cache_dir(name):
    return os.path.join(os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~/.cache")),
                        "b43-pmap", name)


def firmware(args):
    """QEMU's -L: the option's, else a directory in the cache with the
    system's firmware where it has it and fetch-firmware.sh's otherwise."""
    if args.bios:
        return args.bios
    d = cache_dir("firmware")
    os.makedirs(d, exist_ok=True)
    missing = []
    for f in FIRMWARE:
        dst = os.path.join(d, f)
        if os.path.exists(dst):
            continue
        if os.path.islink(dst):
            os.unlink(dst)
        src = next((os.path.join(s, f) for s in FIRMWARE_DIRS
                    if os.path.exists(os.path.join(s, f))), None)
        if src:
            os.symlink(src, dst)
        else:
            missing.append(f)
    if missing:
        print(f"pmap: fetching {', '.join(missing)} into {d}", flush=True)
        if subprocess.run([os.path.join(HERE, "fetch-firmware.sh"), d] + missing).returncode:
            sys.exit("pmap: fetch-firmware.sh failed; --bios takes QEMU's firmware directory")
    return d


def guest(args):
    """The guest's kernel and initramfs: the options', else build-guest.sh's
    in the cache."""
    if args.kernel and args.initrd:
        return args.kernel, args.initrd
    cache = cache_dir("guest")
    k, i = os.path.join(cache, "vmlinuz"), os.path.join(cache, "initrd.gz")
    if not (os.path.exists(k) and os.path.exists(i)):
        print(f"pmap: building the guest into {cache}", flush=True)
        if subprocess.run([os.path.join(HERE, "build-guest.sh"), cache]).returncode:
            sys.exit("pmap: build-guest.sh failed; --kernel and --initrd take a guest")
    return args.kernel or k, args.initrd or i


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("qemu", metavar="QEMU",
                    help="QEMU with bcm-board, a command line (split as a shell does)")
    ap.add_argument("traces", metavar="TRACES", help="b43-next-traces")
    ap.add_argument("board", metavar="BOARD",
                    help="a board's directory in TRACES, or a trace")
    ap.add_argument("-j", "--jobs", type=int, default=os.cpu_count())
    ap.add_argument("--bios", help="QEMU's -L (default: the system's firmware, "
                    "else fetch-firmware.sh's in ~/.cache/b43-pmap/firmware)")
    ap.add_argument("--kernel", help="the guest's kernel (default: build-guest.sh's)")
    ap.add_argument("--initrd", help="the guest's initramfs (default: build-guest.sh's)")
    ap.add_argument("--device", help="bcm-board's IDs (default: wl-revinfo.txt's)")
    ap.add_argument("--d11", type=lambda x: int(x, 0), metavar="ADDR",
                    help="model the D11 core at this backplane address (boardd.py's "
                    "virtual chip, its revision wl-revinfo.txt's corerev or --corerev)")
    ap.add_argument("--corerev", type=lambda x: int(x, 0))
    ap.add_argument("--d11-offset", type=lambda x: int(x, 0), metavar="OFF",
                    help="the D11 core's BAR0 offset, where its data ports are: 0 on a "
                    "PCI board, 0x1000 on the BCM63178's WLAN (default 0, 0x1000 "
                    "with --rax50v2)")
    ap.add_argument("--hold", action="store_true",
                    help="with --d11, a changed read is what the register holds from "
                    "then on (default: only that read changes, as with the replay)")
    ap.add_argument("--scan", action="store_true",
                    help="the guest asks wl for a scan once its interface is up, "
                    "so that it transmits (a guest of build-guest.sh with wscan)")
    ap.add_argument("--wait", type=float,
                    help="seconds the guest waits before it stops (default 0, 2 with --scan)")
    ap.add_argument("--out", help="default: map-BOARD")
    ap.add_argument("--work", help="the runs' directories (default: a temporary one)")
    ap.add_argument("--baselines", type=int, default=3)
    ap.add_argument("--per-read", type=int, default=0,
                    help="each of a register's first N reads its own input")
    ap.add_argument("--only", help="the inputs matching this regex only")
    ap.add_argument("--from", dest="first", type=int, metavar="N",
                    help="change only the baseline's reads from its N-th on "
                    "(reads.tsv numbers them)")
    ap.add_argument("--to", dest="last", type=int, metavar="M",
                    help="change only the baseline's reads up to its M-th")
    ap.add_argument("--reads", metavar="FILE",
                    help="change only the reads FILE names, one per line: a number "
                    "as in reads.tsv, N-M, INPUT, INPUT@READS")
    ap.add_argument("--sets", metavar="FILE",
                    help="make the runs FILE names instead of the map's, one or "
                    "more per line: INPUT=VALUE, INPUT=VALUE@READS")
    ap.add_argument("--diffs", type=int, default=0, metavar="N",
                    help="map.jsonl keeps each output's first N differing values, "
                    "not only its first")
    ap.add_argument("--spread", action="store_true",
                    help="values spread over the register's range, not around "
                    "its baseline value")
    ap.add_argument("--polls", action="store_true",
                    help="change the reads in polls only, all others as captured "
                    "(default: the other way round); out default map-BOARD-polls")
    ap.add_argument("--chip", help="the board has this chip's backplane (boardd.py "
                    "--chip): its models answer the attach")
    ap.add_argument("--bus", metavar="FILE",
                    help="the chip's backplane from a bus file instead (boardd.py --bus)")
    ap.add_argument("--northstar", metavar="OUT",
                    help="the guest is DD-WRT's wl on the bcm4708 board, build.sh's "
                    "OUT; QEMU a qemu-system-arm")
    ap.add_argument("--rax50v2", metavar="DIR",
                    help="the guest is wlshim's wl on the bcm63178 board, "
                    "reverbd's qemu/rax50v2/build.sh's DIR; QEMU a qemu-system-arm")
    ap.add_argument("--chanspec", metavar="CS",
                    help="with --rax50v2, the chanspec wlshim sets before its up "
                    "(reverbd's qemu/rax50v2/wlshim-chanspec.patch), e.g. 0xd024")
    ap.add_argument("--nvram", metavar="FILE",
                    help="with --northstar or --rax50v2, the guest's nvram: key=value "
                    "lines or NUL-terminated entries")
    ap.add_argument("--nvram-map", action="store_true",
                    help="map the nvram's numbers instead of the board's reads; "
                    "out default map-BOARD-nvram")
    ap.add_argument("--timeout", type=int,
                    help="seconds per run (default 300, 900 with --northstar or "
                    "--rax50v2)")
    ap.add_argument("--kvm", action="store_true",
                    help="KVM instead of TCG with -icount: faster, runs do not repeat")
    ap.add_argument("--keep", action="store_true", help="keep each run's directory")
    ap.add_argument("--dry-run", action="store_true", help="list the inputs and stop")
    args = ap.parse_args()
    if args.sets and (args.per_read or args.only or args.first is not None or
                      args.last is not None or args.reads or args.spread or
                      args.polls):
        ap.error("--sets names its runs: no --per-read, --only, --from, --to, "
                 "--reads, --spread or --polls")
    if args.northstar and args.rax50v2:
        ap.error("--northstar or --rax50v2, not both")
    guest_arm = args.northstar or args.rax50v2
    if bool(guest_arm) != bool(args.nvram):
        ap.error("--northstar or --rax50v2 and --nvram go together")
    if guest_arm and (args.scan or args.wait is not None or args.kvm or
                      args.kernel or args.initrd or args.bios):
        ap.error("--northstar and --rax50v2 boot init.c: no --scan, --wait, --kvm, "
                 "--kernel, --initrd or --bios")
    if args.chanspec and not args.rax50v2:
        ap.error("--chanspec goes with --rax50v2")
    if args.d11_offset is None:
        args.d11_offset = 0x1000 if args.rax50v2 else 0
    if args.nvram_map and not args.nvram:
        ap.error("--nvram-map maps --nvram's numbers")
    if args.nvram_map and (args.sets or args.per_read or args.first is not None or
                           args.last is not None or args.reads or args.polls):
        ap.error("--nvram-map changes no read: no --sets, --per-read, --from, "
                 "--to, --reads or --polls")
    args.out_given = args.out is not None
    if args.wait is None:
        args.wait = 2 if args.scan else 0
    if args.timeout is None:
        args.timeout = 900 if guest_arm else 300
    nvram = nvram_pairs(args.nvram) if args.nvram else {}
    nvram_in = nvram_inputs(nvram)

    args.trace = board_trace(args.traces, args.board)
    if not args.rax50v2:
        args.device = args.device or board_device(args.trace)
    if args.d11 is not None and args.corerev is None:
        info = revinfo(args.trace)
        if info is None:
            sys.exit("pmap: --d11 without wl-revinfo.txt: give --corerev")
        args.corerev = int(info["corerev"], 0)
    args.bar_size = bar_size(args.trace)
    args.out = args.out or "map-" + re.sub(r"\.txt(\.gz)?$", "",
                                           args.board.strip(os.sep)).replace(os.sep, "-")
    if args.polls and not args.out_given:
        args.out += "-polls"
    if args.nvram_map and not args.out_given:
        args.out += "-nvram"
    if not guest_arm:
        args.kernel, args.initrd = guest(args)
        if args.scan and b"bin/wscan" not in gzip.open(args.initrd).read():
            sys.exit(f"pmap: {args.initrd} has no wscan: build-guest.sh builds it, "
                     f"delete {cache_dir('guest')} or give --initrd")
        args.bios = firmware(args)
    print(f"pmap: {args.trace}, {args.device or 'bcm63178'}, BAR0 {args.bar_size:#x}, "
          f"out {args.out}", flush=True)

    os.makedirs(args.out, exist_ok=True)
    runner = Runner(args)
    if args.trace.endswith(".gz"):
        args.trace_txt = os.path.join(runner.work, "trace.txt")
        if not os.path.exists(args.trace_txt):
            with gzip.open(args.trace) as src, open(args.trace_txt, "wb") as dst:
                shutil.copyfileobj(src, dst)
    else:
        args.trace_txt = os.path.abspath(args.trace)

    # The baselines, in parallel: the reference and the noise
    with concurrent.futures.ThreadPoolExecutor(args.jobs) as ex:
        bases = list(ex.map(lambda i: runner.run(f"base{i}"), range(args.baselines)))
    for i, (status, log, d) in enumerate(bases):
        if status != "ok":
            sys.exit(f"pmap: baseline {i} {status}, see {d}/console.log")
    parsed = [parse_log(log, args.d11_offset) for _, log, _ in bases]
    reads, base_out, polls = parsed[0][:3]
    order = parsed[0][3]
    noise = set()
    for _, out, *_ in parsed[1:]:
        noise |= {o for o in set(base_out) | set(out)
                  if base_out.get(o) != out.get(o)}
    with open(os.path.join(args.out, "baseline.json"), "w") as f:
        json.dump({"noise": sorted(noise),
                   "outputs": {o: len(v) for o, v in base_out.items()},
                   "inputs": {k: len(v) for k, v in reads.items()},
                   "polls": {k: read_spec(v) for k, v in sorted(polls.items())}},
                  f, indent=1)
    in_polls = ("changed where --sets names them" if args.sets else
                "left as captured, the nvram's numbers changed" if args.nvram_map else
                "the only ones changed" if args.polls else "left as captured")
    print(f"pmap: {len(reads)} registers read, {len(base_out)} written, "
          f"{len(noise)} of them noise: {', '.join(sorted(noise)) or '-'}; "
          f"{sum(len(v) for v in polls.values())} reads in polls of "
          f"{len(polls)} registers, {in_polls}", flush=True)

    with open(os.path.join(args.out, "reads.tsv"), "w") as f:
        f.write("read\tinput\tits read\tvalue\tpoll\n")
        for i, (key, n) in enumerate(order, 1):
            f.write(f"{i}\t{key}\t{n}\t{reads[key][n - 1]:x}\t"
                    f"{'poll' if n in polls.get(key, ()) else ''}\n")
    runs = (sets_file(args.sets, reads, nvram_in) if args.sets else
            nvram_runs(args, nvram_in) if args.nvram_map else
            mapped_runs(args, reads, polls, order))
    print(f"pmap: {len(runs)} runs", flush=True)
    if args.dry_run:
        for key, n, orig, v in runs:
            print(f"{key}{'@' + n if n else ''}\t{orig:x}\t{v:x}")
        return

    jsonl = os.path.join(args.out, "map.jsonl")
    tsv = os.path.join(args.out, "map.tsv")
    done = set()
    if os.path.exists(jsonl):
        with open(jsonl) as f:
            for line in f:
                r = json.loads(line)
                done.add((r["input"], r["read"], r["value"]))
    todo = [r for r in runs if (r[0], r[1], r[3]) not in done]
    new_tsv = not os.path.exists(tsv)
    fj, ft = open(jsonl, "a"), open(tsv, "a")
    if new_tsv:
        ft.write("input\tread\tbaseline\tvalue\tstatus\tchanged\toutputs\n")
    lock = threading.Lock()
    t0, count = time.time(), [0]

    def one(item):
        i, (key, n, orig, v) = item
        if key.startswith("nvram:"):
            k, text = nvram_change(nvram, nvram_in, key, v)
            status, log, d = runner.run(f"r{i}", nvram={k: text})
        else:
            status, log, d = runner.run(f"r{i}", [f"{key}={v:#x}" + (f"@{n}" if n else "")])
        changed = []
        if status == "ok":
            changed = diff(base_out, parse_log(log, args.d11_offset)[1], noise, args.diffs)
        if not args.keep:
            shutil.rmtree(d, ignore_errors=True)
        with lock:
            fj.write(json.dumps({"input": key, "read": n, "baseline": orig,
                                 "value": v, "status": status,
                                 "changed": changed}) + "\n")
            fj.flush()
            shown = "; ".join(fmt_change(c) for c in changed[:20])
            if len(changed) > 20:
                shown += f"; ... {len(changed) - 20} more"
            ft.write(f"{key}\t{n or 'all'}\t{orig:x}\t{v:x}\t{status}\t"
                     f"{len(changed)}\t{shown}\n")
            ft.flush()
            count[0] += 1
            el = time.time() - t0
            print(f"pmap: {count[0]}/{len(todo)} {key}{'@' + n if n else ''}={v:x} "
                  f"{status} {len(changed)} changed, "
                  f"eta {el / count[0] * (len(todo) - count[0]) / 60:.0f} min",
                  flush=True)

    with concurrent.futures.ThreadPoolExecutor(args.jobs) as ex:
        list(ex.map(one, enumerate(todo)))
    fj.close()
    ft.close()
    write_outputs(args.out)
    print(f"pmap: done, {args.out}/map.tsv and outputs.tsv")


if __name__ == "__main__":
    main()
