"""EmbyServer finds the event loop itself; the loop argument is deprecated.

Home Assistant passes hass.loop today only because pyEmby needed it.
Without it, a server created inside a running loop used to make a private
loop, and start() then tried to run that loop inside the running one.
"""

import asyncio
import threading
import unittest
import warnings

import aiohttp

from pyemby import EmbyServer

from test.test_lifecycle import FakeWebSocket
from test.test_requests import FakeResponse, FakeSession


def connected_session():
    """Session whose registration succeeds and websocket connects."""
    session = FakeSession(result=FakeResponse(200, []))
    websocket = FakeWebSocket()

    async def ws_connect(*args, **kwargs):
        return websocket
    session.ws_connect = ws_connect
    return session, websocket


async def until(predicate, timeout=1):
    async def poll():
        while not predicate():
            await asyncio.sleep(0.001)
    await asyncio.wait_for(poll(), timeout)


class TestCreatedInsideRunningLoop(unittest.IsolatedAsyncioTestCase):

    async def test_uses_running_loop_without_warning(self):
        with warnings.catch_warnings():
            warnings.simplefilter('error')
            server = EmbyServer('emby.local', 'secret',
                                session=FakeSession())
        self.assertIs(server._event_loop, asyncio.get_running_loop())
        self.assertFalse(server._own_loop)

    async def test_start_returns_and_connects(self):
        session, websocket = connected_session()
        server = EmbyServer('emby.local', 'secret', session=session)
        self.addAsyncCleanup(server.stop)
        new_calls = []
        server.add_new_devices_callback(new_calls.append)

        server.start()  # must not block or try to run another loop
        await until(lambda: websocket.sent)
        self.assertTrue(server._registered)
        self.assertIn('SessionsStart', websocket.sent[0])

        server.process_msg('{"MessageType": "Sessions", "Data": '
                           '[{"DeviceId": "d", "Client": "c"}]}')
        await until(lambda: new_calls)  # callbacks run on this loop

    async def test_stop_does_not_stop_callers_loop(self):
        server = EmbyServer('emby.local', 'secret', session=FakeSession(
            result=FakeResponse(401)))
        server.start()
        await server.stop()
        await asyncio.sleep(0)
        self.assertTrue(asyncio.get_running_loop().is_running())


class TestLoopArgumentDeprecated(unittest.IsolatedAsyncioTestCase):

    async def test_warns_and_is_still_used(self):
        loop = asyncio.get_running_loop()
        with self.assertWarns(DeprecationWarning) as ctx:
            server = EmbyServer('emby.local', 'secret', loop=loop,
                                session=FakeSession())
        self.assertIn('loop', str(ctx.warning))
        self.assertEqual(ctx.filename, __file__)  # points at the caller
        self.assertIs(server._event_loop, loop)
        self.assertFalse(server._own_loop)

    async def test_home_assistant_positional_call_still_works(self):
        """EmbyServer(host, key, port, ssl, hass.loop), as HA calls it."""
        session, websocket = connected_session()
        with self.assertWarns(DeprecationWarning):
            server = EmbyServer('emby.local', 'secret', 8096, False,
                                asyncio.get_running_loop(), session=session)
        self.addAsyncCleanup(server.stop)
        server.start()
        await until(lambda: websocket.sent)


class TestCreatedOutsideLoopStartedInside(unittest.TestCase):
    """Created at import time or in sync code, started from a coroutine."""

    def test_start_switches_to_running_loop(self):
        session, websocket = connected_session()
        server = EmbyServer('emby.local', 'secret', session=session)
        private = server._event_loop
        self.assertTrue(server._own_loop)

        async def main():
            server.start()
            self.assertIs(server._event_loop, asyncio.get_running_loop())
            await until(lambda: websocket.sent)
            await server.stop()

        asyncio.run(main())
        self.assertFalse(server._own_loop)
        self.assertTrue(private.is_closed())  # not leaked

    def test_register_switches_to_running_loop(self):
        session, websocket = connected_session()
        server = EmbyServer('emby.local', 'secret', session=session)

        async def main():
            self.assertTrue(await server.register())
            # The websocket task runs on this loop, not the unused one.
            await until(lambda: websocket.sent)
            await server.stop()

        asyncio.run(main())


class TestStandalone(unittest.TestCase):
    """No running loop anywhere: start() runs pyEmby's own loop."""

    def test_start_blocks_until_stop(self):
        session = FakeSession(exc=aiohttp.ClientConnectionError('down'))
        server = EmbyServer('emby.local', 'secret', session=session)
        loop = server._event_loop
        thread = threading.Thread(target=server.start)
        thread.start()
        try:
            asyncio.run_coroutine_threadsafe(
                asyncio.sleep(0.05), loop).result(1)
            self.assertTrue(thread.is_alive())
            self.assertIs(server._event_loop, loop)
            asyncio.run_coroutine_threadsafe(server.stop(), loop).result(1)
        finally:
            thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertTrue(loop.is_closed())


if __name__ == '__main__':
    unittest.main()
