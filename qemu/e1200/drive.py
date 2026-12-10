#!/usr/bin/env python3
"""The guest's shell on QEMU's serial socket, one command at a time:

    drive.py SOCKET LOG CMD...

Each command goes once the shell's prompt is back, the next after its
output; the console goes to LOG. CMD_TIMEOUT is the seconds a command may
take (default 600), the boot's prompt 120.
"""

import os
import socket
import sys
import time

PROMPT = b"# "


def connect(path):
    s = socket.socket(socket.AF_UNIX)
    for _ in range(100):
        try:
            s.connect(path)
            return s
        except OSError:
            time.sleep(0.1)
    sys.exit(f"drive.py: no {path}")


def prompt(s, log, timeout):
    """Read up to a prompt at the start of a line."""
    buf = b""
    end = time.time() + timeout
    s.settimeout(0.5)
    while time.time() < end:
        try:
            data = s.recv(4096)
        except socket.timeout:
            continue
        if not data:
            return False
        log.write(data)
        log.flush()
        buf = (buf + data)[-64:]
        if buf.endswith(PROMPT) and (len(buf) == len(PROMPT) or
                                     buf[-len(PROMPT) - 1] in b"\r\n"):
            return True
    return False


def main():
    path, logfile, *cmds = sys.argv[1:]
    timeout = float(os.environ.get("CMD_TIMEOUT", 600))
    s = connect(path)
    with open(logfile, "wb") as log:
        if not prompt(s, log, 120):
            sys.exit("drive.py: no prompt")
        for cmd in cmds:
            s.send(cmd.encode() + b"\n")
            if not prompt(s, log, timeout):
                sys.exit(f"drive.py: no prompt after {cmd}")


main()
