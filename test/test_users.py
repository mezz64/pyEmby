"""EmbyUser, get_users() and get_user() (no network access)."""

from datetime import datetime, timezone
import unittest

import aiohttp

import pyemby
from pyemby import EmbyError, EmbyAuthError, EmbyConnectionError, EmbyUser
from pyemby.user import parse_emby_date

from test.test_requests import FakeResponse, RequestTestCase

JOHN = {
    'Name': 'John', 'Id': '7023fa26879c6170eee01731f7304255',
    'ServerId': 'cd0822f3239cb58ada101091bface8e0',
    'HasPassword': True, 'HasConfiguredPassword': True,
    'LastActivityDate': '2026-12-23T02:58:17.2120578Z',
    'LastLoginDate': '2026-12-20T10:00:00Z',
    'Policy': {'IsAdministrator': True, 'IsHidden': False,
               'IsDisabled': False},
}
KOZAK = {
    'Name': 'kozak', 'Id': '68654d41d023446daa8b28d01b7c7afd',
    'HasPassword': False, 'PrimaryImageTag': 'tag1',
    'Policy': {'IsAdministrator': False, 'IsHidden': True,
               'IsDisabled': True},
}
COLIN = {'Name': 'Colin', 'Id': '77f41fb87a5e4a52bc9bec2cb4ebbd46'}


