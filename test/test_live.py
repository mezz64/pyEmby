"""Tests against a real Emby server.

Skipped unless EMBY_HOST and EMBY_API_KEY are set (EMBY_PORT and EMBY_SSL
optional), so they never run in CI. Run them with:

    EMBY_HOST=192.168.1.10 EMBY_API_KEY=... \\
        .venv/bin/python -m unittest test.test_live -v

No playback commands are sent. The only write is updating pyEmby's own
session capabilities, to make the server push a session update.
"""

import asyncio
import os
import unittest

from pyemby import (
    EmbyAuthError, EmbyConnectionError, EmbyDevice, EmbyError, EmbyServer)
from pyemby.constants import API_URL, FAST_RECONNECT_DELAY

HOST = os.environ.get('EMBY_HOST')
API_KEY = os.environ.get('EMBY_API_KEY')
SSL = os.environ.get('EMBY_SSL', '') in ('1', 'true')
PORT = int(os.environ.get('EMBY_PORT') or (8920 if SSL else 8096))


async def wait_until(predicate, timeout=15):
    async def poll():
        while not predicate():
            await asyncio.sleep(0.1)
    await asyncio.wait_for(poll(), timeout)


@unittest.skipUnless(HOST and API_KEY,
                     'set EMBY_HOST and EMBY_API_KEY to run live tests')
