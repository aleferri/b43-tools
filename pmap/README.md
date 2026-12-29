# pmap — a perturbation map of a Broadcom driver

`pmap.py` boots a guest that loads a driver (`wl`, or anything the initramfs
loads) on b43-tools' board: QEMU's `bcm-board` device served by `boardx.py`,
which replays a capture's reads. It changes one input at a time, one read of
the board, to 4 other values, and records which of the driver's writes
change.

An input is a register as `replay.py` keys its reads: `phy:IDX`, `radio:IDX`,
`obj:IDX` (the index on the data port, at `--d11-offset`, the D11 core's
BAR0 offset: 0 on a PCI board, 0x1000 on the BCM63178's WLAN, whose
backplane is mapped whole) or `mmioBITS:OFF` (any other BAR0
offset, the SROM's words among them: `boardx.py` finds the SROM in the
capture by its CRC and serves the CRC a changed word makes in its last word,
so the driver does not reject it). Its values are 4 distinct primes, so
pairwise coprime, none of them its baseline value: the two nearest it at the
same distance on either side, one from 5/2 of it and one below 2/5 of it, so
37, 43, 101 and 13 for a register that reads 40.

An output is a register the driver writes: `PHY addr`,
`RAD addr`, `SHM idx+half/bits`, `MMIO off/bits`, `CFG off/bits` (the
vendor configuration registers); it changed when the sequence of values
written to it differs from the baseline's. A DMA ring's address is not one,
it is the guest's, and its pointer is the index of the descriptor.

With `--d11 ADDR` the board models the D11 core at that backplane address,
`boardd.py`'s virtual chip with its DMA (its revision `wl-revinfo.txt`'s
corerev, or `--corerev`), and what the driver puts in the DMA rings is an
output too: `TXD/RXD fifo ctrl1|ctrl2` of each descriptor the chip takes
(transmit) or the driver posts (receive), each 16-bit word of a frame the
driver queues, `TXn +off` (TX header and frame), and of what the chip sends,
`AIRn +off` (PLCP and frame). A changed read of a register the chip models
changes that read only, as with the replay; with `--hold` the register
holds it from then on, so a later read of a read/write register returns it
again. `--scan` has the guest ask wl for a scan once
its interface is up, so that it transmits its probe requests, and waits
`--wait` seconds (default 2) before it stops; the guest needs build-guest.sh's
`wscan`.

## What it needs

- QEMU built with reverbd's `qemu/` (github.com/aleferri/reverbd): `bcm-board`;
  for `--northstar` and `--rax50v2` its host scripts too, which `pmap.py`
  finds at `../../qemu` (this repository as reverbd's submodule) or at
  `$REVERBD_QEMU`;
- this repository's `interpreter/` (`board.py`, `boardd.py`, `replay.py`),
  which `pmap.py` finds next to its own directory;
- b43-next-traces;
- Python 3, and for the guest's first build curl, dpkg-deb (or ar and tar),
  zstd, cpio, make and gcc: the host's `gcc`, not the `gcc-13` Ubuntu's
  headers name, or `CC=gcc-14` in the environment;
- with `--northstar`, `build.sh`'s directory, `xz` and the cross binutils
  (`arm-linux-gnueabi-`, or `CROSS_COMPILE`) for `zimage.sh`.

## Running it

```sh
./pmap.py QEMU TRACES BOARD -j JOBS
./pmap.py qemu-system-x86_64 ../../b43-next-traces bcm43142-rev1/hp-2230 -j 16
./pmap.py qemu-system-x86_64 ../../b43-next-traces bcm43142-rev1/hp-2230 -j 16 \
    --d11 0x18001000 --scan
```

BOARD is a board's directory in TRACES, whose trace is its `mmio-attach`
capture and whose PCI IDs are its `wl-revinfo.txt`'s (the chip's revision as
the PCI one), or a trace itself; BAR0's size is the trace's first mapping's.
The results go to `map-BOARD` (`--out`). The guest is built once by
`build-guest.sh` from Ubuntu noble's packages (kernel 6.8.0-151,
`broadcom-sta-dkms`, `busybox-static`) into `~/.cache/b43-pmap/guest`;
`--kernel` and `--initrd` take another. A guest built before `wscan` has to
be built again for `--scan`: delete the cache.

