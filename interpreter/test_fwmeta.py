#!/usr/bin/env python3
"""A version 2 microcode image (b43-asm %cap / %equiv / %log): the code
read without its metadata, and the metadata by tag. The images are the
bytes b43-asm writes for two instructions, with and without
%cap 0x1, %cap 0x4, %equiv 784, 2 and %log 0x019A, 64."""
import os, struct, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import psmlib

CODE = bytes.fromhex("8f001781 0000b064 02f00000 0003bfde")
META = bytes.fromhex("00010004 00000005 00020004 03100002 00030004 019a0040")


def image(ver, tail=b""):
    return struct.pack(">BBxxI", ord("u"), ver, len(CODE)) + CODE + tail


def main():
    d = tempfile.mkdtemp()
    plain, meta = os.path.join(d, "v1.fw"), os.path.join(d, "v2.fw")
    open(plain, "wb").write(image(1))
    open(meta, "wb").write(image(2, META))
    assert psmlib.read_codewords(meta, 1 << 48) == psmlib.read_codewords(plain, 1 << 48)
    records = psmlib.fw_meta(open(meta, "rb").read())
    assert struct.unpack(">I", records[1])[0] == 0x5
    assert struct.unpack(">HH", records[2]) == (784, 2)
    assert struct.unpack(">HH", records[3]) == (0x019A, 64)
    assert psmlib.fw_meta(open(plain, "rb").read()) == {}
    print("fwmeta: OK")


if __name__ == "__main__":
    main()
