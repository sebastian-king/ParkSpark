"""Entry point for the Pi in a parking space.

    python -m parkspark.device --url wss://example/feed --port /dev/ttyACM0

Keeps the serial port and the websocket apart from the logic in occupancy.py
and reader.py, so everything except these few lines is testable off the
hardware.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys

from .occupancy import (
    DEFAULT_OCCUPIED_BELOW,
    DEFAULT_SAMPLES_TO_CONFIRM,
    DEFAULT_VACANT_ABOVE,
    LotTracker,
)
from .reader import ResilientPublisher, run

log = logging.getLogger("parkspark")

DEFAULT_BAUD = 19200


class WebsocketPublisher:
    """websocket-client wrapped in the interface reader.py expects."""

    def __init__(self, url: str, subprotocol: str = "feed", timeout: float = 10.0):
        self.url = url
        self.subprotocol = subprotocol
        # Without a timeout a half-open connection on Pi wifi blocks the
        # read loop for ever, and runit cannot tell: the process is alive.
        self.timeout = timeout
        self._ws = None

    def connect(self) -> None:
        from websocket import create_connection

        self._ws = create_connection(
            self.url, subprotocols=[self.subprotocol], timeout=self.timeout
        )

    def _check_peer(self) -> None:
        """Notice a close frame the server has already sent.

        websocket-client only processes incoming frames when something
        reads, and this publisher never reads. After the server hangs up,
        send() writes into a socket the OS has not failed yet, succeeds,
        and the update is lost with no reconnect.

        Measured behaviour, which is not what the names suggest: straight
        after a remote close, ws.connected is still True and a zero-timeout
        recv() returns an empty string rather than raising. Only once that
        read has happened does connected go False, and even the send after
        that succeeds silently. So the drain has to happen first and
        connected has to be checked after it.
        """
        import websocket

        if self._ws is None:
            return
        try:
            self._ws.settimeout(0)
            self._ws.recv()
        except websocket.WebSocketTimeoutException:
            return  # nothing waiting, which is the normal case
        except BlockingIOError:
            return
        except websocket.WebSocketConnectionClosedException:
            raise ConnectionError("the server closed the connection")
        finally:
            if self._ws is not None:
                try:
                    self._ws.settimeout(self.timeout)
                except Exception:
                    pass
        if not self._ws.connected:
            raise ConnectionError("the server closed the connection")

    def send(self, payload: str) -> None:
        if self._ws is None:
            raise ConnectionError("not connected")
        self._check_peer()
        self._ws.send(payload)

    def close(self) -> None:
        if self._ws is not None:
            self._ws.close()
            self._ws = None


import serial  # noqa: E402  (imported here so the tests need no pyserial)


def serial_lines(port: str, baud: int):
    """Yield lines off the Arduino for as long as the port stays open."""
    with serial.Serial(port, baud, timeout=5) as ser:
        while True:
            line = ser.readline()
            if line:
                yield line


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--url",
        default=os.environ.get("PARKSPARK_URL"),
        help="websocket URL, or set PARKSPARK_URL",
    )
    parser.add_argument("--port", default="/dev/ttyACM0")
    parser.add_argument("--baud", type=int, default=DEFAULT_BAUD)
    parser.add_argument(
        "--first-spot",
        type=int,
        default=1,
        help="number of the first space on this controller, as painted in the lot",
    )
    parser.add_argument("--vacant-above", type=int, default=DEFAULT_VACANT_ABOVE)
    parser.add_argument("--occupied-below", type=int, default=DEFAULT_OCCUPIED_BELOW)
    parser.add_argument(
        "--samples-to-confirm", type=int, default=DEFAULT_SAMPLES_TO_CONFIRM
    )
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)

    if not args.url:
        parser.error("no websocket URL: pass --url or set PARKSPARK_URL")

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )

    lot = LotTracker(
        first_spot=args.first_spot,
        vacant_above=args.vacant_above,
        occupied_below=args.occupied_below,
        samples_to_confirm=args.samples_to_confirm,
    )
    publisher = ResilientPublisher(lambda: WebsocketPublisher(args.url))
    try:
        run(serial_lines(args.port, args.baud), publisher, lot)
    except KeyboardInterrupt:
        log.info("stopping")
    except serial.SerialException as exc:
        # A pulled USB cable, or a port that never appeared. One line and
        # a non-zero exit, so runit can pace the restart.
        log.error("serial port %s failed: %s", args.port, exc)
        return 1
    finally:
        publisher.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
