"""
The D11 PSM instruction set of core revision 130 (the BCM63178's
ucode_mu130_1 and ucodex_mu130_1, 8478 and 6450 instructions, b67's
firmware files and what the RAX50v2's wl uploads to object spaces 0x300 and
0x308), with psm64.py's opcodes.

FROM THE BLOBS (both programs, no hardware measured):
  - A codeword has 54 bits: bits 63:54 are clear in all 14928, 53 is set in
    some. Fields: opcode bit[52:42] (11 bits), operand0 bit[41:28],
    operand1 bit[27:14], operand2 bit[13:0] (14 bits each). So split, every
    jump's target is in its program (3125 and 1714 of them), from PC 0 8363
    of 8478 and 6437 of 6450 words are reached, the rest short runs no jump
    leads to, and 96 and 201 opcodes are not psm64.py's.
  - An operand is arch15's widened by a bit: 0x0000-0x1FFF shared memory,
    0x2000-0x27FF SPR 0x000-0x7FF, 0x2F00-0x2F7F r0..r127 (r104 and r127
    used), the rest of 0x2800-0x2FFF indexed memory, 0x3000-0x3FFF a 12-bit
    signed immediate (0x480 and 0x710 used, 0xFF00 written -0x100).
  - [imm,offN]: N in bits 10:7, bit 6 the second register of its pair,
    bits 5:0 the offset: offset register 2N + bit 6, SPR 0x220 on. Of the
    uses whose last write in the 6 instructions before them is to SPR
    0x220..0x23F, 232 of 358 (main) and 588 of 958 (x) wrote that register,
    3 and 30 its pair's other. The boot clears shared memory 0x0000-0x1FFF
    through [0x00,off5] with SPR 0x225 counting down (0x1B2D..0x1B30).

HIGH CONFIDENCE (from where the blobs use them):
  - COND_TRUE is 0x5F: jext 0x5F is the commonest condition jump (447 and
    377), and no jnext tests it.
  - 0x0B0..0x0BD, as 0x090..0x09D, two operands and a target in operand2
    (all in the program, a median 3 from the jump); at 0x03C8..0x03CA two
    0x0B1 test SPRs 0x474 and 0x476 against 0, as the jne after them SPR
    0x478, all three to 0x03FE. What they compare is not known.

Inference: 0x002 with r0, r0, 0 is a nap, as psm64.py's: one (0x0033) is in
the main program's loop from 0x002C, the target of 17 jext 0x5F, the most.

Not known, kept as unknown instructions: 0x001 (its fields 0x400 or 0xC00,
0, 0 mostly: not arch15's nap), 0x020, 0x032 and 0x033 (a target in
operand2, the x program's), 0x060, 0x070, 0x071, 0x080, 0x081, 0x086, 0x105,
0x108, 0x109, 0x1A1, 0x1A4, 0x1A6, 0x1B1, 0x1B2, 0x1B4.
Not known either: bit 53, on 6418 of x's words and on the main program's
jumps, calls and returns but few of its others (the same low 53 bits carry
it in x and not in main), no linear function of the other bits and the
address; bit 41, operand0's top, on every jext 0x5F and some other jext and
jnext; rets with r2 in operand0 (two in each program, on the boot's path).
"""

import sys

import psm64
import psmlib

NAME = "arch130"
TOP_BIT = 54
OPCODE_SHIFT = 42
OPCODE_MASK = 0x7FF
FIELD_MASK = 0x3FFF
OFFSET0 = 0x220
COND_TRUE = 0x5F
TARGET2 = {*range(0x0B0, 0x0BE), 0x032, 0x033}  # unknown, a target in operand2


def decode_operand(raw: int) -> psmlib.Operand:
    if not raw & 0x2000:
        return psmlib.Operand("mem", raw)
    if raw & 0x3000 == 0x3000:
        v = raw & 0xFFF
        return psmlib.Operand("imm", v - 0x1000 if v & 0x800 else v)
    if raw & 0x3F80 == 0x2F00:
        return psmlib.Operand("reg", raw & 0x7F)
    if raw & 0x3800 == 0x2000:
        return psmlib.Operand("spr", raw & 0x7FF)
    return psmlib.Operand("imem", None, offset=raw & 0x3F,
                          idxreg=2 * (raw >> 7 & 0xF) + (raw >> 6 & 1))


def decode_instr(word: int, logical_addr: int):
    opcode = (word >> OPCODE_SHIFT) & OPCODE_MASK
    raw0, raw1, raw2 = (word >> 28) & FIELD_MASK, (word >> 14) & FIELD_MASK, word & FIELD_MASK
    if opcode == psm64.NAP64:
        return psmlib.Instr(logical_addr, opcode, None, None, None, "nap", {})
    if opcode == 0x004:
        return psmlib.Instr(logical_addr, opcode, None, None, None, "calls", {"label": raw2})
    if opcode == 0x005:
        return psmlib.Instr(logical_addr, opcode, None, None, None, "rets", {})
    if opcode in psm64.BUS_OPCODES:
        return psmlib.Instr(logical_addr, opcode, decode_operand(raw0), decode_operand(raw1),
                            decode_operand(raw2), "bus", {})
    if opcode in TARGET2:
        return psmlib.Instr(logical_addr, opcode, decode_operand(raw0), decode_operand(raw1),
                            None, f"unk_{opcode:03X}", {"label": raw2})
    if opcode == 0x001:
        return psmlib.decode_unknown(opcode, raw0, raw1, raw2, logical_addr, decode_operand)
    return (psmlib.decode_common(psm64.OPCODES.get(opcode, opcode), raw0, raw1, raw2,
                                 logical_addr, decode_operand, 0x7FF)
            or psmlib.decode_unknown(opcode, raw0, raw1, raw2, logical_addr, decode_operand))


def load_program(path: str):
    return [decode_instr(w, i) for i, w in enumerate(psmlib.read_codewords(path, TOP_BIT))]


class PSM(psm64.PSM):
    OFFSET0 = OFFSET0
    COND_TRUE = COND_TRUE


if __name__ == "__main__":
    psmlib.cli(sys.modules[__name__], "ucode_mu130_1.fw 0x0 20")