QEMU's firmware (`bios-256k.bin`, `linuxboot_dma.bin`, `kvmvapic.bin`), for
a build without its own, is the system's where it has it
(`/usr/share/seabios`, `/usr/share/qemu`), the rest fetched once by
`fetch-firmware.sh` from Ubuntu noble's `seabios` and `qemu-system-data`
into `~/.cache/b43-pmap/firmware`; `--bios DIR` takes another. `--device`
overrides the IDs. With `--per-read N` each of a register's first N
reads is an input of its own (the RC calibration's code is read 4 times, the
last is the second pass's), otherwise all of a register's reads change
together. `--only REGEX` keeps the inputs it matches (`'^radio:'`,
`'^mmio16:0x3[89ab]'`); `--dry-run` lists the runs and stops.

A read in a poll, a register read twice or more in a row with nothing else
in between but writes that select it again (its data port's index rewritten
with the same value), is served as captured: what the driver does when a
poll does not end is a map of its own, `--polls`, which changes those reads
only, into `map-BOARD-polls`. A poll that ends at its first read is a read as
any other. The board serves a poll of the driver from one of the capture's,
however many reads it takes (`replay.py`): a read past the capture's poll
gets its last value again, and the driver's next poll the capture's next,
so a poll that goes on for a changed value ends at the read after it.

`--from N` and `--to M` keep the baseline's reads from its N-th or up to its
M-th, numbered over all registers as in `reads.tsv`: the fourth read of the
RC calibration's code alone, say, is `--from 2627 --to 2627` on the HP 2230.

`--reads FILE` keeps the reads a file names, one per line, `#` a comment: a
number as in `reads.tsv` (`2627`) or a range of them (`2538-2627`), an input
with its reads (`radio:0x214@1-3,72`) or without, all of them
(`radio:0x217`). A read of a poll in it stays as captured but with
`--polls`, and `pmap.py` says how many.

`--sets FILE` makes the runs a file names instead of the map's: per line one
or more of `boardx.py`'s `--set`, `INPUT=VALUE` or `INPUT=VALUE@READS`, each
a run of its own (`phy:0x4a5=0xbfac@6`), polls included. It takes none of
the options that choose the map's inputs and values.

Where the register's range has no room for one of the values, and for every
input with `--spread`, they are near 1/8, 3/8, 5/8 and 7/8 of the range. A
register whose reads change all together has its values around its first
read's; one read with values that differ, as the RC calibration's code (0,
0x700, 0x700, 0x708), wants `--per-read`, which takes each read's.

A run is one boot, about 15 s under TCG and 480 MB (about 80 s with `--d11
--scan` on the HP 2230, most of it the ucode); on the HP 2230's capture
the baseline reads 663 registers, so 2580 runs out of their polls, 45
minutes on 16 jobs, and 204 in them. With `--per-read 8` there are 7424. A
second invocation with the same `--out` runs only what is not in `map.jsonl`
yet.

The runs are TCG with `-icount`, which repeat. What the guest kernel still
randomizes, the DMA rings' addresses, differs between the `--baselines`
(default 3), and those outputs are left out of every comparison: they are
listed in `baseline.json`. `--kvm` is faster but runs do not repeat, so more
outputs fall out as noise.

`--chip NAME` gives the board that chip's backplane (`boardd.py --chip`),
whose models answer what the driver reads before a capture starts. `--bus
FILE` takes the chip from a bus file instead (`boardd.py --bus`), as
reverbd's `chips/bcm4360-rev0/bus.txt`. The PHY's version stays the
capture's: for a bus file with another, change the capture's reads of 0x3e0
to it.

## On the Northstar board

With `--northstar OUT` the guest is DD-WRT's `wl` 7.14.164.18 on the
bcm4708 board (reverbd's `qemu/northstar.md`) instead of `broadcom-sta` on a PC:
`build.sh`'s `OUT`, the nvram `--nvram FILE`'s `key=value` lines, the board
on PCIe 0 as `run.sh` puts it, QEMU a `qemu-system-arm` with `bcm4708`. A
run ends at `init.c`'s `init: done`, `--timeout` 900 s by default. `wl`
takes the radio's variables from the nvram, so a chip without SROM, as the
R7000's 4360, attaches there.

`--nvram-map` changes the nvram instead of the board's reads: each number in
it is an input, `nvram:KEY`, or `nvram:KEY[I]` for the I-th of a comma list,
with 4 values as a register's, its width a hex number's digits or a decimal
one's value, in whole bytes; written back as it was (`0xFF32` stays 4
uppercase digits). Each run compresses its own `zImage` (`zimage.sh`, about a
second). `--only '^nvram:pci/1/1/'` keeps the radio's; the default `--out` is
`map-BOARD-nvram`. `--sets` takes `nvram:KEY=VALUE` too.

```sh
./pmap.py qemu-system-arm ../../b43-next-traces cold-2g6.mmiotrace -j 16 \
    --northstar OUT --nvram r7000-guest.txt --chip 4360 \
    --device device-id=0x43a1,subsys-vendor=0x14e4,subsys-id=0x0661,revision=3 \
    --nvram-map --only '^nvram:pci/1/1/'
```

`cold-2g6.mmiotrace` is `wmt2mmiotrace.py`'s of the R7000's
`mmio-cold-2g6`; `r7000-guest.txt` the `pci/1/1/` lines of its `nvram.txt`
with `qemu_chanspec=6 boardnum=32 boardrev=0x1301 boardtype=0x0665` and a
MAC for `pci/1/1/macaddr`. The R7000's `wl-revinfo.txt` lists both radios,
so `--device` names the 2.4 GHz one.

## What it writes

- `map.tsv`: one row per run: input, reads (`all` or their numbers), baseline
  value, value, status, how many outputs changed, the first 20 of them as
  `OUTPUT base>run`, `@i` when the first difference is not the first write,
  `n=a>b` when the number of writes changed;
- `map.jsonl`: the same with every change, as its first differing value,
  and with `--diffs N` its first N as `[index, base, run]`, so a table
  written whole shows each entry the input moves;
- `outputs.tsv`: each output, the inputs that change it and with which
  values, the most changed first;
- `reads.tsv`: the baseline's reads in order: number, input, its read,
  value, whether in a poll;
- `baseline.json`: the noise, the outputs and the inputs with their counts,
  the polls' reads.

Status `ok` is a run whose guest got to its end; `timeout` (`--timeout`,
default 300 s), `panic` and `nodone` are left out of `outputs.tsv`. A value
that a poll never accepts can time a run out.

## One boot

`boot.sh QEMU MMIOTRACE DEVICE DIR [boardx.py options]` boots the guest
once on the board, with `boardx.py`'s `--set`, `--d11` and `--hold` as
given (several `--set` in one boot, where `--sets` makes a run of each),
into `DIR/access.log`; `SCAN=1` has it scan. `MPC=0` keeps the core up
after the up (`wlvar` sets wl's `mpc`), so that wl's watchdog runs, its
calibrations every 120 s included: with `WAIT=300` the BCM4313 makes two of
them. A guest built before `wlvar` has to be built again (boot.sh stops
on it). `acc2mmiotrace.py` writes an access log as an mmiotrace of BAR0,
which b43-next-trace-tools' `mmio2ops` decodes as a capture: b43-next's
`test/phy_lcn/vboard.sh` scores b43 that way on the CQ57's capture with
its SROM changed. The guest's `IOC=C=V,...` makes wl's ioctls, `VAR=NAME=V,...` sets
its integer iovars, `JOIN=SSID` has it join an open network and
`TX=DST,COUNT,LEN[,PRIO]` send UDP datagrams to an IPv4 address: with
boardx.py's `--d11 ... --ap`, wl associates to the virtual chip's AP and
transmits, `IOC=219=1` its frame bursting (WLC_SET_FAKEFRAG). The AP is on
`--ap-channel` (5 GHz above 14); with `--ap-ht 20`, `40+` or `40-` it is an
HT AP, wl sends it A-MPDUs and the log has each one's MPDUs, bytes, MCS,
width and guard interval (`AP A-MPDU`) and the HT capabilities wl
associates with.
`txhdr.py` lists the TX headers an access log's DMA was given, in the
pre-AC format of ucode 598 and later, one line per frame.

## Limits

The replay keys an MMIO register by its BAR0 offset, not by its backplane
address: the same offset under two windows is one input. The SHM's index is
the object window's whole word, selector included.
