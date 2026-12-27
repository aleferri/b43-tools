#!/usr/bin/env python3
"""A version 2 microcode image (b43-asm %cap / %equiv / %log): the code
read without its metadata, and the metadata by tag."""
import os, struct, subprocess, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import psmlib

ASMDIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "assembler")
ASM = os.path.join(ASMDIR, "b43-asm")
SRC = """%arch 15
%start entry
%cap 0x1
%cap 0x4
%equiv 784, 2
%log 0x019A, 64
entry:
	mov	0x123, r1;
	jmp	entry;
"""


def build(src):
    d = tempfile.mkdtemp()
    s, o = os.path.join(d, "t.asm"), os.path.join(d, "t.fw")
    open(s, "w").write(src)
    env = dict(os.environ, PATH=ASMDIR + os.pathsep + os.environ.get("PATH", ""))
    subprocess.run([ASM, s, o], check=True, capture_output=True, env=env)
    return o


def main():
    with_meta = build(SRC)
    plain = build("\n".join(l for l in SRC.splitlines() if not l.startswith(("%cap", "%equiv", "%log"))) + "\n")
    data = open(with_meta, "rb").read()
    assert data[1] == 2 and open(plain, "rb").read()[1] == 1
    assert psmlib.read_codewords(with_meta, 1 << 48) == psmlib.read_codewords(plain, 1 << 48)
    meta = psmlib.fw_meta(data)
    assert struct.unpack(">I", meta[1])[0] == 0x5
    assert struct.unpack(">HH", meta[2]) == (784, 2)
    assert struct.unpack(">HH", meta[3]) == (0x019A, 64)
    print("fwmeta: OK")


if __name__ == "__main__":
    main()
