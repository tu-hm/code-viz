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
    # program writes fd 1/2 itself => keep it stopped until viz-shim has read this line, or its next output can overtake it (§10.1)
    while struct.unpack("i", fcntl.ioctl(WIRE_FD, termios.FIONREAD, bytes(4)))[0]:
        os.sched_yield()  # sleep(10 µs) instead: 1,000 steps 0.2 s => 1.5 s in a 1-vCPU box
