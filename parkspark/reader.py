"""The loop that runs on the Pi in each parking space.

Reads the Arduino over serial, decides whether a car is there, and tells the
central service when that answer changes.

The publisher is kept behind a small interface so the loop can be tested
without a serial port or a network.
"""
from __future__ import annotations

import json
import logging
import time
from typing import Callable, Iterable, Optional, Protocol

from .frames import decode_line
from .occupancy import LotTracker, State, Transition

log = logging.getLogger(__name__)

# Backoff for reconnects. The original had none: the websocket was opened
# once at start-up, and if the link dropped the process kept reading the
# sensors and throwing every update away until someone power-cycled the Pi.
INITIAL_BACKOFF = 1.0
MAX_BACKOFF = 60.0


class Publisher(Protocol):
    def send(self, payload: str) -> None: ...
    def connect(self) -> None: ...
    def close(self) -> None: ...


def update_message(transition: Transition) -> str:
    """The JSON the central service already expects."""
    return json.dumps(
        {
            "key": "update",
            "values": {"spot": transition.spot, "available": transition.available},
        }
    )


class ResilientPublisher:
    """Wraps a publisher so a dropped link does not lose the lot's state.

    On reconnect the whole known state is sent again, because the service
    cannot tell how many changes it missed while the socket was down.
    """

    def __init__(
        self,
        factory: Callable[[], Publisher],
        sleep: Callable[[float], None] = time.sleep,
        max_backoff: float = MAX_BACKOFF,
    ):
        self._factory = factory
        self._sleep = sleep
        self._max_backoff = max_backoff
        self._publisher: Optional[Publisher] = None
        self.reconnects = 0

    def _connect(self) -> Publisher:
        backoff = INITIAL_BACKOFF
        while True:
            publisher = None
            try:
                publisher = self._factory()
                publisher.connect()
                self._publisher = publisher
                return publisher
            except Exception as exc:  # the link is down, so keep trying
                if publisher is not None:
                    try:
                        publisher.close()
                    except Exception:
                        pass
                log.warning("connect failed (%s), retrying in %.0fs", exc, backoff)
                self._sleep(backoff)
                backoff = min(backoff * 2, self._max_backoff)

    def _drop(self) -> None:
        """Let go of the current publisher, closing it if we can.

        Dropping the reference without closing leaked a socket on every
        reconnect, which on a Pi running for months on flaky wifi adds up.
        """
        publisher, self._publisher = self._publisher, None
        if publisher is None:
            return
        try:
            publisher.close()
        except Exception as exc:
            log.debug("closing the old publisher failed (%s)", exc)

    def send(self, payload: str) -> bool:
        """Send one message. Returns whether it had to reconnect first."""
        reconnected = False
        for attempt in (1, 2):
            if self._publisher is None:
                self._connect()
                reconnected = reconnected or attempt > 1
            try:
                self._publisher.send(payload)
                return reconnected
            except Exception as exc:
                log.warning("send failed (%s), reconnecting", exc)
                self._drop()
                if attempt == 2:
                    raise
                # Counted here, where a reconnect is actually attempted.
                self.reconnects += 1
                reconnected = True
        return reconnected

    def resend_state(self, snapshot: dict) -> None:
        for spot, state in sorted(snapshot.items()):
            if state is State.UNKNOWN:
                continue
            self.send(update_message(Transition(spot=spot, state=state)))

    def close(self) -> None:
        self._drop()


def run(
    lines: Iterable[bytes],
    publisher: ResilientPublisher,
    lot: Optional[LotTracker] = None,
) -> LotTracker:
    """Drive the tracker from a stream of serial lines.

    Takes any iterable of lines so the caller decides where they come from:
    a live port on the Pi, or a recorded capture in a test.
    """
    lot = lot or LotTracker()
    for raw in lines:
        readings = decode_line(raw)
        if readings is None:
            log.debug("dropped unparseable frame: %r", raw)
            continue
        for transition in lot.update(readings):
            log.info("spot %d is now %s", transition.spot, transition.state.value)
            if publisher.send(update_message(transition)):
                # The link dropped and came back. The service cannot know
                # how many changes it missed while the socket was down, so
                # everything this Pi is sure about goes again.
                log.info("link returned, resending the state of the lot")
                publisher.resend_state(lot.snapshot())
    return lot
