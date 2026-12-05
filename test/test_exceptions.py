"""Distinct exceptions and get_server_info() (no network access).

A caller like a Home Assistant config flow needs to tell a rejected API
key from an unreachable server, so the raising request path maps every
failure to EmbyAuthError or EmbyConnectionError. The older api_request()
keeps returning None for any failure.
"""

import asyncio
import unittest
from unittest import mock

import aiohttp

import pyemby
from pyemby import server as server_module
from pyemby import EmbyError, EmbyAuthError, EmbyConnectionError

from test.test_requests import FakeResponse, RequestTestCase

SERVER_INFO = {'Id': 'abc123', 'ServerName': 'Test', 'Version': '4.11.0.21'}


class BadJsonResponse(FakeResponse):

    def __init__(self, exc):
        super().__init__(200)
        self.exc = exc

    async def json(self):
        raise self.exc


class TestHierarchy(unittest.TestCase):

    def test_exported_and_share_a_base(self):
        self.assertIs(pyemby.EmbyAuthError, EmbyAuthError)
        self.assertTrue(issubclass(EmbyAuthError, EmbyError))
        self.assertTrue(issubclass(EmbyConnectionError, EmbyError))
        self.assertFalse(issubclass(EmbyAuthError, EmbyConnectionError))


class TestGetJson(RequestTestCase):

    async def assert_raises(self, exc_type, **session_kwargs):
        self.use_session(**session_kwargs)
        with self.assertRaises(exc_type) as ctx:
            await self.server._get_json('http://x/Sessions')
        return ctx.exception

    async def test_rejected_key_is_auth_error(self):
        for status in (401, 403):
            with self.subTest(status=status):
                err = await self.assert_raises(
                    EmbyAuthError, result=FakeResponse(status))
                self.assertIn(str(status), str(err))

    async def test_error_status_is_connection_error(self):
        for status in (404, 500, 503):
            with self.subTest(status=status):
                err = await self.assert_raises(
                    EmbyConnectionError, result=FakeResponse(status))
                self.assertNotIsInstance(err, EmbyAuthError)

    async def test_network_errors_are_connection_errors(self):
        for exc in (aiohttp.ClientConnectionError('refused'),
                    ConnectionRefusedError(111, 'refused'),
                    OSError('no route to host')):
            with self.subTest(exc=exc):
                err = await self.assert_raises(EmbyConnectionError, exc=exc)
                self.assertIs(err.__cause__, exc)

    async def test_timeout_is_connection_error(self):
        with mock.patch.object(server_module, 'DEFAULT_TIMEOUT', 0.01):
            await self.assert_raises(EmbyConnectionError,
                                     result=FakeResponse(200, []), delay=1)

    async def test_invalid_json_is_connection_error(self):
        for exc in (ValueError('Expecting value'),
                    aiohttp.ContentTypeError(mock.Mock(), ())):
            with self.subTest(exc=exc):
                await self.assert_raises(EmbyConnectionError,
                                         result=BadJsonResponse(exc))

    async def test_error_payload_is_base_error(self):
        err = await self.assert_raises(EmbyError, result=FakeResponse(
            200, {'error': {'code': 1, 'message': 'bad'}}))
        self.assertNotIsInstance(err, (EmbyAuthError, EmbyConnectionError))
        self.assertIn('bad', str(err))

    async def test_response_released(self):
        for response in (FakeResponse(200, []), FakeResponse(401),
                         FakeResponse(503)):
            self.use_session(result=response)
            try:
                await self.server._get_json('http://x')
            except EmbyError:
                pass
            self.assertTrue(response.released, response.status)

    async def test_cancellation_is_not_converted(self):
        self.use_session(exc=asyncio.CancelledError())
        with self.assertRaises(asyncio.CancelledError):
            await self.server._get_json('http://x')


class TestApiRequestStillReturnsNone(RequestTestCase):

    async def test_invalid_json_returns_none(self):
        """Used to escape as an uncaught ValueError."""
        self.use_session(result=BadJsonResponse(ValueError('bad')))
        with self.assertLogs('pyemby.server', 'ERROR'):
            self.assertIsNone(await self.server.api_request('http://x', {}))

    async def test_auth_error_returns_none(self):
        self.use_session(result=FakeResponse(401))
        with self.assertLogs('pyemby.server', 'ERROR') as logs:
            self.assertIsNone(await self.server.api_request('http://x', {}))
        self.assertIn('401', logs.output[0])


class TestRegisterLogging(RequestTestCase):

    async def test_rejected_key_says_so(self):
        self.use_session(result=FakeResponse(401))
        with self.assertLogs('pyemby.server', 'ERROR') as logs:
            self.assertFalse(await self.server.register())
        self.assertIn('check the API key', logs.output[0])
        self.assertFalse(self.server._registered)


class TestGetServerInfo(RequestTestCase):

    async def test_returns_info(self):
        session = self.use_session(result=FakeResponse(200, SERVER_INFO))
        self.assertEqual(await self.server.get_server_info(), SERVER_INFO)
        url = session.calls[0][0][0]
        self.assertEqual(url, 'http://emby.local:8096/System/Info')

    async def test_does_not_need_start(self):
        """Usable to validate a config before anything is started."""
        self.use_session(result=FakeResponse(200, SERVER_INFO))
        self.assertFalse(self.server._registered)
        await self.server.get_server_info()
        self.assertIsNone(self.server._register_task)
        self.assertIsNone(self.server._socket_task)

    async def test_rejected_key(self):
        self.use_session(result=FakeResponse(401))
        with self.assertRaises(EmbyAuthError):
            await self.server.get_server_info()

    async def test_unreachable(self):
        self.use_session(exc=aiohttp.ClientConnectionError('refused'))
        with self.assertRaises(EmbyConnectionError):
            await self.server.get_server_info()

    async def test_not_an_emby_server(self):
        for payload in ([], {}, {'ServerName': 'x'}, 'hello'):
            with self.subTest(payload=payload):
                self.use_session(result=FakeResponse(200, payload))
                with self.assertRaises(EmbyConnectionError):
                    await self.server.get_server_info()


if __name__ == '__main__':
    unittest.main()
