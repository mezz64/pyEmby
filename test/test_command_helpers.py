"""General command, message and play helpers on EmbyDevice (no network).

Request shapes follow what Emby's own web client sends when it remote
controls another session (modules/sessionplayer.js in Emby 4.11):
general commands are POSTed to /Sessions/{Id}/Command as
{"Name": ..., "Arguments": {...}} with string values, messages to
/Sessions/{Id}/Message as JSON, and play requests to /Sessions/{Id}/Playing
with query parameters.
"""

from pyemby import EmbyDevice, EmbyError, EmbyAuthError, EmbyConnectionError
from pyemby.constants import PLAY_NEXT, REPEAT_ALL

from test.test_commands import CommandTestCase, TextResponse

BASE = 'http://emby.local:8096/Sessions/sess-1'


class HelperTestCase(CommandTestCase):

    async def sent(self, call):
        """Await a helper call; return (url, json body, params) it POSTed."""
        session = self.use_session(result=TextResponse(204))
        self.assertIsNone(await call)
        self.assertEqual(len(session.calls), 1)
        args, kwargs = session.calls[0]
        return args[0], kwargs.get('json'), kwargs.get('params')


class TestGeneralCommands(HelperTestCase):

    async def test_send_command_without_arguments(self):
        url, body, _ = await self.sent(self.device.send_command('GoHome'))
        self.assertEqual(url, BASE + '/Command')
        self.assertEqual(body, {'Name': 'GoHome'})

    async def test_arguments_are_sent_as_strings(self):
        _, body, _ = await self.sent(self.device.send_command(
            'Custom', {'Number': 5, 'Flag': True, 'Off': False, 'Text': 'x'}))
        self.assertEqual(body['Arguments'], {
            'Number': '5', 'Flag': 'true', 'Off': 'false', 'Text': 'x'})

    async def test_helpers_send_expected_commands(self):
        dev = self.device
        cases = (
            (dev.set_volume(35), 'SetVolume', {'Volume': '35'}),
            (dev.set_volume(0), 'SetVolume', {'Volume': '0'}),
            (dev.set_volume(100), 'SetVolume', {'Volume': '100'}),
            (dev.volume_up(), 'VolumeUp', None),
            (dev.volume_down(), 'VolumeDown', None),
            (dev.set_mute(True), 'Mute', None),
            (dev.set_mute(False), 'Unmute', None),
            (dev.toggle_mute(), 'ToggleMute', None),
            (dev.set_repeat_mode(REPEAT_ALL), 'SetRepeatMode',
             {'RepeatMode': 'RepeatAll'}),
            (dev.set_shuffle(True), 'SetShuffle', {'Shuffle': 'true'}),
            (dev.set_shuffle(False), 'SetShuffle', {'Shuffle': 'false'}),
            (dev.set_audio_stream_index(2), 'SetAudioStreamIndex',
             {'Index': '2'}),
            (dev.set_subtitle_stream_index(-1), 'SetSubtitleStreamIndex',
             {'Index': '-1'}),
        )
        for call, name, arguments in cases:
            with self.subTest(name=name, arguments=arguments):
                url, body, _ = await self.sent(call)
                self.assertEqual(url, BASE + '/Command')
                expected = {'Name': name}
                if arguments:
                    expected['Arguments'] = arguments
                self.assertEqual(body, expected)

    async def test_fractional_volume_is_rounded(self):
        _, body, _ = await self.sent(self.device.set_volume(35.6))
        self.assertEqual(body['Arguments'], {'Volume': '36'})

    def test_invalid_values_raise_before_sending(self):
        session = self.use_session(result=TextResponse(204))
        for call in (lambda: self.device.set_volume(101),
                     lambda: self.device.set_volume(-1),
                     lambda: self.device.set_volume(True),
                     lambda: self.device.set_repeat_mode('RepeatSome')):
            with self.assertRaises(ValueError):
                call()
        self.assertEqual(session.calls, [])

    async def test_failures_raise(self):
        for response, exc_type in (
                (TextResponse(404, 'Session sess-1 not found.'), EmbyError),
                (TextResponse(401), EmbyAuthError),
                (TextResponse(500), EmbyConnectionError)):
            with self.subTest(status=response.status):
                self.use_session(result=response)
                with self.assertRaises(exc_type):
                    await self.device.set_mute(True)


class TestPlayPause(HelperTestCase):

    async def test_play_pause(self):
        url, body, _ = await self.sent(self.device.media_play_pause())
        self.assertEqual(url, BASE + '/Playing/PlayPause')
        self.assertIsNone(body)


class TestSendMessage(HelperTestCase):

    async def test_text_only(self):
        url, body, _ = await self.sent(self.device.send_message('Hello'))
        self.assertEqual(url, BASE + '/Message')
        self.assertEqual(body, {'Text': 'Hello'})

    async def test_header_and_timeout(self):
        _, body, _ = await self.sent(
            self.device.send_message('Dinner', header='Home', timeout=7.5))
        self.assertEqual(body, {'Text': 'Dinner', 'Header': 'Home',
                                'TimeoutMs': 7500})

    async def test_failure_raises(self):
        self.use_session(result=TextResponse(404, 'gone'))
        with self.assertRaises(EmbyError):
            await self.device.send_message('Hello')


class TestPlayItems(HelperTestCase):

    async def test_play_now(self):
        url, body, params = await self.sent(
            self.device.play_items(['a1', 'b2']))
        self.assertEqual(url, BASE + '/Playing')
        self.assertIsNone(body)
        self.assertEqual(params, {'ItemIds': 'a1,b2', 'PlayCommand': 'PlayNow'})

    async def test_command_and_start_position(self):
        _, _, params = await self.sent(self.device.play_items(
            ['a1'], command=PLAY_NEXT, start_position=90.5))
        self.assertEqual(params, {'ItemIds': 'a1', 'PlayCommand': 'PlayNext',
                                  'StartPositionTicks': 905000000})

    async def test_single_id_string(self):
        _, _, params = await self.sent(self.device.play_items('a1'))
        self.assertEqual(params['ItemIds'], 'a1')

    async def test_invalid_arguments_raise_before_sending(self):
        session = self.use_session(result=TextResponse(204))
        with self.assertRaises(ValueError):
            await self.device.play_items([])
        with self.assertRaises(ValueError):
            await self.device.play_items(['a1'], command='PlaySometime')
        self.assertEqual(session.calls, [])


class TestSupportsCommand(HelperTestCase):

    def make(self, commands):
        session = {'Id': 'sess-1'}
        if commands is not None:
            session['SupportedCommands'] = commands
        return EmbyDevice(session, self.server)

    def test_listed_commands(self):
        dev = self.make(['Mute', 'Unmute', 'ToggleMute', 'DisplayMessage'])
        self.assertTrue(dev.supports_command('Mute'))
        self.assertTrue(dev.supports_command('displaymessage'))
        self.assertFalse(dev.supports_command('SetVolume'))

    def test_no_commands_reported(self):
        self.assertFalse(self.make(None).supports_command('Mute'))
        self.assertFalse(self.make([]).supports_command('Mute'))
