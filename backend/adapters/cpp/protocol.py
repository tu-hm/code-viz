import fcntl
import json
import os
import struct
import termios

WIRE_FD = 3

wire = os.fdopen(WIRE_FD, "w", buffering=1)
os.set_inheritable(WIRE_FD, False)


def send(msg):
    wire.write(json.dumps(msg, separators=(",", ":")) + "\n")
    while struct.unpack("i", fcntl.ioctl(WIRE_FD, termios.FIONREAD, bytes(4)))[0]:
        os.sched_yield()
