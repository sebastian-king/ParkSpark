"""The reconnect path against a real websocket server."""
import asyncio
import json
import threading
import time

import pytest

websockets = pytest.importorskip("websockets")
pytest.importorskip("websocket")

from parkspark.device import WebsocketPublisher
from parkspark.occupancy import LotTracker
from parkspark.reader import ResilientPublisher, run


class Server:
    """A websocket server that can be told to hang up after N messages.

    The handler does the closing itself rather than the test reaching in
    from another thread, which keeps everything on the server's own event
    loop and makes the drop deterministic.
    """

    def __init__(self, drop_after=None):
        self.drop_after = drop_after
        self.received = []
        self.connections = 0
        self.port = None
        self._loop = None
        self._server = None
        self._thread = None
        self._ready = threading.Event()

    async def _handle(self, connection):
        self.connections += 1
        seen = 0
        try:
            async for message in connection:
                self.received.append(message)
                seen += 1
                if self.drop_after is not None and seen >= self.drop_after:
                    await connection.close()
                    return
        except Exception:
            pass

    def _run(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)

        async def start():
            self._server = await websockets.serve(
                self._handle, "127.0.0.1", 0, subprotocols=["feed"]
            )
            self.port = self._server.sockets[0].getsockname()[1]
            self._ready.set()
            await asyncio.Future()

        try:
            self._loop.run_until_complete(start())
        except (asyncio.CancelledError, RuntimeError):
            pass

    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        assert self._ready.wait(10), "server did not start"
        return self

    def stop(self):
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread is not None:
            self._thread.join(timeout=5)

    @property
    def url(self):
        return f"ws://127.0.0.1:{self.port}"


@pytest.fixture
def server():
    s = Server().start()
    try:
        yield s
    finally:
        s.stop()


@pytest.fixture
def flaky_server():
    """Hangs up after the first message it receives."""
    s = Server(drop_after=1).start()
    try:
        yield s
    finally:
        s.stop()


def values_of(messages):
    return [json.loads(m)["values"] for m in messages]


def test_messages_reach_a_real_server(server):
    rp = ResilientPublisher(lambda: WebsocketPublisher(server.url), sleep=lambda s: None)
    run([b"100-900-\r\n"], rp, LotTracker(samples_to_confirm=1))
    rp.close()
    time.sleep(0.5)
    assert {"spot": 1, "available": 0} in values_of(server.received)


def test_the_lot_is_resent_after_the_server_hangs_up(flaky_server):
    # The service cannot know what it missed while the socket was down, so
    # everything this Pi is sure about goes again. The server drops the
    # connection after the first message it sees.
    rp = ResilientPublisher(
        lambda: WebsocketPublisher(flaky_server.url), sleep=lambda s: None
    )
    lot = LotTracker(samples_to_confirm=1)

    run([b"100-900-\r\n"], rp, lot)      # two updates, dropped after the first
    time.sleep(0.5)
    run([b"100-100-\r\n"], rp, lot)      # space 2 fills; the send reconnects
    rp.close()
    time.sleep(0.5)

    assert rp.reconnects >= 1
    assert flaky_server.connections >= 2, "the client never reconnected"
    # After the reconnect the whole lot is repeated, so both spaces appear
    # again with their settled state.
    assert {"spot": 1, "available": 0} in values_of(flaky_server.received)


def test_a_server_that_is_not_there_yet_is_waited_for(server):
    # The Pi boots before the network is up more often than not.
    attempts = []
    url = server.url

    def factory():
        attempts.append(1)
        if len(attempts) < 3:
            return WebsocketPublisher("ws://127.0.0.1:1")  # nothing listening
        return WebsocketPublisher(url)

    rp = ResilientPublisher(factory, sleep=lambda s: None)
    run([b"100-900-\r\n"], rp, LotTracker(samples_to_confirm=1))
    rp.close()
    time.sleep(0.5)
    assert len(attempts) >= 3
    assert {"spot": 1, "available": 0} in values_of(server.received)
