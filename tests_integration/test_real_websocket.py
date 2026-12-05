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
    """A websocket server that can be cut off mid-run."""

    def __init__(self):
        self.received = []
        self.port = None
        self._loop = None
        self._server = None
        self._thread = None
        self._ready = threading.Event()

    async def _handle(self, connection):
        try:
            async for message in connection:
                self.received.append(message)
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
        except asyncio.CancelledError:
            pass

    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        assert self._ready.wait(10), "server did not start"
        return self

    def drop_everyone(self):
        async def close():
            for connection in list(self._server.connections):
                await connection.close()

        asyncio.run_coroutine_threadsafe(close(), self._loop).result(timeout=5)

    def stop(self):
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._loop.stop)


@pytest.fixture
def server():
    s = Server().start()
    try:
        yield s
    finally:
        s.stop()


def test_messages_reach_a_real_server(server):
    url = f"ws://127.0.0.1:{server.port}"
    rp = ResilientPublisher(lambda: WebsocketPublisher(url), sleep=lambda s: None)
    run([b"100-900-\r\n"], rp, LotTracker(samples_to_confirm=1))
    rp.close()
    time.sleep(0.3)
    values = [json.loads(m)["values"] for m in server.received]
    assert {"spot": 1, "available": 0} in values


def test_the_lot_is_resent_after_the_server_drops_the_connection(server):
    # The whole point of the reconnect path: the service cannot know what
    # it missed while the socket was down, so everything goes again.
    url = f"ws://127.0.0.1:{server.port}"
    rp = ResilientPublisher(lambda: WebsocketPublisher(url), sleep=lambda s: None)
    lot = LotTracker(samples_to_confirm=1)

    run([b"100-900-\r\n"], rp, lot)
    time.sleep(0.3)
    server.drop_everyone()
    time.sleep(0.3)

    run([b"100-100-\r\n"], rp, lot)
    rp.close()
    time.sleep(0.3)

    assert rp.reconnects >= 1
    values = [json.loads(m)["values"] for m in server.received]
    # Space 2 flipped to occupied, and both spaces were repeated after the
    # link came back.
    assert values.count({"spot": 1, "available": 0}) >= 2
