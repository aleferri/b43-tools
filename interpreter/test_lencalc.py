"""txe.lencalc(): the length calculator's data symbols (SPR 0x229) and TX time
(SPR 0x225) against what the RT-AC56U's BCM4352 holds under 784.2."""
import txe

# (0x220 command, PLCP word 0, PLCP word 1, length) -> (0x229, 0x225); None:
# the chip value was not read
CHIP = [
    ((4, 0x0000, 0x0000, 1482), (0x01C9, 0x0748)),   # HT20 MCS 0, long GI
    ((4, 0x0000, 0x8000, 1482), (0x01C9, 0x0694)),   # HT20 MCS 0, short GI
    ((4, 0x0003, 0x0000, 1482), (0x0073, 0x01F0)),   # HT20 MCS 3, long GI
    ((4, 0x0003, 0x8000, 1482), (0x0073, 0x01C4)),   # HT20 MCS 3, short GI
    ((4, 0x0007, 0x8000, 1482), (0x002E, 0x00CC)),   # HT20 MCS 7, short GI
    ((4, 0x0087, 0x8000, 1482), (0x0016, 0x0074)),   # HT40 MCS 7, short GI
    ((4, 0x000F, 0x0000, 1482), (0x0017, None)),     # HT20 MCS 15
    ((2, 0x0009, 0x0000, 1482), (0x007C, None)),     # 24 Mb/s
    ((2, 0x100B, 0x0000, 0x0080), (0x002C, 0x00C4)),  # the idle beacon, 6 Mb/s
]


def test_lencalc_matches_the_chip():
    for args, (symbols, us) in CHIP:
        got = txe.lencalc(*args)
        assert got[0] == symbols, (args, got)
        if us is not None:
            assert got[1] == us, (args, got)


def test_lencalc_unknown_formats():
    assert txe.lencalc(8, 0, 0, 100) is None        # not a command it knows
    assert txe.lencalc(2, 0x0000, 0, 100) is None   # not an L-SIG rate


def test_lencalc_leaves_vht_alone():
    # 784.2 sends a single VHT frame with 0x220 = 6 and the VHT-SIG-A in 0x221 / 0x222 (b1hdr VHT20, 78 bytes)
    assert txe.lencalc(6, 0x07F4, 0x0480, 0x0052) is None


if __name__ == "__main__":
    test_lencalc_matches_the_chip()
    test_lencalc_unknown_formats()
    test_lencalc_leaves_vht_alone()
    print("ok")
