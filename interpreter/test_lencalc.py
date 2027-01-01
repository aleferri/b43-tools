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


# VHT frames, command 6 with the VHT-SIG-A in 0x221 / 0x222: TX time (0x225) as read back on the chip
VHT_CHIP = [
    ((6, 0x07F6, 0x9580, 0x008E), 0x0030),  # B1 784.2: VHT80 MCS 9 NSS 2 LDPC short GI, 142 bytes (b1sig80)
    ((6, 0x07F6, 0x8580, 0x008E), 0x0030),  # MCS 8, short GI
    ((6, 0x07F6, 0x4480, 0x008E), 0x0030),  # MCS 4, long GI
    ((6, 0x07F6, 0x1D80, 0x008E), 0x003C),  # MCS 1, short GI: the LDPC extra symbol
    ((6, 0x03F4, 0x0080, 0x0182), 0x0208),  # AC56U open ucode: VHT20 MCS 0 NSS 1 BCC, 386 bytes (ac56lat80s)
    ((6, 0x03F4, 0x0080, 0x0056), 0x0098),  # 86 bytes
]


def test_vht_psdu_matches_the_chip():
    # AC56U open ucode: VHT40 MCS 2 short GI BCC, 386 bytes -> 0x226 0x0061, 0x22B 0x0192 (ac56lc), 20 symbols (0x229 0x14)
    assert txe.vht_psdu(0x03F5, 0x2180, 0x0182) == (0x0061, 0x0192)
    assert txe.lencalc(6, 0x03F5, 0x2180, 0x0182)[0] == 0x14


def test_lsig_and_sigb_hi_match_the_chip():
    # L-SIG LENGTH = ceil((TX time - 20) / 4) * 3 - 3, read back in SPR 0x228 (ac56lc)
    for us, want in ((44, 0x000F), (80, 0x002A), (112, 0x0042), (104, 0x003C), (116, 0x0045)):
        assert max(0, -(-(us - 20) // 4) * 3 - 3) == want
    assert txe.VHT_SIGB_RSVD[1] == 0x0018 and txe.VHT_SIGB_RSVD[2] == 0x0060
    # ours at VHT40 MCS 2: TX time 0x70 = 112 us
    assert txe.lencalc(6, 0x03F5, 0x2180, 0x0182)[1] == 0x70


def test_lencalc_vht_matches_the_chip():
    for args, us in VHT_CHIP:
        got = txe.lencalc(*args)
        assert got is not None and got[1] == us, (args, got)


if __name__ == "__main__":
    test_lencalc_matches_the_chip()
    test_lencalc_unknown_formats()
    test_lencalc_vht_matches_the_chip()
    test_vht_psdu_matches_the_chip()
    test_lsig_and_sigb_hi_match_the_chip()
    print("ok")