class SequenceSession:
    """Answers each GET with the next canned response."""

    def __init__(self, *results):
        self.results = list(results)
        self.calls = []

    async def get(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


class UserTestCase(RequestTestCase):

    def use_sequence(self, *results):
        self.server._api_session = SequenceSession(*results)
        self.server._own_session = False
        return self.server._api_session

    def urls(self):
        return [call[0][0] for call in self.server._api_session.calls]


class TestEmbyUser(unittest.TestCase):

    def test_exported(self):
        self.assertIs(pyemby.EmbyUser, EmbyUser)

    def test_properties(self):
        user = EmbyUser(JOHN)
        self.assertEqual(user.id, JOHN['Id'])
        self.assertEqual(user.name, 'John')
        self.assertEqual(user.server_id, JOHN['ServerId'])
        self.assertTrue(user.is_administrator)
        self.assertFalse(user.is_hidden)
        self.assertFalse(user.is_disabled)
        self.assertTrue(user.has_password)
        self.assertIsNone(user.primary_image_tag)
        self.assertEqual(
            user.last_activity_date,
            datetime(2026, 12, 23, 2, 58, 17, 212057, tzinfo=timezone.utc))
        self.assertEqual(user.last_login_date,
                         datetime(2026, 12, 20, 10, tzinfo=timezone.utc))
        self.assertIs(user.raw, JOHN)

    def test_flags(self):
        user = EmbyUser(KOZAK)
        self.assertFalse(user.is_administrator)
        self.assertTrue(user.is_hidden)
        self.assertTrue(user.is_disabled)
        self.assertFalse(user.has_password)
        self.assertEqual(user.primary_image_tag, 'tag1')

    def test_missing_fields_have_defaults(self):
        user = EmbyUser({'Id': 'x', 'Policy': None})
        self.assertEqual(user.name, '')
        self.assertIsNone(user.server_id)
        self.assertFalse(user.is_administrator)
        self.assertFalse(user.is_hidden)
        self.assertFalse(user.has_password)
        self.assertIsNone(user.last_activity_date)

    def test_repr(self):
        self.assertEqual(repr(EmbyUser(COLIN)),
                         "<EmbyUser 'Colin' {}>".format(COLIN['Id']))


class TestParseEmbyDate(unittest.TestCase):

    def test_formats(self):
        utc = timezone.utc
        cases = {
            '2026-12-23T02:58:17.2120578Z':
                datetime(2026, 12, 23, 2, 58, 17, 212057, tzinfo=utc),
            '2026-12-23T02:58:17.5Z':
                datetime(2026, 12, 23, 2, 58, 17, 500000, tzinfo=utc),
            '2026-12-23T02:58:17Z': datetime(2026, 12, 23, 2, 58, 17,
                                             tzinfo=utc),
            '2026-12-23T02:58:17': datetime(2026, 12, 23, 2, 58, 17,
                                            tzinfo=utc),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(parse_emby_date(text), expected)

    def test_offset(self):
        parsed = parse_emby_date('2026-12-23T02:58:17.25+02:00')
        self.assertEqual(parsed, datetime(2026, 12, 23, 0, 58, 17, 250000,
                                          tzinfo=timezone.utc))

    def test_invalid(self):
        for value in (None, '', 'yesterday', 12, '2026-13-45T00:00:00Z'):
            with self.subTest(value=value):
                self.assertIsNone(parse_emby_date(value))


class TestGetUsers(UserTestCase):

    async def test_returns_users_sorted_by_name(self):
        self.use_sequence(FakeResponse(
            200, {'Items': [JOHN, KOZAK, COLIN], 'TotalRecordCount': 3}))
        users = await self.server.get_users()
        self.assertEqual([user.name for user in users],
                         ['Colin', 'John', 'kozak'])
        self.assertTrue(all(isinstance(user, EmbyUser) for user in users))
        self.assertEqual(self.urls(),
                         ['http://emby.local:8096/Users/Query'])

    async def test_includes_hidden_and_disabled(self):
        self.use_sequence(FakeResponse(200, {'Items': [KOZAK]}))
        users = await self.server.get_users()
        self.assertEqual([user.id for user in users], [KOZAK['Id']])

    async def test_falls_back_to_plain_list_on_older_servers(self):
        self.use_sequence(FakeResponse(404), FakeResponse(200, [JOHN, COLIN]))
        users = await self.server.get_users()
        self.assertEqual([user.name for user in users], ['Colin', 'John'])
        self.assertEqual(self.urls(),
                         ['http://emby.local:8096/Users/Query',
                          'http://emby.local:8096/Users'])

    async def test_skips_entries_without_an_id(self):
        self.use_sequence(FakeResponse(
            200, {'Items': [JOHN, {'Name': 'ghost'}, 'junk']}))
        users = await self.server.get_users()
        self.assertEqual([user.name for user in users], ['John'])

    async def test_does_not_need_start(self):
        self.use_sequence(FakeResponse(200, {'Items': []}))
        self.assertEqual(await self.server.get_users(), [])
        self.assertIsNone(self.server._socket_task)

    async def test_rejected_key(self):
        self.use_sequence(FakeResponse(401))
        with self.assertRaises(EmbyAuthError):
            await self.server.get_users()

    async def test_unreachable(self):
        self.use_sequence(aiohttp.ClientConnectionError('refused'))
        with self.assertRaises(EmbyConnectionError):
            await self.server.get_users()

    async def test_both_endpoints_missing(self):
        self.use_sequence(FakeResponse(404), FakeResponse(404))
        with self.assertRaises(EmbyConnectionError):
            await self.server.get_users()

    async def test_unexpected_response(self):
        for payload in ({}, {'Items': None}, 'hello', None):
            with self.subTest(payload=payload):
                self.use_sequence(FakeResponse(200, payload))
                with self.assertRaises(EmbyConnectionError):
                    await self.server.get_users()


class TestGetUser(UserTestCase):

    async def test_returns_user(self):
        self.use_sequence(FakeResponse(200, JOHN))
        user = await self.server.get_user(JOHN['Id'])
        self.assertEqual(user.name, 'John')
        self.assertEqual(self.urls(), [
            'http://emby.local:8096/Users/{}'.format(JOHN['Id'])])

    async def test_id_is_escaped(self):
        self.use_sequence(FakeResponse(200, JOHN))
        await self.server.get_user('a/b?c')
        self.assertEqual(self.urls(),
                         ['http://emby.local:8096/Users/a%2Fb%3Fc'])

    async def test_unknown_user_is_emby_error_not_connection_error(self):
        self.use_sequence(FakeResponse(404))
        with self.assertRaises(EmbyError) as ctx:
            await self.server.get_user('0' * 32)
        self.assertNotIsInstance(ctx.exception, EmbyConnectionError)
        self.assertIn('0' * 32, str(ctx.exception))

    async def test_rejected_key(self):
        self.use_sequence(FakeResponse(403))
        with self.assertRaises(EmbyAuthError):
            await self.server.get_user(JOHN['Id'])

    async def test_server_error(self):
        self.use_sequence(FakeResponse(500))
        with self.assertRaises(EmbyConnectionError):
            await self.server.get_user('not-a-guid')

    async def test_unexpected_response(self):
        for payload in ([], {}, {'Name': 'x'}):
            with self.subTest(payload=payload):
                self.use_sequence(FakeResponse(200, payload))
                with self.assertRaises(EmbyConnectionError):
                    await self.server.get_user(JOHN['Id'])


if __name__ == '__main__':
    unittest.main()
