"""Server messages other than session updates (no network access).

Emby announces a restart or shutdown with ServerRestarting or
ServerShuttingDown before it drops connections. pyEmby then reports
disconnected at once, closes its websocket itself, and (after a restart
announcement) retries quickly instead of backing off. Every message other
than Sessions also goes to event callbacks.

Note: with an API key, Emby 4.11 doesn't send user-specific messages such
as LibraryChanged or UserDataChanged (checked against a live server), so
those are only forwarded when the server sends them.
"""

import json
from unittest import mock

from pyemby import EmbyServer
from pyemby.constants import (
    RESTART_FAST_RETRY_WINDOW, RESTART_RECONNECT_DELAY)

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


class TestServerGoingDown(EventTestCase):

    async def test_restart_disconnects_and_reconnects(self):
        first = RecordingWebSocket()
        second = ScriptedWebSocket()
        server = await self.start_connected(first, second)
        with self.assertLogs('pyemby.server', 'INFO') as logs:
            first.feed(message('ServerRestarting'))
            await self.wait_for(lambda: self.connection == [True, False, True])
        self.assertTrue(first.closed)
        self.assertEqual(self.session.ws_calls, 2)
        self.assertEqual(self.events, [('ServerRestarting', '')])
        self.assertTrue(any('is restarting' in line for line in logs.output))
        self.assertIsNotNone(server._restart_announced_at)

    async def test_shutdown_disconnects_without_fast_retry(self):
        first = RecordingWebSocket()
        server = await self.start_connected(first)
        first.feed(message('ServerShuttingDown'))
        await self.wait_for(lambda: first.closed)
        self.assertEqual(self.connection[:2], [True, False])
        self.assertEqual(self.events, [('ServerShuttingDown', '')])
        self.assertIsNone(server._restart_announced_at)

    async def test_disconnect_is_reported_before_the_socket_closes(self):
        """Devices go unavailable as soon as the announcement arrives."""
        first = RecordingWebSocket()
        server = await self.start_connected(first)
        closed_when_reported = []
        server.add_connection_callback(
            lambda connected: closed_when_reported.append(first.closed))
        server.process_msg(message('ServerRestarting'))
        self.assertFalse(server.connected)
        await self.wait_for(lambda: closed_when_reported)
        self.assertEqual(closed_when_reported[0], False)


class TestReconnectDelay(ReliabilityTestCase):

    def make(self):
        server = EmbyServer('emby.local', 'secret',
                            session=ScriptedSession())
        self.addAsyncCleanup(server.stop)
        return server

    async def test_normal_backoff_without_announcement(self):
        server = self.make()
        self.assertEqual(server._next_reconnect_delay(1), 10)
        self.assertEqual(server._next_reconnect_delay(3), 20)

    async def test_fast_retry_after_restart_announcement(self):
        server = self.make()
        server.process_msg(message('ServerRestarting'))
        for fail_count in (1, 3, 20):
            self.assertEqual(server._next_reconnect_delay(fail_count),
                             RESTART_RECONNECT_DELAY)

    async def test_fast_retry_window_expires(self):
        server = self.make()
        server.process_msg(message('ServerRestarting'))
        later = server._event_loop.time() + RESTART_FAST_RETRY_WINDOW + 1
        with mock.patch.object(server._event_loop, 'time',
                               return_value=later):
            self.assertEqual(server._next_reconnect_delay(3), 20)
        self.assertIsNone(server._restart_announced_at)
        self.assertEqual(server._next_reconnect_delay(3), 20)

    async def test_shutdown_keeps_normal_backoff(self):
        server = self.make()
        server.process_msg(message('ServerRestarting'))
        server.process_msg(message('ServerShuttingDown'))
        self.assertEqual(server._next_reconnect_delay(3), 20)

    async def test_shorter_normal_delay_is_kept(self):
        server = self.make()
        server._reconnect_delay = lambda fail_count: 0
        server.process_msg(message('ServerRestarting'))
        self.assertEqual(server._next_reconnect_delay(1), 0)
