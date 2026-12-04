"""Parse the serial frames the Arduino sends.

The Arduino prints one analog reading per sensor, joined with "-" and
terminated with a newline, at 19200 baud:

    412-98-377-401-55-390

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

    fields = [f.strip() for f in text.split("-")]
    # A trailing separator is normal and is dropped. An empty field anywhere
    # else means the line was cut short or began mid-number, so the frame is
    # thrown away rather than silently renumbering the spaces that follow it.
    if fields and not fields[-1]:
        fields.pop()
    if not fields or any(not f for f in fields):
        return None

    readings = []
    for field in fields:
        if not field.isdigit():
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