class TestLiveServer(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.emby = EmbyServer(HOST, API_KEY, port=PORT, ssl=SSL)
        self.addAsyncCleanup(self.emby.stop)

    async def test_register_and_list_devices(self):
        self.assertTrue(await self.emby.register())
        self.assertIsInstance(self.emby.sessions, list)
        for key, device in self.emby.devices.items():
            self.assertIsInstance(device, EmbyDevice)
            # pyEmby's own sessions (this or another instance) are hidden.
            self.assertFalse(self.emby._is_pyemby_session(device.session_raw),
                             key)
            self.assertEqual(key, '{}.{}'.format(device.unique_id,
                                                 device.client))
            # Every property must be readable on real data.
            for prop in ('name', 'username', 'app_version', 'state',
                         'is_nowplaying', 'supported_commands',
                         'playable_media_types', 'device_type', 'user_id',
                         'volume_level', 'is_muted', 'repeat_mode',
                         'shuffle', 'playback_rate', 'can_seek',
                         'play_method', 'audio_stream_index',
                         'subtitle_stream_index',
                         'supports_remote_control', 'media_title',
                         'media_type', 'media_artist', 'media_image_url',
                         'media_position', 'media_runtime',
                         'media_percent_played'):
                getattr(device, prop)

    async def test_websocket_receives_session_updates(self):
        received = []
        original = self.emby.process_msg

        def record(msg):
            received.append(msg)
            original(msg)
        self.emby.process_msg = record

        self.emby.start()
        await wait_until(lambda: self.emby.wsck is not None)
        await asyncio.sleep(0.5)  # let SessionsStart reach the server

        # Emby 4.x only pushes "Sessions" messages when a session changes,
        # not on a timer. Trigger a harmless change to pyEmby's own session
        # (its reported capabilities) so an update is sent.
        url = '{}/Sessions/Capabilities'.format(
            self.emby.construct_url(API_URL))
        await self.emby.api_post(url, {'PlayableMediaTypes': '',
                                       'SupportsMediaControl': 'false'})
        await wait_until(lambda: any('"Sessions"' in m for m in received))
        self.assertIsNotNone(self.emby.wsck)
        self.assertFalse(self.emby._socket_task.done())

    async def test_connection_state_follows_websocket(self):
        events = []
        self.emby.add_connection_callback(events.append)
        self.emby._reconnect_delay = lambda fail_count: 0
        self.emby.start()
        await wait_until(lambda: events == [True])
        self.assertTrue(self.emby.connected)

        await self.emby.wsck.close()  # simulate the connection dropping
        await wait_until(lambda: events == [True, False, True])
        self.assertTrue(self.emby.connected)

        await self.emby.stop()
        await asyncio.sleep(0)
        self.assertEqual(events, [True, False, True, False])
        self.assertFalse(self.emby.connected)

    async def test_drop_reconnects_fast(self):
        """With the real delays, a dropped connection is back within the
        fast retry interval, not the 10 s first backoff step."""
        events = []
        self.emby.add_connection_callback(events.append)
        self.emby.start()
        await wait_until(lambda: events == [True])
        loop = asyncio.get_running_loop()
        dropped = loop.time()
        await self.emby.wsck.close()  # simulate the connection dropping
        await wait_until(lambda: events == [True, False, True], timeout=9)
        self.assertLess(loop.time() - dropped, FAST_RECONNECT_DELAY + 3)

    async def test_reconnect_reloads_sessions(self):
        """Dropping the websocket reconnects and reloads the session list
        (the server sends nothing on its own after a reconnect)."""
        reloads = []
        original = self.emby._refresh_sessions

        async def record():
            reloads.append(self.emby.wsck)
            await original()
        self.emby._refresh_sessions = record
        self.emby._reconnect_delay = lambda fail_count: 0

        self.emby.start()
        await wait_until(lambda: len(reloads) == 1)
        first = self.emby.wsck
        await first.close()  # simulate the connection dropping
        await wait_until(lambda: len(reloads) == 2)
        self.assertIsNot(reloads[1], first)
        self.assertFalse(self.emby._socket_task.done())
        self.assertTrue(self.emby.devices or self.emby.sessions is not None)

    async def test_stop_is_clean(self):
        self.emby.start()
        await wait_until(lambda: self.emby.wsck is not None)
        await asyncio.wait_for(self.emby.stop(), 5)
        self.assertIsNone(self.emby.wsck)
        self.assertIsNone(self.emby._socket_task)

    async def test_bad_api_key_is_rejected(self):
        bad = EmbyServer(HOST, 'not-a-real-key', port=PORT, ssl=SSL)
        self.addAsyncCleanup(bad.stop)
        with self.assertLogs('pyemby.server', 'ERROR'):
            self.assertFalse(await bad.register())
        with self.assertRaises(EmbyAuthError):
            await bad.get_server_info()

    async def test_command_to_ended_session_raises(self):
        """Uses a made-up session ID, so nothing is sent to a player."""
        gone = EmbyDevice({'Id': 'pyemby-test-no-such-session'}, self.emby)
        with self.assertRaises(EmbyError) as ctx:
            await gone.media_pause()
        self.assertNotIsInstance(ctx.exception,
                                 (EmbyAuthError, EmbyConnectionError))
        self.assertIn('404', str(ctx.exception))

        bad = EmbyServer(HOST, 'not-a-real-key', port=PORT, ssl=SSL)
        self.addAsyncCleanup(bad.stop)
        with self.assertRaises(EmbyAuthError):
            await EmbyDevice({'Id': 'pyemby-test-no-such-session'},
                             bad).media_pause()

    async def test_helpers_to_ended_session_raise(self):
        """General commands, messages and play requests reach Emby's
        session lookup (HTTP 404), so the endpoints exist and the server
        routes them. Uses a made-up session ID: nothing reaches a player.
        """
        gone = EmbyDevice({'Id': 'pyemby-test-no-such-session'}, self.emby)
        for name, call in (
                ('set_volume', gone.set_volume(20)),
                ('set_shuffle', gone.set_shuffle(True)),
                ('media_play_pause', gone.media_play_pause()),
                ('send_message', gone.send_message('test', timeout=1)),
                ('play_items', gone.play_items(['1']))):
            with self.subTest(name):
                with self.assertRaises(EmbyError) as ctx:
                    await call
                self.assertNotIsInstance(
                    ctx.exception, (EmbyAuthError, EmbyConnectionError))
                self.assertIn('404', str(ctx.exception))

    async def test_server_info(self):
        info = await self.emby.get_server_info()
        self.assertTrue(info['Id'])
        self.assertTrue(info['ServerName'])
        self.assertTrue(info['Version'])

    async def test_users(self):
        users = await self.emby.get_users()
        self.assertTrue(users, 'expected at least one user on the server')
        self.assertEqual([user.name.casefold() for user in users],
                         sorted(user.name.casefold() for user in users))
        info = await self.emby.get_server_info()
        for user in users:
            self.assertTrue(user.id)
            self.assertTrue(user.name)
            self.assertEqual(user.server_id, info['Id'])
            # Every property must be readable on real data.
            for prop in ('is_administrator', 'is_hidden', 'is_disabled',
                         'has_password', 'primary_image_tag',
                         'last_activity_date', 'last_login_date'):
                getattr(user, prop)
        self.assertTrue(any(user.is_administrator for user in users))

        one = await self.emby.get_user(users[0].id)
        self.assertEqual(one.id, users[0].id)
        self.assertEqual(one.name, users[0].name)

    async def test_unknown_user_is_emby_error(self):
        with self.assertRaises(EmbyError) as ctx:
            await self.emby.get_user('0' * 32)
        self.assertNotIsInstance(
            ctx.exception, (EmbyAuthError, EmbyConnectionError))

    async def test_wrong_port_is_connection_error(self):
        wrong = EmbyServer(HOST, API_KEY, port=1, ssl=SSL)
        self.addAsyncCleanup(wrong.stop)
        with self.assertRaises(EmbyConnectionError):
            await wrong.get_server_info()


if __name__ == '__main__':
    unittest.main()
