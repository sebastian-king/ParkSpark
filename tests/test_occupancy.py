import pytest

from parkspark.occupancy import (
    DEFAULT_OCCUPIED_BELOW,
    DEFAULT_SAMPLES_TO_CONFIRM,
    DEFAULT_VACANT_ABOVE,
    LotTracker,
    SpotTracker,
    State,
    Transition,
)

LIT = DEFAULT_VACANT_ABOVE + 20       # bright, no car over the sensor
SHADE = DEFAULT_OCCUPIED_BELOW - 20   # dark, a car is parked over it
BAND = (DEFAULT_VACANT_ABOVE + DEFAULT_OCCUPIED_BELOW) // 2  # inside dead band


def feed(tracker, reading, times):
    """Push the same reading in and return every transition it produced."""
    return [t for t in (tracker.update(reading) for _ in range(times)) if t]


class TestConfirmation:
    def test_one_reading_is_not_enough(self):
        t = SpotTracker(1)
        assert t.update(SHADE) is None
        assert t.state is State.UNKNOWN

    def test_state_changes_once_the_run_is_long_enough(self):
        t = SpotTracker(1)
        changes = feed(t, SHADE, DEFAULT_SAMPLES_TO_CONFIRM)
        assert changes == [Transition(spot=1, state=State.OCCUPIED)]
        assert t.state is State.OCCUPIED

    def test_a_steady_space_reports_once_not_every_reading(self):
        t = SpotTracker(1)
        changes = feed(t, SHADE, 50)
        assert len(changes) == 1

    def test_a_broken_run_starts_again(self):
        t = SpotTracker(1, samples_to_confirm=3)
        assert t.update(SHADE) is None
        assert t.update(SHADE) is None
        assert t.update(LIT) is None      # run broken one short
        assert t.update(SHADE) is None
        assert t.update(SHADE) is None
        assert t.update(SHADE) is not None

    def test_samples_to_confirm_of_one_reports_immediately(self):
        t = SpotTracker(1, samples_to_confirm=1)
        assert t.update(SHADE) == Transition(spot=1, state=State.OCCUPIED)


class TestHysteresis:
    def test_readings_in_the_dead_band_hold_the_current_state(self):
        t = SpotTracker(1)
        feed(t, SHADE, DEFAULT_SAMPLES_TO_CONFIRM)
        assert t.state is State.OCCUPIED
        assert feed(t, BAND, 20) == []
        assert t.state is State.OCCUPIED

    def test_noise_either_side_of_the_old_single_threshold_does_not_flip(self):
        # The original compared against one value of 225, so a sensor sitting
        # near it sent a websocket message on almost every reading. These
        # values straddle 225 and must produce nothing.
        t = SpotTracker(1)
        feed(t, SHADE, DEFAULT_SAMPLES_TO_CONFIRM)
        noisy = [224, 226, 223, 227, 225, 230, 220] * 5
        assert [t.update(r) for r in noisy].count(None) == len(noisy)
        assert t.state is State.OCCUPIED

    def test_a_car_arriving_and_leaving_reports_both_ways(self):
        t = SpotTracker(1)
        assert feed(t, LIT, DEFAULT_SAMPLES_TO_CONFIRM)[0].state is State.VACANT
        assert feed(t, SHADE, DEFAULT_SAMPLES_TO_CONFIRM)[0].state is State.OCCUPIED
        assert feed(t, LIT, DEFAULT_SAMPLES_TO_CONFIRM)[0].state is State.VACANT

    def test_crossing_fully_is_needed_not_just_entering_the_band(self):
        t = SpotTracker(1)
        feed(t, LIT, DEFAULT_SAMPLES_TO_CONFIRM)
        assert feed(t, DEFAULT_OCCUPIED_BELOW, 10) == []  # boundary is exclusive
        assert feed(t, DEFAULT_OCCUPIED_BELOW - 1, DEFAULT_SAMPLES_TO_CONFIRM)


class TestWireFormat:
    def test_vacant_sends_available_one(self):
        assert Transition(3, State.VACANT).available == 1

    def test_occupied_sends_available_zero(self):
        assert Transition(3, State.OCCUPIED).available == 0


class TestConfiguration:
    def test_overlapping_thresholds_are_rejected(self):
        with pytest.raises(ValueError, match="dead band"):
            SpotTracker(1, vacant_above=200, occupied_below=200)

    def test_inverted_thresholds_are_rejected(self):
        with pytest.raises(ValueError, match="dead band"):
            SpotTracker(1, vacant_above=100, occupied_below=300)

    def test_zero_samples_is_rejected(self):
        with pytest.raises(ValueError, match="at least 1"):
            SpotTracker(1, samples_to_confirm=0)


class TestLot:
    def test_spaces_are_numbered_from_one(self):
        lot = LotTracker(samples_to_confirm=1)
        changes = lot.update([SHADE, LIT])
        assert [c.spot for c in changes] == [1, 2]

    def test_only_changed_spaces_are_reported(self):
        lot = LotTracker(samples_to_confirm=1)
        lot.update([SHADE, LIT])
        assert lot.update([SHADE, SHADE]) == [Transition(2, State.OCCUPIED)]

    def test_more_sensors_than_expected_do_not_crash(self):
        # The original held a fixed six-element list, so a seventh sensor
        # raised IndexError on the first frame.
        lot = LotTracker(samples_to_confirm=1)
        changes = lot.update([SHADE] * 9)
        assert len(changes) == 9
        assert sorted(lot.snapshot()) == list(range(1, 10))

    def test_snapshot_reports_every_known_space(self):
        lot = LotTracker(samples_to_confirm=1)
        lot.update([SHADE, LIT, BAND])
        assert lot.snapshot() == {
            1: State.OCCUPIED,
            2: State.VACANT,
            3: State.UNKNOWN,
        }


class TestDappledShade:
    """A sensor oscillating across the dead band must still decide.

    Half of these readings are unambiguously occupied and half sit in the
    band. Resetting the run on an in-band reading meant none of them ever
    counted and the space stayed UNKNOWN for ever.
    """

    def test_a_sensor_straddling_the_band_still_confirms(self):
        t = SpotTracker(1)
        changes = []
        for _ in range(3):
            for reading in (209, 215, 208, 214, 207, 213, 206, 212, 205, 211):
                change = t.update(reading)
                if change:
                    changes.append(change)
        assert t.state is State.OCCUPIED
        assert len(changes) == 1

    def test_the_vacant_boundary_is_exclusive_too(self):
        # Only occupied_below was covered: flipping > to >= on the vacant
        # side broke nothing.
        t = SpotTracker(1)
        assert feed(t, DEFAULT_VACANT_ABOVE, 10) == []
        assert t.state is State.UNKNOWN
        assert feed(t, DEFAULT_VACANT_ABOVE + 1, DEFAULT_SAMPLES_TO_CONFIRM)
        assert t.state is State.VACANT
