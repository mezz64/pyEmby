"""IPv6 hosts: addresses must be bracketed in every URL pyEmby builds.

Without brackets, http://fe80::1:8096 is not a valid URL: the address's
colons run into the port.
"""

import asyncio
import socket
import unittest

from aiohttp import web, WSMsgType

from pyemby import EmbyDevice, EmbyServer
from pyemby.constants import API_URL, SOCKET_URL
from pyemby.server import _url_host

from test.test_server import make_server


class TestUrlHost(unittest.TestCase):

    def test_ipv6_is_bracketed(self):
        self.assertEqual(_url_host('::1'), '[::1]')
        self.assertEqual(_url_host('2001:db8::10'), '[2001:db8::10]')
        self.assertEqual(_url_host('::ffff:192.168.1.10'),
                         '[::ffff:192.168.1.10]')

    def test_already_bracketed_unchanged(self):
        self.assertEqual(_url_host('[::1]'), '[::1]')

    def test_zone_id_is_percent_encoded(self):
        self.assertEqual(_url_host('fe80::1%eth0'), '[fe80::1%25eth0]')

    def test_other_hosts_unchanged(self):
        for host in ('192.168.1.10', 'emby.local', 'emby', 'localhost',
                     'xn--emby-9ra.example'):
            with self.subTest(host=host):
                self.assertEqual(_url_host(host), host)

    def test_surrounding_whitespace_removed(self):
        self.assertEqual(_url_host(' ::1 '), '[::1]')
        self.assertEqual(_url_host('emby.local '), 'emby.local')


class TestConstructUrl(unittest.TestCase):

    def setUp(self):
        self.server = make_server()
        self.addCleanup(self.server._event_loop.close)
        self.server._host = '2001:db8::10'

    def test_all_schemes(self):
        for ssl, style, expected in (
                (False, API_URL, 'http://[2001:db8::10]:8096'),
                (True, API_URL, 'https://[2001:db8::10]:8096'),
                (False, SOCKET_URL, 'ws://[2001:db8::10]:8096'),
                (True, SOCKET_URL, 'wss://[2001:db8::10]:8096')):
            with self.subTest(ssl=ssl, style=style):
                self.server._ssl = ssl
                self.assertEqual(self.server.construct_url(style), expected)

    def test_unknown_style(self):
        self.assertIsNone(self.server.construct_url('other'))

    def test_ipv4_unchanged(self):
        self.server._host = '192.168.1.10'
        self.assertEqual(self.server.construct_url(API_URL),
                         'http://192.168.1.10:8096')

    def test_device_urls(self):
        device = EmbyDevice({
            'Id': 'sess-1', 'PlayState': {}, 'NowPlayingItem': {
                'Id': 'item-1', 'ImageTags': {'Primary': 'tag'}}},
            self.server)
        self.assertTrue(device.media_image_url.startswith(
            'http://[2001:db8::10]:8096/Items/item-1/Images/Primary?'))


def ipv6_loopback_available():
    try:
        with socket.socket(socket.AF_INET6) as sock:
            sock.bind(('::1', 0))
        return True
    except OSError:
        return False


@unittest.skipUnless(ipv6_loopback_available(), 'no IPv6 loopback')
class TestRealServerOverIpv6(unittest.IsolatedAsyncioTestCase):
    """Register and open the websocket against a local server on [::1]."""

    async def asyncSetUp(self):
        self.ws_messages = asyncio.Queue()
        app = web.Application()
        app.router.add_get('/Sessions', self.sessions)
        app.router.add_get('/', self.websocket)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, '::1', 0)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]
        self.addAsyncCleanup(self.runner.cleanup)

    async def sessions(self, request):
        if request.headers.get('X-Emby-Token') != 'secret':
            return web.Response(status=401)
        return web.json_response([{'DeviceId': 'tv', 'Client': 'Emby',
                                   'DeviceName': 'TV'}])

    async def websocket(self, request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        async for msg in ws:
            if msg.type == WSMsgType.TEXT:
                await self.ws_messages.put(msg.data)
        return ws

    async def test_register_and_websocket(self):
        for host in ('::1', '[::1]'):
            with self.subTest(host=host):
                server = EmbyServer(host, 'secret', port=self.port,
                                    loop=asyncio.get_running_loop())
                try:
                    self.assertTrue(await server.register())
                    self.assertIn('tv.Emby', server.devices)
                    msg = await asyncio.wait_for(self.ws_messages.get(), 5)
                    self.assertIn('SessionsStart', msg)
                finally:
                    await server.stop()


if __name__ == '__main__':
    unittest.main()
