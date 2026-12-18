"""
The D11 PSM instruction set of core revision 65 (the BCM4366c0's ucode65 and
ucodex65, ucode 1128.13905), on top of psm15.py.

CONFIRMED (from the blobs, with b43-dasm --arch 15):
  - the instruction words, as the firmware writes them to the ucode memory
    (dongled.py's trace of its upload) and as b67-fwcutter writes them, are
    arch15's: ucode65's 5393 codewords and ucodex65's 1084 leave bits 63:51
    clear, and b43-dasm --arch 15 decodes them but for the opcodes below.

HIGH CONFIDENCE (from where the blobs use them):
  - the two-operand jumps are at 0x090..0x09D, arch15's 0x0D0..0x0DD less
    0x40: their third operand is a target in the program (0x009's jumps to
    0x00F, past the code after it), and the arch15 opcodes are not in the
    blobs (ucode65 has 624 of them). The add and sub families are at
    0x180..0x183 and 0x190..0x193, 419 and 105 instructions with a
    destination; 0x1C0 and 0x1D0 are there once and three times.

  - 0x102 and 0x103 ("bus" here) start a transaction of the PHY or the
    radio: their destination is SPR 0x02F (the PHY, data SPR 0x019) or 0x034
    (the radio, data SPR 0x031), whose bit 15 the code waits on to clear
    before and after; the first operand is the register, the second 0x20 to
    write the data SPR to it (0x0A1's, after the data is set) and 0 to read
    it (0x09D's, the data read after it), 0xFC00 in 0x103's reads of PHY
    registers 0x00F and 0x010, the AC-PHY's table data, after the table's
    address. How they encode the command in the SPR is not known: the
    profile's (core.py, CMD64) is this interpreter's.

  - The offset registers of [imm,offN] operands are SPRs 0x350.., not
    arch15's 0x060..: the TX path sets SPR 0x350 to the shared memory word
    it copies a TX header to, less 0x18 (0x01AB, 0x01B9), then reads the
    header's chanspec as [0x1B,off0] (0x0389) and compares it with the
    channel's; SPR 0x060..0x062 it tests as flags (0x0001..0x0003).
  - [imm,offN] is imm's bits 5:0 from the offset register 2N + bit 6,
    SPR 0x350..0x35D: the ucode loads pointers into all of them, and SPR
    0x358 and 0x35D it never reads but through such operands. With it the
    TX header's current rate block, SPR 0x351 at 0x02CC..0x02D4, is the one
    [0x40..0x49,off0] read (0x01E2, 0x03A5: its PHY control word); the MPDU
    header, SPR 0x354 at 0x01D6, is [k,off2], whose frame control bit 10
    (More Fragments) keeps a frame's slot at its end (0x0904); SPR 0x35C,
    never written, is low off6, never used.

Inference: 0x002 (twice in ucode65, operands r0, r0, 0) is a nap, as
arch15's 0x001: one starts the main loop (0x003B), where a wake-up from the
hardware is what the loop waits for.

Not known, kept as unknown instructions (ucode65, ucodex65): 0x070 and 0x071 (3, 0, a target in their third operand), 0x082 (1, 0),
0x0B0 and 0x0B1 (6, 6, a target in their third operand: 0x21F's to itself
while SPR 0x3E8 is not 0).
"""

import dataclasses
import sys

import psm15
import psmlib

NAME = "arch64"
TOP_BIT = psm15.TOP_BIT

OPCODES = {**{0x090 + n: 0x0D0 + n for n in range(0xE)},
           **{0x180 + n: 0x1C0 + n for n in range(4)},
           **{0x190 + n: 0x1D0 + n for n in range(4)}}
OPCODE_SHIFT = 39
OPCODE_MASK = 0xFFF
BUS_OPCODES = (0x102, 0x103)
OFFSET0 = 0x350
NAP64 = 0x002
BUS_WRITE = 0x20


OFFSET_HIGH = 0x40


def offset_operand(op):
    """[imm,offN]: imm's bits 5:0 from the offset register 2N + bit 6."""
    if op is None or op.kind != "imem":
        return op
    return psmlib.Operand("imem", None, offset=op.offset & ~OFFSET_HIGH,
                          idxreg=2 * op.idxreg + bool(op.offset & OFFSET_HIGH))


def decode_instr(word: int, logical_addr: int):
    opcode = (word >> OPCODE_SHIFT) & OPCODE_MASK
    if opcode in OPCODES:
        word = word & ~(OPCODE_MASK << OPCODE_SHIFT) | OPCODES[opcode] << OPCODE_SHIFT
    if opcode == NAP64:
        return psmlib.Instr(logical_addr, opcode, None, None, None, "nap", {})
    ins = psm15.decode_instr(word, logical_addr)
    ins = dataclasses.replace(ins, op0=offset_operand(ins.op0), op1=offset_operand(ins.op1),
                              op2=offset_operand(ins.op2))
    if opcode in BUS_OPCODES:
        ins = dataclasses.replace(ins, mnem="bus")
    return ins


def load_program(path: str):
    return [decode_instr(w, i) for i, w in enumerate(psmlib.read_codewords(path, TOP_BIT))]


class PSM(psm15.PSM):
    """`buses` are the profile's (core.IndirectBus), which vchip sets."""
    ISA_MNEMS = psm15.PSM.ISA_MNEMS | {"bus"}
    OFFSET0 = OFFSET0
    buses = ()

    def execute_isa(self, instr):
        if instr.mnem != "bus":
            return super().execute_isa(instr)
        for bus in self.buses:
            if ("spr", bus.addr_spr) == (instr.op2.kind, instr.op2.value):
                cmd = bus.command
                flag = cmd.write if self.read(instr.op1) & BUS_WRITE else cmd.read
                self.write(instr.op2, flag | cmd.busy | self.read(instr.op0) & cmd.addr_mask)
                return self.pc + 1, "BEST-EFFORT", "a bus transaction (psm64.py)"
        raise psmlib.HaltExecution(f"bus to {instr.op2!r}: no bus of the profile there")


if __name__ == "__main__":
    psmlib.cli(sys.modules[__name__], "ucode65.fw 0x0 20")
