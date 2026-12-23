#!/usr/bin/env python3
"""Exercise pyEmby against a real Emby server.

Connection settings come from flags or environment variables:

    EMBY_HOST      server host name or IP            (required)
    EMBY_API_KEY   API key from Dashboard > API Keys  (required)
    EMBY_PORT      port, default 8096 (8920 with --ssl)
    EMBY_SSL       set to 1 to use https/wss

Commands:

    monitor              watch devices, connection changes and other
                         server messages (default)
    info                 register once, list sessions, exit
    users                list the server's user accounts, exit
    control KEY ACTION [VALUE]
                         send a command; ACTION is one of:
                           play, pause, playpause, stop, next, previous,
                           seek SECONDS, volume 0-100, volumeup, volumedown,
                           mute, unmute, togglemute,
                           repeat RepeatNone|RepeatAll|RepeatOne,
                           shuffle on|off, audio INDEX, subtitle INDEX (-1 off),
                           message TEXT, play-item ITEM_ID
    capture FILE         save raw /Sessions JSON (for building test fixtures)

KEY for `control` may be the full device key (<DeviceId>.<Client>) or any
unique, case-insensitive substring of the key or device name.

Add -v for pyEmby debug logging.
"""

import argparse
import asyncio
import json
import logging
import os
import sys
import time

from pyemby import EmbyError, EmbyServer
from pyemby.constants import API_URL

_LOGGER = logging.getLogger('emby_live')


def parse_args():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--host', default=os.environ.get('EMBY_HOST'))
    parser.add_argument('--api-key', default=os.environ.get('EMBY_API_KEY'))
    parser.add_argument('--port', type=int,
                        default=int(os.environ['EMBY_PORT'])
                        if os.environ.get('EMBY_PORT') else None)
    parser.add_argument('--ssl', action='store_true',
                        default=os.environ.get('EMBY_SSL', '') in ('1', 'true'))
    parser.add_argument('-v', '--verbose', action='store_true',
                        help='enable pyEmby debug logging')
    parser.add_argument('--timeout', type=float, default=15,
                        help='seconds to wait for the server (info/control/capture)')

    sub = parser.add_subparsers(dest='command')
    sub.add_parser('monitor', help='watch devices and events')
    sub.add_parser('info', help='list current sessions and exit')
    sub.add_parser('users', help='list user accounts and exit')
    ctl = sub.add_parser('control', help='send a command to a device')
    ctl.add_argument('device')
    ctl.add_argument('action', choices=sorted(
        CONTROL_ACTIONS_NO_VALUE + CONTROL_ACTIONS_WITH_VALUE))
    ctl.add_argument('value', nargs='?',
                     help='the value for actions that take one')
    cap = sub.add_parser('capture', help='save raw session JSON')
    cap.add_argument('file')

    args = parser.parse_args()
    args.command = args.command or 'monitor'
    if not args.host or not args.api_key:
        parser.error('set EMBY_HOST and EMBY_API_KEY (or pass --host/--api-key)')
    if args.port is None:
        args.port = 8920 if args.ssl else 8096
    if args.command == 'control' \
            and args.action in CONTROL_ACTIONS_WITH_VALUE \
            and args.value is None:
        parser.error('{} needs a value'.format(args.action))
    return args


CONTROL_ACTIONS_NO_VALUE = [
    'play', 'pause', 'playpause', 'stop', 'next', 'previous', 'volumeup',
    'volumedown', 'mute', 'unmute', 'togglemute']
# The Emby general command each non-playback `control` action sends.
CONTROL_COMMAND_NAMES = {
    'volume': 'SetVolume', 'volumeup': 'VolumeUp', 'volumedown': 'VolumeDown',
    'mute': 'Mute', 'unmute': 'Unmute', 'togglemute': 'ToggleMute',
    'repeat': 'SetRepeatMode', 'shuffle': 'SetShuffle',
    'audio': 'SetAudioStreamIndex', 'subtitle': 'SetSubtitleStreamIndex',
    'message': 'DisplayMessage'}
CONTROL_ACTIONS_WITH_VALUE = [
    'seek', 'volume', 'repeat', 'shuffle', 'audio', 'subtitle', 'message',
    'play-item']


