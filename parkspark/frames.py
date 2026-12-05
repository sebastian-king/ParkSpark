"""Parse the serial frames the Arduino sends.

The Arduino prints one analog reading per sensor, each followed by "-",
then ends the line, at 19200 baud:

    412-98-377-401-55-390-

A hyphen-joined frame has no checksum and no length, so a frame can arrive
half-written the first time the port is opened, or be cut short if the
Arduino resets. Anything that does not parse cleanly is dropped rather than
crashing the reader, which is what the original did on the first stray byte.
"""
from __future__ import annotations

from typing import List, Optional

# A 10-bit ADC on the Arduino, so readings run 0 to 1023.
ADC_MIN = 0
ADC_MAX = 1023

SEPARATOR = "-"


def parse_frame(line: str) -> Optional[List[int]]:
    """Return the readings in one line, or None if the line is unusable.

    Returning None rather than raising keeps the read loop simple: a bad
    frame is skipped and the next one is read 200ms later.
    """
    if line is None:
        return None
    text = line.strip()
    if not text:
        return None

    # The multi-sensor sketch prints a separator after every reading, so a
    # complete frame ends in one and a frame cut short by the read timeout
    # does not. That makes the trailing separator the only evidence of
    # truncation this format carries, and dropping it silently turned a
    # cut-off frame into a valid short one: a six-space lot reporting three.
    #
    # The single-sensor sketch prints the reading and nothing else, so a
    # frame with no separator at all is one space and is taken as complete.
    if SEPARATOR in text:
        if not text.endswith(SEPARATOR):
            return None
        text = text[:-1]
    fields = [f.strip() for f in text.split(SEPARATOR)]
    # An empty field anywhere else means the line began mid-number, so the
    # frame goes rather than renumbering every space after it.
    if not fields or any(not f for f in fields):
        return None

    readings = []
    for field in fields:
        if not field.isascii() or not field.isdigit():
            return None
        value = int(field)
        if not ADC_MIN <= value <= ADC_MAX:
            return None
        readings.append(value)

    return readings


def decode_line(raw: bytes, encoding: str = "ascii") -> Optional[List[int]]:
    """Parse a line straight off the serial port.

    pyserial hands back bytes. Under Python 2 these compared and split like
    text, which is why the original worked without decoding them. Under
    Python 3 they do not, so the decode is explicit here.
    """
    try:
        text = raw.decode(encoding)
    except (UnicodeDecodeError, AttributeError):
        return None
    return parse_frame(text)
