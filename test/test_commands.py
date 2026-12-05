"""Playback commands raise when they fail (no network access).

They used to log and return None, so a caller like Home Assistant could
not tell the user a play/pause didn't happen. The status codes and
messages below are what Emby 4.11 returns.
"""

import asyncio
from unittest import mock

import aiohttp

from pyemby import EmbyDevice, EmbyError, EmbyAuthError, EmbyConnectionError
from pyemby import server as server_module

from test.test_requests import FakeResponse, RequestTestCase


class TextResponse(FakeResponse):

    def __init__(self, status, text=''):
        super().__init__(status)
        self._text = text

    async def text(self):
        return self._text


class CommandTestCase(RequestTestCase):

    def setUp(self):
        super().setUp()
        self.device = EmbyDevice({'Id': 'sess-1'}, self.server)


class TestCommandsSucceed(CommandTestCase):

    async def test_each_command_posts_to_its_url(self):
        for command, path in ((self.device.media_play, 'unpause'),
                              (self.device.media_pause, 'pause'),
                              (self.device.media_stop, 'stop'),
                              (self.device.media_next, 'nexttrack'),
                              (self.device.media_previous, 'previoustrack')):
            with self.subTest(path=path):
                session = self.use_session(result=TextResponse(204))
                self.assertIsNone(await command())
                self.assertEqual(
                    session.calls[0][0][0],
                    'http://emby.local:8096/Sessions/sess-1/Playing/' + path)

    async def test_seek(self):
        session = self.use_session(result=TextResponse(204))
        await self.device.media_seek(90.5)
        url, kwargs = session.calls[0][0][0], session.calls[0][1]
        self.assertTrue(url.endswith('/Sessions/sess-1/Playing/seek'))
        self.assertEqual(kwargs['params'],
                         {'SeekPositionTicks': 905000000, 'static': 'true'})

    async def test_any_2xx_is_success(self):
        for status in (200, 204):
            with self.subTest(status=status):
                self.use_session(result=TextResponse(status))
                await self.device.media_pause()

    async def test_response_released(self):
        for response in (TextResponse(204), TextResponse(404, 'gone')):
            self.use_session(result=response)
            try:
                await self.device.media_pause()
            except EmbyError:
                pass
            self.assertTrue(response.released, response.status)


class TestCommandsRaise(CommandTestCase):

    async def assert_raises(self, exc_type, **session_kwargs):
        self.use_session(**session_kwargs)
        with self.assertRaises(exc_type) as ctx:
            await self.device.media_pause()
        return ctx.exception

    async def test_session_gone(self):
        err = await self.assert_raises(EmbyError, result=TextResponse(
            404, 'Session sess-1 not found.'))
        self.assertNotIsInstance(err, (EmbyAuthError, EmbyConnectionError))
        self.assertIn('404', str(err))
        self.assertIn('Session sess-1 not found.', str(err))

    async def test_refused(self):
        err = await self.assert_raises(EmbyError, result=TextResponse(
            400, "Requested value 'bogus' was not found."))
        self.assertNotIsInstance(err, (EmbyAuthError, EmbyConnectionError))
        self.assertIn('bogus', str(err))

    async def test_rejected_key(self):
        for status in (401, 403):
            with self.subTest(status=status):
                await self.assert_raises(EmbyAuthError, result=TextResponse(
                    status, 'Access token is invalid or expired.'))

    async def test_server_error(self):
        for status in (500, 503):
            with self.subTest(status=status):
                await self.assert_raises(EmbyConnectionError,
                                         result=TextResponse(status))

    async def test_unreachable(self):
        exc = aiohttp.ClientConnectionError('refused')
        err = await self.assert_raises(EmbyConnectionError, exc=exc)
        self.assertIs(err.__cause__, exc)

    async def test_timeout(self):
        with mock.patch.object(server_module, 'DEFAULT_TIMEOUT', 0.01):
            await self.assert_raises(EmbyConnectionError,
                                     result=TextResponse(204), delay=1)

    async def test_long_message_truncated(self):
        err = await self.assert_raises(EmbyError,
                                       result=TextResponse(404, 'x' * 5000))
        self.assertLess(len(str(err)), 300)

    async def test_cancellation_is_not_converted(self):
        self.use_session(exc=asyncio.CancelledError())
        with self.assertRaises(asyncio.CancelledError):
            await self.device.media_pause()


class TestApiPostStillReturnsNone(CommandTestCase):

    async def test_failure_logs_and_returns_none(self):
        self.use_session(result=TextResponse(404, 'Session x not found.'))
        with self.assertLogs('pyemby.server', 'ERROR') as logs:
            self.assertIsNone(await self.server.api_post('http://x', {}))
        self.assertIn('Session x not found.', logs.output[0])

    async def test_success_returns_text(self):
        self.use_session(result=TextResponse(204))
        self.assertEqual(await self.server.api_post('http://x', {}), '')