def control_call(device, action, value):
    """Return the coroutine that sends a `control` action."""
    simple = {
        'play': device.media_play, 'pause': device.media_pause,
        'playpause': device.media_play_pause, 'stop': device.media_stop,
        'next': device.media_next, 'previous': device.media_previous,
        'volumeup': device.volume_up, 'volumedown': device.volume_down,
        'mute': lambda: device.set_mute(True),
        'unmute': lambda: device.set_mute(False),
        'togglemute': device.toggle_mute,
    }
    if action in simple:
        return simple[action]()
    try:
        if action == 'seek':
            return device.media_seek(float(value))
        if action == 'volume':
            return device.set_volume(int(value))
        if action == 'repeat':
            return device.set_repeat_mode(value)
        if action == 'shuffle':
            if value not in ('on', 'off'):
                raise ValueError('shuffle takes on or off')
            return device.set_shuffle(value == 'on')
        if action == 'audio':
            return device.set_audio_stream_index(int(value))
        if action == 'subtitle':
            return device.set_subtitle_stream_index(int(value))
        if action == 'message':
            return device.send_message(value, header='pyEmby', timeout=10)
        if action == 'play-item':
            return device.play_items([value])
    except ValueError as err:
        raise SystemExit('Invalid value for {}: {}'.format(action, err))
    raise SystemExit('Unknown action {}'.format(action))


def describe(device):
    """One-line summary of a device's current state."""
    parts = [device.state]
    if device.is_nowplaying:
        title = device.media_title or '?'
        if device.media_series_title:
            title = '{} S{}E{} {}'.format(device.media_series_title,
                                         device.media_season,
                                         device.media_episode, title)
        elif device.media_artist:
            title = '{} - {}'.format(device.media_artist, title)
        parts.append('[{}] {}'.format(device.media_type, title))
        if device.media_position is not None and device.media_runtime:
            parts.append('{:.0f}/{:.0f}s ({:.0f}%)'.format(
                device.media_position, device.media_runtime,
                device.media_percent_played))
    if not device.supports_remote_control:
        parts.append('(no remote control)')
    return '  '.join(parts)


def find_device(emby, query):
    if query in emby.devices:
        return emby.devices[query]
    query = query.lower()
    matches = [dev for key, dev in emby.devices.items()
               if query in key.lower() or query in (dev.name or '').lower()]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        sys.exit('No device matches {!r}. Run `info` to list devices.'.format(query))
    sys.exit('{!r} matches several devices:\n  {}'.format(
        query, '\n  '.join('{} ({})'.format(d.name, key)
                           for key, d in emby.devices.items() if d in matches)))


def print_devices(emby):
    if not emby.devices:
        print('No client sessions reported by the server.')
    for key, device in sorted(emby.devices.items()):
        print('{}  ({}, user: {})\n    key: {}\n    {}\n    {}'.format(
            device.name, device.client, device.username or '-', key,
            describe(device), describe_details(device)))


def describe_details(device):
    """One line with the device's player details and supported commands."""
    parts = []
    if device.volume_level is not None:
        parts.append('volume {}'.format(device.volume_level))
    if device.is_muted:
        parts.append('muted')
    if device.repeat_mode and device.repeat_mode != 'RepeatNone':
        parts.append(device.repeat_mode)
    if device.shuffle:
        parts.append('shuffle')
    if device.play_method:
        parts.append(device.play_method)
    if device.playback_rate not in (None, 1):
        parts.append('speed {}'.format(device.playback_rate))
    parts.append('commands: {}'.format(
        ', '.join(device.supported_commands) or 'none'))
    return '  '.join(parts)


async def wait_registered(emby, timeout):
    """Start the connection and wait until the initial session list loads."""
    emby.start()
    deadline = time.monotonic() + timeout
    while not emby._registered:  # pylint: disable=protected-access
        if time.monotonic() > deadline:
            raise SystemExit('Could not register with {} within {:.0f}s; '
                             'see the log above.'.format(
                                 emby.construct_url(API_URL), timeout))
        await asyncio.sleep(0.1)


