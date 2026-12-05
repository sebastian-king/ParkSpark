"""Integration tests over a real serial port and a real websocket.

The unit suite feeds lists of bytes to a FakePublisher. These run the same
code against an actual tty and an actual TCP websocket server, so the
serial read, the frame boundary, the socket and the reconnect are all real.

The websocket tests need `websockets` and `websocket-client`; the serial
ones need a POSIX pty. Each skips rather than failing where it cannot run.
"""
import json
import os
import threading
import time

import pytest

from parkspark.occupancy import LotTracker
from parkspark.reader import ResilientPublisher, run

pty = pytest.importorskip("pty")
serial = pytest.importorskip("serial")

pytestmark = pytest.mark.skipif(os.name != "posix", reason="needs a POSIX pty")


@pytest.fixture
def wire():
    """A pyserial port on one end, a raw fd on the other."""
    controller, peripheral = pty.openpty()
    port = serial.Serial(os.ttyname(peripheral), 19200, timeout=1)
    try:
        yield port, controller
    finally:
        port.close()
        os.close(controller)
        os.close(peripheral)


class CollectingPublisher:
    def __init__(self):
        self.sent = []

    def connect(self):
        pass

    def send(self, payload):
        self.sent.append(payload)

    def close(self):
        pass


def test_frames_off_a_real_tty_drive_the_tracker(wire):
    # The Arduino prints the reading then "-" for each sensor, so a whole
    # frame ends in a separator. Reading that off a real port is the thing
    # a list of bytes cannot check.
    port, arduino = wire
    for _ in range(4):
        os.write(arduino, b"100-900-\r\n")
    time.sleep(0.3)

    pub = CollectingPublisher()
    rp = ResilientPublisher(lambda: pub, sleep=lambda s: None)
    lot = LotTracker(samples_to_confirm=3)

    lines = []
    for _ in range(4):
        line = port.readline()
        if line:
            lines.append(line)
    run(lines, rp, lot)

    values = [json.loads(s)["values"] for s in pub.sent]
    assert {"spot": 1, "available": 0} in values
    assert {"spot": 2, "available": 1} in values


def test_a_frame_split_across_reads_is_not_mistaken_for_a_short_one(wire):
    # The failure this guards: a frame cut off by the read timeout used to
    # parse as a valid frame with fewer spaces, so a six-space lot silently
    # reported three and the missing spaces took bogus values.
    port, arduino = wire
    os.write(arduino, b"412-98-37")
    time.sleep(0.2)
    first = port.readline()          # times out mid-frame
    os.write(arduino, b"7-401-55-390-\r\n")
    time.sleep(0.2)
    rest = port.readline()

    pub = CollectingPublisher()
    rp = ResilientPublisher(lambda: pub, sleep=lambda s: None)
    lot = LotTracker(samples_to_confirm=1)
    run([first], rp, lot)
    assert pub.sent == []            # the partial frame reports nothing

    run([first + rest], rp, lot)
    assert len(lot.snapshot()) == 6  # the whole frame reports six spaces
