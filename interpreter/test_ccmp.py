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
"""crypto.py's CCMP against 802.11-2016's test vector (J.6.4)."""

import unittest

import crypto

KEY = bytes.fromhex("c97c1f67ce371185514a8a19f2bdd52f")
PN = 0xB5039776E70C
HEADER = bytes.fromhex("0848c32c0fd2e128a57c5030f1844408abaea5b8fcba8033")
PLAIN = bytes.fromhex("f8ba1a55d02f85ae967bb62fb6cda8eb7e78a050")
SEALED = bytes.fromhex("f3d0a2fe9a3dbf2342a643e43246e80c3c04d0197845ce0b16f97623")


class Ccmp(unittest.TestCase):
    def test_vector(self):
        mpdu = crypto.ccmp_encrypt(KEY, HEADER + PLAIN, PN)
        self.assertEqual(mpdu[len(HEADER) + 8:], SEALED)
        self.assertEqual(crypto.ccmp_open(KEY, mpdu, len(HEADER)), PLAIN)

    def test_bad_mic(self):
        mpdu = crypto.ccmp_encrypt(KEY, HEADER + PLAIN, PN)
        self.assertIsNone(crypto.ccmp_open(KEY, mpdu[:-1] + bytes([mpdu[-1] ^ 1]), len(HEADER)))


if __name__ == "__main__":
    unittest.main()
