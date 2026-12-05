import json

import pytest

from parkspark.occupancy import LotTracker, State, Transition
from parkspark.reader import ResilientPublisher, run, update_message


class FakePublisher:
    """A socket that can be told to fail on demand."""

    def __init__(self, fail_on_send=0, fail_on_connect=0):
        self.sent = []
        self.connects = 0
        self.closed = False
        self._fail_on_send = fail_on_send
        self._fail_on_connect = fail_on_connect

    def connect(self):
        self.connects += 1
        if self._fail_on_connect > 0:
            self._fail_on_connect -= 1
            raise ConnectionRefusedError("link down")

    def send(self, payload):
        if self._fail_on_send > 0:
            self._fail_on_send -= 1
            raise BrokenPipeError("socket closed")
        self.sent.append(payload)

    def close(self):
        self.closed = True


def frames(*lines):
    return [l.encode() for l in lines]


class TestMessage:
    def test_vacant_matches_the_existing_api(self):
        assert json.loads(update_message(Transition(3, State.VACANT))) == {
            "key": "update",
            "values": {"spot": 3, "available": 1},
        }

    def test_occupied_matches_the_existing_api(self):
        assert json.loads(update_message(Transition(1, State.OCCUPIED))) == {
            "key": "update",
            "values": {"spot": 1, "available": 0},
        }


class TestRun:
    def test_a_car_arriving_sends_one_update(self):
        pub = FakePublisher()
        rp = ResilientPublisher(lambda: pub, sleep=lambda s: None)
        run(frames("100", "100", "100", "100", "100"), rp,
            LotTracker(samples_to_confirm=3))
        assert len(pub.sent) == 1
        assert json.loads(pub.sent[0])["values"] == {"spot": 1, "available": 0}

    def test_unparseable_frames_are_skipped_without_stopping(self):
        pub = FakePublisher()
        rp = ResilientPublisher(lambda: pub, sleep=lambda s: None)
        lot = run(
            frames("Hello From Arduino!", "100", "\xff", "100", "100"),
            rp,
            LotTracker(samples_to_confirm=3),
        )
        assert lot.snapshot() == {1: State.OCCUPIED}

    def test_a_quiet_lot_sends_nothing(self):
        pub = FakePublisher()
        rp = ResilientPublisher(lambda: pub, sleep=lambda s: None)
        run(frames(*(["900"] * 10)), rp, LotTracker(samples_to_confirm=3))
        assert len(pub.sent) == 1  # the first confirmation only


class TestReconnect:
    def test_a_dropped_socket_is_reopened_and_the_message_still_goes(self):
        pub = FakePublisher(fail_on_send=1)
        rp = ResilientPublisher(lambda: pub, sleep=lambda s: None)
        rp.send("hello")
        assert pub.sent == ["hello"]
        assert rp.reconnects == 1
        assert pub.connects == 2

    def test_connect_retries_until_the_link_comes_back(self):
        waits = []
        pub = FakePublisher(fail_on_connect=3)
        rp = ResilientPublisher(lambda: pub, sleep=waits.append)
        rp.send("hello")
        assert pub.sent == ["hello"]
        assert waits == [1.0, 2.0, 4.0]  # doubling backoff

    def test_backoff_is_capped(self):
        waits = []
        pub = FakePublisher(fail_on_connect=10)
        rp = ResilientPublisher(lambda: pub, sleep=waits.append, max_backoff=8.0)
        rp.send("hello")
        assert max(waits) == 8.0

    def test_state_is_resent_after_a_reconnect(self):
        # The service cannot know what it missed while the socket was down,
        # so the device repeats everything it is sure about.
        pub = FakePublisher()
        rp = ResilientPublisher(lambda: pub, sleep=lambda s: None)
        lot = LotTracker(samples_to_confirm=1)
        lot.update([100, 900, 225])  # occupied, vacant, inside the dead band
        rp.resend_state(lot.snapshot())
        sent = [json.loads(s)["values"] for s in pub.sent]
        assert sent == [{"spot": 1, "available": 0}, {"spot": 2, "available": 1}]

    def test_unknown_spaces_are_not_resent(self):
        pub = FakePublisher()
        rp = ResilientPublisher(lambda: pub, sleep=lambda s: None)
        rp.resend_state({1: State.UNKNOWN})
        assert pub.sent == []

    def test_a_send_that_keeps_failing_is_raised(self):
        pub = FakePublisher(fail_on_send=5)
        rp = ResilientPublisher(lambda: pub, sleep=lambda s: None)
        with pytest.raises(BrokenPipeError):
            rp.send("hello")

    def test_close_is_passed_through(self):
        pub = FakePublisher()
        rp = ResilientPublisher(lambda: pub, sleep=lambda s: None)
        rp.send("hello")
        rp.close()
        assert pub.closed


class TestResendIsActuallyWired:
    """resend_state was documented in three places and called by nobody.

    The only test that touched it called it directly and never reconnected,
    which is exactly why nobody noticed.
    """

    def test_a_reconnect_mid_run_resends_the_whole_lot(self):
        pub = FakePublisher()
        rp = ResilientPublisher(lambda: pub, sleep=lambda s: None)
        lot = LotTracker(samples_to_confirm=1)
        # Space 1 fills, space 2 empties, then the socket breaks on the
        # next send and the lot has to be repeated.
        run(frames("100-900-"), rp, lot)
        pub._fail_on_send = 1
        run(frames("100-100-"), rp, lot)
        sent = [json.loads(s)["values"] for s in pub.sent]
        # The two first-pass updates, then the change that failed and was
        # retried, then both spaces repeated.
        assert {"spot": 1, "available": 0} in sent
        assert sent[-2:] == [
            {"spot": 1, "available": 0},
            {"spot": 2, "available": 0},
        ]
        assert rp.reconnects == 1

    def test_send_reports_whether_it_reconnected(self):
        pub = FakePublisher()
        rp = ResilientPublisher(lambda: pub, sleep=lambda s: None)
        assert rp.send("first") is False
        pub._fail_on_send = 1
        assert rp.send("second") is True

    def test_a_dropped_publisher_is_closed_not_leaked(self):
        pub = FakePublisher(fail_on_send=1)
        rp = ResilientPublisher(lambda: pub, sleep=lambda s: None)
        rp.send("hello")
        assert pub.closed is True

    def test_a_steady_link_does_not_resend(self):
        pub = FakePublisher()
        rp = ResilientPublisher(lambda: pub, sleep=lambda s: None)
        run(frames("100-900-", "100-900-"), rp, LotTracker(samples_to_confirm=1))
        assert len(pub.sent) == 2
