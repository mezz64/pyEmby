"""
pyemby.device
~~~~~~~~~~~~~~~~~~~~
Device access class.
Copyright (c) 2017-2021 John Mihalic <https://github.com/mezz64>
Licensed under the MIT license.

"""

from __future__ import annotations

from collections.abc import Coroutine, Mapping, Sequence
import logging
from typing import TYPE_CHECKING, Any, TypedDict

from pyemby.constants import (
    STATE_PAUSED, STATE_PLAYING, STATE_IDLE, STATE_OFF, API_URL,
    PLAY_COMMANDS, PLAY_NOW, REPEAT_MODES)

if TYPE_CHECKING:
    from pyemby.server import EmbyServer

_LOGGER = logging.getLogger(__name__)


class PlayState(TypedDict, total=False):
    """The PlayState of an Emby session, as far as pyEmby reads it."""

    PositionTicks: int
    IsPaused: bool
    IsMuted: bool
    VolumeLevel: int
    RepeatMode: str
    Shuffle: bool
    PlaybackRate: float
    CanSeek: bool
    PlayMethod: str
    AudioStreamIndex: int
    SubtitleStreamIndex: int


class NowPlayingItem(TypedDict, total=False):
    """The NowPlayingItem of an Emby session, as far as pyEmby reads it."""

    Id: str
    Name: str
    Type: str
    SeriesName: str
    ParentIndexNumber: int
    IndexNumber: int
    Album: str
    Artists: list[str] | str
    AlbumArtist: str
    RunTimeTicks: int
    IsThemeMedia: bool
    ThumbItemId: str
    PrimaryImageItemId: str
    ImageTags: dict[str, str]


class Session(TypedDict, total=False):
    """An Emby session from /Sessions, as far as pyEmby reads it.

    Emby sends more fields than these; they are kept in the dict but not
    typed here. Keys are missing when Emby has no value for them.
    """

    Id: str
    DeviceId: str
    DeviceName: str
    Client: str
    UserName: str
    UserId: str
    DeviceType: str
    ApplicationVersion: str
    SupportsRemoteControl: bool
    SupportedCommands: list[str]
    PlayableMediaTypes: list[str]
    NowPlayingItem: NowPlayingItem
    PlayState: PlayState


# Session values that are worth an update callback when they change, even
# while the device is paused or idle. (While playing, every update fires.)
_WATCHED_SESSION_KEYS = (
    'DeviceName', 'UserName', 'UserId', 'DeviceType', 'ApplicationVersion',
    'SupportsRemoteControl', 'SupportedCommands', 'PlayableMediaTypes')
_WATCHED_PLAYSTATE_KEYS = (
    'IsMuted', 'VolumeLevel', 'RepeatMode', 'Shuffle', 'PlaybackRate',
    'CanSeek', 'PlayMethod', 'AudioStreamIndex', 'SubtitleStreamIndex')


def watched_values(session: Session) -> tuple[Any, ...]:
    """Return the session values whose change should notify listeners.

    Compared by EmbyServer.update_check to report changes such as volume,
    mute or remote control support on a device that isn't playing.
    """
    play_state: Any = session.get('PlayState') or {}
    raw: Any = session
    return (tuple(raw.get(key) for key in _WATCHED_SESSION_KEYS)
            + tuple(play_state.get(key) for key in _WATCHED_PLAYSTATE_KEYS))