async def monitor(emby):
    loop = asyncio.get_running_loop()
    watched = set()
    started = time.monotonic()

    def log(event, key):
        device = emby.devices.get(key)
        name = device.name if device else key
        detail = describe(device) if device else ''
        print('{:7.1f}s  {:<8} {}  {}'.format(
            time.monotonic() - started, event, name, detail), flush=True)

    def on_update(key):
        log('update', key)

    def on_new(_):
        for key in emby.devices:
            if key not in watched:
                watched.add(key)
                emby.add_update_callback(on_update, key)
                log('new', key)

    def on_stale(key):
        log('stale', key)

    def on_connection(connected):
        print('{:7.1f}s  {}'.format(
            time.monotonic() - started,
            'connected: receiving live updates' if connected
            else 'disconnected: device states are not being updated'),
            flush=True)

    def on_event(message_type, data):
        print('{:7.1f}s  event    {}  {:.200}'.format(
            time.monotonic() - started, message_type,
            json.dumps(data) if data not in ('', None) else ''), flush=True)

    emby.add_new_devices_callback(on_new)
    emby.add_stale_devices_callback(on_stale)
    emby.add_connection_callback(on_connection)
    emby.add_event_callback(on_event)
    emby.start()
    print('Monitoring {} (Ctrl-C to quit)'.format(emby.construct_url(API_URL)),
          flush=True)
    await loop.create_future()  # run until interrupted


async def run(args):
    emby = EmbyServer(args.host, args.api_key, port=args.port, ssl=args.ssl)
    try:
        if args.command == 'monitor':
            await monitor(emby)
        elif args.command == 'info':
            try:
                info = await emby.get_server_info()
            except EmbyError as err:
                raise SystemExit('Cannot use server: {}'.format(err))
            print('Server: {} (Emby {})'.format(info.get('ServerName'),
                                                info.get('Version')))
            await wait_registered(emby, args.timeout)
            print_devices(emby)
        elif args.command == 'users':
            try:
                users = await emby.get_users()
            except EmbyError as err:
                raise SystemExit('Cannot list users: {}'.format(err))
            for user in users:
                flags = [name for name, on in (
                    ('admin', user.is_administrator),
                    ('hidden', user.is_hidden),
                    ('disabled', user.is_disabled),
                    ('no password', not user.has_password)) if on]
                last = user.last_activity_date
                print('{:<20} {}  last active {}  {}'.format(
                    user.name, user.id,
                    last.strftime('%Y-%m-%d %H:%M UTC') if last else 'never',
                    ', '.join(flags)))
            print('{} user(s)'.format(len(users)))
        elif args.command == 'capture':
            await wait_registered(emby, args.timeout)
            with open(args.file, 'w', encoding='utf-8') as handle:
                json.dump(emby.sessions, handle, indent=2, sort_keys=True)
            print('Wrote {} session(s) to {}. It contains user names, device '
                  'IDs and IP addresses: review before sharing or committing.'
                  .format(len(emby.sessions or []), args.file))
        elif args.command == 'control':
            await wait_registered(emby, args.timeout)
            device = find_device(emby, args.device)
            print('Before: {}  {}\n        {}'.format(
                device.name, describe(device), describe_details(device)))
            if args.action not in ('play', 'pause', 'playpause', 'stop',
                                   'next', 'previous', 'seek', 'play-item') \
                    and device.supported_commands \
                    and not device.supports_command(
                        CONTROL_COMMAND_NAMES.get(args.action, '')):
                print('Note: the device does not list this command in its '
                      'supported commands; it may ignore it.')
            try:
                await control_call(device, args.action, args.value)
            except EmbyError as err:
                raise SystemExit('Command failed: {}'.format(err))
            await asyncio.sleep(2)  # let the websocket report the change
            print('After:  {}  {}\n        {}'.format(
                device.name, describe(device), describe_details(device)))
    finally:
        await emby.stop()


def main():
    args = parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format='%(asctime)s %(levelname)-7s %(name)s: %(message)s',
        datefmt='%H:%M:%S')
    if not args.verbose:
        logging.getLogger('pyemby').setLevel(logging.WARNING)
    try:
        asyncio.run(run(args))
    except KeyboardInterrupt:
        print('\nStopped.')


if __name__ == '__main__':
    main()
