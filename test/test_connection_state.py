"""Connection state: connected, and callbacks when it changes.

While the websocket is down, device states freeze at their last value.
Without a way to know that, a caller like Home Assistant keeps showing a
device as playing (or idle) through an outage. With it, the caller can
mark devices unavailable until live updates resume.
"""

import asyncio
import copy

import aiohttp

from pyemby.constants import STATE_PLAYING

from test.test_device import IDLE_SESSION
from test.test_reliability import (
    CLOSED, DEV_NAME, ReliabilityTestCase, ScriptedSession, ScriptedWebSocket)
from test.test_requests import FakeResponse


def playing():
    return dict(copy.deepcopy(IDLE_SESSION), NowPlayingItem={
        'Id': 'i1', 'Name': 'Pilot', 'Type': 'Episode'})


class TestConnectionState(ReliabilityTestCase):

    def start(self, session):
        self.server = self.make_server(session)
        self.events = []
        self.server.add_connection_callback(self.events.append)
        self.server.start()

    async def test_not_connected_until_websocket_subscribed(self):
        self.start(ScriptedSession(get_results=[FakeResponse(200, [])]))
        self.assertFalse(self.server.connected)
        await self.wait_for(lambda: self.events)
        self.assertTrue(self.server.connected)
        self.assertEqual(self.events, [True])

    async def test_drop_and_reconnect(self):
        first, second = ScriptedWebSocket(), ScriptedWebSocket()
        session = ScriptedSession(get_results=[FakeResponse(200, [])],
                                  websockets=[first, second])
        self.start(session)
        await self.wait_for(lambda: self.events == [True])

        first.feed(CLOSED)
        await self.wait_for(lambda: self.events == [True, False, True])
        self.assertTrue(self.server.connected)
        self.assertEqual(session.ws_calls, 2)

    async def test_not_connected_while_reconnecting(self):
        first = ScriptedWebSocket()
        session = ScriptedSession(get_results=[FakeResponse(200, [])],
                                  websockets=[first])
        self.start(session)
        await self.wait_for(lambda: self.server.connected)

        attempts = []

        async def refuse(*args, **kwargs):
            attempts.append(1)
            raise aiohttp.ClientConnectionError('refused')
        session.ws_connect = refuse
        first.feed(CLOSED)
        await self.wait_for(lambda: len(attempts) >= 3)
        self.assertFalse(self.server.connected)
        self.assertEqual(self.events, [True, False])  # one event per change

    async def test_states_are_fresh_when_reconnect_reported(self):
        """The reload runs before True is reported, so a caller that marks
        devices available again never shows the pre-outage state."""
        first, second = ScriptedWebSocket(), ScriptedWebSocket()
        session = ScriptedSession(
            get_results=[FakeResponse(200, [copy.deepcopy(IDLE_SESSION)]),
                         FakeResponse(200, [copy.deepcopy(IDLE_SESSION)]),
                         FakeResponse(200, [playing()])],
            websockets=[first, second])
        self.server = self.make_server(session)
        seen = []
        self.server.add_connection_callback(lambda connected: seen.append(
            (connected, self.server.devices[DEV_NAME].state)))
        self.server.start()
        await self.wait_for(lambda: len(seen) == 1)

        first.feed(CLOSED)
        await self.wait_for(lambda: len(seen) == 3)
        self.assertEqual(seen[2], (True, STATE_PLAYING))

    async def test_failed_reload_still_connected(self):
        """Updates flow over the websocket even if the reload failed."""
        session = ScriptedSession(get_results=[FakeResponse(200, []),
                                               FakeResponse(503)])
        with self.assertLogs('pyemby.server', 'ERROR'):
            self.start(session)
            await self.wait_for(lambda: self.events == [True])

    async def test_stop_reports_disconnected(self):
        self.start(ScriptedSession(get_results=[FakeResponse(200, [])]))
        await self.wait_for(lambda: self.events == [True])
        await self.server.stop()
        await asyncio.sleep(0)
        self.assertFalse(self.server.connected)
        self.assertEqual(self.events, [True, False])

    async def test_never_connected_reports_nothing(self):
        session = ScriptedSession(get_results=[FakeResponse(503)])
        with self.assertLogs('pyemby.server', 'WARNING'):
            self.start(session)
            await self.wait_for(lambda: session.get_calls >= 3)
            await self.server.stop()
        await asyncio.sleep(0)
        self.assertFalse(self.server.connected)
        self.assertEqual(self.events, [])

    async def test_remove_connection_callback(self):
        session = ScriptedSession(get_results=[FakeResponse(200, [])])
        self.start(session)
        self.server.remove_connection_callback(self.events.append)
        self.server.remove_connection_callback(self.events.append)  # no-op
        await self.wait_for(lambda: self.server.connected)
        await asyncio.sleep(0.01)
        self.assertEqual(self.events, [])
