"""Turn photoresistor readings into occupied and vacant events.

Nothing in this module touches a serial port or a socket, so the behaviour
that used to need a car and a car park to test can be tested at a desk.

The sensor is a photoresistor under the car. An empty space is lit, so it
reads high. A car parked over it casts a shadow, so it reads low.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Dict, Iterable, List, Optional

# The original firmware compared against a single value of 225. One threshold
# means a space sitting near it flips state on sensor noise alone, and every
# flip was a websocket message. These two put a dead band around that value.
DEFAULT_VACANT_ABOVE = 240
DEFAULT_OCCUPIED_BELOW = 210

# A passing shadow, someone walking over the space, or a cloud should not be
# reported as a parked car. Three readings at 200ms each is about half a
# second of agreement before anything is sent.
DEFAULT_SAMPLES_TO_CONFIRM = 3


class State(Enum):
    UNKNOWN = "unknown"
    VACANT = "vacant"
    OCCUPIED = "occupied"


@dataclass(frozen=True)
class Transition:
    """A confirmed change of state for one space."""

    spot: int
    state: State

    @property
    def available(self) -> int:
        """1 or 0, matching the field the websocket API already expects."""
        return 1 if self.state is State.VACANT else 0


class SpotTracker:
    """Debounced, hysteretic state for a single parking space."""

    def __init__(
        self,
        spot: int,
        vacant_above: int = DEFAULT_VACANT_ABOVE,
        occupied_below: int = DEFAULT_OCCUPIED_BELOW,
        samples_to_confirm: int = DEFAULT_SAMPLES_TO_CONFIRM,
    ):
        if occupied_below >= vacant_above:
            raise ValueError(
                f"occupied_below ({occupied_below}) must be under "
                f"vacant_above ({vacant_above}) to leave a dead band"
            )
        if samples_to_confirm < 1:
            raise ValueError("samples_to_confirm must be at least 1")
        self.spot = spot
        self.vacant_above = vacant_above
        self.occupied_below = occupied_below
        self.samples_to_confirm = samples_to_confirm
        self.state = State.UNKNOWN
        self._candidate: Optional[State] = None
        self._streak = 0

    def _classify(self, reading: int) -> Optional[State]:
        """Which side of the dead band this reading falls, if either."""
        if reading > self.vacant_above:
            return State.VACANT
        if reading < self.occupied_below:
            return State.OCCUPIED
        return None

    def update(self, reading: int) -> Optional[Transition]:
        """Feed one reading. Returns a Transition only when state changes."""
        observed = self._classify(reading)
        if observed is None:
            # Inside the dead band: no vote either way. The run is held
            # rather than reset, because clearing it meant a sensor in
            # dappled shade, oscillating across the band, never confirmed
            # anything at all. The old single threshold flapped on that
            # input; resetting here made it go silent instead, which is the
            # harder failure to notice.
            return None

        if observed is self.state:
            self._candidate = None
            self._streak = 0
            return None

        if observed is self._candidate:
            self._streak += 1
        else:
            self._candidate = observed
            self._streak = 1

        if self._streak < self.samples_to_confirm:
            return None

        self.state = observed
        self._candidate = None
        self._streak = 0
        return Transition(spot=self.spot, state=observed)


class LotTracker:
    """Every space in the lot, grown on demand.

    The original kept a fixed six-element list, so a controller wired to a
    seventh sensor raised IndexError on the first reading. Spaces are added
    here as readings for them arrive.
    """

    def __init__(self, first_spot: int = 1, **tracker_kwargs):
        # A controller Pi wired to spaces 7 to 12 numbers its first sensor
        # 7, not 1. Numbering by frame position alone meant every
        # controller in the lot reported spot 1.
        self.first_spot = first_spot
        self._tracker_kwargs = tracker_kwargs
        self._spots: Dict[int, SpotTracker] = {}

    def tracker_for(self, spot: int) -> SpotTracker:
        if spot not in self._spots:
            self._spots[spot] = SpotTracker(spot, **self._tracker_kwargs)
        return self._spots[spot]

    def update(self, readings: Iterable[int]) -> List[Transition]:
        """Feed one serial frame. Returns only the spaces that changed.

        Spaces are numbered from 1, matching the websocket API and the signs
        painted in the lot.
        """
        changes = []
        for index, reading in enumerate(readings, start=self.first_spot):
            transition = self.tracker_for(index).update(reading)
            if transition is not None:
                changes.append(transition)
        return changes

    def snapshot(self) -> Dict[int, State]:
        return {spot: tracker.state for spot, tracker in sorted(self._spots.items())}