class EmbyDevice(object):
    """ Represents properties of an Emby Device. """

    session: Session

    def __init__(self, session: Session, server: EmbyServer) -> None:
        """Initialize Emby device object."""
        self.server = server
        self.is_active = True
        self.update_data(session)

    def update_data(self, session: Session) -> None:
        """ Update session object. """
        self.session = session

    def set_active(self, active: bool) -> None:
        """ Mark device as on/off. """
        self.is_active = active

    @property
    def session_raw(self) -> Session:
        """ Return raw session data. """
        return self.session

    @property
    def session_id(self) -> str | None:
        """ Return current session Id. """
        try:
            return self.session['Id']
        except KeyError:
            return None

    @property
    def unique_id(self) -> str | None:
        """ Return device id."""
        try:
            return self.session['DeviceId']
        except KeyError:
            return None

    @property
    def name(self) -> str | None:
        """ Return device name."""
        try:
            return self.session['DeviceName']
        except KeyError:
            return None

    @property
    def client(self) -> str | None:
        """ Return client name. """
        try:
            return self.session['Client']
        except KeyError:
            return None

    @property
    def username(self) -> str | None:
        """ Return device name."""
        try:
            return self.session['UserName']
        except KeyError:
            return None

    @property
    def app_version(self) -> str | None:
        """Return the client app's version, e.g. '2.0.97'.

        Emby reports this for every session; it changes when the app on
        the device is updated.
        """
        return self.session.get('ApplicationVersion')

    @property
    def media_title(self) -> str | None:
        """ Return title currently playing."""
        try:
            return self.session['NowPlayingItem']['Name']
        except KeyError:
            return None

    @property
    def media_season(self) -> int | None:
        """Season of curent playing media (TV Show only)."""
        try:
            return self.session['NowPlayingItem']['ParentIndexNumber']
        except KeyError:
            return None

    @property
    def media_series_title(self) -> str | None:
        """The title of the series of current playing media (TV Show only)."""
        try:
            return self.session['NowPlayingItem']['SeriesName']
        except KeyError:
            return None

    @property
    def media_episode(self) -> int | None:
        """Episode of current playing media (TV Show only)."""
        try:
            return self.session['NowPlayingItem']['IndexNumber']
        except KeyError:
            return None

    @property
    def media_album_name(self) -> str | None:
        """Album name of current playing media (Music track only)."""
        try:
            return self.session['NowPlayingItem']['Album']
        except KeyError:
            return None

    @property
    def media_artist(self) -> str | None:
        """Artist(s) of current playing media (Music track only).

        Multiple artists are joined into one comma separated string.
        """
        try:
            artists = self.session['NowPlayingItem']['Artists']
        except KeyError:
            return None
        if isinstance(artists, str):
            return artists or None
        return ', '.join(artist for artist in artists if artist) or None

    @property
    def media_album_artist(self) -> str | None:
        """Album artist of current playing media (Music track only)."""
        try:
            return self.session['NowPlayingItem']['AlbumArtist']
        except KeyError:
            return None

    @property
    def media_id(self) -> str | None:
        """ Return title currently playing."""
        try:
            return self.session['NowPlayingItem']['Id']
        except KeyError:
            return None

    @property
    def media_type(self) -> str | None:
        """ Return type currently playing."""
        try:
            return self.session['NowPlayingItem']['Type']
        except KeyError:
            return None

    @property
    def media_image_url_deprecated(self) -> str | None:
        """Image url of current playing media."""
        if self.is_nowplaying:
            base = self.server.construct_url(API_URL)
            try:
                image_id = self.session['NowPlayingItem']['ThumbItemId']
                image_type = 'Thumb'
            except KeyError:
                try:
                    image_id = self.session[
                        'NowPlayingItem']['PrimaryImageItemId']
                    image_type = 'Primary'
                except KeyError:
                    return None
            url = '{0}/Items/{1}/Images/{2}?api_key={3}'.format(
                base, image_id, image_type, self.server.api_key)
            return url
        else:
            return None

    @property
    def media_image_url(self) -> str | None:
        """Image url of current playing media."""
        if self.is_nowplaying:
            base = self.server.construct_url(API_URL)
            try:
                image_id = self.session['NowPlayingItem']['ImageTags']['Thumb']
                image_type = 'Thumb'
            except KeyError:
                try:
                    image_id = self.session[
                        'NowPlayingItem']['ImageTags']['Primary']
                    image_type = 'Primary'
                except KeyError:
                    return None
            url = '{0}/Items/{1}/Images/{2}?width=500&tag={3}&api_key={4}'.format(
                base, self.media_id, image_type, image_id, self.server.api_key)
            return url
        else:
            return None

    @property
    def media_position(self) -> float | None:
        """ Return position currently playing."""
        try:
            return int(self.session['PlayState']['PositionTicks']) / 10000000
        except KeyError:
            return None

    @property
    def media_runtime(self) -> float | None:
        """ Return total runtime length."""
        try:
            return int(
                self.session['NowPlayingItem']['RunTimeTicks']) / 10000000
        except KeyError:
            return None

    @property
    def media_percent_played(self) -> float | None:
        """ Return media percent played. """
        position = self.media_position
        runtime = self.media_runtime
        if position is None or runtime is None:
            return None
        return (position / runtime) * 100

    @property
    def state(self) -> str:
        """ Return current playstate of the device. """
        if self.is_active:
            if 'NowPlayingItem' in self.session:
                if self.session.get('PlayState', {}).get('IsPaused'):
                    return STATE_PAUSED
                else:
                    return STATE_PLAYING
            else:
                return STATE_IDLE
        else:
            return STATE_OFF

    @property
    def is_nowplaying(self) -> bool:
        """ Return true if an item is currently active. """
        if self.state == 'Idle' or self.state == 'Off':
            return False
        else:
            return True

    @property
    def supports_remote_control(self) -> bool:
        """ Return remote control status. """
        return self.session.get('SupportsRemoteControl', False)

    @property
    def supported_commands(self) -> list[str]:
        """Return the general commands the client accepts.

        For example 'SetVolume', 'Mute' or 'DisplayMessage'. Empty if the
        client reports none. Playback commands (play, pause, seek, ...)
        are not listed here.
        """
        return list(self.session.get('SupportedCommands') or [])

    @property
    def playable_media_types(self) -> list[str]:
        """Return the media types the client can play, e.g. ['Video']."""
        return list(self.session.get('PlayableMediaTypes') or [])

    @property
    def device_type(self) -> str | None:
        """Return the device type, if the client reports one."""
        return self.session.get('DeviceType')

    @property
    def user_id(self) -> str | None:
        """Return the ID of the user signed in on the device."""
        return self.session.get('UserId')

    def _play_state(self) -> PlayState:
        return self.session.get('PlayState') or {}

    @property
    def volume_level(self) -> int | None:
        """Return the volume, 0 to 100, if the client reports it."""
        return self._play_state().get('VolumeLevel')

    @property
    def is_muted(self) -> bool | None:
        """Return True if the client reports it is muted."""
        return self._play_state().get('IsMuted')

    @property
    def repeat_mode(self) -> str | None:
        """Return 'RepeatNone', 'RepeatAll' or 'RepeatOne'."""
        return self._play_state().get('RepeatMode')

    @property
    def shuffle(self) -> bool | None:
        """Return True if the client is shuffling its queue."""
        return self._play_state().get('Shuffle')

    @property
    def playback_rate(self) -> float | None:
        """Return the playback speed, 1 for normal speed."""
        return self._play_state().get('PlaybackRate')

    @property
    def can_seek(self) -> bool:
        """Return True if the current media can be seeked."""
        return bool(self._play_state().get('CanSeek', False))

    @property
    def play_method(self) -> str | None:
        """Return 'DirectPlay', 'DirectStream' or 'Transcode' while playing."""
        return self._play_state().get('PlayMethod')

    @property
    def audio_stream_index(self) -> int | None:
        """Return the index of the audio stream being played."""
        return self._play_state().get('AudioStreamIndex')

    @property
    def subtitle_stream_index(self) -> int | None:
        """Return the index of the subtitle stream shown; -1 means off."""
        return self._play_state().get('SubtitleStreamIndex')

    async def set_playstate(self, state: str, pos: float = 0) -> None:
        """Send a playstate command to this device.

        Raises EmbyAuthError if the API key is rejected, EmbyConnectionError
        if the server can't be reached, and EmbyError with the server's
        message if the command is refused (e.g. the session has ended).
        """
        url = '{}/Sessions/{}/Playing/{}'.format(
            self.server.construct_url(API_URL), self.session_id, state)
        params: dict[str, int | str] = {}

        if state == 'seek':
            params['SeekPositionTicks'] = int(pos * 10000000)
            params['static'] = 'true'

        _LOGGER.debug('Playstate URL: %s', url)

        await self.server._post(url, params)

    def media_play(self) -> Coroutine[Any, Any, None]:
        """ Send play command to device. """
        return self.set_playstate('unpause')

    def media_pause(self) -> Coroutine[Any, Any, None]:
        """ Send pause command to device. """
        return self.set_playstate('pause')

    def media_stop(self) -> Coroutine[Any, Any, None]:
        """ Send stop command to device. """
        return self.set_playstate('stop')

    def media_next(self) -> Coroutine[Any, Any, None]:
        """ Send next track command to device. """
        return self.set_playstate('nexttrack')

    def media_previous(self) -> Coroutine[Any, Any, None]:
        """ Send previous track command to device. """
        return self.set_playstate('previoustrack')

    def media_seek(self, position: float) -> Coroutine[Any, Any, None]:
        """ Send seek command to device. """
        return self.set_playstate('seek', position)

    def media_play_pause(self) -> Coroutine[Any, Any, None]:
        """Toggle between playing and paused."""
        return self.set_playstate('PlayPause')

    def supports_command(self, command: str) -> bool:
        """Return True if the client lists command in supported_commands.

        Use it to decide which controls to offer for a device: the
        general command helpers below send a command whether or not the
        client lists it. The match ignores case.
        """
        command = command.lower()
        return any(name.lower() == command
                   for name in self.supported_commands)

    async def send_command(
            self, command: str,
            arguments: Mapping[str, Any] | None = None) -> None:
        """Send a general command, such as 'GoHome' or 'SetVolume'.

        Argument values are sent as strings, which is what Emby expects:
        True and False become 'true' and 'false'. Raises like
        set_playstate().
        """
        url = '{}/Sessions/{}/Command'.format(
            self.server.construct_url(API_URL), self.session_id)
        body: dict[str, Any] = {'Name': command}
        if arguments:
            body['Arguments'] = {
                key: _argument_string(value)
                for key, value in arguments.items()}
        _LOGGER.debug('General command %s: %s', command, body)
        await self.server._post(url, json_body=body)

    def set_volume(self, level: int) -> Coroutine[Any, Any, None]:
        """Set the volume, 0 to 100. Raises ValueError outside that range."""
        if isinstance(level, bool) or not 0 <= level <= 100:
            raise ValueError(
                'volume must be from 0 to 100, got {!r}'.format(level))
        return self.send_command('SetVolume', {'Volume': round(level)})

    def volume_up(self) -> Coroutine[Any, Any, None]:
        """Turn the volume up one step."""
        return self.send_command('VolumeUp')

    def volume_down(self) -> Coroutine[Any, Any, None]:
        """Turn the volume down one step."""
        return self.send_command('VolumeDown')

    def set_mute(self, muted: bool) -> Coroutine[Any, Any, None]:
        """Mute (True) or unmute (False)."""
        return self.send_command('Mute' if muted else 'Unmute')

    def toggle_mute(self) -> Coroutine[Any, Any, None]:
        """Toggle mute."""
        return self.send_command('ToggleMute')

    def set_repeat_mode(self, mode: str) -> Coroutine[Any, Any, None]:
        """Set repeat to 'RepeatNone', 'RepeatAll' or 'RepeatOne'.

        Raises ValueError for any other value.
        """
        if mode not in REPEAT_MODES:
            raise ValueError('repeat mode must be one of {}, got {!r}'.format(
                ', '.join(REPEAT_MODES), mode))
        return self.send_command('SetRepeatMode', {'RepeatMode': mode})

    def set_shuffle(self, shuffle: bool) -> Coroutine[Any, Any, None]:
        """Turn shuffle on (True) or off (False)."""
        return self.send_command('SetShuffle', {'Shuffle': bool(shuffle)})

    def set_audio_stream_index(self, index: int) -> Coroutine[Any, Any, None]:
        """Switch to the audio stream with this index."""
        return self.send_command('SetAudioStreamIndex', {'Index': index})

    def set_subtitle_stream_index(
            self, index: int) -> Coroutine[Any, Any, None]:
        """Show the subtitle stream with this index; -1 turns subtitles off."""
        return self.send_command('SetSubtitleStreamIndex', {'Index': index})

    async def send_message(self, text: str, header: str | None = None,
                           timeout: float | None = None) -> None:
        """Show a message on the device's screen.

        timeout is in seconds. Without one, the message stays until the
        user dismisses it. Raises like set_playstate().
        """
        url = '{}/Sessions/{}/Message'.format(
            self.server.construct_url(API_URL), self.session_id)
        body: dict[str, Any] = {'Text': text}
        if header is not None:
            body['Header'] = header
        if timeout is not None:
            body['TimeoutMs'] = int(timeout * 1000)
        await self.server._post(url, json_body=body)

    async def play_items(self, item_ids: Sequence[str],
                         command: str = PLAY_NOW,
                         start_position: float | None = None) -> None:
        """Play library items on the device.

        item_ids are Emby item IDs, played in order. command is one of
        'PlayNow' (default), 'PlayNext', 'PlayLast', 'PlayShuffle' or
        'PlayInstantMix'. start_position is in seconds and applies to the
        first item. Raises ValueError for an unknown command or no items,
        otherwise raises like set_playstate().
        """
        if isinstance(item_ids, str):
            item_ids = [item_ids]
        if not item_ids:
            raise ValueError('item_ids is empty')
        if command not in PLAY_COMMANDS:
            raise ValueError('play command must be one of {}, got {!r}'.format(
                ', '.join(PLAY_COMMANDS), command))
        url = '{}/Sessions/{}/Playing'.format(
            self.server.construct_url(API_URL), self.session_id)
        params: dict[str, Any] = {'ItemIds': ','.join(item_ids),
                                  'PlayCommand': command}
        if start_position is not None:
            params['StartPositionTicks'] = int(start_position * 10000000)
        await self.server._post(url, params)


def _argument_string(value: Any) -> str:
    """Convert a general command argument to the string Emby expects."""
    if isinstance(value, bool):
        return 'true' if value else 'false'
    return str(value)
