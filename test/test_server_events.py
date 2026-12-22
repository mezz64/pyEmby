"""Server messages other than session updates, and fast reconnects.

Emby 4.11 sends no notice before it restarts: a live restart dropped
pyEmby's API-key connection without any message first. So instead of
reacting to ServerRestarting, pyEmby retries every few seconds for the
first minute after any working connection drops, then backs off.

Every message other than Sessions goes to event callbacks. With an API
key, Emby doesn't send user-specific messages such as LibraryChanged or
UserDataChanged either (checked against a live server), so those are only
forwarded if a server sends them.
"""

import asyncio
import json
from unittest import mock

from pyemby import EmbyServer
from pyemby.constants import FAST_RECONNECT_DELAY, FAST_RECONNECT_WINDOW

from test.test_device import IDLE_SESSION
from test.test_reliability import (
    ReliabilityTestCase, ScriptedSession, ScriptedWebSocket, sessions_msg)
from test.test_requests import FakeResponse


def message(message_type, data=''):
    return json.dumps({'MessageType': message_type, 'Data': data})


class RecordingWebSocket(ScriptedWebSocket):

    closed = False

    async def close(self):
        self.closed = True
        await super().close()


class EventTestCase(ReliabilityTestCase):

    async def start_connected(self, *websockets):
        self.session = ScriptedSession(get_results=[FakeResponse(200, [])],
                                       websockets=list(websockets))
        server = self.make_server(self.session)
        self.events = []
        self.connection = []
        server.add_event_callback(
            lambda message_type, data: self.events.append(
                (message_type, data)))
        server.add_connection_callback(self.connection.append)
        server.start()
        await self.wait_for(lambda: self.connection == [True])
        return server


class TestEventCallbacks(EventTestCase):

    async def test_non_session_messages_go_to_event_callbacks(self):
        websocket = ScriptedWebSocket()
        server = await self.start_connected(websocket)
        websocket.feed(message('RestartRequired'))
        websocket.feed(sessions_msg(IDLE_SESSION))
        websocket.feed(message('LibraryChanged', {'ItemsAdded': ['1']}))
        await self.wait_for(lambda: len(self.events) == 2)
        self.assertEqual(self.events, [
            ('RestartRequired', ''),
            ('LibraryChanged', {'ItemsAdded': ['1']})])
        self.assertIn('device-1.Emby Theater', server.devices)
        self.assertEqual(self.connection, [True])  # nothing else changed

    async def test_remove_event_callback(self):
        websocket = ScriptedWebSocket()
        server = await self.start_connected(websocket)
        removed = []

        def callback(message_type, data):
            removed.append(message_type)
        server.add_event_callback(callback)
        server.remove_event_callback(callback)
        server.remove_event_callback(callback)  # removing twice is fine
        websocket.feed(message('RestartRequired'))
        await self.wait_for(lambda: self.events)
        self.assertEqual(removed, [])


class TestAnnouncementsAreOnlyForwarded(EventTestCase):

    async def test_restart_message_does_not_change_connection(self):
        websocket = RecordingWebSocket()
        server = await self.start_connected(websocket)
        websocket.feed(message('ServerRestarting'))
        await self.wait_for(lambda: self.events)
        self.assertEqual(self.events, [('ServerRestarting', '')])
        self.assertTrue(server.connected)
        self.assertFalse(websocket.closed)
        self.assertEqual(self.session.ws_calls, 1)


class TestReconnectDelay(ReliabilityTestCase):

    def make(self):
        server = EmbyServer('emby.local', 'secret',
                            session=ScriptedSession())
        self.addAsyncCleanup(server.stop)
        return server

    async def test_fast_retries_during_first_minute(self):
        server = self.make()
        for down_for in (0, 5, 30, FAST_RECONNECT_WINDOW - 0.1):
            self.assertEqual(server._next_reconnect_delay(down_for, 0),
                             FAST_RECONNECT_DELAY)

    async def test_backoff_after_first_minute(self):
        server = self.make()
        delays = [server._next_reconnect_delay(FAST_RECONNECT_WINDOW + 1, n)
                  for n in (1, 2, 3, 20)]
        self.assertEqual(delays, [10, 15, 20, 60])

    async def test_shorter_normal_delay_is_kept(self):
        server = self.make()
        server._reconnect_delay = lambda fail_count: 0
        self.assertEqual(server._next_reconnect_delay(0, 0), 0)


class TestReconnectLoop(EventTestCase):

    async def test_drop_uses_fast_retry_and_resets_after_reconnect(self):
        """Each drop of a working connection starts a new fast window, and
        failures inside the window don't count toward the backoff."""
        first = ScriptedWebSocket()
        second = ScriptedWebSocket()
        third = ScriptedWebSocket()
        server = await self.start_connected(first, second, third)
        calls = []
        real = server._next_reconnect_delay

        def spy(down_for, fail_count):
            calls.append((down_for, fail_count, real(down_for, fail_count)))
            return 0
        server._next_reconnect_delay = spy
        server._reconnect_delay = EmbyServer._reconnect_delay  # real values

        await first.close()
        await self.wait_for(lambda: self.connection == [True, False, True])
        await second.close()
        await self.wait_for(
            lambda: self.connection == [True, False, True, False, True])

        self.assertEqual(len(calls), 2)
        for down_for, fail_count, delay in calls:
            self.assertEqual(down_for, 0)
            self.assertEqual(fail_count, 0)
            self.assertEqual(delay, FAST_RECONNECT_DELAY)

    async def test_backoff_counts_only_failures_after_the_window(self):
        """Retries 30 s apart: two inside the first minute (fast, not
        counted), then backoff counting from 1."""
        first = ScriptedWebSocket()
        server = await self.start_connected(first)
        loop = server._event_loop
        real_time = loop.time
        offset = [0.0]
        seen = []

        def spy(down_for, fail_count):
            seen.append((down_for >= FAST_RECONNECT_WINDOW, fail_count))
            offset[0] += 30  # the next attempt fails 30 s later
            return 0
        server._next_reconnect_delay = spy

        refusals = iter(range(3))

        async def refuse_then_connect(*args, **kwargs):
            if next(refusals, None) is not None:
                raise OSError('refused')
            return ScriptedWebSocket()
        self.session.ws_connect = refuse_then_connect

        # Debug mode would report each 30 s jump as a slow callback.
        loop.slow_callback_duration = float('inf')
        # Only ever moves forward, so asyncio's timers stay consistent.
        with mock.patch.object(loop, 'time',
                               side_effect=lambda: real_time() + offset[0]):
            await first.close()
            # Not wait_for(): its timeout runs on the shifted clock.
            for _ in range(10000):
                if len(seen) == 4 and server.connected:
                    break
                await asyncio.sleep(0)
        self.assertEqual(seen, [(False, 0), (False, 0), (True, 1), (True, 2)])
